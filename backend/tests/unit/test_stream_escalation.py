"""Escalation off the live hot path (Phase 2 review M2) and the runtime's stop and event
frame fixes (L5, L6).

Live: a state change is published at once as a pending event; the deep model confirms in
the background (one at a time per stream) and the verdict is applied when it arrives.
Batch: confirmation stays inline (nothing is dropped there anyway).
"""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest

from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.storage.fake import InMemoryFrameStore
from openspan03.clock import SystemClock
from openspan03.domain.asks import Alert, Escalation
from openspan03.domain.models import Beat, Decision, Event, RunMode
from openspan03.ports.storage import frame_key
from openspan03.services.alerts import AlertService
from openspan03.services.escalation import ConfirmRequest, FakeConfirmer
from openspan03.services.executors import Executors
from openspan03.services.stream_runtime import (
    EVENTS_TOPIC,
    Lifecycle,
    RunEvent,
    StreamRuntime,
    StreamStatus,
    beat_topic,
    status_topic,
)
from tests.runtime_support import (
    FAST_CONFIG,
    RED,
    ListSource,
    TruthBackend,
    make_deps,
    new_run,
    read_all,
    runtime_asks,
    scene_frames,
    seed,
    stream_and_asks,
)

ESCALATING = RED.model_copy(update={"escalate": Escalation(on_transition=True, low_confidence_streak=50)})


@pytest.fixture
def executors() -> Iterator[Executors]:
    pools = Executors.create(image_threads=2, io_threads=2)
    yield pools
    pools.shutdown()


class SlowConfirmer(FakeConfirmer):
    """Scripted verdicts after `delay_s` (the deep model's time, I/O for the app)."""

    def __init__(self, verdicts: list[bool | None], *, default: bool | None = True, delay_s: float) -> None:
        super().__init__(verdicts, default=default)
        self.delay_s = delay_s

    async def confirm(self, request: ConfirmRequest) -> bool | None:
        await asyncio.sleep(self.delay_s)
        return await super().confirm(request)


def drain(sub: Any) -> list[Any]:
    out = []
    while sub._queue:
        out.append(sub._queue.popleft())
    return out


async def live_run(
    executors: Executors,
    confirmer: FakeConfirmer,
    *,
    interval_s: float = 0.1,
    config: Any = FAST_CONFIG,
    stop_after_s: float | None = None,
    **deps_kw: Any,
) -> tuple[StreamRuntime, InMemoryStore, list[Beat], list[RunEvent], list[StreamStatus]]:
    store = InMemoryStore()
    stream, asks = stream_and_asks((ESCALATING,))
    await seed(store, stream, asks)
    bus = InMemoryEventBus()
    run = new_run(stream, RunMode.LIVE)
    beats = bus.subscribe(beat_topic(run.id), maxsize=10_000)
    events = bus.subscribe(EVENTS_TOPIC, maxsize=1000)
    statuses = bus.subscribe(status_topic(stream.id), maxsize=1000)
    deps = make_deps(
        TruthBackend(), executors=executors, store=store, bus=bus, confirmer=confirmer, **deps_kw
    )
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=run,
        asks=runtime_asks(asks),
        source_factory=lambda s: ListSource(scene_frames(), live=True, interval_s=interval_s, start_ms=s),
        deps=deps,
        config=config,
    )
    await runtime.start()
    if stop_after_s is not None:
        await asyncio.sleep(stop_after_s)
        await asyncio.wait_for(runtime.stop("stopped by user"), 10)
    await asyncio.wait_for(runtime.wait(), 30)
    return runtime, store, drain(beats), drain(events), drain(statuses)


async def stored(store: InMemoryStore, run_id: str) -> tuple[list[Decision], list[Event]]:
    decisions = await read_all(store, lambda u: u.decisions.in_range(run_id))
    events = await read_all(store, lambda u: u.events.list_for_run(run_id))
    return decisions, events


