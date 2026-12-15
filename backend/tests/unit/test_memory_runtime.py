"""Memory against the real stream runtime (tasks 4.1, 4.3, 4.8): notes from a running
stream, the prompt prefix between context refreshes, latched asks across runs."""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from datetime import timedelta
from typing import Any

import numpy as np
import pytest

from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.adapters.inference.memory_embedders import CaptionImageEmbedder, WordTextEmbedder
from openspan03.adapters.inference.prompts import system_prompt
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.persistence.memory_fake import InMemoryMemoryRepository
from openspan03.adapters.storage.fake import InMemoryFrameStore
from openspan03.clock import FakeClock, SystemClock
from openspan03.domain.asks import HysteresisAggregate, LatchRule
from openspan03.domain.memory import NoteLevel, TriggerConfig
from openspan03.domain.models import Ask, RunMode, Stream, StreamKind
from openspan03.ports.inference import DecisionRequest, DecisionResult
from openspan03.ports.sources import Frame
from openspan03.services.executors import Executors
from openspan03.services.inference_scheduler import InferenceScheduler
from openspan03.services.memory import ContextBuilder, MemoryConfig, MemoryDeps, MemoryService
from openspan03.services.stream_manager import StreamManager
from openspan03.services.stream_runtime import StreamRuntime
from tests.runtime_support import (
    FAST_CONFIG,
    RED,
    T0,
    H,
    ListSource,
    TruthBackend,
    W,
    jpeg_of,
    make_deps,
    new_run,
    read_all,
    runtime_asks,
    scene_frames,
    seed,
    stream_and_asks,
)
from tests.unit.test_memory_service import ScriptedChat


@pytest.fixture
def executors() -> Iterator[Executors]:
    pools = Executors.create(image_threads=2, io_threads=2)
    yield pools
    pools.shutdown()


def frames_of(images: Sequence[np.ndarray[Any, np.dtype[np.uint8]]]) -> list[Frame]:
    return [
        Frame(
            seq=i,
            t_media_ms=i * 200,
            wall_time=T0 + timedelta(milliseconds=i * 200),
            width=W,
            height=H,
            jpeg=jpeg_of(img),
        )
        for i, img in enumerate(images)
    ]


def static(n: int) -> list[np.ndarray[Any, np.dtype[np.uint8]]]:
    return [np.zeros((H, W, 3), np.uint8) for _ in range(n)]


def noise(n: int, seed: int = 3) -> list[np.ndarray[Any, np.dtype[np.uint8]]]:
    rng = np.random.default_rng(seed)
    return [rng.integers(0, 255, (H, W, 3), dtype=np.uint8) for _ in range(n)]


async def watch(executors: Executors, frames: list[Frame]) -> tuple[list[Any], ScriptedChat]:
    """Run RED over `frames` (batch) with a note writer attached; the notes written."""
    store = InMemoryStore()
    stream, asks = stream_and_asks((RED,))
    await seed(store, stream, asks)
    bus = InMemoryEventBus()
    frame_store = InMemoryFrameStore()
    deps = make_deps(TruthBackend(), executors=executors, store=store, bus=bus, frame_store=frame_store)
    run = new_run(stream, RunMode.BATCH)
    async with store.unit_of_work() as u:
        await u.runs.add(run)
        await u.commit()
    chat = ScriptedChat()
    memory = MemoryService(
        MemoryDeps(
            repo=InMemoryMemoryRepository(store),
            bus=bus,
            frame_store=frame_store,
            clock=SystemClock(),
            chat=lambda: chat,
            text_embedder=WordTextEmbedder(),
            image_embedder=CaptionImageEmbedder(),
            store=store,
        ),
        MemoryConfig(trigger=TriggerConfig(min_gap_s=1, max_per_window=100)),
    )
    writer = await memory.attach(stream.id, run.id, live=False)
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=run,
        asks=runtime_asks(asks),
        source_factory=lambda start: ListSource(frames, start_ms=start),
        deps=deps,
        config=FAST_CONFIG,
    )
    await runtime.start()
    await asyncio.wait_for(runtime.wait(), 30)
    for _ in range(20):
        await asyncio.sleep(0)
    await writer.drain()
    notes = await memory._deps.repo.recent(stream.id, level=NoteLevel.SCENE, limit=50)
    await memory.aclose()
    return notes, chat


async def test_a_running_stream_writes_notes_on_its_events(executors: Executors) -> None:
    notes, _chat = await watch(executors, scene_frames())
    triggers = sorted((n.start_ms, n.trigger) for n in notes)
    assert "event" in {t for _, t in triggers}
    assert triggers[0][0] == 2000  # the red square appears at 2 s: the event's onset frame
    assert "scene_change" not in {t for _, t in triggers}  # single-beat changes are no scene change


async def test_a_running_stream_writes_a_note_on_a_scene_change(executors: Executors) -> None:
    notes, _ = await watch(executors, frames_of(static(10) + noise(6) + static(10)))
    assert [n.trigger for n in notes] == ["scene_change"]


async def test_a_static_stream_writes_nothing(executors: Executors) -> None:
    notes, chat = await watch(executors, frames_of(static(150)))
    assert notes == []
    assert chat.calls == []


# --- the prompt prefix between context refreshes (task 4.3) ---------------------------------


class ClockedSource(ListSource):
    """Advances the fake clock by one beat per frame and calls `on_frame` first."""

    def __init__(self, frames: Sequence[Frame], clock: FakeClock, on_frame: Callable[[int], None]) -> None:
        super().__init__(frames)
        self._clock = clock
        self._on_frame = on_frame

    async def frames(self) -> AsyncIterator[Frame]:
        async for frame in super().frames():
            self._clock.advance(0.2)
            self._on_frame(frame.t_media_ms)
            yield frame


