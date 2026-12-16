"""Runtime fixes found by fault injection (`./x fault-test`): F1, F2, F3, F8, F13.

Each test reproduces the cause on the runtime itself, without Docker (the fault scenarios prove the
same thing on the real stack).
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest

from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.domain.asks import Escalation
from openspan03.domain.models import RunMode
from openspan03.metrics import Metrics
from openspan03.ports.inference import DecisionRequest, DecisionResult
from openspan03.services.escalation import ConfirmRequest, FakeConfirmer
from openspan03.services.executors import Executors
from openspan03.services.stream_runtime import (
    EVENTS_TOPIC,
    Lifecycle,
    ResumeState,
    RunEvent,
    StreamRuntime,
    StreamStatus,
    beat_topic,
    default_prepare,
    status_topic,
)
from tests.runtime_support import (
    BOXES,
    FAST_CONFIG,
    RED,
    ListSource,
    TruthBackend,
    make_deps,
    new_run,
    runtime_asks,
    scene_frames,
    seed,
    stream_and_asks,
)

ESCALATING = RED.model_copy(update={"escalate": Escalation(on_transition=True, low_confidence_streak=50)})


@pytest.fixture
def executors() -> Iterator[Executors]:
    pools = Executors.create(image_threads=4, io_threads=2)
    yield pools
    pools.shutdown()


# --- F13: a resumed run never gives a counter a negative amount -------------------------------


async def test_a_resumed_run_counts_its_drops_on_top_of_the_stored_total(executors: Executors) -> None:
    stream, asks = stream_and_asks()
    run = new_run(stream, RunMode.BATCH).model_copy(
        update={"stats": {"dropped_beats": 50, "last_t_media_ms": 0}}
    )
    metrics = Metrics()
    deps = make_deps(
        TruthBackend(), executors=executors, store=InMemoryStore(), bus=InMemoryEventBus(), metrics=metrics
    )
    deps.scheduler.dropped[stream.id] = 7  # an earlier runtime of this stream in the same process
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=run,
        asks=runtime_asks(asks),
        source_factory=lambda start: ListSource(scene_frames(), start_ms=start),
        deps=deps,
        config=FAST_CONFIG,
        resume=ResumeState(run=run, last={}, open_events={}),
    )
    await runtime.start()
    await runtime.wait()
    assert runtime.stats.restarts == 0
    assert runtime.stats.dropped_beats == 50  # the stored total; nothing was dropped by this runtime
    assert (
        metrics.dropped_beats.labels(stream=stream.id)._value.get() == 0
    )  # nothing negative, nothing invented


async def test_the_dropped_count_never_goes_down(executors: Executors) -> None:
    stream, asks = stream_and_asks()
    run = new_run(stream, RunMode.LIVE).model_copy(update={"stats": {"dropped_beats": 10}})
    metrics = Metrics()
    deps = make_deps(TruthBackend(), executors=executors, bus=InMemoryEventBus(), metrics=metrics)
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=run,
        asks=runtime_asks(asks),
        source_factory=lambda start: ListSource(scene_frames(), start_ms=start),
        deps=deps,
        config=FAST_CONFIG,
        resume=ResumeState(run=run, last={}, open_events={}),
    )
    seen = [runtime.stats.dropped_beats]
    for scheduler_drops in (0, 3, 3, 5):
        deps.scheduler.dropped[stream.id] = scheduler_drops
        runtime._count_drops()
        seen.append(runtime.stats.dropped_beats)
    assert seen == sorted(seen)
    assert seen[-1] == 15  # 10 stored + 5 this process


# --- F8: a restart note goes once the stage has run on ---------------------------------------


class _FlakyPrepare:
    """`prepare` crashes once, as a stage does on a hiccup."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.failed = False

    def __call__(self, jpeg: bytes) -> Any:
        if not self.failed:
            self.failed = True
            raise RuntimeError("prepare hiccup")
        return self.inner(jpeg)