async def test_a_slow_confirmation_does_not_stall_a_live_stream(executors: Executors) -> None:
    # Review probe P11: a 2 s confirmation, two transitions, a camera-paced source.
    runtime, store, beats, bus_events, _ = await live_run(executors, SlowConfirmer([], delay_s=2.0))
    times = [b.t_ms for b in beats]
    assert runtime.stats.dropped_beats == 0  # nothing dropped because of the escalations
    assert max(b - a for a, b in itertools.pairwise(times)) <= 400
    assert len(times) == len(scene_frames())
    shown = [e for b in beats for e in b.events]
    pending = [e for e in shown if e.pending]
    assert [(e.to, e.t_ms) for e in pending] == [("on", 2000), ("off", 6000)]  # at once, provisional
    settled = [e for e in shown if not e.pending]
    assert [(e.id, e.confirmed) for e in settled] == [(e.id, True) for e in pending[: len(settled)]]
    _, events = await stored(store, runtime.run_id)
    assert [(e.to_state, e.start_ms, e.confirmed) for e in events] == [
        ("on", 2000, True),
        ("off", 6000, True),
    ]
    assert [m.event.confirmed for m in bus_events] == [True, True]  # webhooks and notes see verdicts only
    assert runtime.stats.escalations == 2
    assert runtime.stats.confirmed == 2


async def test_a_late_rejection_rolls_back_and_holds_the_change(executors: Executors) -> None:
    confirmer = SlowConfirmer([False], default=True, delay_s=0.3)
    config = replace(FAST_CONFIG, reject_cooldown_s=1.0)
    runtime, store, beats, bus_events, _ = await live_run(executors, confirmer, config=config)
    decisions, events = await stored(store, runtime.run_id)
    rejected = [e for e in events if e.confirmed is False]
    assert [(e.to_state, e.start_ms) for e in rejected] == [("on", 2000)]
    updates = [e for b in beats for e in b.events if not e.pending]
    assert updates[0].confirmed is False  # the UI is told to take the pending event back
    state = {d.t_media_ms: d.state for d in decisions}
    verdict_beat = next(b.t_ms for b in beats if any(e.confirmed is False for e in b.events))
    assert state[verdict_beat] == "off"  # rolled back when the verdict arrived
    standing = [e for e in events if e.confirmed is not False]
    assert (standing[0].to_state, standing[0].confirmed) == ("on", True)  # asked again after the cooldown
    assert all(m.event.confirmed is not False for m in bus_events)
    assert runtime.stats.rejected == 1


async def test_stop_cancels_a_pending_confirmation(executors: Executors) -> None:
    confirmer = SlowConfirmer([], delay_s=60.0)
    started = asyncio.get_running_loop().time()
    runtime, store, _beats, _, statuses = await live_run(
        executors, confirmer, stop_after_s=2.6
    )  # the square is on from 2 s
    assert asyncio.get_running_loop().time() - started < 10
    assert statuses[-1].state is Lifecycle.STOPPED
    _, events = await stored(store, runtime.run_id)
    assert [(e.to_state, e.confirmed) for e in events] == [("on", None)]  # stands, unconfirmed
    assert runtime.stats.unconfirmed == 1
    leftover = [t for t in asyncio.all_tasks() if "escalat" in t.get_name()]
    assert leftover == []


async def test_escalations_beyond_the_bound_stay_unconfirmed(executors: Executors) -> None:
    confirmer = SlowConfirmer([], delay_s=5.0)
    config = replace(FAST_CONFIG, max_pending_escalations=1, confirm_deadline_s=30.0)
    runtime, store, _, _, _ = await live_run(executors, confirmer, config=config, interval_s=0.05)
    _, events = await stored(store, runtime.run_id)
    assert [(e.to_state, e.confirmed) for e in events] == [("on", True), ("off", None)]
    assert len(confirmer.requests) == 1  # one confirmation at a time per stream


# --- L5: a second stop during the final flush -------------------------------------------------


class SlowFlushStore(InMemoryStore):
    """Decision writes take a while: the final flush of a stop is slow."""

    def __init__(self) -> None:
        super().__init__()
        self.slow = False

    def unit_of_work(self) -> Any:
        if self.slow:
            return _Slow(super().unit_of_work())
        return super().unit_of_work()


