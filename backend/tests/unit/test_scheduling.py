import asyncio
import itertools
import math
from fractions import Fraction

import pytest

from openspan03.clock import FakeClock
from openspan03.domain.scheduling import (
    BEAT_MS,
    MAX_RATE_HZ,
    MIN_RATE_HZ,
    STREAM_FPS,
    AskSchedule,
    BeatPlan,
    Cadence,
    LatestWinsQueue,
    LimitInputs,
    RateMeter,
    beat_of,
    limiting_factor,
    plan_beat,
)


def test_beat_constants() -> None:
    assert BEAT_MS == 200
    assert STREAM_FPS == 5
    assert (Fraction(1, 5), Fraction(5)) == (MIN_RATE_HZ, MAX_RATE_HZ)


def test_beat_of_media_time() -> None:
    assert [beat_of(t) for t in (0, 199, 200, 399, 400, 1000)] == [0, 0, 1, 1, 2, 5]
    with pytest.raises(ValueError, match="negative"):
        beat_of(-1)


def test_two_hz_on_five_fps_is_due_on_the_right_beats() -> None:
    cadence = Cadence(2.0)
    due = [b for b in range(10) if cadence.due(b)]
    # floor(b * 2 / 5) increases at b = 0, 3, 5, 8: gaps of 3 and 2 beats, 2 per second.
    assert due == [0, 3, 5, 8]


@pytest.mark.parametrize(("rate", "expected"), [(5.0, list(range(10))), (1.0, [0, 5]), (0.2, [0])])
def test_divisible_rates(rate: float, expected: list[int]) -> None:
    assert [b for b in range(10) if Cadence(rate).due(b)] == expected


