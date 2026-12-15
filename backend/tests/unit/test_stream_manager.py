"""StreamManager and the deep-model confirm (tasks 2.12)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.adapters.inference.endpoints import EndpointRegistry
from openspan03.adapters.inference.fake import FakeChatClient
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.sources.ffmpeg import FfmpegFileSource
from openspan03.adapters.storage.fake import InMemoryFrameStore
from openspan03.clock import FakeClock, SystemClock
from openspan03.config import Settings
from openspan03.domain.asks import Escalation
from openspan03.domain.models import RunMode, StreamKind
from openspan03.errors import (
    Conflict,
    InferenceProtocolError,
    InferenceUnavailable,
    NotFound,
    ValidationFailed,
)
from openspan03.ports.inference import ChatMessage, DecisionRequest
from openspan03.services.ask_compiler import JsonChat
from openspan03.services.escalation import (
    ConfirmRequest,
    DeepConfirmer,
    FakeConfirmer,
    parse_verdict,
    proposed_answer,
)
from openspan03.services.executors import Executors
from openspan03.services.inference_scheduler import InferenceScheduler
from openspan03.services.stream_manager import (
    DeepJsonChat,
    EndpointView,
    RegistryDecisionBackend,
    StreamManager,
    ask_compiler,
    deep_chat,
    default_source_factory,
)
from openspan03.services.stream_runtime import Lifecycle, StreamStatus, status_topic
from tests.contract.suites.ports import TINY_JPEG
from tests.runtime_support import (
    BOXES,
    FAST_CONFIG,
    RED,
    ListSource,
    TruthBackend,
    scene_frames,
    seed,
    stream_and_asks,
)


@pytest.fixture
def executors() -> Iterator[Executors]:
    pools = Executors.create(image_threads=2, io_threads=2)
    yield pools
    pools.shutdown()


def manager_for(executors: Executors, store: InMemoryStore | None = None, **kw: object) -> StreamManager:
    clock = SystemClock()
    return StreamManager(
        scheduler=InferenceScheduler(clock, concurrency={"fast": 2}),
        backend=kw.pop("backend", TruthBackend(delay_s=0.005)),  # type: ignore[arg-type]
        bus=InMemoryEventBus(),
        frame_store=InMemoryFrameStore(),
        executors=executors,
        clock=clock,
        store=store,
        config=FAST_CONFIG,
        **kw,  # type: ignore[arg-type]
    )


async def test_start_status_stop_for_many_streams(executors: Executors) -> None:
    store = InMemoryStore()
    manager = manager_for(executors, store, slots=lambda: 2)
    started = []
    for _ in range(3):
        stream, asks = stream_and_asks((RED, BOXES))
        await seed(store, stream, asks)
        started.append(
            await manager.start(
                stream,
                asks,
                mode=RunMode.LIVE,
                source_factory=lambda s: ListSource(scene_frames(), live=True, interval_s=0.02),
            )
        )
        with pytest.raises(Conflict):
            await manager.start(stream, asks, mode=RunMode.LIVE, source_factory=lambda s: ListSource([]))
    assert [s.state for s in started] == [Lifecycle.STARTING] * 3
    await asyncio.sleep(0.3)
    statuses = manager.statuses()
    assert {s.state for s in statuses} == {Lifecycle.RUNNING}
    assert all(s.demand_hz == 6.0 for s in statuses)  # 5 Hz + 1 Hz
    assert manager.demand_hz() == 18.0
    capacity = manager.capacity_hz()
    assert capacity is not None
    assert capacity > 0
    assert all(s.capacity_hz is not None and s.capacity_hz > 0 for s in manager.statuses())
    slots = {manager.runtime(s.stream_id)._slot for s in started}  # type: ignore[union-attr]
    assert slots == {0, 1}  # slot affinity: streams spread over the server's slots
    stopped = await manager.stop(started[0].stream_id)
    assert stopped.state is Lifecycle.STOPPED
    assert stopped.reason == "stopped by user"
    status = manager.status(started[0].stream_id)
    assert status is not None
    assert status.state is Lifecycle.STOPPED
    await manager.shutdown()
    assert {s.state for s in manager.statuses()} == {Lifecycle.STOPPED}
    assert {s.reason for s in manager.statuses()[1:]} == {"app shutting down"}
    with pytest.raises(ValidationFailed, match="shutting down"):
        await manager.start(stream, asks, mode=RunMode.LIVE)
    with pytest.raises(NotFound):
        await manager.stop("nope")
    assert manager.status("nope") is None


async def test_a_finished_stream_can_start_again(executors: Executors) -> None:
    manager = manager_for(executors)
    stream, asks = stream_and_asks((RED,))
    first = await manager.start(
        stream, asks, mode=RunMode.BATCH, source_factory=lambda s: ListSource(scene_frames(1))
    )
    await manager.runtime(stream.id).wait()  # type: ignore[union-attr]
    second = await manager.start(
        stream, asks, mode=RunMode.BATCH, source_factory=lambda s: ListSource(scene_frames(1))
    )
    assert second.run_id != first.run_id
    await manager.shutdown()


async def test_start_needs_compiled_asks_and_a_supported_source(executors: Executors) -> None:
    manager = manager_for(executors)
    stream, asks = stream_and_asks((RED,))
    with pytest.raises(ValidationFailed, match="asks"):
        await manager.start(stream, [asks[0].model_copy(update={"enabled": False})], mode=RunMode.LIVE)
    camera = stream.model_copy(update={"kind": StreamKind.RTSP, "uri": "http://cam/1"})  # wrong scheme
    with pytest.raises(ValidationFailed, match="rtsp"):
        await manager.start(camera, asks, mode=RunMode.LIVE)
    with pytest.raises(ValidationFailed, match="database"):
        await manager.resume(stream, asks, "run")


def test_default_source_factory_uses_ffmpeg_for_files() -> None:
    stream, _ = stream_and_asks((RED,))
    source = default_source_factory(stream, RunMode.LIVE)(1000)
    assert isinstance(source, FfmpegFileSource)
    assert source.live  # a file in real time stands in for a camera
    assert not default_source_factory(stream, RunMode.BATCH)(0).live


async def test_resume_and_auto_resume(executors: Executors) -> None:
    store = InMemoryStore()
    manager = manager_for(executors, store)
    stream, asks = stream_and_asks((RED,))
    await seed(store, stream, asks)
    frames = scene_frames()
    status = await manager.start(
        stream,
        asks,
        mode=RunMode.LIVE,
        source_factory=lambda s: ListSource(frames, live=True, start_ms=s, interval_s=0.02),
    )
    await asyncio.sleep(0.3)  # a few flushes: the run and some decisions are stored
    await manager.runtime(stream.id).kill()  # type: ignore[union-attr]
    with pytest.raises(NotFound):
        await manager.resume(stream, asks, "missing")
    # auto-resume only picks unfinished live runs; the source factory comes from the stream (a file).
    resumed = await manager.auto_resume([stream.id, "unknown"])
    assert [s.run_id for s in resumed] == [status.run_id]
    await manager.shutdown()
    assert await manager_for(executors).auto_resume([stream.id]) == []  # no database: nothing


async def test_a_graceful_shutdown_leaves_a_live_run_to_resume(executors: Executors) -> None:
    """A deploy stops the app gracefully. A monitored camera must continue its run afterwards,
    exactly as it does after a kill (one history, one run id), and a stop by the user must not."""
    store = InMemoryStore()
    manager = manager_for(executors, store)
    stream, asks = stream_and_asks((RED,))
    await seed(store, stream, asks)
    frames = scene_frames()
    status = await manager.start(
        stream,
        asks,
        mode=RunMode.LIVE,
        source_factory=lambda s: ListSource(frames, live=True, start_ms=s, interval_s=0.02),
    )
    await asyncio.sleep(0.3)
    await manager.shutdown()  # what the app does on SIGTERM
    after = manager_for(executors, store)  # the new process
    resumed = await after.auto_resume([stream.id])
    assert [s.run_id for s in resumed] == [status.run_id]
    await asyncio.sleep(0.3)
    await after.stop(stream.id)  # a stop by the user ends the run for good
    assert await manager_for(executors, store).auto_resume([stream.id]) == []
    await after.shutdown()


async def test_status_changes_are_published(executors: Executors) -> None:
    manager = manager_for(executors)
    stream, asks = stream_and_asks((RED,))
    sub = manager._bus.subscribe(status_topic(stream.id))
    await manager.start(
        stream, asks, mode=RunMode.BATCH, source_factory=lambda s: ListSource(scene_frames(1))
    )
    await manager.runtime(stream.id).wait()  # type: ignore[union-attr]
    seen = []
    while sub._queue:  # type: ignore[attr-defined]
        message = sub._queue.popleft()  # type: ignore[attr-defined]
        assert isinstance(message, StreamStatus)
        seen.append(message.state)
    assert seen[0] is Lifecycle.STARTING
    assert Lifecycle.RUNNING in seen
    assert seen[-1] is Lifecycle.STOPPED


# --- the registry-backed parts ------------------------------------------------------------------


def registry(*, deep: bool = True, fast_up: bool = True) -> EndpointRegistry:
    def fast(request: httpx.Request) -> httpx.Response:
        if not fast_up:
            raise httpx.ConnectError("refused", request=request)
        if request.url.path == "/props":
            return httpx.Response(200, json={"total_slots": 3})
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "qwen3.5-2b"}]})
        return httpx.Response(200, json={"status": "ok"})

    settings = Settings(
        fast_url="http://fast.test",
        deep_url="http://deep.test" if deep else None,
        data_dir=Path("/tmp"),  # noqa: S108
    )
    transports = {"fast": httpx.MockTransport(fast), "deep": httpx.MockTransport(fast)}
    return EndpointRegistry.from_settings(settings, clock=FakeClock(), transports=transports)


async def test_registry_backend_follows_the_probed_model_and_slots() -> None:
    reg = registry()
    backend = RegistryDecisionBackend(reg)
    assert backend.slots() == 1  # not probed yet
    await reg.probe_all()
    assert backend.slots() == 3
    first = backend._current()
    assert backend._current() is first
    reg.require("fast").capabilities = replace(reg.require("fast").capabilities, model="other")
    assert backend._current() is not first
    with pytest.raises(ValueError, match="image"):
        await backend.decide(DecisionRequest(images=[], asks=[RED]))
    assert deep_chat(reg)() is not None
    assert deep_chat(registry(deep=False))() is None
    await reg.aclose()


async def test_endpoint_view_usable_and_problems() -> None:
    assert EndpointView().usable("fast")
    assert EndpointView().problems([RED]) == []
    reg = registry(deep=False, fast_up=False)
    view = EndpointView(reg)
    assert view.usable("fast")  # not probed yet: assumed usable
    await reg.probe_all()
    assert not view.usable("fast")
    escalating = RED.model_copy(update={"escalate": Escalation(on_transition=True)})
    targeted = RED.model_copy(update={"target": "red square"})
    assert view.problems([escalating, targeted]) == [
        "deep endpoint not configured: state changes are not confirmed",
        "perception endpoint not configured: no heatmaps",
    ]
    assert view.problems([RED]) == []
    up = registry(deep=True)
    await up.probe_all()
    up.require("deep").breaker.trip()
    assert EndpointView(up).problems([escalating]) == ["deep endpoint down: state changes are not confirmed"]
    await reg.aclose()
    await up.aclose()


async def test_manager_from_registry(executors: Executors) -> None:
    reg = registry()
    manager = StreamManager.from_registry(
        reg,
        scheduler=InferenceScheduler(SystemClock()),
        bus=InMemoryEventBus(),
        frame_store=InMemoryFrameStore(),
        executors=executors,
        clock=SystemClock(),
        store=None,
    )
    assert isinstance(manager._confirmer, DeepConfirmer)
    await reg.probe_all()
    assert manager._models() == {"fast": "qwen3.5-2b", "deep": "qwen3.5-2b"}
    await reg.aclose()


# --- escalation ---------------------------------------------------------------------------------


def request(state: str = "on") -> ConfirmRequest:
    return ConfirmRequest(image=TINY_JPEG, spec=RED, state=state, reason="transition")


@pytest.mark.parametrize(("reply", "verdict"), [("A", True), (" b", False), ("maybe", None), ("", None)])
async def test_deep_confirmer_reads_one_letter(reply: str, verdict: bool | None) -> None:
    chat = FakeChatClient(reply=reply)
    assert await DeepConfirmer(chat).confirm(request()) is verdict
    messages: list[ChatMessage] = list(chat.calls[0])
    assert [m.role for m in messages] == ["system", "user", "user"]
    assert messages[1].images == [TINY_JPEG]
    assert "a red square is visible" in messages[2].text


async def test_deep_confirmer_without_endpoint_or_on_error() -> None:
    assert await DeepConfirmer(lambda: None).confirm(request()) is None

    class Down(FakeChatClient):
        async def complete(self, *args: object, **kw: object) -> str:
            raise InferenceUnavailable("deep down")

    assert await DeepConfirmer(Down()).confirm(request()) is None


def test_proposed_answer_and_verdicts() -> None:
    assert proposed_answer(RED, "off") == "no red square"
    assert proposed_answer(BOXES, "3") == "3"
    assert proposed_answer(BOXES, "9") == "9"
    assert parse_verdict("A.") is True


async def test_fake_confirmer_scripts_verdicts() -> None:
    fake = FakeConfirmer([False, None], default=True)
    assert [await fake.confirm(request()) for _ in range(3)] == [False, None, True]
    assert len(fake.requests) == 3


# --- the ask compiler wiring ----------------------------------------------------------------------


async def test_deep_json_chat_and_compiler_wiring() -> None:
    sent: list[dict[str, object]] = []

    def deep(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/chat/completions":
            body = json.loads(request.content)
            sent.append(body)
            content = body.get("content_override") or '{"probe": "Is the door open?"}'
            return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "qwen3.5-9b"}]})
        if request.url.path == "/props":
            return httpx.Response(200, json={"total_slots": 1})
        return httpx.Response(200, json={"status": "ok"})

    settings = Settings(fast_url="http://fast.test", deep_url="http://deep.test", data_dir=Path("/tmp"))  # noqa: S108
    reg = EndpointRegistry.from_settings(
        settings,
        clock=FakeClock(),
        transports={"fast": httpx.MockTransport(deep), "deep": httpx.MockTransport(deep)},
    )
    chat = DeepJsonChat(reg)
    assert isinstance(chat, JsonChat)
    assert chat.model_id == "deep"
    await reg.probe_all()
    assert chat.model_id == "qwen3.5-9b"
    answer = await chat.complete_json("sys", "q", {"type": "object"}, image_jpeg=TINY_JPEG, timeout_s=5)
    assert answer == {"probe": "Is the door open?"}
    body = sent[0]
    assert body["response_format"]["json_schema"]["schema"] == {"type": "object"}  # type: ignore[index]
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert body["messages"][1]["content"][0]["type"] == "image_url"  # type: ignore[index]
    compiler = ask_compiler(reg, FakeClock())
    assert compiler._chat_source is not None
    assert compiler._chat_source() is not None
    heuristic = ask_compiler(registry(deep=False), FakeClock())
    result = await heuristic.compile("Is the door open?")
    assert result.source == "heuristic"
    await reg.aclose()


async def test_deep_json_chat_rejects_a_non_object() -> None:
    def deep(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": "[1]"}}]})

    settings = Settings(fast_url="http://fast.test", deep_url="http://deep.test", data_dir=Path("/tmp"))  # noqa: S108
    reg = EndpointRegistry.from_settings(
        settings, clock=FakeClock(), transports={"deep": httpx.MockTransport(deep)}
    )
    with pytest.raises(InferenceProtocolError):
        await DeepJsonChat(reg).complete_json("s", "u", {"type": "array"})
    await reg.aclose()
