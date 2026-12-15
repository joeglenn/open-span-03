"""The yes/no debounce in the running engine: one confident reading enters, a duration exits,
no information holds, and the safeguards around alerts still hold.

Real model answers are replayed in the benchmark (docs/benchmarks/phase0-events.md); here
the frames are drawn so the truth is exact and the model's readings are scripted.
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Any

import numpy as np
import pytest

from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.clock import SystemClock
from openspan03.domain.asks import (
    Alert,
    AskOption,
    AskSpec,
    Escalation,
    HysteresisAggregate,
    LatchRule,
)
from openspan03.domain.models import Beat, Decision, Event, RunMode
from openspan03.domain.readout import readout_from_logprobs
from openspan03.ports.inference import DecisionRequest, DecisionResult
from openspan03.ports.sources import Frame
from openspan03.services.alerts import AlertService
from openspan03.services.escalation import FakeConfirmer
from openspan03.services.executors import Executors
from openspan03.services.stream_runtime import (
    EVENTS_TOPIC,
    RunEvent,
    StreamRuntime,
    beat_topic,
)
from tests.runtime_support import (
    FAST_CONFIG,
    T0,
    H,
    ListSource,
    W,
    jpeg_of,
    make_deps,
    new_run,
    read_all,
    runtime_asks,
    seed,
    stream_and_asks,
    truth_of,
)

Script = Callable[[int, bool], tuple[float, float]]  # (call index, red visible) -> (p_yes, p_no)


def truthful(i: int, red: bool) -> tuple[float, float]:
    return (0.9, 0.05) if red else (0.05, 0.9)


@dataclass
class ScriptBackend:
    """Answers a yes / no / cannot-tell ask with the scripted probabilities; what is left of
    p(yes) + p(no) goes to \"cannot tell\". Calls are counted per ask."""

    script: Script = truthful
    calls: int = 0
    requests: list[DecisionRequest] = field(default_factory=list)

    async def decide(self, request: DecisionRequest) -> DecisionResult:
        red, _ = truth_of(request.images[-1])
        readouts = []
        for spec in request.asks:
            p_yes, p_no = self.script(self.calls, red)
            self.calls += 1
            p_cannot = max(1e-6, 1.0 - p_yes - p_no)
            labels = spec.labels()
            logprobs = {"A": math.log(p_yes), "B": math.log(p_no), "C": math.log(p_cannot)}
            readouts.append(readout_from_logprobs({k: logprobs[k] for k in labels}, labels))
        return DecisionResult(
            readouts=readouts, latency_ms=1.0, model="script", abstained=[False] * len(readouts)
        )


def bool_spec(aggregate: HysteresisAggregate | None = None, **fields: Any) -> AskSpec:
    fields.setdefault("cadence_hz", 5.0)
    return AskSpec(
        kind="bool",
        probe="Is there a red square in the frame?",
        options=[
            AskOption(label="A", key="yes", description="a red square is visible"),
            AskOption(label="B", key="no", description="no red square"),
            AskOption(label="C", key="abstain", description="cannot tell"),
        ],
        aggregate=aggregate or HysteresisAggregate(),
        escalate=fields.pop("escalate", Escalation(on_transition=False, low_confidence_streak=50)),
        **fields,
    )


def frames_with_red(spans: Sequence[tuple[int, int]], seconds: float) -> list[Frame]:
    """5 fps frames, a red square inside the spans [start, end) ms, the rest empty."""
    out = []
    for i, t in enumerate(range(0, int(seconds * 1000), 200)):
        img = np.zeros((H, W, 3), np.uint8)
        if any(s <= t < e for s, e in spans):
            img[40:120, 40:120] = (0, 0, 255)
        out.append(
            Frame(
                seq=i,
                t_media_ms=t,
                wall_time=T0 + timedelta(milliseconds=t),
                width=W,
                height=H,
                jpeg=jpeg_of(img),
            )
        )
    return out


@pytest.fixture
def executors() -> Iterator[Executors]:
    pools = Executors.create(image_threads=2, io_threads=2)
    yield pools
    pools.shutdown()


@dataclass
class Result:
    runtime: StreamRuntime
    store: InMemoryStore
    beats: list[Beat]
    bus_events: list[RunEvent]
    decisions: list[Decision]
    events: list[Event]
    backend: ScriptBackend
    ask_id: str


