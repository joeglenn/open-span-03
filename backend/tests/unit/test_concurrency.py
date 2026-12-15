"""Concurrency rule: blocking and CPU work runs in the app's named pools, the event loop
stays responsive, and independent streams use several cores at once."""

from __future__ import annotations

import asyncio
import hashlib
import threading
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest

from openspan03.adapters.persistence.crypto import SecretBox
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.storage import disk_frames
from openspan03.adapters.storage.disk_frames import DiskFrameStore
from openspan03.api.app import create_app
from openspan03.config import Settings
from openspan03.domain.models import RunMode
from openspan03.services.executors import (
    IMAGE_THREAD_PREFIX,
    IO_THREAD_PREFIX,
    Executors,
    default_image_threads,
)
from openspan03.services.stream_runtime import StreamRuntime, default_prepare
from tests.runtime_support import (
    FAST_CONFIG,
    RED,
    ListSource,
    TruthBackend,
    make_deps,
    new_run,
    runtime_asks,
    scene_frames,
    stream_and_asks,
)

BLOCK = b"x" * (4 * 1024 * 1024)


def heavy(rounds: int) -> Any:
    """A CPU-bound image stage: hashlib releases the GIL on large buffers, like OpenCV."""

    def prepare(jpeg: bytes) -> Any:
        digest = b""
        for _ in range(rounds):
            digest = hashlib.sha256(BLOCK).digest()
        assert digest
        return default_prepare(jpeg)

    return prepare


class InlineExecutors(Executors):
    """The 'before': image work on the event loop itself (what the rule forbids)."""

    async def run_image(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
        return fn(*args, **kwargs)


@pytest.fixture
def executors() -> Iterator[Executors]:
    pools = Executors.create(image_threads=4, io_threads=2)
    yield pools
    pools.shutdown()


def test_pools_are_bounded_and_named() -> None:
    pools = Executors.create(image_threads=3, io_threads=2)
    assert pools.image._max_workers == 3
    assert pools.io._max_workers == 2
    assert 2 <= default_image_threads() <= 8
    pools.shutdown()
    assert pools.closed
    with pytest.raises(ValueError, match="at least one"):
        Executors.create(image_threads=0)


async def test_work_runs_on_the_named_threads(executors: Executors, tmp_path: Path) -> None:
    assert (await executors.run_image(lambda: threading.current_thread().name)).startswith(
        IMAGE_THREAD_PREFIX
    )
    assert (await executors.run_io(lambda: threading.current_thread().name)).startswith(IO_THREAD_PREFIX)
    # The frame ring writes (with fsync) in the I/O pool.
    seen: list[str] = []
    real = disk_frames._write_atomic

    def spy(*args: Any) -> None:
        seen.append(threading.current_thread().name)
        real(*args)

    disk_frames._write_atomic = spy  # type: ignore[assignment]
    try:
        store = DiskFrameStore(tmp_path, executor=executors.io)
        key = await store.put("run1", 0, b"\xff\xd8x")
        assert await store.pin(key)
    finally:
        disk_frames._write_atomic = real
    assert seen
    assert all(name.startswith(IO_THREAD_PREFIX) for name in seen)
    # Fernet for stream URIs, off the loop.
    box = SecretBox(b"0" * 43 + b"=", executor=executors.io)
    token = await box.aencrypt("rtsp://user:pw@cam/1")
    assert await box.adecrypt(token) == "rtsp://user:pw@cam/1"


async def test_runtime_decodes_frames_in_the_image_pool(executors: Executors) -> None:
    names: set[str] = set()

    def prepare(jpeg: bytes) -> Any:
        names.add(threading.current_thread().name)
        return default_prepare(jpeg)

    stream, asks = stream_and_asks((RED,))
    deps = make_deps(TruthBackend(), executors=executors, prepare=prepare)
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=new_run(stream),
        asks=runtime_asks(asks),
        source_factory=lambda s: ListSource(scene_frames(1), start_ms=s),
        deps=deps,
        config=FAST_CONFIG,
    )
    await runtime.start()
    await runtime.wait()
    assert names
    assert all(n.startswith(IMAGE_THREAD_PREFIX) for n in names)


async def _run_streams(executors: Executors, n: int, rounds: int, frames: int = 15) -> float:
    runtimes = []
    for _ in range(n):
        stream, asks = stream_and_asks((RED,))
        deps = make_deps(TruthBackend(), executors=executors, prepare=heavy(rounds))
        runtimes.append(
            StreamRuntime(
                stream_id=stream.id,
                run=new_run(stream),
                asks=runtime_asks(asks),
                source_factory=lambda s: ListSource(scene_frames(frames / 5), start_ms=s),
                deps=deps,
                config=replace(FAST_CONFIG, max_carry_s=0.0),
            )
        )
    started = time.perf_counter()
    for runtime in runtimes:
        await runtime.start()
    for runtime in runtimes:
        await runtime.wait()
    return time.perf_counter() - started


@pytest.mark.loop_timing
async def test_two_streams_run_in_parallel(executors: Executors) -> None:
    rounds = 20
    await _run_streams(executors, 1, rounds, frames=3)  # warm up
    one = await _run_streams(executors, 1, rounds)
    two = await _run_streams(executors, 2, rounds)
    print(f"\nCPU-heavy stage, 15 frames: one stream {one:.2f} s, two streams {two:.2f} s ({two / one:.2f}x)")
    assert two < 1.6 * one


async def _healthz_worst_ms(executors: Executors, tmp_path: Path) -> float:
    settings = Settings(fast_url="http://127.0.0.1:9", data_dir=tmp_path)
    app = create_app(settings, store=InMemoryStore())
    stream, asks = stream_and_asks((RED,))
    deps = make_deps(TruthBackend(), executors=executors, prepare=heavy(60))  # ~0.1 s per frame
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=new_run(stream, RunMode.LIVE),
        asks=runtime_asks(asks),
        source_factory=lambda s: ListSource(scene_frames(), live=True, interval_s=0.05),
        deps=deps,
        config=replace(FAST_CONFIG, max_carry_s=0.0),
    )
    worst = 0.0
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            await runtime.start()
            for _ in range(15):
                # Sleep 10 ms, then ask: anything over that is time the loop was not free.
                started = time.perf_counter()
                await asyncio.sleep(0.01)
                response = await client.get("/healthz")
                worst = max(worst, (time.perf_counter() - started - 0.01) * 1000)
                assert response.status_code == 200
            await runtime.stop()
    return worst


@pytest.mark.loop_timing
async def test_health_answers_fast_while_frames_are_crunched(executors: Executors, tmp_path: Path) -> None:
    pooled = await _healthz_worst_ms(executors, tmp_path / "a")
    inline = InlineExecutors(image=executors.image, io=executors.io)
    on_loop = await _healthz_worst_ms(inline, tmp_path / "b")
    print(f"\n/healthz worst of 15 while decoding: pool {pooled:.1f} ms, on the loop {on_loop:.1f} ms")
    assert pooled < 100
    assert on_loop > pooled  # the same work on the loop delays the health check