async def _run_with_flaky_prepare(
    executors: Executors, clear_s: float
) -> tuple[StreamRuntime, list[StreamStatus]]:
    stream, asks = stream_and_asks()
    bus = InMemoryEventBus()
    statuses = bus.subscribe(status_topic(stream.id), maxsize=1000)
    deps = make_deps(TruthBackend(), executors=executors, bus=bus, prepare=_FlakyPrepare(default_prepare))
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=new_run(stream, RunMode.BATCH),
        asks=runtime_asks(asks),
        source_factory=lambda start: ListSource(scene_frames(), start_ms=start),
        deps=deps,
        config=replace(FAST_CONFIG, restart_note_clear_s=clear_s),
    )
    await runtime.start()
    await asyncio.wait_for(runtime.wait(), 30)
    out = []
    while statuses._queue:
        out.append(statuses._queue.popleft())
    return runtime, out


async def test_a_restart_note_clears_after_the_stage_ran_cleanly(executors: Executors) -> None:
    runtime, states = await _run_with_flaky_prepare(executors, clear_s=0.0)
    first = next(i for i, s in enumerate(states) if s.state is Lifecycle.DEGRADED)
    assert states[first].cause.code == "prepare_restarting"
    assert any(s.state is Lifecycle.RUNNING for s in states[first + 1 :])
    assert runtime.stats.restarts == 1  # the count stays visible in the run's stats


async def test_a_restart_note_stays_while_the_stage_has_not_run_long_enough(executors: Executors) -> None:
    _, states = await _run_with_flaky_prepare(executors, clear_s=3600.0)
    first = next(i for i, s in enumerate(states) if s.state is Lifecycle.DEGRADED)
    assert not any(s.state is Lifecycle.RUNNING for s in states[first + 1 :])


# --- F1: a fast model that misses its deadline shows on the stream ---------------------------


class _SlowFast(TruthBackend):
    """`mode`: hang (never answers), trickle (many short waits that add up past any deadline), ok."""

    mode: str = "ok"

    async def decide(self, request: DecisionRequest) -> DecisionResult:
        if self.mode == "hang":
            await asyncio.sleep(3600)
        if self.mode == "trickle":
            for _ in range(1000):  # a byte every 20 ms: no single wait is long
                await asyncio.sleep(0.02)
        return await super().decide(request)


async def _wait_for(predicate: Any, seconds: float = 20.0) -> None:
    async with asyncio.timeout(seconds):
        while not predicate():
            await asyncio.sleep(0.02)


@pytest.mark.parametrize("mode", ["hang", "trickle"])
async def test_a_fast_model_that_misses_its_deadline_is_shown_and_clears(
    executors: Executors, mode: str
) -> None:
    stream, asks = stream_and_asks()
    backend = _SlowFast()
    backend.mode = mode
    bus = InMemoryEventBus()
    deps = make_deps(backend, executors=executors, bus=bus)
    frames = scene_frames() * 20  # plenty of frames, paced like a camera
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=new_run(stream, RunMode.LIVE),
        asks=runtime_asks(asks),
        source_factory=lambda start: ListSource(frames, live=True, interval_s=0.05, start_ms=0),
        deps=deps,
        config=replace(FAST_CONFIG, live_deadline_s=0.2, slow_after_misses=2),
    )
    await runtime.start()
    try:
        await _wait_for(lambda: runtime.state is Lifecycle.DEGRADED)
        status = runtime.status()
        assert status.cause.code == "fast_endpoint_slow", status.cause
        assert "0.2" in (status.cause.detail or "")  # the time waited
        assert "fast" in (status.reason or "")
        backend.mode = "ok"
        await _wait_for(lambda: runtime.state is Lifecycle.RUNNING)
        assert runtime.status().cause.code is None
    finally:
        await runtime.stop()