def drain(sub: Any) -> list[Any]:
    out = []
    while sub._queue:
        out.append(sub._queue.popleft())
    return out


async def run(
    executors: Executors,
    spec: AskSpec,
    frames: Sequence[Frame],
    *,
    script: Script = truthful,
    config: Any = None,
    mode: RunMode = RunMode.BATCH,
    interval_s: float = 0.0,
    confirmer: FakeConfirmer | None = None,
    **deps_kw: Any,
) -> Result:
    store = InMemoryStore()
    stream, asks = stream_and_asks((spec,))
    await seed(store, stream, asks)
    bus = InMemoryEventBus()
    backend = ScriptBackend(script)
    run_ = new_run(stream, mode)
    beats = bus.subscribe(beat_topic(run_.id), maxsize=10_000)
    events = bus.subscribe(EVENTS_TOPIC, maxsize=1000)
    deps = make_deps(backend, executors=executors, store=store, bus=bus, confirmer=confirmer, **deps_kw)
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=run_,
        asks=runtime_asks(asks),
        source_factory=lambda s: ListSource(
            frames, live=mode is RunMode.LIVE, interval_s=interval_s, start_ms=s
        ),
        deps=deps,
        config=config or FAST_CONFIG,
    )
    await runtime.start()
    await asyncio.wait_for(runtime.wait(), 60)
    decisions = await read_all(store, lambda u: u.decisions.in_range(run_.id))
    stored = await read_all(store, lambda u: u.events.list_for_run(run_.id))
    return Result(
        runtime, store, drain(beats), drain(events), sorted(decisions, key=lambda d: d.t_media_ms),
        stored, backend, asks[0].id,
    )  # fmt: skip


EVERY_BEAT = replace(FAST_CONFIG, max_carry_s=0.0)  # every due beat is a fresh reading


def state_at(result: Result, t_ms: int) -> str | None:
    return next(d.state for d in result.decisions if d.t_media_ms == t_ms)


def changes(events: Sequence[Event]) -> list[tuple[str | None, str | None, int]]:
    return [(e.from_state, e.to_state, e.start_ms) for e in events if e.confirmed is not False]


# --- fast enter, slow exit, no information --------------------------------------------------


async def test_default_ask_enters_on_the_first_confident_reading_and_exits_after_a_duration(
    executors: Executors,
) -> None:
    r = await run(executors, bool_spec(), frames_with_red([(2000, 6000)], 14), config=EVERY_BEAT)
    assert changes(r.events) == [("unknown", "on", 2000), ("on", "off", 6000)]
    assert state_at(r, 2000) == "on"  # one reading
    assert state_at(r, 10_400) == "on"  # 4.4 s of no
    assert state_at(r, 10_600) == "off"  # 4.6 s of no: the exit is a duration
    off = next(e for e in r.events if e.to_state == "off")
    assert off.start_ms == 6000  # dated to the first no of the run


async def test_the_exit_duration_is_the_same_at_another_cadence(executors: Executors) -> None:
    slow = bool_spec(cadence_hz=2.0)
    r = await run(executors, slow, frames_with_red([(2000, 6000)], 14), config=EVERY_BEAT)
    off_beat = next(d.t_media_ms for d in r.decisions if d.state == "off" and d.t_media_ms > 6000)
    assert 10_500 <= off_beat <= 11_200  # 4.5 s after the first no, whatever the readings per second


async def test_cannot_tell_readings_do_not_reset_the_enter_streak(executors: Executors) -> None:
    # Two readings needed; every other reading in the red stretch is "cannot tell" on top.
    def script(i: int, red: bool) -> tuple[float, float]:
        if not red:
            return (0.05, 0.9)
        return (0.9, 0.05) if i % 2 == 0 else (0.05, 0.05)

    spec = bool_spec(HysteresisAggregate(enter_beats=2))
    r = await run(executors, spec, frames_with_red([(2000, 8000)], 10), script=script, config=EVERY_BEAT)
    assert any(d.answer is None for d in r.decisions)  # the abstentions are stored as such
    on_at = next(e.start_ms for e in r.events if e.to_state == "on")
    assert on_at <= 2600  # two yes readings, one abstention between them


