# ruff: noqa: PT018
"""A fast model server that refuses every request (HTTP 4xx) is shown on the stream.

Real engine and real HTTP: a StreamRuntime on a live source, the real `LlamaDecisionBackend` and
`EndpointClient`, and the truth server (tests/truth_server.py) made to answer 400 with a
llama.cpp-style body, as a `llama-server` restarted without `--mmproj` does. Until now such a beat
was a lost beat with nothing attached: a new stream stayed `starting` for ever.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterator
from dataclasses import replace
from http.server import ThreadingHTTPServer
from typing import Any

import pytest

from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.adapters.inference.endpoints import EndpointClient
from openspan03.adapters.inference.llama_chat import OPENAI_LOGPROBS, LlamaDecisionBackend
from openspan03.adapters.inference.prompts import GENERIC_PROFILE
from openspan03.domain.models import RunMode
from openspan03.services.executors import Executors
from openspan03.services.health_cause import RAW_MAX
from openspan03.services.stream_runtime import Lifecycle, StreamRuntime
from tests.runtime_support import (
    FAST_CONFIG,
    ListSource,
    make_deps,
    new_run,
    runtime_asks,
    scene_frames,
    stream_and_asks,
)
from tests.truth_server import LLAMA_NO_MMPROJ, Handler


class _Refusing(Handler):
    """A handler class of its own: `refuse` is set per test, never on the shared one."""


@pytest.fixture
def executors() -> Iterator[Executors]:
    pools = Executors.create(image_threads=4, io_threads=2)
    yield pools
    pools.shutdown()


@pytest.fixture
def server() -> Iterator[tuple[str, type[Handler]]]:
    handler = type("_Refusing", (_Refusing,), {"refuse": None})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=httpd.serve_forever, name="truth-server", daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", handler
    httpd.shutdown()
    httpd.server_close()
    thread.join(5)


async def _wait_for(predicate: Any, seconds: float = 20.0) -> None:
    async with asyncio.timeout(seconds):
        while not predicate():
            await asyncio.sleep(0.02)


async def _watching(url: str, executors: Executors) -> tuple[StreamRuntime, EndpointClient]:
    stream, asks = stream_and_asks()
    client = EndpointClient("fast", url, timeout_s=3.0)
    backend = LlamaDecisionBackend(client, model="truth", profile=GENERIC_PROFILE, route=OPENAI_LOGPROBS)
    deps = make_deps(backend, executors=executors, bus=InMemoryEventBus())
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=new_run(stream, RunMode.LIVE),
        asks=runtime_asks(asks),
        source_factory=lambda start: ListSource(scene_frames() * 30, live=True, interval_s=0.05, start_ms=0),
        deps=deps,
        config=replace(FAST_CONFIG, live_deadline_s=2.0, slow_after_misses=2),
    )
    await runtime.start()
    return runtime, client


async def test_a_server_that_refuses_every_beat_is_shown_and_clears_at_the_first_answer(
    server: tuple[str, type[Handler]], executors: Executors
) -> None:
    url, handler = server
    handler.refuse = (400, LLAMA_NO_MMPROJ)
    runtime, client = await _watching(url, executors)
    try:
        await _wait_for(lambda: runtime.state is Lifecycle.DEGRADED, 10)
        status = runtime.status()
        assert status.cause.code == "fast_endpoint_refused", status.cause
        assert "Settings > Models" in (status.cause.detail or "")
        assert "mmproj" in (status.cause.raw or "") and "HTTP 400" in (status.cause.raw or "")
        assert status.limited_by == "none"  # it answers at once: not overload, not the source
        handler.refuse = None  # the server is fixed
        await _wait_for(lambda: runtime.state is Lifecycle.RUNNING, 10)
        assert runtime.status().cause.code is None
    finally:
        await runtime.stop()
        await client.aclose()


async def test_the_message_is_cleaned_and_capped(
    server: tuple[str, type[Handler]], executors: Executors
) -> None:
    url, handler = server
    handler.refuse = (
        400,
        "bad\x00 \x1b[31mrequest\x1b[0m " + "x" * 5000 + " Authorization: Bearer sk-secret-123456",
    )
    runtime, client = await _watching(url, executors)
    try:
        await _wait_for(lambda: runtime.state is Lifecycle.DEGRADED, 10)
        raw = runtime.status().cause.raw or ""
        assert 0 < len(raw) <= RAW_MAX
        assert "\x00" not in raw and "\x1b" not in raw
        assert "sk-secret-123456" not in raw
    finally:
        await runtime.stop()
        await client.aclose()


async def test_a_busy_answer_of_the_server_is_not_a_refusal(
    server: tuple[str, type[Handler]], executors: Executors
) -> None:
    """429 means wait and ask again: it never marks the stream."""
    url, handler = server
    handler.refuse = (429, "slot busy")
    runtime, client = await _watching(url, executors)
    try:
        await asyncio.sleep(1.5)
        assert runtime.status().cause.code != "fast_endpoint_refused"
        assert runtime.state is not Lifecycle.DEGRADED
    finally:
        await runtime.stop()
        await client.aclose()


async def test_one_refused_beat_does_not_mark_the_stream(
    server: tuple[str, type[Handler]], executors: Executors
) -> None:
    url, handler = server
    handler.refuse = (400, LLAMA_NO_MMPROJ)
    stream, asks = stream_and_asks()
    client = EndpointClient("fast", url, timeout_s=3.0)
    backend = LlamaDecisionBackend(client, model="truth", profile=GENERIC_PROFILE, route=OPENAI_LOGPROBS)
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=new_run(stream, RunMode.LIVE),
        asks=runtime_asks(asks),
        source_factory=lambda start: ListSource(scene_frames() * 30, live=True, interval_s=0.05, start_ms=0),
        deps=make_deps(backend, executors=executors, bus=InMemoryEventBus()),
        config=replace(FAST_CONFIG, live_deadline_s=2.0, slow_after_misses=1000),
    )
    await runtime.start()
    try:
        await asyncio.sleep(1.5)
        assert runtime.state is not Lifecycle.DEGRADED
    finally:
        await runtime.stop()
        await client.aclose()