async def test_one_missed_beat_does_not_mark_the_stream(executors: Executors) -> None:
    stream, asks = stream_and_asks()
    backend = _SlowFast()
    backend.mode = "hang"
    deps = make_deps(backend, executors=executors, bus=InMemoryEventBus())
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=new_run(stream, RunMode.LIVE),
        asks=runtime_asks(asks),
        source_factory=lambda start: ListSource(scene_frames(), live=True, interval_s=0.05, start_ms=0),
        deps=deps,
        config=replace(FAST_CONFIG, live_deadline_s=0.2, slow_after_misses=100),
    )
    await runtime.start()
    await asyncio.sleep(1.0)
    assert runtime.state is not Lifecycle.DEGRADED
    await runtime.stop()


# --- F2 / F3: a hung deep model delays nothing for long and says so --------------------------


class _HungConfirmer(FakeConfirmer):
    """The first `hung` confirmations never answer; later ones answer at once."""

    def __init__(self, hung: int) -> None:
        super().__init__([], default=True)
        self.hung = hung

    async def confirm(self, request: ConfirmRequest) -> bool | None:
        if self.hung > 0:
            self.hung -= 1
            await asyncio.sleep(3600)
        return await super().confirm(request)


async def test_a_hung_deep_model_delays_a_change_by_the_deadline_at_most(executors: Executors) -> None:
    store = InMemoryStore()
    stream, asks = stream_and_asks((ESCALATING,))
    await seed(store, stream, asks)
    bus = InMemoryEventBus()
    run = new_run(stream, RunMode.LIVE)
    beats = bus.subscribe(beat_topic(run.id), maxsize=10_000)
    events = bus.subscribe(EVENTS_TOPIC, maxsize=1000)
    statuses = bus.subscribe(status_topic(stream.id), maxsize=1000)
    loop = asyncio.get_running_loop()
    pending_at: list[float] = []
    stood_at: list[float] = []

    async def watch_beats() -> None:
        async for beat in beats:
            if any(e.pending for e in beat.events):
                pending_at.append(loop.time())

    async def watch_events() -> None:
        async for message in events:
            assert isinstance(message, RunEvent)
            stood_at.append(loop.time())

    watchers = [asyncio.create_task(watch_beats()), asyncio.create_task(watch_events())]
    confirmer = _HungConfirmer(hung=2)
    deadline = 0.6
    deps = make_deps(TruthBackend(), executors=executors, store=store, bus=bus, confirmer=confirmer)
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=run,
        asks=runtime_asks(asks),
        source_factory=lambda s: ListSource(scene_frames(), live=True, interval_s=0.1, start_ms=s),
        deps=deps,
        config=replace(FAST_CONFIG, confirm_deadline_s=deadline, deep_note_ttl_s=3600.0),
    )
    await runtime.start()
    seen_states: list[StreamStatus] = []
    status_task = asyncio.create_task(_collect(statuses, seen_states))
    await asyncio.wait_for(runtime.wait(), 30)
    for task in (*watchers, status_task):
        task.cancel()
    # both changes (on, off) were hung: each stands unconfirmed within its own deadline (plus a beat or two)
    assert len(pending_at) == 2, (pending_at, stood_at)
    assert len(stood_at) == 2, (pending_at, stood_at)
    for shown, stood in zip(pending_at, stood_at, strict=True):
        assert stood - shown <= deadline + 0.6, stood - shown
    # the stream says why (F3): a note that is not a failure
    degraded = [
        s for s in seen_states if s.state is Lifecycle.DEGRADED and s.cause.code == "deep_endpoint_slow"
    ]
    assert degraded, [(s.state, s.reason) for s in seen_states]
    assert degraded[0].cause.notes == ()  # the cause itself, not "reduced" with a note beside it
    assert "too slowly" in str(degraded[0].cause.detail)
    assert "deep" in (degraded[0].reason or "")
    assert not any(s.state is Lifecycle.FAILED for s in seen_states[:-1])
    assert runtime.stats.unconfirmed == 2


