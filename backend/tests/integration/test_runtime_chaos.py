"""The runtime's persistence on PostgreSQL, and chaos (task 2.13): `./x test-int -m chaos`.

The database outage is made by a TCP proxy between the app and PostgreSQL: cutting
it kills every open connection and refuses new ones, which is what the app sees when
the database container restarts; restoring it is the database coming back. (The dev
container has no Docker socket, so the test cannot restart the compose service
itself; the client-side effect is the same.) Slow and failing inference come from
the fake backend.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
from collections.abc import AsyncIterator, Iterator
from dataclasses import replace

import pytest
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.pool import NullPool

from openspan03.adapters.persistence.crypto import SecretBox
from openspan03.adapters.persistence.db import make_engine
from openspan03.adapters.persistence.repositories import SqlStore
from openspan03.domain.models import Decision, RunMode
from openspan03.services.executors import Executors
from openspan03.services.persistence_writer import WriterConfig
from openspan03.services.stream_manager import StreamManager
from openspan03.services.stream_runtime import Lifecycle, StreamRuntime
from tests.integration.conftest import database_url
from tests.runtime_support import (
    FAST_CONFIG,
    RED,
    ListSource,
    TruthBackend,
    make_deps,
    new_run,
    queued,
    read_all,
    runtime_asks,
    scene_frames,
    seed,
    stream_and_asks,
)


class TcpProxy:
    """127.0.0.1:<port> -> PostgreSQL. `cut()` drops and refuses connections, `restore()`
    accepts them again on the same port, `delay_s` slows every chunk down."""

    def __init__(self, host: str, port: int) -> None:
        self._target = (host, port)
        self._server: asyncio.Server | None = None
        self._writers: set[asyncio.StreamWriter] = set()
        self.port = 0
        self.delay_s = 0.0

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", self.port)
        self.port = self._server.sockets[0].getsockname()[1]

    async def _pipe(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(OSError, asyncio.CancelledError):
            while data := await reader.read(65536):
                if self.delay_s:
                    await asyncio.sleep(self.delay_s)
                writer.write(data)
                await writer.drain()
        writer.close()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            up_reader, up_writer = await asyncio.open_connection(*self._target)
        except OSError:
            writer.close()
            return
        self._writers |= {writer, up_writer}
        try:
            await asyncio.gather(self._pipe(reader, up_writer), self._pipe(up_reader, writer))
        finally:
            self._writers -= {writer, up_writer}

    async def cut(self) -> None:
        if self._server is not None:
            self._server.close()
            self._server = None
        for writer in list(self._writers):
            transport = writer.transport
            transport.abort()
        self._writers.clear()

    async def restore(self) -> None:
        await self.start()

    async def close(self) -> None:
        await self.cut()


@pytest.fixture
async def proxy() -> AsyncIterator[TcpProxy]:
    url = make_url(database_url())
    p = TcpProxy(url.host or "db", url.port or 5432)
    await p.start()
    yield p
    await p.close()


@pytest.fixture
async def proxied_store(engine: AsyncEngine, box: SecretBox, proxy: TcpProxy) -> AsyncIterator[SqlStore]:
    """A store whose connections go through the proxy (the `engine` fixture truncates first)."""
    del engine
    url = make_url(database_url()).set(host="127.0.0.1", port=proxy.port)
    proxied = make_engine(url.render_as_string(hide_password=False), poolclass=NullPool)
    yield SqlStore(proxied, box)
    await proxied.dispose()


@pytest.fixture
def executors() -> Iterator[Executors]:
    pools = Executors.create(image_threads=4, io_threads=2)
    yield pools
    pools.shutdown()


def paced(start_ms: int, *, live: bool) -> ListSource:
    return ListSource(scene_frames(), live=live, interval_s=0.002, start_ms=start_ms)


async def stored_decisions(store: SqlStore, run_id: str) -> list[Decision]:
    async with store.unit_of_work() as uow:
        return await uow.decisions.in_range(run_id)


WRITER = WriterConfig(
    flush_rows=10, flush_interval_s=0.05, retry_base_s=0.05, retry_max_s=0.3, close_timeout_s=10
)


async def test_truth_run_is_stored_once_on_postgres(sql_store: SqlStore, executors: Executors) -> None:
    stream, asks = stream_and_asks((RED,))
    await seed(sql_store, stream, asks)
    deps = make_deps(TruthBackend(), executors=executors, store=sql_store)
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=new_run(stream),
        asks=runtime_asks(asks),
        source_factory=lambda s: ListSource(scene_frames(), start_ms=s),
        deps=deps,
        config=replace(FAST_CONFIG, writer=WRITER),
    )
    await runtime.start()
    status = await runtime.wait()
    assert status.state is Lifecycle.STOPPED
    decisions = await read_all(sql_store, lambda u: u.decisions.in_range(runtime.run_id))
    assert [d.t_media_ms for d in decisions] == list(range(0, 8000, 200))
    events = await read_all(sql_store, lambda u: u.events.list_for_run(runtime.run_id))
    assert [(e.to_state, e.start_ms, e.end_ms) for e in events] == [("on", 2000, 6000), ("off", 6000, None)]
    frames = await read_all(sql_store, lambda u: u.frames.list_for_run(runtime.run_id))
    assert [f.t_media_ms for f in frames] == [2000, 6000]
    run = await read_all(sql_store, lambda u: u.runs.get(runtime.run_id))
    assert run.stats["beats"] == 40
    assert run.ended_at is not None


async def test_crash_and_resume_on_postgres(sql_store: SqlStore, executors: Executors) -> None:
    stream, asks = stream_and_asks((RED,))
    await seed(sql_store, stream, asks)
    deps = make_deps(TruthBackend(delay_s=0.01), executors=executors, store=sql_store)
    config = replace(FAST_CONFIG, writer=replace(WRITER, flush_interval_s=10))
    manager = StreamManager(
        scheduler=deps.scheduler, backend=deps.backend, bus=deps.bus, frame_store=deps.frame_store,
        executors=executors, clock=deps.clock, store=sql_store, config=config,
    )  # fmt: skip
    frames = scene_frames()
    status = await manager.start(
        stream,
        asks,
        mode=RunMode.BATCH,
        source_factory=lambda s: ListSource(frames, start_ms=s, interval_s=0.005),
    )
    runtime = manager.runtime(stream.id)
    assert runtime is not None
    while runtime.stats.beats < 25:
        await asyncio.sleep(0.005)
    await runtime.kill()
    stored = await read_all(sql_store, lambda u: u.decisions.in_range(status.run_id))
    assert runtime.stats.beats - len(stored) <= WRITER.flush_rows  # at most one batch lost
    await manager.resume(stream, asks, status.run_id, source_factory=lambda s: ListSource(frames, start_ms=s))
    final = await asyncio.wait_for(manager.runtime(stream.id).wait(), 30)  # type: ignore[union-attr]
    assert final.state is Lifecycle.STOPPED
    stored = await read_all(sql_store, lambda u: u.decisions.in_range(status.run_id))
    assert [d.t_media_ms for d in stored] == list(range(0, 8000, 200))  # complete, no duplicates
    events = await read_all(sql_store, lambda u: u.events.list_for_run(status.run_id))
    assert [e.to_state for e in events] == ["on", "off"]


# --- chaos -------------------------------------------------------------------------------------


@pytest.mark.chaos
async def test_database_restart_during_a_live_run(
    proxied_store: SqlStore, proxy: TcpProxy, executors: Executors
) -> None:
    stream, asks = stream_and_asks((RED,))
    await seed(proxied_store, stream, asks)
    deps = make_deps(TruthBackend(), executors=executors, store=proxied_store)
    run = new_run(stream, RunMode.LIVE)
    beats = deps.bus.subscribe(f"run.{run.id}.beats", maxsize=10_000)
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=run,
        asks=runtime_asks(asks),
        source_factory=lambda s: ListSource(scene_frames(), live=True, interval_s=0.05),
        deps=deps,
        config=replace(FAST_CONFIG, writer=WRITER),
    )
    await runtime.start()
    await asyncio.sleep(0.4)
    await proxy.cut()  # the database goes away mid-run
    for _ in range(200):
        if runtime.state is Lifecycle.DEGRADED:
            break
        await asyncio.sleep(0.01)
    assert runtime.state is Lifecycle.DEGRADED
    assert runtime.reason is not None
    assert "database unavailable" in runtime.reason
    during = queued(beats)
    await asyncio.sleep(0.5)
    assert queued(beats) > during  # live beats keep flowing
    await proxy.restore()  # and comes back
    for _ in range(300):
        if runtime.status().state is Lifecycle.RUNNING:
            break
        await asyncio.sleep(0.01)
    assert runtime.status().state is Lifecycle.RUNNING
    status = await asyncio.wait_for(runtime.wait(), 30)
    stored = await read_all(proxied_store, lambda u: u.decisions.in_range(run.id))
    keys = [(d.ask_id, d.t_media_ms) for d in stored]
    assert len(keys) == len(set(keys))
    assert len(stored) + status.dropped_rows == status.stats["beats"]  # every beat stored or counted
    assert status.dropped_rows == 0  # the buffer held the outage


@pytest.mark.chaos
async def test_slow_database_batch_waits_live_drops_counted(
    proxied_store: SqlStore, proxy: TcpProxy, executors: Executors
) -> None:
    proxy.delay_s = 0.05
    tight = replace(WRITER, flush_rows=5, max_rows=10)
    for mode in (RunMode.BATCH, RunMode.LIVE):
        stream, asks = stream_and_asks((RED,))
        await seed(proxied_store, stream, asks)
        deps = make_deps(TruthBackend(), executors=executors, store=proxied_store)
        runtime = StreamRuntime(
            stream_id=stream.id,
            run=new_run(stream, mode),
            asks=runtime_asks(asks),
            source_factory=functools.partial(paced, live=mode is RunMode.LIVE),
            deps=deps,
            config=replace(FAST_CONFIG, writer=tight, max_carry_s=0.0),
        )
        await runtime.start()
        status = await asyncio.wait_for(runtime.wait(), 60)
        stored = await stored_decisions(proxied_store, runtime.run_id)
        if mode is RunMode.BATCH:
            assert status.dropped_rows == 0
            assert len(stored) == 40  # batch waited for the database
        else:
            assert status.dropped_rows > 0  # live kept real time and counted what it dropped
            assert len(stored) + status.dropped_rows == status.stats["beats"]


@pytest.mark.chaos
async def test_slow_and_failing_inference(sql_store: SqlStore, executors: Executors) -> None:
    stream, asks = stream_and_asks((RED,))
    await seed(sql_store, stream, asks)
    backend = TruthBackend(delay_s=0.08)  # slower than the frames come in
    deps = make_deps(backend, executors=executors, store=sql_store)
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=new_run(stream, RunMode.LIVE),
        asks=runtime_asks(asks),
        source_factory=lambda s: ListSource(scene_frames(), live=True, interval_s=0.03),
        deps=deps,
        config=replace(FAST_CONFIG, writer=WRITER, max_carry_s=0.0),
    )
    await runtime.start()
    await asyncio.sleep(0.3)
    backend.fail = True
    for _ in range(200):
        if runtime.state is Lifecycle.PAUSED:
            break
        await asyncio.sleep(0.01)
    assert runtime.state is Lifecycle.PAUSED
    backend.fail = False
    status = await asyncio.wait_for(runtime.wait(), 30)
    assert status.state is Lifecycle.STOPPED
    stats = status.stats
    assert stats["dropped_beats"] > 0  # latest wins under slow inference
    stored = await read_all(sql_store, lambda u: u.decisions.in_range(runtime.run_id))
    assert len(stored) == stats["beats"]
    assert stats["beats"] + stats["dropped_beats"] + stats["failed_beats"] == stats["frames"]