async def test_a_long_run_without_information_shows_unknown_not_a_stale_yes(
    executors: Executors,
) -> None:
    def script(i: int, red: bool) -> tuple[float, float]:
        if 15 <= i < 80:  # 3.0 s .. 16.0 s: cannot tell, whatever is in view
            return (0.05, 0.05)
        return truthful(i, red)

    r = await run(
        executors, bool_spec(), frames_with_red([(2000, 19_000)], 20), script=script, config=EVERY_BEAT
    )
    assert state_at(r, 12_000) == "on"
    assert state_at(r, 12_800) == "on"  # exactly stale_s (10 s) after the last reading with information
    assert state_at(r, 13_000) == "unknown"
    assert state_at(r, 15_800) == "unknown"
    assert state_at(r, 16_000) == "on"  # information is back
    assert changes(r.events) == [("unknown", "on", 2000)]  # the display made no event


async def test_a_carried_static_scene_does_not_go_stale(executors: Executors) -> None:
    r = await run(executors, bool_spec(), frames_with_red([(0, 60_000)], 40))
    assert r.runtime.stats.carried > 0
    assert {d.state for d in r.decisions} == {"on"}


# --- the alert safeguards with a one-reading enter -----------------------------------------------

LIVE = replace(FAST_CONFIG, reject_cooldown_s=1.0)


def escalating(**kw: Any) -> AskSpec:
    return bool_spec(escalate=Escalation(on_transition=True, low_confidence_streak=50), **kw)


async def alerts_for(result: Result, alert: Alert) -> list[Event]:
    async with result.store.unit_of_work() as uow:
        run_ = await uow.runs.get(result.runtime.run_id)
        assert run_ is not None
        (ask,) = await uow.asks.list_for_stream(run_.stream_id)
        assert ask.spec is not None
        await uow.asks.update(ask.model_copy(update={"spec": ask.spec.model_copy(update={"alert": alert})}))
        await uow.commit()
    service = AlertService(bus=InMemoryEventBus(), store=result.store, clock=SystemClock())
    return [a for m in result.bus_events if (a := await service.handle(m)) is not None]


async def test_live_one_reading_enters_at_once_as_pending_then_the_background_check_confirms(
    executors: Executors,
) -> None:
    class Slow(FakeConfirmer):
        async def confirm(self, request: Any) -> bool | None:
            await asyncio.sleep(0.3)
            return await super().confirm(request)

    r = await run(
        executors, escalating(), frames_with_red([(2000, 6000)], 12), mode=RunMode.LIVE,
        interval_s=0.05, confirmer=Slow(default=True), config=LIVE,
    )  # fmt: skip
    shown = [(b.t_ms, e) for b in r.beats for e in b.events]
    pending = [(t, e) for t, e in shown if e.pending]
    assert (pending[0][0], pending[0][1].to, pending[0][1].t_ms) == (2000, "on", 2000)  # the same beat
    settled = [e for _, e in shown if not e.pending]
    assert settled[0].id == pending[0][1].id
    assert settled[0].confirmed is True
    assert [(e.to_state, e.confirmed) for e in r.events][:1] == [("on", True)]
    alerts = await alerts_for(r, Alert(on="yes", cooldown_s=60.0))
    assert [(a.to_state, a.start_ms, a.confirmed) for a in alerts] == [("yes", 2000, True)]


async def test_live_a_rejected_one_reading_change_is_rolled_back_and_never_alerts(
    executors: Executors,
) -> None:
    class Slow(FakeConfirmer):
        async def confirm(self, request: Any) -> bool | None:
            await asyncio.sleep(0.3)
            return await super().confirm(request)

    r = await run(
        executors, escalating(), frames_with_red([(2000, 12_000)], 14), mode=RunMode.LIVE,
        interval_s=0.05, confirmer=Slow([False], default=True), config=LIVE,
    )  # fmt: skip
    rejected = [e for e in r.events if e.confirmed is False]
    assert [(e.to_state, e.start_ms) for e in rejected] == [("on", 2000)]
    verdict_beat = next(b.t_ms for b in r.beats if any(e.confirmed is False for e in b.events))
    assert state_at(r, verdict_beat) in ("off", "unknown")  # rolled back when the verdict came
    standing = [e for e in r.events if e.confirmed is not False]
    assert (standing[0].to_state, standing[0].confirmed) == ("on", True)  # asked again after the hold
    alerts = await alerts_for(r, Alert(on="yes", cooldown_s=60.0))
    assert [a.start_ms for a in alerts] == [standing[0].start_ms]  # the rejected change never reached it
    assert all(m.event.confirmed is not False for m in r.bus_events)