class _Slow:
    def __init__(self, inner: Any) -> None:
        self._inner = inner

    async def __aenter__(self) -> Any:
        await asyncio.sleep(0.3)
        return await self._inner.__aenter__()

    async def __aexit__(self, *exc: object) -> Any:
        return await self._inner.__aexit__(*exc)


async def test_a_second_stop_during_the_flush_still_ends_stopped(executors: Executors) -> None:
    store = SlowFlushStore()
    stream, asks = stream_and_asks((RED,))
    await seed(store, stream, asks)
    bus = InMemoryEventBus()
    statuses = bus.subscribe(status_topic(stream.id), maxsize=1000)
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=new_run(stream, RunMode.LIVE),
        asks=runtime_asks(asks),
        source_factory=lambda s: ListSource(scene_frames(), live=True, interval_s=0.05, start_ms=s),
        deps=make_deps(TruthBackend(), executors=executors, store=store, bus=bus),
        config=FAST_CONFIG,
    )
    await runtime.start()
    await asyncio.sleep(0.3)
    store.slow = True
    first = asyncio.create_task(runtime.stop("app shutting down"))
    await asyncio.sleep(0.05)  # the first stop is flushing now
    second = await asyncio.wait_for(runtime.stop("restarting"), 10)
    await asyncio.wait_for(first, 10)
    assert second.state is Lifecycle.STOPPED
    assert runtime.state is Lifecycle.STOPPED
    published = [s.state for s in drain(statuses)]
    assert published[-1] is Lifecycle.STOPPED


# --- L6: an event points at a frame that was stored --------------------------------------------


class ForgetfulFrames(InMemoryFrameStore):
    """The onset frame has left the ring: pinning it fails."""

    def __init__(self, gone: set[str]) -> None:
        super().__init__()
        self.gone = gone

    async def pin(self, key: str) -> bool:
        if key in self.gone:
            return False
        return await super().pin(key)


async def test_an_event_points_at_the_frame_that_was_kept(executors: Executors) -> None:
    store = InMemoryStore()
    stream, asks = stream_and_asks((RED,))
    await seed(store, stream, asks)
    run = new_run(stream, RunMode.BATCH)
    frames = ForgetfulFrames({frame_key(run.id, 2000)})
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=run,
        asks=runtime_asks(asks),
        source_factory=lambda s: ListSource(scene_frames(), start_ms=s),
        deps=make_deps(TruthBackend(), executors=executors, store=store, frame_store=frames),
        config=FAST_CONFIG,
    )
    await runtime.start()
    await asyncio.wait_for(runtime.wait(), 30)
    _, events = await stored(store, run.id)
    first = next(e for e in events if e.to_state == "on")
    assert first.start_ms == 2000
    frame_id = first.frame_id
    assert frame_id is not None
    kept = await read_all(store, lambda u: u.frames.get(frame_id))
    assert kept is not None  # the thumbnail exists, and retention sees it referenced
    assert kept.t_media_ms > 2000  # the current frame, kept instead of the lost onset frame


async def test_alerts_follow_only_changes_that_stand(executors: Executors) -> None:
    # Live escalation publishes a pending change on the beat at once; the alert service
    # (EVENTS_TOPIC) sees a change only once it stands, with the bool state `on` mapped to
    # the rule's `yes`: a change the deep model rejects never alerts.
    confirmer = SlowConfirmer([False], default=True, delay_s=0.3)
    config = replace(FAST_CONFIG, reject_cooldown_s=1.0)
    runtime, store, _, bus_events, _ = await live_run(executors, confirmer, config=config)
    async with store.unit_of_work() as uow:
        run = await uow.runs.get(runtime.run_id)
        assert run is not None
        (ask,) = await uow.asks.list_for_stream(run.stream_id)
        assert ask.spec is not None
        spec = ask.spec.model_copy(update={"alert": Alert(on="yes", cooldown_s=0.0)})
        await uow.asks.update(ask.model_copy(update={"spec": spec}))
        await uow.commit()
    alerts = AlertService(bus=InMemoryEventBus(), store=store, clock=SystemClock())
    fired = [a for m in bus_events if (a := await alerts.handle(m)) is not None]
    _, events = await stored(store, runtime.run_id)
    rejected = [e.start_ms for e in events if e.confirmed is False]
    standing_on = [e.start_ms for e in events if e.confirmed is True and e.to_state == "on"]
    assert rejected
    assert [(a.to_state, a.start_ms, a.confirmed) for a in fired] == [("yes", standing_on[0], True)]
    assert all(m.event.confirmed is not False for m in bus_events)  # the rejection never reached it


