"""The stream runtime on synthetic frames (task 2.12): truth, hysteresis, carry and
abstain, events, escalation, lifecycle, supervisor, latest-wins and clean shutdown."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from dataclasses import dataclass, replace
from typing import Any

import pytest

from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.storage.fake import InMemoryFrameStore
from openspan03.domain.ask_rules import heuristic_spec
from openspan03.domain.asks import (
    AskOption,
    AskSpec,
    Escalation,
    HysteresisAggregate,
    LatchRule,
    MedianAggregate,
)
from openspan03.domain.models import Beat, Decision, Event, RunMode
from openspan03.domain.readout import readout_from_logprobs
from openspan03.domain.tracker import AskTracker, Reading, count_key, parse_count
from openspan03.ports.inference import DecisionRequest, DecisionResult
from openspan03.ports.storage import frame_key
from openspan03.services.escalation import FakeConfirmer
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
    BOXES,
    FAST_CONFIG,
    RED,
    ListSource,
    TruthBackend,
    boxes_at,
    isolated_flips,
    make_deps,
    new_run,
    openspan03_threads,
    read_all,
    red_on,
    runtime_asks,
    scene_frames,
    seed,
    stream_and_asks,
)


@pytest.fixture
def executors() -> Iterator[Executors]:
    pools = Executors.create(image_threads=4, io_threads=2)
    yield pools
    pools.shutdown()


@pytest.fixture
def store() -> InMemoryStore:
    return InMemoryStore()


def drain(sub: Any) -> list[Any]:
    out = []
    while sub._queue:
        out.append(sub._queue.popleft())
    return out


async def run_scene(
    executors: Executors,
    store: InMemoryStore | None,
    backend: TruthBackend,
    *,
    specs: tuple[Any, ...] = (RED, BOXES),
    mode: RunMode = RunMode.BATCH,
    source: ListSource | None = None,
    config: Any = FAST_CONFIG,
    **deps_kw: Any,
) -> tuple[StreamRuntime, list[Any], dict[str, Any]]:
    stream, asks = stream_and_asks(specs)
    if store is not None:
        await seed(store, stream, asks)
    bus = InMemoryEventBus()
    deps = make_deps(backend, executors=executors, store=store, bus=bus, **deps_kw)
    run = new_run(stream, mode)
    beats = bus.subscribe(beat_topic(run.id), maxsize=10_000)
    events = bus.subscribe(EVENTS_TOPIC, maxsize=1000)
    statuses = bus.subscribe(status_topic(stream.id), maxsize=1000)
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=run,
        asks=runtime_asks(asks),
        source_factory=lambda start: source or ListSource(scene_frames(), start_ms=start),
        deps=deps,
        config=config,
    )
    await runtime.start()
    status = await asyncio.wait_for(runtime.wait(), 30)
    ids = {"red": asks[0].id, "boxes": asks[1].id if len(asks) > 1 else None, "status": status}
    return runtime, [drain(beats), drain(events), drain(statuses)], ids


def by_ask(decisions: list[Decision], ask_id: str) -> list[Decision]:
    return sorted((d for d in decisions if d.ask_id == ask_id), key=lambda d: d.t_media_ms)


async def stored(store: InMemoryStore, run_id: str) -> tuple[list[Decision], list[Event]]:
    decisions = await read_all(store, lambda u: u.decisions.in_range(run_id))
    events = await read_all(store, lambda u: u.events.list_for_run(run_id))
    return decisions, events


# --- truth -------------------------------------------------------------------------------------


async def test_truth_scene_gives_the_exact_decisions_states_and_events(
    executors: Executors, store: InMemoryStore
) -> None:
    backend = TruthBackend()
    runtime, (beats, events, statuses), ids = await run_scene(executors, store, backend)
    assert ids["status"].state is Lifecycle.STOPPED
    assert ids["status"].reason == "end of media"
    decisions, stored_events = await stored(store, runtime.run_id)

    red = by_ask(decisions, ids["red"])
    assert [d.t_media_ms for d in red] == list(range(0, 8000, 200))  # every beat, 5 Hz
    assert [d.answer for d in red] == ["yes" if red_on(d.t_media_ms) else "no" for d in red]
    boxes = by_ask(decisions, ids["boxes"])
    assert [d.t_media_ms for d in boxes] == list(range(0, 8000, 1000))  # 1 Hz
    assert [d.answer for d in boxes] == [str(boxes_at(d.t_media_ms)) for d in boxes]
    # Hysteresis: OFF after 3 negative beats (the baseline), ON at the second positive
    # beat, OFF at the third negative one. Median over 3 for the count.
    state = {d.t_media_ms: d.state for d in red}
    assert (state[0], state[400], state[2000], state[2200], state[6200], state[6400]) == (
        "unknown", "off", "off", "on", "on", "off",
    )  # fmt: skip
    assert [d.state for d in boxes] == ["0", "0", "0", "0", "1", "1", "3", "3"]
    # Events: the first UNKNOWN->OFF and the first count are no events; onsets are exact.
    got = [(e.ask_id, e.from_state, e.to_state, e.start_ms) for e in stored_events]
    assert sorted(got, key=lambda e: e[3]) == [
        (ids["red"], "off", "on", 2000),
        (ids["boxes"], "0", "1", 3000),
        (ids["boxes"], "1", "3", 5000),
        (ids["red"], "on", "off", 6000),
    ]
    red_on_event = next(e for e in stored_events if e.to_state == "on")
    assert red_on_event.end_ms == 6000  # closed by the next change
    assert red_on_event.confirmed is None  # no escalation asked for
    # Bus: one beat per frame, the events on the events topic, states in order.
    assert [b.t_ms for b in beats] == list(range(0, 8000, 200))
    assert all(isinstance(b, Beat) and len(b.asks) == 2 for b in beats)
    assert sum(len(b.events) for b in beats) == 4
    assert [m.event.to_state for m in events if isinstance(m, RunEvent)] == ["on", "1", "3", "off"]
    assert [s.state for s in statuses if isinstance(s, StreamStatus)][-1] is Lifecycle.STOPPED
    # Frames at events are pinned and recorded; the frame id on the event matches.
    frames = await read_all(store, lambda u: u.frames.list_for_run(runtime.run_id))
    assert sorted(f.t_media_ms for f in frames) == [2000, 3000, 5000, 6000]
    assert {e.frame_id for e in stored_events} == {f.id for f in frames}
    frame_store = runtime._deps.frame_store
    assert isinstance(frame_store, InMemoryFrameStore)
    assert frame_key(runtime.run_id, 2000) in frame_store.pinned
    # Run stats are stored with the run.
    run = await read_all(store, lambda u: u.runs.get(runtime.run_id))
    assert run.ended_at is not None
    assert run.stats["beats"] == 40
    assert run.stats["events"] == 4
    assert run.stats["dropped_beats"] == 0


async def test_one_image_per_beat_shared_by_the_asks_of_the_beat(executors: Executors) -> None:
    backend = TruthBackend()
    runtime, _, _ = await run_scene(executors, None, backend)
    both = [r for r in backend.requests if len(r.asks) == 2]
    assert both, "beats where both asks were due send them in one request"
    assert all(len(r.images) == 1 for r in backend.requests)
    assert runtime.stats.evaluated_beats == len(backend.requests)
    assert runtime.stats.prompt_tokens_first == 300 * runtime.stats.requests
    assert runtime.stats.later_asks == len(both)


async def test_carry_on_unchanged_frames(executors: Executors) -> None:
    """Static frames younger than max_carry_s are carried, not sent to the model."""
    backend = TruthBackend()
    runtime, (beats, _, _), _ = await run_scene(executors, None, backend)
    assert runtime.stats.carried > 0
    assert runtime.stats.evaluated_beats < 40
    carried_beats = [b for b in beats if all(a.carried for a in b.asks)]
    assert carried_beats


async def test_flicker_is_suppressed_by_hysteresis(executors: Executors, store: InMemoryStore) -> None:
    # Random single-beat flips, kept clear of the first beats (the baseline) and of the
    # two changes, where one flip would legitimately move the onset by a beat.
    quiet = {*range(4), *range(8, 13), *range(28, 33)}
    flips = isolated_flips(40) - quiet
    backend = TruthBackend(flip=lambda i: i in flips)
    config = replace(FAST_CONFIG, max_carry_s=0.0)  # every beat evaluated: flicker reaches the aggregator
    runtime, _, _ids = await run_scene(executors, store, backend, specs=(RED,), config=config)
    decisions, events = await stored(store, runtime.run_id)
    wrong = [d for d in decisions if d.answer != ("yes" if red_on(d.t_media_ms) else "no")]
    assert len(wrong) >= 4, "the noisy fake must actually flicker"
    assert [(e.from_state, e.to_state, e.start_ms) for e in events] == [
        ("off", "on", 2000),
        ("on", "off", 6000),
    ]


async def test_abstentions_hold_the_state_and_are_stored_without_answer(
    executors: Executors, store: InMemoryStore
) -> None:
    backend = TruthBackend(abstain=lambda i: 12 <= i < 18)  # around the 2 s change
    config = replace(FAST_CONFIG, max_carry_s=0.0)
    runtime, _, _ = await run_scene(executors, store, backend, specs=(RED,), config=config)
    decisions, events = await stored(store, runtime.run_id)
    abstained = [d for d in decisions if d.answer is None]
    assert [d.t_media_ms for d in abstained] == list(range(2400, 3600, 200))
    assert runtime.stats.abstained == 6
    # The ON state came at 2200 before the abstentions, and they do not change it.
    assert all(d.state == "on" for d in abstained)
    assert [e.to_state for e in events] == ["on", "off"]


async def test_bool_ask_that_starts_on_gives_an_event(executors: Executors, store: InMemoryStore) -> None:
    frames = [f for f in scene_frames() if 2000 <= f.t_media_ms < 6000]
    source = ListSource(frames)
    runtime, _, _ = await run_scene(executors, store, TruthBackend(), specs=(RED,), source=source)
    _, events = await stored(store, runtime.run_id)
    assert [(e.from_state, e.to_state, e.start_ms) for e in events] == [("unknown", "on", 2000)]


# --- escalation --------------------------------------------------------------------------------

ESCALATING = RED.model_copy(update={"escalate": Escalation(on_transition=True, low_confidence_streak=3)})


async def test_confirmed_transition_is_marked(executors: Executors, store: InMemoryStore) -> None:
    confirmer = FakeConfirmer(default=True)
    runtime, _, _ = await run_scene(
        executors, store, TruthBackend(), specs=(ESCALATING,), confirmer=confirmer
    )
    _, events = await stored(store, runtime.run_id)
    assert [(e.to_state, e.confirmed) for e in events] == [("on", True), ("off", True)]
    assert [r.reason for r in confirmer.requests] == ["transition", "transition"]
    assert [r.state for r in confirmer.requests] == ["on", "off"]
    assert runtime.stats.confirmed == 2


async def test_rejected_transition_is_rolled_back_and_recorded(
    executors: Executors, store: InMemoryStore
) -> None:
    confirmer = FakeConfirmer([False], default=True)
    config = replace(FAST_CONFIG, reject_cooldown_s=1.0)
    runtime, (_beats, bus_events, _), _ = await run_scene(
        executors, store, TruthBackend(), specs=(ESCALATING,), confirmer=confirmer, config=config
    )
    decisions, events = await stored(store, runtime.run_id)
    rejected = [e for e in events if e.confirmed is False]
    assert [(e.to_state, e.start_ms) for e in rejected] == [("on", 2000)]
    assert all(m.event.confirmed is not False for m in bus_events)  # rejected events are not published
    state = {d.t_media_ms: d.state for d in decisions}
    assert state[2200] == "off"  # rolled back
    assert state[3000] == "off"  # the same change is held back during the 1 s cooldown
    assert state[3200] == "on"  # then it is asked again and confirmed
    standing = [e for e in events if e.confirmed is not False]
    assert next((e.to_state, e.start_ms, e.confirmed) for e in standing)[0] == "on"
    assert runtime.stats.rejected == 1


async def test_deep_unavailable_leaves_events_unconfirmed(executors: Executors, store: InMemoryStore) -> None:
    confirmer = FakeConfirmer(default=None)
    runtime, _, _ = await run_scene(
        executors, store, TruthBackend(), specs=(ESCALATING,), confirmer=confirmer
    )
    _, events = await stored(store, runtime.run_id)
    assert [(e.to_state, e.confirmed) for e in events] == [("on", None), ("off", None)]
    assert runtime.stats.unconfirmed == 2


async def test_low_confidence_streak_asks_the_deep_model(executors: Executors, store: InMemoryStore) -> None:
    spec = RED.model_copy(update={"escalate": Escalation(on_transition=False, low_confidence_streak=3)})
    confirmer = FakeConfirmer([False], default=True)
    backend = TruthBackend(abstain=lambda i: 12 <= i < 15)  # three in a row while ON
    config = replace(FAST_CONFIG, max_carry_s=0.0)
    runtime, _, _ = await run_scene(
        executors, store, backend, specs=(spec,), confirmer=confirmer, config=config
    )
    decisions, _ = await stored(store, runtime.run_id)
    assert [(r.reason, r.state) for r in confirmer.requests] == [("low_confidence", "on")]
    state = {d.t_media_ms: d.state for d in decisions}
    assert state[2800] == "unknown"  # rejected: the state is reset


# --- lifecycle -----------------------------------------------------------------------------------


async def test_paused_while_fast_is_down_then_resumes(executors: Executors) -> None:
    ready = {"fast": False}
    backend = TruthBackend()
    stream, asks = stream_and_asks((RED,))
    bus = InMemoryEventBus()
    deps = make_deps(backend, executors=executors, bus=bus, fast_ready=lambda: ready["fast"])
    statuses = bus.subscribe(status_topic(stream.id), maxsize=100)
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=new_run(stream),
        asks=runtime_asks(asks),
        source_factory=lambda start: ListSource(scene_frames(2), start_ms=start),
        deps=deps,
        config=FAST_CONFIG,
    )
    await runtime.start()
    for _ in range(200):
        if runtime.state is Lifecycle.PAUSED:
            break
        await asyncio.sleep(0.01)
    assert runtime.state is Lifecycle.PAUSED
    assert runtime.reason is not None
    assert "fast" in runtime.reason
    assert backend.calls == 0
    ready["fast"] = True
    status = await asyncio.wait_for(runtime.wait(), 10)
    assert status.state is Lifecycle.STOPPED
    assert status.stats["beats"] == 10  # batch: nothing lost while paused
    seen = [s.state for s in drain(statuses)]
    assert seen.index(Lifecycle.PAUSED) < seen.index(Lifecycle.RUNNING)


async def test_inference_unavailable_pauses_and_batch_retries_the_frame(executors: Executors) -> None:
    backend = TruthBackend(fail=True)
    stream, asks = stream_and_asks((RED,))
    deps = make_deps(backend, executors=executors)
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=new_run(stream),
        asks=runtime_asks(asks),
        source_factory=lambda start: ListSource(scene_frames(1), start_ms=start),
        deps=deps,
        config=FAST_CONFIG,
    )
    await runtime.start()
    for _ in range(200):
        if runtime.state is Lifecycle.PAUSED:
            break
        await asyncio.sleep(0.01)
    assert runtime.state is Lifecycle.PAUSED
    backend.fail = False
    status = await asyncio.wait_for(runtime.wait(), 10)
    assert status.stats["beats"] == 5
    assert status.stats["failed_beats"] == 0


async def test_degraded_when_an_optional_endpoint_is_missing(executors: Executors) -> None:
    problems = ["deep endpoint not configured: state changes are not confirmed"]
    backend = TruthBackend(delay_s=0.01)
    stream, asks = stream_and_asks((ESCALATING,))
    deps = make_deps(backend, executors=executors, optional_problems=lambda specs: problems)
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=new_run(stream),
        asks=runtime_asks(asks),
        source_factory=lambda start: ListSource(scene_frames(2), start_ms=start, interval_s=0.01),
        deps=deps,
        config=FAST_CONFIG,
    )
    await runtime.start()
    for _ in range(300):
        if runtime.state is Lifecycle.DEGRADED:
            break
        await asyncio.sleep(0.01)
    assert runtime.state is Lifecycle.DEGRADED
    assert runtime.reason == problems[0]
    await runtime.stop()


# --- supervisor ------------------------------------------------------------------------------------


async def test_crashed_source_restarts_where_it_stopped(executors: Executors, store: InMemoryStore) -> None:
    starts: list[int] = []

    def factory(start: int) -> ListSource:
        starts.append(start)
        return ListSource(scene_frames(), start_ms=start, fail_at=5 if len(starts) == 1 else None)

    stream, asks = stream_and_asks((RED,))
    await seed(store, stream, asks)
    deps = make_deps(TruthBackend(), executors=executors, store=store)
    runtime = StreamRuntime(
        stream_id=stream.id, run=new_run(stream), asks=runtime_asks(asks), source_factory=factory, deps=deps,
        config=FAST_CONFIG,
    )  # fmt: skip
    await runtime.start()
    status = await asyncio.wait_for(runtime.wait(), 20)
    assert status.state is Lifecycle.STOPPED
    assert starts == [0, 1000]
    assert status.stats["reconnects"] == 1
    assert status.stats["restarts"] == 1
    decisions, _ = await stored(store, runtime.run_id)
    assert [d.t_media_ms for d in decisions] == list(range(0, 8000, 200))


async def test_source_that_keeps_crashing_fails_the_run(executors: Executors) -> None:
    stream, asks = stream_and_asks((RED,))
    deps = make_deps(TruthBackend(), executors=executors)
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=new_run(stream),
        asks=runtime_asks(asks),
        source_factory=lambda start: ListSource(scene_frames(1), fail_at=0),
        deps=deps,
        config=FAST_CONFIG,
    )
    await runtime.start()
    status = await asyncio.wait_for(runtime.wait(), 20)
    assert status.state is Lifecycle.FAILED
    assert status.reason is not None
    assert "source failed after 5 restarts" in status.reason
    assert "source broke" in status.reason


async def test_stall_watchdog_reconnects(executors: Executors) -> None:
    starts: list[int] = []

    def factory(start: int) -> ListSource:
        starts.append(start)
        return ListSource(scene_frames(2), start_ms=start, stall_at=3 if len(starts) == 1 else None)

    stream, asks = stream_and_asks((RED,))
    deps = make_deps(TruthBackend(), executors=executors)
    runtime = StreamRuntime(
        stream_id=stream.id, run=new_run(stream), asks=runtime_asks(asks), source_factory=factory, deps=deps,
        config=replace(FAST_CONFIG, stall_s=0.2),
    )  # fmt: skip
    await runtime.start()
    status = await asyncio.wait_for(runtime.wait(), 20)
    assert status.state is Lifecycle.STOPPED
    assert starts == [0, 600]
    assert status.stats["beats"] == 10


async def test_crashed_beat_stage_restarts(executors: Executors) -> None:
    calls = {"n": 0}
    from openspan03.services.stream_runtime import default_prepare  # noqa: PLC0415

    def flaky_prepare(jpeg: bytes) -> Any:
        calls["n"] += 1
        if calls["n"] == 3:
            raise RuntimeError("decoder bug")
        return default_prepare(jpeg)

    stream, asks = stream_and_asks((RED,))
    deps = make_deps(TruthBackend(), executors=executors, prepare=flaky_prepare)
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=new_run(stream),
        asks=runtime_asks(asks),
        source_factory=lambda start: ListSource(scene_frames(2), start_ms=start),
        deps=deps,
        config=FAST_CONFIG,
    )
    await runtime.start()
    status = await asyncio.wait_for(runtime.wait(), 20)
    assert status.state is Lifecycle.STOPPED
    assert status.stats["restarts"] == 1
    assert status.stats["beats"] == 9  # the frame being prepared when it crashed is lost


# --- latest wins, batch, cancellation ---------------------------------------------------------------


async def test_live_source_drops_stale_frames_and_counts_them(executors: Executors) -> None:
    backend = TruthBackend(delay_s=0.06)  # slower than the 20 ms frame interval
    stream, asks = stream_and_asks((RED,))
    deps = make_deps(backend, executors=executors)
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=new_run(stream, RunMode.LIVE),
        asks=runtime_asks(asks),
        source_factory=lambda start: ListSource(scene_frames(), live=True, interval_s=0.02),
        deps=deps,
        config=replace(FAST_CONFIG, max_carry_s=0.0),
    )
    await runtime.start()
    status = await asyncio.wait_for(runtime.wait(), 20)
    stats = status.stats
    assert stats["frames"] == 40
    assert stats["dropped_beats"] > 0
    assert stats["beats"] + stats["dropped_beats"] == 40


async def test_batch_never_drops(executors: Executors) -> None:
    backend = TruthBackend(delay_s=0.005)
    runtime, _, _ = await run_scene(
        executors, None, backend, specs=(RED,), config=replace(FAST_CONFIG, max_carry_s=0.0)
    )
    assert runtime.stats.dropped_beats == 0
    assert runtime.stats.beats == 40


async def test_stop_leaves_no_tasks_or_threads(executors: Executors) -> None:
    stream, asks = stream_and_asks((RED,))
    deps = make_deps(TruthBackend(delay_s=0.01), executors=executors, store=InMemoryStore())
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=new_run(stream, RunMode.LIVE),
        asks=runtime_asks(asks),
        source_factory=lambda start: ListSource(scene_frames(), live=True, interval_s=0.02),
        deps=deps,
        config=FAST_CONFIG,
    )
    before = asyncio.all_tasks()
    await runtime.start()
    await asyncio.sleep(0.2)
    status = await runtime.stop("test over")
    assert status.state is Lifecycle.STOPPED
    assert status.reason == "test over"
    leaked = [t for t in asyncio.all_tasks() - before if not t.done()]
    assert leaked == []
    executors.shutdown()
    assert openspan03_threads() == []


# --- latched, window and count asks (ask compiler specs) ------------------------------------------

LEFT = RED.model_copy(
    update={
        "probe": "Is the red square in view?",
        "aggregate": HysteresisAggregate(enter_beats=2, exit_beats=3, latch=True),
        "latch": LatchRule(on="no", after="yes"),
    }
)


async def test_latch_on_no_after_yes_fires_when_it_leaves(executors: Executors, store: InMemoryStore) -> None:
    runtime, _, _ = await run_scene(
        executors, store, TruthBackend(), specs=(LEFT,), config=replace(FAST_CONFIG, max_carry_s=0.0)
    )
    decisions, events = await stored(store, runtime.run_id)
    state = {d.t_media_ms: d.state for d in decisions}
    assert state[1800] == "off"  # never seen yet: not armed, not latched
    assert state[5800] == "off"  # in view: armed, but it has not left
    assert state[6400] == "on"
    assert state[7800] == "on"
    assert [(e.to_state, e.start_ms) for e in events] == [("on", 6000)]


async def test_latch_never_armed_when_never_seen(executors: Executors, store: InMemoryStore) -> None:
    source = ListSource([f for f in scene_frames() if f.t_media_ms < 2000])
    runtime, _, _ = await run_scene(executors, store, TruthBackend(), specs=(LEFT,), source=source)
    decisions, events = await stored(store, runtime.run_id)
    assert {d.state for d in decisions[3:]} == {"off"}
    assert events == []


WINDOW = AskSpec(
    kind="window",
    probe="Looking at these frames from the last 2 s, is a red square showing?",
    options=[AskOption(label="A", key="yes"), AskOption(label="B", key="no")],
    cadence_hz=1.0,
    context="strip",
    window_s=2.0,
    aggregate=HysteresisAggregate(enter_beats=1, exit_beats=1),
    escalate=Escalation(on_transition=False, low_confidence_streak=50),
)


async def test_window_ask_waits_then_sends_an_oldest_first_strip(
    executors: Executors, store: InMemoryStore
) -> None:
    backend = TruthBackend()
    frames = scene_frames()
    when = {id(f.jpeg): f.t_media_ms for f in frames}  # static frames have equal bytes
    config = replace(FAST_CONFIG, window_frames=4)
    runtime, (beats, _, _), _ = await run_scene(
        executors, store, backend, specs=(WINDOW,), source=ListSource(frames), config=config
    )
    assert {b.asks[0].state for b in beats if b.t_ms < 2000} == {"waiting"}
    assert all(b.asks[0].state != "waiting" for b in beats if b.t_ms >= 2000)
    decisions, _ = await stored(store, runtime.run_id)
    assert min(d.t_media_ms for d in decisions) == 2000  # nothing decided while waiting
    for request in backend.requests:
        times = [when[id(j)] for j in request.images]
        assert len(times) == 4
        assert times == sorted(times)  # oldest first, current last
        assert times[-1] - times[0] <= 2000


COUNT11 = AskSpec(
    kind="count",
    probe="How many boxes?",
    options=[
        AskOption(label=chr(65 + i), key=k)
        for i, k in enumerate([*map(str, range(11)), "11_plus", "abstain"])
    ],
    aggregate=MedianAggregate(window=3),
)


def test_count_keys_map_11_plus_and_ignore_abstain() -> None:
    ask = AskTracker("a", COUNT11)
    probs: dict[str, float] = {}
    for key in ("11_plus", "11_plus", "abstain"):
        ask.feed(0, Reading(answer=None if key == "abstain" else key, confidence=0.9, probs=probs))
    assert ask.state() == "11_plus"
    assert parse_count("11_plus") == 11
    assert parse_count("abstain") is None
    assert parse_count("7") == 7
    assert count_key(11) == "11_plus"
    assert count_key(3) == "3"
    ask.prime("11_plus")
    assert ask.state() == "11_plus"


async def test_abstain_option_is_an_abstention(executors: Executors, store: InMemoryStore) -> None:
    class SaysAbstain(TruthBackend):
        async def decide(self, request: Any) -> Any:
            result = await super().decide(request)
            labels = request.asks[0].labels()
            forced = readout_from_logprobs({labels[-1]: -0.01}, labels)
            return replace(result, readouts=[forced])

    runtime, _, _ = await run_scene(executors, store, SaysAbstain(), specs=(COUNT11,))
    decisions, _ = await stored(store, runtime.run_id)
    assert {d.answer for d in decisions} == {None}
    assert runtime.stats.abstained == runtime.stats.answers


class NoneOfTheseBackend(TruthBackend):
    """A model looking at a scene that shows none of the things asked about: its mass goes
    to the option that can say so ("none" or "no"), else to "cannot tell"."""

    async def decide(self, request: Any) -> Any:
        self.calls += 1
        readouts = []
        for spec in request.asks:
            by_key = {o.key: o.label for o in spec.options}
            want = by_key.get("none") or by_key.get("no") or by_key["abstain"]
            labels = spec.labels()
            readouts.append(
                readout_from_logprobs({lb: -0.05 if lb == want else -6.0 for lb in labels}, labels)
            )
        n = len(readouts)
        return DecisionResult(readouts=readouts, latency_ms=1.0, model="none", abstained=[False] * n)


async def test_none_of_the_options_is_an_answer_not_an_abstention(
    executors: Executors, store: InMemoryStore
) -> None:
    # Phase 2 review H4: "Is there a car or other vehicle in the frame?" on a clip with no
    # vehicle abstained on every beat, because its spec had no option meaning "no".
    quiet = Escalation(on_transition=False, low_confidence_streak=50)
    specs = tuple(
        heuristic_spec(q).model_copy(update={"escalate": quiet, "cadence_hz": 5.0})
        for q in ("Is there a car or other vehicle in the frame?", "Is there a dog or a cat on the sofa?")
    )
    runtime, _, ids = await run_scene(executors, store, NoneOfTheseBackend(), specs=specs)
    decisions, _ = await stored(store, runtime.run_id)
    vehicle, pets = by_ask(decisions, ids["red"]), by_ask(decisions, ids["boxes"])
    assert vehicle
    assert pets
    assert {d.answer for d in vehicle} == {"no"}
    assert {d.answer for d in pets} == {"none"}
    assert runtime.stats.abstained == 0


# --- carried answers and the enter/exit streaks (Phase 2 review, author item f) -------------


async def test_a_carried_wrong_reading_on_a_static_scene_does_not_reach_on(
    executors: Executors, store: InMemoryStore
) -> None:
    # The reviewer's scenario: one wrong "yes" on a static, empty scene is carried for
    # max_carry_s; if carried beats counted toward enter_beats, that one reading turns ON.
    empty = [f for f in scene_frames() if f.t_media_ms < 2000]  # no red square, nothing moves
    backend = TruthBackend(flip=lambda i: i == 0)  # the first reading is wrong
    runtime, (_beats, bus_events, _), ids = await run_scene(
        executors, store, backend, specs=(RED,), source=ListSource(empty)
    )
    decisions, events = await stored(store, runtime.run_id)
    assert events == []
    assert bus_events == []
    assert "on" not in {d.state for d in by_ask(decisions, ids["red"])}
    assert backend.red_calls >= 2  # the unsettled ask was asked again, not carried


async def test_a_real_change_on_a_static_scene_still_enters_at_the_next_beat(
    executors: Executors, store: InMemoryStore
) -> None:
    runtime, _, ids = await run_scene(executors, store, TruthBackend(), specs=(RED,))
    decisions, events = await stored(store, runtime.run_id)
    state = {d.t_media_ms: d.state for d in by_ask(decisions, ids["red"])}
    assert state[2200] == "on"  # two fresh readings, 200 ms apart
    assert [(e.to_state, e.start_ms) for e in events][:1] == [("on", 2000)]


# --- decision diagnostics (Phase 2 review: covered mass and readout route per decision) ----


@dataclass
class RoutedBackend(TruthBackend):
    async def decide(self, request: DecisionRequest) -> DecisionResult:
        result = await super().decide(request)
        return replace(result, routes=["logit-bias"] * len(result.readouts))


async def test_decisions_store_the_covered_mass_and_the_readout_route(
    executors: Executors, store: InMemoryStore
) -> None:
    runtime, _, ids = await run_scene(executors, store, RoutedBackend(), specs=(RED,))
    decisions, _ = await stored(store, runtime.run_id)
    fresh = [d for d in by_ask(decisions, ids["red"]) if not d.carried]
    carried = [d for d in by_ask(decisions, ids["red"]) if d.carried]
    assert fresh
    assert all(d.readout_route == "logit-bias" for d in fresh)
    assert all(d.covered_mass is not None and 0.0 <= d.covered_mass <= 1.0 for d in fresh)
    assert all((d.covered_mass, d.readout_route) == (None, None) for d in carried)
