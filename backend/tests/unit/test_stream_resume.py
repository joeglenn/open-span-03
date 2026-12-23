"""Resume and ask changes on a running stream (Phase 2 review H3).

A resume starts where the asks being resumed are; an ask change on a live stream gives a
newly evaluated beat within a second, and on a running stream it swaps the asks in place.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any

import pytest

from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.storage.fake import InMemoryFrameStore
from openspan03.clock import SystemClock
from openspan03.domain.models import Ask, Beat, Decision, Event, EventKind, Run, RunMode, Stream
from openspan03.errors import NotFound
from openspan03.ports.sources import FrameSource
from openspan03.services.executors import Executors
from openspan03.services.inference_scheduler import InferenceScheduler
from openspan03.services.stream_manager import StreamManager
from openspan03.services.stream_runtime import beat_topic
from tests.runtime_support import (
    BOXES,
    FAST_CONFIG,
    RED,
    T0,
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


def manager_for(
    executors: Executors,
    store: InMemoryStore,
    bus: InMemoryEventBus | None = None,
    sources: Callable[[int], FrameSource] | None = None,
) -> StreamManager:
    clock = SystemClock()
    return StreamManager(
        scheduler=InferenceScheduler(clock, concurrency={"fast": 2, "deep": 1}),
        backend=TruthBackend(delay_s=0.005),
        bus=bus or InMemoryEventBus(),
        frame_store=InMemoryFrameStore(),
        executors=executors,
        clock=clock,
        store=store,
        config=FAST_CONFIG,
        sources=(lambda stream, mode: sources) if sources is not None else None,
    )


def decision(run_id: str, ask_id: str, t_ms: int) -> Decision:
    return Decision(
        run_id=run_id,
        ask_id=ask_id,
        t_media_ms=t_ms,
        wall_time=T0 + timedelta(milliseconds=t_ms),
        answer="no",
        confidence=0.9,
        probs={"no": 0.9, "yes": 0.1},
        state="off",
        latency_ms=1.0,
    )


def capture(starts: list[int], frames: Any = None) -> Callable[[int], FrameSource]:
    def make(start_ms: int) -> FrameSource:
        starts.append(start_ms)
        return ListSource(frames if frames is not None else scene_frames(1, start_ms=0), start_ms=start_ms)

    return make


async def stopped_run(
    store: InMemoryStore, stream: Stream, rows: dict[str, list[int]], head_ms: int | None = None
) -> Run:
    stats = {} if head_ms is None else {"last_t_media_ms": head_ms}
    run = Run(id="run-1", stream_id=stream.id, mode=RunMode.BATCH, started_at=T0, ended_at=T0, stats=stats)
    async with store.unit_of_work() as uow:
        await uow.runs.add(run)
        await uow.decisions.add_many([decision(run.id, a, t) for a, ts in rows.items() for t in ts])
        await uow.commit()
    return run


def disabled(ask: Ask) -> Ask:
    return ask.model_copy(update={"enabled": False})


async def test_resume_starts_at_the_asks_being_resumed_not_at_a_disabled_one(executors: Executors) -> None:
    # Review probe P4: A has rows up to 3,000 ms, B (now disabled) only up to 200 ms.
    store = InMemoryStore()
    stream, (a, b) = stream_and_asks((RED, BOXES))
    await seed(store, stream, [a, b])
    run = await stopped_run(store, stream, {a.id: [0, 1000, 3000], b.id: [0, 200]})
    manager = manager_for(executors, store)
    starts: list[int] = []
    await manager.resume(stream, [a, disabled(b)], run.id, source_factory=capture(starts))
    await manager.shutdown()
    assert starts == [3000]


async def test_an_ask_without_a_stored_decision_starts_at_the_run_head(executors: Executors) -> None:
    store = InMemoryStore()
    stream, (a, b) = stream_and_asks((RED, BOXES))
    await seed(store, stream, [a, b])
    # A (now disabled) has rows up to 200 ms; the run went on to 3,000 ms with an ask
    # since deleted. B was added now and has no rows.
    run = await stopped_run(store, stream, {a.id: [0, 200]}, head_ms=3000)
    manager = manager_for(executors, store)
    starts: list[int] = []
    await manager.resume(stream, [disabled(a), b], run.id, source_factory=capture(starts))
    await manager.shutdown()
    assert starts == [3000]  # not 200: nothing before the head is evaluated again


async def first_evaluated_beat(sub: Any, ask_id: str, after_ms: int, timeout_s: float) -> float | None:
    """Wall seconds until a beat later than `after_ms` carries a fresh answer of `ask_id`."""
    started = time.monotonic()
    deadline = started + timeout_s
    while time.monotonic() < deadline:
        while sub._queue:
            beat = sub._queue.popleft()
            if not isinstance(beat, Beat) or beat.t_ms <= after_ms:
                continue
            mine = next((x for x in beat.asks if x.ask_id == ask_id), None)
            if mine is not None and not mine.carried:
                return time.monotonic() - started
        await asyncio.sleep(0.01)
    return None


def last_t(sub: Any) -> int:
    seen = -1
    while sub._queue:
        beat = sub._queue.popleft()
        if isinstance(beat, Beat):
            seen = max(seen, beat.t_ms)
    return seen


async def test_live_edit_after_a_disable_gives_a_new_evaluated_beat_within_1_s(executors: Executors) -> None:
    store = InMemoryStore()
    bus = InMemoryEventBus()
    frames = scene_frames(30)

    def source(start_ms: int) -> FrameSource:  # a camera-paced replay of the scene
        return ListSource(frames, live=True, interval_s=0.2, start_ms=start_ms)

    manager = manager_for(executors, store, bus, sources=source)
    stream, (a, b) = stream_and_asks((RED, BOXES))
    await seed(store, stream, [a, b])
    status = await manager.start(stream, [a, b], mode=RunMode.LIVE)
    sub = bus.subscribe(beat_topic(status.run_id), maxsize=10_000)
    await asyncio.sleep(1.2)
    await manager.apply_asks(stream, [a, disabled(b)], status.run_id)  # B stops at ~1 s
    await asyncio.sleep(3.5)
    edited = a.model_copy(update={"spec": RED.model_copy(update={"cadence_hz": 2.0})})
    head = last_t(sub)
    assert head >= 2500  # B's last row is at about 1,000 ms
    await manager.apply_asks(stream, [edited, disabled(b)], status.run_id)
    waited = await first_evaluated_beat(sub, a.id, head, timeout_s=3.0)
    await manager.shutdown()
    assert waited is not None
    assert waited < 1.0


# --- live ask swap: ask changes apply from the next beat without a restart -------------------


def beats_of(sub: Any) -> list[Beat]:
    out = []
    while sub._queue:
        message = sub._queue.popleft()
        if isinstance(message, Beat):
            out.append(message)
    return out


class Counting:
    """A source factory that counts how often the source is (re)opened."""

    def __init__(self, frames: Any, *, live: bool) -> None:
        self.frames = frames
        self.live = live
        self.starts: list[int] = []

    def __call__(self, start_ms: int) -> FrameSource:
        self.starts.append(start_ms)
        return ListSource(
            self.frames, live=self.live, interval_s=0.05 if self.live else 0.03, start_ms=start_ms
        )


async def test_an_ask_edit_on_a_live_stream_is_swapped_in_without_a_restart(executors: Executors) -> None:
    store = InMemoryStore()
    bus = InMemoryEventBus()
    source = Counting(scene_frames(8), live=True)
    manager = manager_for(executors, store, bus, sources=source)
    stream, (a, b) = stream_and_asks((RED, BOXES))
    await seed(store, stream, [a, b])
    status = await manager.start(stream, [a, b], mode=RunMode.LIVE)
    runtime = manager.runtime(stream.id)
    beats = bus.subscribe(beat_topic(status.run_id), maxsize=10_000)
    statuses = bus.subscribe(f"stream.{stream.id}.status", maxsize=1000)
    await asyncio.sleep(0.6)
    edited = a.model_copy(update={"spec": RED.model_copy(update={"probe": "Is a red square in view?"})})
    told: list[tuple[str, list[str]]] = []
    manager.on_asks.append(lambda run_id, asks: told.append((run_id, [x.id for x in asks])))
    assert await manager.apply_asks(stream, [edited, disabled(b)], status.run_id) == "swapped"
    assert told == [(status.run_id, [a.id, b.id])]  # the alerts drop what they cached of an edited ask
    swapped_at = time.monotonic()
    backend = manager._backend
    assert isinstance(backend, TruthBackend)
    calls_before = len(backend.requests)
    await asyncio.wait_for(runtime.wait(), 30)  # type: ignore[union-attr]
    seen = beats_of(beats)
    assert manager.runtime(stream.id) is runtime  # the same runtime, run and source
    assert source.starts == [0]
    assert not any(s.reason == "restarting with the changed asks" for s in statuses._queue)
    times = [x.t_ms for x in seen]
    assert times == sorted(set(times))  # no beat twice
    stats = runtime.stats  # type: ignore[union-attr]
    assert len(times) + stats.dropped_beats == len(scene_frames(8))  # none lost
    later = [r.asks for r in backend.requests[calls_before:]]
    assert later
    assert all(specs == [edited.spec] for specs in later)  # the new spec, B gone
    after = [x for x in seen if {y.ask_id for y in x.asks} == {a.id}]
    assert after  # beats after the swap list only the remaining ask
    assert time.monotonic() - swapped_at < 30
    rows = await read_rows(store, status.run_id)
    assert len(rows) == len(set(rows))
    await manager.shutdown()


async def read_rows(store: InMemoryStore, run_id: str) -> list[tuple[str, int]]:
    async with store.unit_of_work() as uow:
        return [(d.ask_id, d.t_media_ms) for d in await uow.decisions.in_range(run_id)]


async def test_asks_added_and_disabled_during_a_batch_run_follow_from_the_next_beat(
    executors: Executors,
) -> None:
    store = InMemoryStore()
    source = Counting(scene_frames(8), live=False)
    manager = manager_for(executors, store, sources=source)
    manager._backend = TruthBackend(delay_s=0.02)
    stream, (a, b) = stream_and_asks((RED, BOXES))
    await seed(store, stream, [a, b])
    status = await manager.start(stream, [a], mode=RunMode.BATCH)
    runtime = manager.runtime(stream.id)
    await asyncio.sleep(0.4)
    assert await manager.apply_asks(stream, [a, b], status.run_id) == "swapped"
    await asyncio.sleep(0.4)
    assert await manager.apply_asks(stream, [disabled(a), b], status.run_id) == "swapped"
    await asyncio.wait_for(runtime.wait(), 30)  # type: ignore[union-attr]
    rows = await read_rows(store, status.run_id)
    a_times = sorted(t for k, t in rows if k == a.id)
    b_times = sorted(t for k, t in rows if k == b.id)
    assert source.starts == [0]
    assert a_times[0] == 0
    assert b_times[0] > 0  # B joined mid-run
    assert a_times[-1] < b_times[-1]  # A left mid-run, B went on to the end (at 1 Hz)
    assert b_times[-1] >= 7000
    assert len(rows) == len(set(rows))
    stats = runtime.stats  # type: ignore[union-attr]
    assert (stats.frames, stats.beats, stats.dropped_beats) == (40, 40, 0)  # every frame once


async def test_the_first_ask_with_a_target_needs_a_restart(executors: Executors) -> None:
    store = InMemoryStore()
    source = Counting(scene_frames(8), live=True)
    manager = manager_for(executors, store, sources=source)
    manager._perception = lambda: None  # a perception endpoint is configured (and down)
    stream, (a, b) = stream_and_asks((RED, BOXES))
    await seed(store, stream, [a, b])
    status = await manager.start(stream, [a], mode=RunMode.LIVE)
    await asyncio.sleep(0.3)
    targeted = b.model_copy(update={"spec": BOXES.model_copy(update={"target": "white box"})})
    assert await manager.apply_asks(stream, [a, targeted], status.run_id) == "restarted"
    await asyncio.sleep(0.2)
    assert len(source.starts) == 2
    assert manager.runtime(stream.id).localizer is not None  # type: ignore[union-attr]
    await manager.shutdown()


async def test_a_run_that_ends_while_an_edit_is_prepared_is_resumed_not_swapped(
    executors: Executors, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Found by the PostgreSQL route suite: the run ended while apply_asks read the joining
    # asks' priming (database I/O), and swap_asks then raised "the stream is not running".
    store = InMemoryStore()
    manager = manager_for(executors, store, sources=Counting(scene_frames(8), live=True))
    stream, (a, b) = stream_and_asks((RED, BOXES))
    await seed(store, stream, [a, b])
    status = await manager.start(stream, [a], mode=RunMode.LIVE)
    runtime = manager.runtime(stream.id)
    assert runtime is not None
    await asyncio.sleep(0.2)
    priming = manager._priming

    async def slow_priming(*args: Any) -> Any:
        await runtime.stop("end of media")  # the run ends during the read
        return await priming(*args)

    monkeypatch.setattr(manager, "_priming", slow_priming)
    assert await manager.apply_asks(stream, [a, b], status.run_id) == "resumed"
    resumed = manager.runtime(stream.id)
    assert resumed is not None
    assert resumed is not runtime
    assert set(resumed.ask_ids) == {a.id, b.id}
    await manager.shutdown()


# --- resume guards (review mutants M2 and M4) -------------------------------------------------


async def test_resume_refuses_a_run_of_another_stream(executors: Executors) -> None:
    store = InMemoryStore()
    stream, (a,) = stream_and_asks((RED,))
    other, (o,) = stream_and_asks((RED,))
    await seed(store, stream, [a])
    await seed(store, other, [o])
    run = await stopped_run(store, other, {o.id: [0, 200]})
    manager = manager_for(executors, store)
    with pytest.raises(NotFound):
        await manager.resume(stream, [a], run.id, source_factory=capture([]))
    await manager.shutdown()


async def test_resume_reattaches_only_events_without_an_end(executors: Executors) -> None:
    store = InMemoryStore()
    stream, (a, b) = stream_and_asks((RED, BOXES))
    await seed(store, stream, [a, b])
    run = await stopped_run(store, stream, {a.id: [0, 3000], b.id: [0, 3000]})

    def event(ask_id: str, start: int, end: int | None) -> Event:
        return Event(
            id=f"e-{ask_id}", run_id=run.id, ask_id=ask_id, kind=EventKind.STATE_CHANGE,
            from_state="off", to_state="on", start_ms=start, end_ms=end,
        )  # fmt: skip

    async with store.unit_of_work() as uow:
        await uow.events.add(event(a.id, 1000, 2000))  # closed: stays closed
        await uow.events.add(event(b.id, 1000, None))  # open: the run continues it
        await uow.commit()
    manager = manager_for(executors, store)
    await manager.resume(stream, [a, b], run.id, source_factory=capture([], frames=[]))
    runtime = manager.runtime(stream.id)
    assert runtime is not None
    assert runtime._asks[a.id].open_event is None
    reattached = runtime._asks[b.id].open_event
    assert reattached is not None
    assert reattached.id == f"e-{b.id}"
    await manager.shutdown()


async def test_resume_and_priming_take_the_open_change_not_an_alert_of_the_same_moment(
    executors: Executors,
) -> None:
    store = InMemoryStore()
    stream, (a,) = stream_and_asks((RED,))
    await seed(store, stream, [a])
    run = await stopped_run(store, stream, {a.id: [0, 3000]})
    change = Event(
        id="e-change", run_id=run.id, ask_id=a.id, kind=EventKind.STATE_CHANGE,
        from_state="off", to_state="on", start_ms=1000,
    )  # fmt: skip
    alert = Event(
        id="z-alert", run_id=run.id, ask_id=a.id, kind=EventKind.ALERT, to_state="on", start_ms=1000
    )
    async with store.unit_of_work() as uow:  # same start, the alert's id sorts after the change's
        await uow.events.add(change)
        await uow.events.add(alert)
        await uow.commit()
    manager = manager_for(executors, store)
    primed = await manager._priming(stream, run.id, manager._runtime_asks([a]))
    assert primed[a.id].open_event == change
    await manager.resume(stream, [a], run.id, source_factory=capture([], frames=[]))
    runtime = manager.runtime(stream.id)
    assert runtime is not None
    assert runtime._asks[a.id].open_event == change
    await manager.shutdown()


async def test_a_stored_unknown_state_resumes_from_the_open_change(executors: Executors) -> None:
    # The last decision was stored while stale ("unknown"); the ask was ON (its change is open).
    store = InMemoryStore()
    stream, (a,) = stream_and_asks((RED,))
    await seed(store, stream, [a])
    run = await stopped_run(store, stream, {})
    async with store.unit_of_work() as uow:
        await uow.decisions.add_many([decision(run.id, a.id, 30_000).model_copy(update={"state": "unknown"})])
        await uow.events.add(
            Event(
                id="e-on",
                run_id=run.id,
                ask_id=a.id,
                kind=EventKind.STATE_CHANGE,
                from_state="off",
                to_state="on",
                start_ms=1000,
            )
        )
        await uow.commit()
    manager = manager_for(executors, store)
    primed = await manager._priming(stream, run.id, manager._runtime_asks([a]))
    assert primed[a.id].state == "on"
    await manager.resume(stream, [a], run.id, source_factory=capture([], frames=[]))
    runtime = manager.runtime(stream.id)
    assert runtime is not None
    assert runtime._asks[a.id].core_state() == "on"
    await manager.shutdown()