# --- a verdict that comes while no frame does ---------------------------------------------------


async def cut_off(
    executors: Executors, confirmer: FakeConfirmer, *, seconds: float = 2.4, **deps_kw: Any
) -> tuple[StreamRuntime, InMemoryStore, Any, Any]:
    """A camera whose cable is cut at `seconds`, right after the square came into view: no frame
    comes any more, and no end."""
    store, bus = InMemoryStore(), InMemoryEventBus()
    stream, asks = stream_and_asks((ESCALATING,))
    await seed(store, stream, asks)
    run = new_run(stream, RunMode.LIVE)
    beats = bus.subscribe(beat_topic(run.id), maxsize=1000)
    events = bus.subscribe(EVENTS_TOPIC, maxsize=1000)
    seen = scene_frames(seconds)
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=run,
        asks=runtime_asks(asks),
        source_factory=lambda s: ListSource(
            [*seen, seen[-1]], live=True, interval_s=0.05, stall_at=len(seen), start_ms=s
        ),
        deps=make_deps(
            deps_kw.pop("backend", TruthBackend()), executors=executors, store=store, bus=bus,
            confirmer=confirmer, **deps_kw,
        ),
        config=replace(FAST_CONFIG, stall_s=60.0),
    )  # fmt: skip
    await runtime.start()
    return runtime, store, beats, events


async def until(predicate: Any, timeout_s: float = 5.0) -> None:
    async with asyncio.timeout(timeout_s):
        while not predicate():
            await asyncio.sleep(0.01)


@pytest.mark.parametrize("verdict", [True, None, False])
async def test_a_verdict_is_applied_without_waiting_for_the_next_frame(
    executors: Executors, verdict: bool | None
) -> None:
    runtime, _, beats, events = await cut_off(executors, SlowConfirmer([verdict], delay_s=0.5))
    await until(lambda: runtime._settled)
    assert [m.event.confirmed for m in drain(events)] == ([] if verdict is False else [verdict])
    told = [e for b in drain(beats) for e in b.events]
    assert [(e.to, e.pending) for e in told] == [("on", True)]
    # beats have strictly increasing times, so the update goes with the next one
    assert [(e.to, e.pending, e.confirmed) for e in runtime._settled] == [("on", False, verdict)]
    assert not runtime.stats.restarts
    await runtime.stop()
    assert drain(events) == []  # the stop has nothing left to say


async def test_a_verdict_is_applied_while_the_fast_model_is_down(executors: Executors) -> None:
    ready = True
    runtime, _, _, events = await cut_off(
        executors, SlowConfirmer([], delay_s=0.4), seconds=5, fast_ready=lambda: ready
    )
    await until(lambda: runtime._escalations)
    ready = False  # the beats after the change wait for the model
    await until(lambda: events._queue)
    assert runtime.state is Lifecycle.PAUSED
    assert [m.event.confirmed for m in drain(events)] == [True]
    await runtime.stop()


async def test_a_stop_while_a_verdict_is_applied_loses_no_event(executors: Executors) -> None:
    runtime, store, _, events = await cut_off(executors, SlowConfirmer([], delay_s=0.4))
    applying = asyncio.Event()
    keep = runtime._keep_frame

    async def slow(*args: Any) -> str:
        applying.set()
        await asyncio.sleep(0.1)
        return await keep(*args)

    runtime._keep_frame = slow  # type: ignore[method-assign, assignment]
    await asyncio.wait_for(applying.wait(), 5)
    await runtime.stop()
    assert [(m.event.to_state, m.event.confirmed) for m in drain(events)] == [("on", True)]
    _, kept = await stored(store, runtime.run_id)
    assert [(e.to_state, e.confirmed, e.end_ms) for e in kept] == [("on", True, None)]