async def _collect(sub: Any, out: list[StreamStatus]) -> None:
    async for status in sub:
        out.append(status)


async def test_the_deep_note_clears_when_the_deep_model_answers(executors: Executors) -> None:
    store = InMemoryStore()
    stream, asks = stream_and_asks((ESCALATING,))
    await seed(store, stream, asks)
    bus = InMemoryEventBus()
    statuses = bus.subscribe(status_topic(stream.id), maxsize=1000)
    deps = make_deps(
        TruthBackend(), executors=executors, store=store, bus=bus, confirmer=_HungConfirmer(hung=1)
    )  # the first change hangs, the second is answered
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=new_run(stream, RunMode.LIVE),
        asks=runtime_asks(asks),
        source_factory=lambda s: ListSource(scene_frames(), live=True, interval_s=0.1, start_ms=s),
        deps=deps,
        config=replace(FAST_CONFIG, confirm_deadline_s=0.4, deep_note_ttl_s=3600.0),
    )
    seen: list[StreamStatus] = []
    task = asyncio.create_task(_collect(statuses, seen))
    await runtime.start()
    await asyncio.wait_for(runtime.wait(), 30)
    task.cancel()
    flags = [
        s.cause.code == "deep_endpoint_slow"
        for s in seen
        if s.state in (Lifecycle.DEGRADED, Lifecycle.RUNNING)
    ]
    assert True in flags, flags
    assert flags[-1] is False, flags
    assert runtime.stats.confirmed == 1


# --- F15: an ask added to a file run just before its end is not lost ---------------------------


class _Hooked(StreamRuntime):
    """Runs `hook(runtime, t_ms)` in each beat after the pending ask change was applied."""

    hook: Any = None

    async def _settle_escalations(self, t_ms: int) -> Any:
        if self.hook is not None:
            self.hook(self, t_ms)
        return await super()._settle_escalations(t_ms)


async def _file_run(executors: Executors, hook: Any) -> tuple[_Hooked, list[Any], list[str]]:
    stream, asks = stream_and_asks((RED, BOXES))
    store = InMemoryStore()
    await seed(store, stream, asks)
    bus = InMemoryEventBus()
    run = new_run(stream, RunMode.BATCH)
    beats = bus.subscribe(beat_topic(run.id), maxsize=10_000)
    deps = make_deps(TruthBackend(), executors=executors, store=store, bus=bus)
    both = runtime_asks(asks)
    runtime = _Hooked(
        stream_id=stream.id,
        run=run,
        asks=both[:1],
        source_factory=lambda start: ListSource(scene_frames(), start_ms=start),
        deps=deps,
        config=FAST_CONFIG,
    )
    runtime.hook = lambda rt, t_ms: hook(rt, t_ms, both)
    await runtime.start()
    await asyncio.wait_for(runtime.wait(), 30)
    got = []
    while beats._queue:
        got.append(beats._queue.popleft())
    return runtime, got, [a.id for a in both]


async def test_an_ask_change_during_the_last_beat_is_refused_not_lost(executors: Executors) -> None:
    last_ms = scene_frames()[-1].t_media_ms
    seen: list[str | None] = []

    def hook(rt: StreamRuntime, t_ms: int, both: Any) -> None:
        if t_ms == last_ms:
            seen.append(rt.swap_blocker(both))  # the manager then restarts the run with the new asks

    await _file_run(executors, hook)
    assert seen
    assert seen[0] is not None


async def test_an_ask_change_before_the_last_beat_reaches_it(executors: Executors) -> None:
    frames = scene_frames()
    before_last = frames[-2].t_media_ms

    def hook(rt: StreamRuntime, t_ms: int, both: Any) -> None:
        if t_ms == before_last:
            assert rt.swap_blocker(both) is None
            rt.swap_asks(both)

    _, beats, ask_ids = await _file_run(executors, hook)
    assert {a.ask_id for a in beats[-1].asks} == set(ask_ids)