async def test_incidents_are_grouped_by_the_cooldown_and_an_alert_can_fire_on_one_reading(
    executors: Executors,
) -> None:
    spans = [(2000, 4000), (10_000, 12_000), (18_000, 20_000)]
    frames = frames_with_red(spans, 22)
    r = await run(executors, bool_spec(), frames, config=EVERY_BEAT)
    assert [c for c in changes(r.events) if c[1] == "on"] == [
        ("unknown", "on", 2000),
        ("off", "on", 10_000),
        ("off", "on", 18_000),
    ]
    one = await alerts_for(r, Alert(on="yes", min_duration_s=0.0, cooldown_s=60.0))
    assert [a.start_ms for a in one] == [2000]  # three comings and goings, one incident
    r2 = await run(executors, bool_spec(), frames, config=EVERY_BEAT)
    every = await alerts_for(r2, Alert(on="yes", min_duration_s=0.0, cooldown_s=0.0))
    assert [a.start_ms for a in every] == [2000, 10_000, 18_000]


async def test_the_min_duration_is_the_real_length_not_the_exit_lag(executors: Executors) -> None:
    # A 0.4 s appearance: the state is on for 4.9 s (the exit is a duration), but the incident
    # is dated by the readings, so a 3 s minimum still filters it out.
    frames = frames_with_red([(2000, 2400), (9000, 14_000)], 20)
    r = await run(executors, bool_spec(), frames, config=EVERY_BEAT)
    assert changes(r.events)[:3] == [("unknown", "on", 2000), ("on", "off", 2400), ("off", "on", 9000)]
    long_only = await alerts_for(r, Alert(on="yes", min_duration_s=3.0, cooldown_s=0.0))
    assert [a.start_ms for a in long_only] == [9000]
    r2 = await run(executors, bool_spec(), frames, config=EVERY_BEAT)
    both = await alerts_for(r2, Alert(on="yes", min_duration_s=0.3, cooldown_s=0.0))
    assert [a.start_ms for a in both] == [2000, 9000]


# --- latch and carried answers ----------------------------------------------------------------------


async def test_a_latched_ask_needs_two_confident_readings_and_then_stays(executors: Executors) -> None:
    def script(i: int, red: bool) -> tuple[float, float]:
        return (0.9, 0.05) if i in (10, 40, 41) else (0.05, 0.9)  # one stray yes, later two in a row

    spec = bool_spec(HysteresisAggregate(latch=True), latch=LatchRule(on="yes"))
    r = await run(executors, spec, frames_with_red([], 20), script=script, config=EVERY_BEAT)
    assert changes(r.events) == [("off", "on", 8000)]  # the stray yes at 2.0 s did nothing
    assert {d.state for d in r.decisions if d.t_media_ms >= 8200} == {"on"}  # no exit, no stale display


async def test_carried_answers_do_not_feed_the_streaks(executors: Executors) -> None:
    # A static red scene, the state on, one wrong "no": the ask is unsettled, so it is asked
    # again at the next beat (not carried), the yes resets the exit run, and nothing leaves on.
    def script(i: int, red: bool) -> tuple[float, float]:
        return (0.05, 0.9) if i == 6 else truthful(i, red)

    r = await run(executors, bool_spec(), frames_with_red([(0, 30_000)], 30), script=script)
    assert r.runtime.stats.carried > 0
    assert changes(r.events) == [("unknown", "on", 0)]
    wrong = next(d for d in r.decisions if d.answer == "no")
    after = next(d for d in r.decisions if d.t_media_ms > wrong.t_media_ms)
    assert not after.carried  # asked again, not carried


async def test_an_exit_in_progress_is_never_carried(executors: Executors) -> None:
    # After the red leaves, the first no makes the ask unsettled: every beat until the state
    # is off is a fresh reading, so the duration counts readings, not one reading repeated.
    r = await run(executors, bool_spec(), frames_with_red([(0, 2000)], 12))
    inside = [d for d in r.decisions if 2000 <= d.t_media_ms <= 6400]
    assert inside
    assert not any(d.carried for d in inside)
    assert state_at(r, 6400) == "on"
    assert state_at(r, 7000) == "off"