@pytest.mark.parametrize("rate", [0.2, 0.3, 0.7, 1.0, 1.5, 2.0, 2.5, 3.0, 4.0, 4.7, 5.0])
def test_no_drift_over_ten_minutes(rate: float) -> None:
    cadence = Cadence(rate)
    beats = 10 * 60 * STREAM_FPS
    due = [b for b in range(beats) if cadence.due(b)]
    exact = Fraction(rate).limit_denominator(1000) * 600
    # The number of evaluations is the exact count, rounded up (beat 0 always counts).
    assert len(due) == -(-exact // 1)
    # Gaps are the floor or the ceiling of the ideal period, never anything else.
    period = Fraction(STREAM_FPS) / cadence.rate
    gaps = {b - a for a, b in itertools.pairwise(due)}
    assert gaps <= {math.floor(period), math.ceil(period)}


@pytest.mark.parametrize("rate", [0.1, 5.1, 0.0, -1.0, float("nan")])
def test_rate_out_of_range(rate: float) -> None:
    with pytest.raises(ValueError, match="rate"):
        Cadence(rate)


def test_cadence_counts_from_its_start_beat() -> None:
    cadence = Cadence(1.0, start_beat=7)
    assert [b for b in range(20) if cadence.due(b)] == [7, 12, 17]


def test_ask_schedule_due_asks() -> None:
    schedule = AskSchedule()
    schedule.set("fast", 5.0)
    schedule.set("half", 2.0)
    schedule.set("slow", 1.0)
    assert schedule.due(0) == ["fast", "half", "slow"]
    assert schedule.due(1) == ["fast"]
    assert schedule.due(3) == ["fast", "half"]
    assert schedule.due(5) == ["fast", "half", "slow"]
    schedule.remove("fast")
    schedule.remove("unknown")
    assert schedule.due(1) == []
    assert schedule.ask_ids() == ["half", "slow"]
    # Re-setting a cadence restarts it at the given beat.
    schedule.set("slow", 1.0, start_beat=6)
    assert "slow" not in schedule.due(10)
    assert "slow" in schedule.due(11)
    assert schedule.demand_hz() == Fraction(3)


def test_nothing_due_carries() -> None:
    plan = plan_beat(beat=1, due=[], changed=True, last_eval_ms={}, now_ms=200, max_carry_s=5.0)
    assert plan == BeatPlan(beat=1, evaluate=(), carry=())


def test_changed_frame_evaluates_every_due_ask() -> None:
    plan = plan_beat(
        beat=3, due=["a", "b"], changed=True, last_eval_ms={"a": 400, "b": 400}, now_ms=600, max_carry_s=5.0
    )
    assert plan.evaluate == ("a", "b")
    assert plan.carry == ()


def test_unchanged_frame_with_fresh_answers_carries() -> None:
    plan = plan_beat(
        beat=3, due=["a", "b"], changed=False, last_eval_ms={"a": 0, "b": 200}, now_ms=600, max_carry_s=5.0
    )
    assert plan.evaluate == ()
    assert plan.carry == ("a", "b")


def test_unchanged_frame_with_one_stale_answer_evaluates_all_due() -> None:
    # The image is paid once per beat, so one stale answer refreshes every due ask.
    plan = plan_beat(
        beat=30, due=["a", "b"], changed=False, last_eval_ms={"a": 5800, "b": 0}, now_ms=6000, max_carry_s=5.0
    )
    assert plan.evaluate == ("a", "b")
    plan = plan_beat(
        beat=30, due=["a", "b"], changed=False, last_eval_ms={"a": 5800}, now_ms=6000, max_carry_s=5.0
    )
    assert plan.evaluate == ("a", "b"), "an ask never answered is always evaluated"


def test_age_exactly_max_carry_is_stale() -> None:
    plan = plan_beat(beat=25, due=["a"], changed=False, last_eval_ms={"a": 0}, now_ms=5000, max_carry_s=5.0)
    assert plan.evaluate == ("a",)
    plan = plan_beat(beat=24, due=["a"], changed=False, last_eval_ms={"a": 0}, now_ms=4999, max_carry_s=5.0)
    assert plan.carry == ("a",)


async def test_live_queue_keeps_latest_and_counts_drops() -> None:
    queue: LatestWinsQueue[int] = LatestWinsQueue(live=True)
    for beat in range(5):
        await queue.put(beat)
    assert queue.dropped == 4
    assert len(queue) == 1
    assert await queue.get() == 4
    assert len(queue) == 0


async def test_batch_queue_never_drops_and_applies_backpressure() -> None:
    queue: LatestWinsQueue[int] = LatestWinsQueue(live=False, maxsize=2)
    await queue.put(0)
    await queue.put(1)
    blocked = asyncio.ensure_future(queue.put(2))
    await asyncio.sleep(0)
    assert not blocked.done()
    assert await queue.get() == 0
    await asyncio.wait_for(blocked, 1.0)
    assert [await queue.get(), await queue.get()] == [1, 2]
    assert queue.dropped == 0


async def test_get_waits_for_put() -> None:
    queue: LatestWinsQueue[str] = LatestWinsQueue(live=True)
    waiter = asyncio.ensure_future(queue.get())
    await asyncio.sleep(0)
    assert not waiter.done()
    await queue.put("beat")
    assert await asyncio.wait_for(waiter, 1.0) == "beat"


def test_queue_rejects_bad_size() -> None:
    with pytest.raises(ValueError, match="maxsize"):
        LatestWinsQueue[int](live=False, maxsize=0)


def test_rate_meter_sliding_window() -> None:
    clock = FakeClock()
    meter = RateMeter(clock, window_s=10.0)
    assert meter.rate() == 0.0
    for _ in range(20):  # 4 answers per beat for 5 beats = 20 answers in 1 s
        meter.record(1)
        clock.advance(0.05)
    # Less than a window has passed: rate over the elapsed time, not the full window.
    assert meter.rate() == pytest.approx(20.0, rel=1e-6)
    clock.advance(9.0)
    assert meter.rate() == pytest.approx(2.0, rel=1e-6)
    clock.advance(10.0)
    assert meter.rate() == 0.0


def test_rate_meter_steady_state() -> None:
    clock = FakeClock()
    meter = RateMeter(clock, window_s=5.0)
    for _ in range(600):  # 2 answers every 200 ms for 2 minutes
        meter.record(2)
        clock.advance(0.2)
    assert meter.rate() == pytest.approx(10.0, rel=0.05)
    with pytest.raises(ValueError, match="window"):
        RateMeter(clock, window_s=0)
    with pytest.raises(ValueError, match="count"):
        meter.record(-1)


# --- what limits a stream's reading rate ---------------------------------------------------------


def _limit(**kw: float | bool) -> LimitInputs:
    base: dict[str, float | bool] = {
        "live": True, "age_s": 30.0, "demand_hz": 1.5, "max_cadence_hz": 1.0, "source_hz": 5.0,
        "answers_hz": 1.5, "carried_hz": 0.0, "miss_hz": 0.0,
    }  # fmt: skip
    return LimitInputs(**{**base, **kw})  # type: ignore[arg-type]


def test_limit_cadence_when_the_stream_gets_what_its_asks_want() -> None:
    assert limiting_factor(_limit()) == "cadence"


def test_limit_the_deployed_case_is_the_scene_not_the_model() -> None:
    # Two asks at 1 and 0.5 Hz on a still picture: readings carried, 0.85 fresh answers a second.
    got = limiting_factor(_limit(answers_hz=0.85, carried_hz=0.6))
    assert got == "scene"


def test_limit_source_when_frames_come_slower_than_the_fastest_ask_needs() -> None:
    assert limiting_factor(_limit(source_hz=0.4, answers_hz=0.4)) == "source"
    assert (
        limiting_factor(_limit(demand_hz=1.0, source_hz=0.9, answers_hz=0.9)) == "cadence"
    )  # 1 Hz ask on ~1 fps: fine


def test_limit_model_only_when_beats_were_lost() -> None:
    assert limiting_factor(_limit(answers_hz=0.8, miss_hz=0.3)) == "model"
    assert limiting_factor(_limit(source_hz=0.2, miss_hz=0.1)) == "model"  # a loss outranks the rest


def test_an_idle_model_is_never_the_limit() -> None:
    # Beats were lost, but the stream's requests were out only a fifth of the time: not the model.
    idle = _limit(answers_hz=0.8, carried_hz=0.6, miss_hz=0.3, busy_share=0.2)
    assert limiting_factor(idle) == "scene"
    assert limiting_factor(_limit(miss_hz=0.3, busy_share=0.2)) == "cadence"
    assert limiting_factor(_limit(answers_hz=0.8, miss_hz=0.3, busy_share=0.5)) == "model"
    assert limiting_factor(_limit(answers_hz=0.8, miss_hz=0.3, busy_share=0.49)) != "model"


def test_limit_none_when_not_judgeable() -> None:
    assert limiting_factor(_limit(live=False, miss_hz=1.0)) == "none"
    assert limiting_factor(_limit(age_s=2.0, miss_hz=1.0)) == "none"
    assert limiting_factor(_limit(answers_hz=0.2)) == "none"  # short, nothing carried, nothing lost


def test_limit_low_rates_tolerate_one_reading_of_jitter() -> None:
    assert (
        limiting_factor(_limit(demand_hz=0.2, max_cadence_hz=0.2, source_hz=5.0, answers_hz=0.1)) == "cadence"
    )