class PromptLog(TruthBackend):
    def __init__(self, clock: FakeClock) -> None:
        super().__init__()
        self.clock = clock
        self.prompts: list[tuple[float, str]] = []

    async def decide(self, request: DecisionRequest) -> DecisionResult:
        self.prompts.append((self.clock.monotonic(), system_prompt(request.context)))
        return await super().decide(request)


async def test_prompt_prefix_is_byte_identical_between_refreshes(executors: Executors) -> None:
    clock = FakeClock(T0)
    backend = PromptLog(clock)
    stream, asks = stream_and_asks((RED.model_copy(update={"cadence_hz": 5.0}),))
    run = new_run(stream, RunMode.BATCH)
    deps = make_deps(
        backend,
        executors=executors,
        clock=clock,
        scheduler=InferenceScheduler(clock, concurrency={"fast": 1}),
    )
    holder: dict[str, ContextBuilder] = {}

    def on_frame(t_ms: int) -> None:  # a new note every 3 s of media, the same note otherwise
        holder["b"].offer(rollup="Quiet.", notes=[f"note {t_ms // 3000}"], states=[("Red?", "off")])

    frames = frames_of(noise(300))  # every frame changes: every beat is evaluated
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=run,
        asks=runtime_asks(asks),
        source_factory=lambda start: ClockedSource(frames, clock, on_frame),
        deps=deps,
        config=FAST_CONFIG,
    )
    holder["b"] = ContextBuilder(runtime, clock, refresh_s=10.0)
    await runtime.start()
    await asyncio.wait_for(runtime.wait(), 30)
    prompts = backend.prompts
    assert len(prompts) >= 250
    switches = [i for i in range(1, len(prompts)) if prompts[i][1] != prompts[i - 1][1]]
    assert 4 <= len(switches) <= 7  # 60 s of media, a change offered every 3 s, pushed at most every 10 s
    times = [prompts[0][0]] + [prompts[i][0] for i in switches]
    assert all(b - a >= 10.0 - 1e-6 for a, b in itertools.pairwise(times[1:]))  # the first is the start
    for a, b in zip([0, *switches], [*switches, len(prompts)], strict=True):
        run_prompts = {p for _, p in prompts[a:b]}
        assert len(run_prompts) == 1  # byte-identical within a refresh period
    assert len({p for _, p in prompts}) == len(switches) + 1
    assert all(len(p.encode()) - len(system_prompt().encode()) <= 120 * 3 + 40 for _, p in prompts)


# --- latched asks across runs (task 4.8) -------------------------------------------------------


LATCHED = RED.model_copy(
    update={
        "aggregate": HysteresisAggregate(enter_beats=2, exit_beats=3, latch=True),
        "latch": LatchRule(on="yes"),
    }
)


def latch_manager(executors: Executors, store: InMemoryStore) -> StreamManager:
    clock = SystemClock()
    return StreamManager(
        scheduler=InferenceScheduler(clock, concurrency={"fast": 2}),
        backend=TruthBackend(),
        bus=InMemoryEventBus(),
        frame_store=InMemoryFrameStore(),
        executors=executors,
        clock=clock,
        store=store,
        config=FAST_CONFIG,
    )


async def run_to_end(
    manager: StreamManager, stream: Stream, asks: Sequence[Ask], seconds: float, **kw: Any
) -> tuple[list[Any], list[Any]]:
    status = await manager.start(
        stream, asks, mode=RunMode.BATCH, source_factory=lambda s: ListSource(scene_frames(seconds)), **kw
    )
    await manager.runtime(stream.id).wait()  # type: ignore[union-attr]
    decisions = await read_all(manager._store, lambda u: u.decisions.in_range(status.run_id))  # type: ignore[arg-type]
    events = await read_all(manager._store, lambda u: u.events.list_for_run(status.run_id))  # type: ignore[arg-type]
    return sorted(decisions, key=lambda d: d.t_media_ms), events


async def test_a_latched_ask_starts_afresh_in_a_new_run_of_a_file(executors: Executors) -> None:
    # Review M1: run 2 of the same file started ON and never reported its event.
    store = InMemoryStore()
    manager = latch_manager(executors, store)
    stream, asks = stream_and_asks((LATCHED,))
    await seed(store, stream, asks)
    _, first_events = await run_to_end(manager, stream, asks, 8)
    assert [e.to_state for e in first_events] == ["on"]
    decisions, events = await run_to_end(manager, stream, asks, 8)
    assert decisions[0].state in {"unknown", "off", None}
    assert [e.to_state for e in events] == ["on"]  # the event the user re-analyses for
    kept, kept_events = await run_to_end(manager, stream, asks, 1, keep_latches=True)
    assert {d.state for d in kept} == {"on"}  # the override still keeps it
    assert kept_events == []
    await manager.shutdown()


async def test_a_latched_ask_stays_on_in_the_next_run_of_a_camera(executors: Executors) -> None:
    store = InMemoryStore()
    manager = latch_manager(executors, store)
    stream, asks = stream_and_asks((LATCHED,), kind=StreamKind.RTSP)
    await seed(store, stream, asks)
    await run_to_end(manager, stream, asks, 8)
    # The next run sees only the first second: no red square, yet the collision has happened.
    decisions, events = await run_to_end(manager, stream, asks, 1)
    assert decisions
    assert {d.state for d in decisions} == {"on"}
    assert events == []
    fresh, _ = await run_to_end(manager, stream, asks, 1, keep_latches=False)
    assert "on" not in {d.state for d in fresh}
    await manager.shutdown()
