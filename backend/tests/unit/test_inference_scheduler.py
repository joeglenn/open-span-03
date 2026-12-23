"""InferenceScheduler: fairness, live before batch, stale beats, deadlines, per-endpoint slots."""

import asyncio

import pytest
from prometheus_client import CollectorRegistry

from openspan03.clock import FakeClock, SystemClock
from openspan03.errors import InferenceTimeout, InferenceUnavailable
from openspan03.metrics import Metrics
from openspan03.services.inference_scheduler import BeatSuperseded, InferenceScheduler


class Gate:
    """A job body that waits until released, recording the order jobs start in."""

    def __init__(self) -> None:
        self.started: list[str] = []
        self.release = asyncio.Event()

    def job(self, name: str, result: object = None):
        async def run() -> object:
            self.started.append(name)
            await self.release.wait()
            return result if result is not None else name

        return run


def recorder(log: list[str], name: str):
    async def run() -> str:
        log.append(name)
        await asyncio.sleep(0)
        return name

    return run


def value(v: int):
    async def run() -> int:
        return v

    return run


async def settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


async def test_two_streams_get_equal_turns() -> None:
    sched = InferenceScheduler(FakeClock(), concurrency={"fast": 1})
    gate = Gate()
    blocker = asyncio.ensure_future(sched.submit(gate.job("block"), stream="x", endpoint="fast", live=False))
    await settle()
    log: list[str] = []
    jobs = [
        asyncio.ensure_future(sched.submit(recorder(log, f"{s}{i}"), stream=s, endpoint="fast", live=False))
        for s in ("a", "b")
        for i in range(4)
    ]  # all of a queued before any of b
    await settle()
    gate.release.set()
    await asyncio.gather(blocker, *jobs)
    assert log == ["a0", "b0", "a1", "b1", "a2", "b2", "a3", "b3"]


async def test_live_runs_before_batch() -> None:
    sched = InferenceScheduler(FakeClock(), concurrency={"fast": 1})
    gate = Gate()
    blocker = asyncio.ensure_future(sched.submit(gate.job("block"), stream="x", endpoint="fast"))
    await settle()
    log: list[str] = []
    batch = [
        asyncio.ensure_future(
            sched.submit(recorder(log, f"file{i}"), stream="file", endpoint="fast", live=False)
        )
        for i in range(2)
    ]
    live = asyncio.ensure_future(sched.submit(recorder(log, "cam"), stream="cam", endpoint="fast", beat=7))
    await settle()
    gate.release.set()
    await asyncio.gather(blocker, live, *batch)
    assert log == ["cam", "file0", "file1"]


async def test_stale_beats_are_cancelled() -> None:
    metrics = Metrics(CollectorRegistry())
    sched = InferenceScheduler(FakeClock(), concurrency={"fast": 1}, metrics=metrics)
    gate = Gate()
    blocker = asyncio.ensure_future(sched.submit(gate.job("block"), stream="cam", endpoint="fast", beat=1))
    await settle()
    log: list[str] = []
    old = asyncio.ensure_future(sched.submit(recorder(log, "beat2"), stream="cam", endpoint="fast", beat=2))
    other = asyncio.ensure_future(
        sched.submit(recorder(log, "door2"), stream="door", endpoint="fast", beat=2)
    )
    await settle()
    new = asyncio.ensure_future(sched.submit(recorder(log, "beat3"), stream="cam", endpoint="fast", beat=3))
    with pytest.raises(BeatSuperseded):
        await old
    gate.release.set()
    assert await blocker == "block"  # a beat already running is not interrupted
    assert await new == "beat3"
    assert await other == "door2"  # other streams are not touched
    assert log == ["door2", "beat3"]
    assert sched.dropped["cam"] == 1
    assert metrics.registry.get_sample_value("openspan03_dropped_beats_total", {"stream": "cam"}) == 1


async def test_batch_jobs_are_never_dropped() -> None:
    sched = InferenceScheduler(FakeClock(), concurrency={"fast": 1})
    gate = Gate()
    blocker = asyncio.ensure_future(sched.submit(gate.job("block"), stream="f", endpoint="fast", live=False))
    await settle()
    log: list[str] = []
    jobs = [
        asyncio.ensure_future(
            sched.submit(recorder(log, str(b)), stream="f", endpoint="fast", live=False, beat=b)
        )
        for b in range(3)
    ]
    await settle()
    gate.release.set()
    await asyncio.gather(blocker, *jobs)
    assert log == ["0", "1", "2"]


async def test_deadline_passed_while_queued_skips_the_job() -> None:
    clock = FakeClock()
    sched = InferenceScheduler(clock, concurrency={"fast": 1})
    gate = Gate()
    blocker = asyncio.ensure_future(sched.submit(gate.job("block"), stream="x", endpoint="fast"))
    await settle()
    log: list[str] = []
    late = asyncio.ensure_future(
        sched.submit(recorder(log, "late"), stream="cam", endpoint="fast", deadline_s=0.5)
    )
    await settle()
    clock.advance(0.6)
    gate.release.set()
    with pytest.raises(InferenceTimeout, match="deadline"):
        await late
    await blocker
    assert log == []


async def test_deadline_bounds_a_running_job() -> None:
    sched = InferenceScheduler(FakeClock(), concurrency={"fast": 1})

    async def slow() -> str:
        await asyncio.sleep(5)
        return "too late"

    with pytest.raises(InferenceTimeout, match="deadline"):
        await sched.submit(slow, stream="cam", endpoint="fast", deadline_s=0.05)
    assert (
        await sched.submit(lambda: asyncio.sleep(0, "ok"), stream="cam", endpoint="fast") == "ok"
    )  # slot freed


async def test_a_slow_endpoint_does_not_starve_the_other_streams() -> None:
    sched = InferenceScheduler(FakeClock(), concurrency={"fast": 1, "deep": 1})
    gate = Gate()
    stuck = [
        asyncio.ensure_future(sched.submit(gate.job(f"deep{i}"), stream="a", endpoint="deep", live=False))
        for i in range(3)
    ]
    await settle()
    results = [await sched.submit(value(i), stream="b", endpoint="fast") for i in range(5)]
    assert results == [0, 1, 2, 3, 4]
    assert gate.started == ["deep0"]
    assert sched.pending("deep") == 2
    gate.release.set()
    await asyncio.gather(*stuck)
    assert sched.pending() == 0


async def test_concurrency_matches_the_endpoint_slots() -> None:
    sched = InferenceScheduler(FakeClock(), concurrency={"fast": 2})
    gate = Gate()
    jobs = [
        asyncio.ensure_future(sched.submit(gate.job(f"j{i}"), stream=f"s{i}", endpoint="fast", live=False))
        for i in range(4)
    ]
    await settle()
    assert len(gate.started) == 2
    assert sched.running("fast") == 2
    sched.set_concurrency("fast", 3)
    await settle()
    assert len(gate.started) == 3
    gate.release.set()
    await asyncio.gather(*jobs)
    with pytest.raises(ValueError, match="concurrency"):
        sched.set_concurrency("fast", 0)


async def test_unknown_endpoints_get_one_slot() -> None:
    sched = InferenceScheduler(FakeClock())
    gate = Gate()
    jobs = [
        asyncio.ensure_future(sched.submit(gate.job(str(i)), stream="s", endpoint="embed", live=False))
        for i in range(2)
    ]
    await settle()
    assert gate.started == ["0"]
    gate.release.set()
    await asyncio.gather(*jobs)


async def test_errors_reach_the_caller_and_free_the_slot() -> None:
    sched = InferenceScheduler(FakeClock(), concurrency={"fast": 1})

    async def fail() -> None:
        raise InferenceUnavailable("down")

    with pytest.raises(InferenceUnavailable):
        await sched.submit(fail, stream="cam", endpoint="fast")
    assert await sched.submit(lambda: asyncio.sleep(0, 1), stream="cam", endpoint="fast") == 1


async def test_cancelled_callers_free_their_place() -> None:
    sched = InferenceScheduler(FakeClock(), concurrency={"fast": 1})
    gate = Gate()
    running = asyncio.ensure_future(sched.submit(gate.job("run"), stream="a", endpoint="fast"))
    queued = asyncio.ensure_future(sched.submit(gate.job("queued"), stream="b", endpoint="fast"))
    await settle()
    queued.cancel()
    running.cancel()
    await settle()
    assert sched.running("fast") == 0
    assert sched.pending() == 0
    assert gate.started == ["run"]
    assert await sched.submit(lambda: asyncio.sleep(0, "next"), stream="c", endpoint="fast") == "next"


async def test_capacity_is_measured_in_answers_per_second() -> None:
    clock = FakeClock()
    sched = InferenceScheduler(clock, concurrency={"fast": 1}, window_s=10.0)
    assert sched.capacity() == {}

    async def decide() -> None:
        clock.advance(0.5)  # each request takes half a second

    for _ in range(4):
        await sched.submit(decide, stream="cam", endpoint="fast", answers=3)
    assert sched.capacity()["fast"] == pytest.approx(12 / 2.0)


async def test_queue_depth_is_exported() -> None:
    metrics = Metrics(CollectorRegistry())
    sched = InferenceScheduler(FakeClock(), concurrency={"fast": 1}, metrics=metrics)
    gate = Gate()
    jobs = [
        asyncio.ensure_future(sched.submit(gate.job(str(i)), stream=str(i), endpoint="fast"))
        for i in range(3)
    ]
    await settle()
    assert metrics.registry.get_sample_value("openspan03_queue_depth", {"queue": "inference:fast"}) == 2
    gate.release.set()
    await asyncio.gather(*jobs)
    assert metrics.registry.get_sample_value("openspan03_queue_depth", {"queue": "inference:fast"}) == 0


async def test_close_fails_queued_and_running_jobs() -> None:
    sched = InferenceScheduler(FakeClock(), concurrency={"fast": 1})
    gate = Gate()
    jobs = [
        asyncio.ensure_future(sched.submit(gate.job(str(i)), stream=str(i), endpoint="fast"))
        for i in range(2)
    ]
    await settle()
    await sched.aclose()
    for job in jobs:
        with pytest.raises(InferenceUnavailable, match="closed"):
            await job
    with pytest.raises(InferenceUnavailable, match="closed"):
        await sched.submit(gate.job("x"), stream="x", endpoint="fast")


def test_validation() -> None:
    with pytest.raises(ValueError, match="concurrency"):
        InferenceScheduler(FakeClock(), concurrency={"fast": 0})


# --- review 2, finding 2: background work beside busy cameras ----------------------------


def busy_job(clock: FakeClock, log: list[str], name: str, seconds: float = 0.05):
    async def run() -> str:
        log.append(name)
        await clock.sleep(seconds)  # model time passes on the fake clock
        return name

    return run


async def keep_busy(
    sched: InferenceScheduler, clock: FakeClock, stream: str, stop: asyncio.Event, log: list[str]
) -> None:
    """A camera: its next call goes in as soon as the last one is answered."""
    while not stop.is_set():
        await sched.submit(busy_job(clock, log, stream), stream=stream, endpoint="fast")


@pytest.mark.parametrize("cameras", [2, 6])
async def test_background_work_runs_beside_busy_cameras(cameras: int) -> None:
    clock = FakeClock()
    sched = InferenceScheduler(clock, concurrency={"fast": 1})
    stop = asyncio.Event()
    log: list[str] = []
    cams = [asyncio.ensure_future(keep_busy(sched, clock, f"cam{i}", stop, log)) for i in range(cameras)]
    await settle()
    batch = [
        asyncio.ensure_future(
            sched.submit(
                busy_job(clock, log, "batch"), stream="background", endpoint="fast", live=False, deadline_s=60
            )
        )
        for _ in range(5)
    ]
    for _ in range(4000):  # the cameras go on; the background checks must get through
        if all(b.done() for b in batch):
            break
        await asyncio.sleep(0)
    stop.set()
    await asyncio.gather(*cams)
    assert all(b.done() and b.exception() is None for b in batch), (
        f"batch still queued: {log.count('batch')} ran"
    )
    assert clock.monotonic() < 5.0  # a few seconds of camera time, not a minute


async def test_live_keeps_its_stated_share_while_background_work_is_saturated() -> None:
    clock = FakeClock()
    sched = InferenceScheduler(clock, concurrency={"fast": 1})
    stop = asyncio.Event()
    log: list[str] = []
    cams = [asyncio.ensure_future(keep_busy(sched, clock, f"cam{i}", stop, log)) for i in range(2)]
    await settle()
    batch = [
        asyncio.ensure_future(
            sched.submit(busy_job(clock, log, "batch"), stream="file", endpoint="fast", live=False)
        )
        for _ in range(200)  # far more than can finish
    ]
    while len(log) < 300:
        await asyncio.sleep(0)
    stop.set()
    await asyncio.gather(*cams)
    served = log[:300]
    live = len([x for x in served if x != "batch"])
    background = served.count("batch")
    assert background >= 300 // 6  # a guaranteed minimum share (one turn in five by default)
    assert live >= 300 * 4 // 5 - 4  # and live keeps at least four turns in five
    for task in batch:
        task.cancel()
    await asyncio.gather(*batch, return_exceptions=True)


async def test_a_queued_background_call_times_out_on_time_whatever_its_place() -> None:
    """Cameras hold every slot: the deadline of a waiting call still fires when time has
    passed and anything happens at the scheduler (a new call, a finished call)."""
    clock = FakeClock()
    sched = InferenceScheduler(clock, concurrency={"fast": 1})
    gate = Gate()
    blocker = asyncio.ensure_future(sched.submit(gate.job("block"), stream="cam", endpoint="fast"))
    await settle()
    waiting = asyncio.ensure_future(
        sched.submit(value(1), stream="background", endpoint="fast", live=False, deadline_s=1.0)
    )
    await settle()
    clock.advance(1.5)
    other = asyncio.ensure_future(sched.submit(value(2), stream="cam2", endpoint="fast"))
    await settle()
    with pytest.raises(InferenceTimeout, match="deadline"):
        await asyncio.wait_for(waiting, 1)
    assert sched.pending("fast") == 1  # only the live call is still queued
    gate.release.set()
    await asyncio.gather(blocker, other)


async def test_a_queued_call_times_out_by_itself_with_nothing_else_happening() -> None:
    sched = InferenceScheduler(SystemClock(), concurrency={"fast": 1})
    gate = Gate()
    blocker = asyncio.ensure_future(sched.submit(gate.job("block"), stream="cam", endpoint="fast"))
    await settle()
    waiting = asyncio.ensure_future(
        sched.submit(value(1), stream="background", endpoint="fast", live=False, deadline_s=0.2)
    )
    with pytest.raises(InferenceTimeout, match="deadline"):
        await asyncio.wait_for(waiting, 2)  # the timer, not a pump, expired it
    assert sched.pending("fast") == 0
    gate.release.set()
    await blocker
    await sched.aclose()


async def test_the_background_share_is_a_setting() -> None:
    clock = FakeClock()
    sched = InferenceScheduler(clock, concurrency={"fast": 1}, batch_every=1)
    stop = asyncio.Event()
    log: list[str] = []
    cams = [asyncio.ensure_future(keep_busy(sched, clock, f"cam{i}", stop, log)) for i in range(2)]
    await settle()
    batch = [
        asyncio.ensure_future(
            sched.submit(busy_job(clock, log, "batch"), stream="f", endpoint="fast", live=False)
        )
        for _ in range(100)
    ]
    while len(log) < 100:
        await asyncio.sleep(0)
    stop.set()
    await asyncio.gather(*cams)
    assert 40 <= log[:100].count("batch") <= 60  # one turn in two
    for task in batch:
        task.cancel()
    await asyncio.gather(*batch, return_exceptions=True)
    with pytest.raises(ValueError, match="batch_every"):
        InferenceScheduler(clock, batch_every=0)


# --- how busy an endpoint was, and with what (System status: background model work) ---------------


async def test_usage_is_the_share_of_the_last_minute_a_call_was_running() -> None:
    clock = FakeClock()
    sched = InferenceScheduler(clock, concurrency={"deep": 1})

    async def six_seconds() -> str:
        await clock.sleep(6)
        return "done"

    await sched.submit(six_seconds, stream="s", endpoint="deep", live=False, kind="note")
    await clock.sleep(54)  # a full minute since the scheduler started
    usage = sched.usage("deep")
    assert usage.busy_share == pytest.approx(0.1)
    assert usage.per_min == {"note": pytest.approx(1.0)}


async def test_usage_forgets_what_is_older_than_the_window() -> None:
    clock = FakeClock()
    sched = InferenceScheduler(clock, concurrency={"deep": 1})

    async def two_seconds() -> None:
        await clock.sleep(2)

    for _ in range(3):
        await sched.submit(two_seconds, stream="s", endpoint="deep", live=True, kind="confirmation")
    await clock.sleep(120)
    usage = sched.usage("deep")
    assert (usage.busy_share, usage.per_min) == (0.0, {})


async def test_usage_counts_a_call_that_is_still_running() -> None:
    clock = FakeClock()
    sched = InferenceScheduler(clock, concurrency={"deep": 1})
    gate = Gate()
    task = asyncio.ensure_future(sched.submit(gate.job("long"), stream="s", endpoint="deep", live=False))
    await settle()
    await clock.sleep(30)
    assert sched.usage("deep").busy_share == pytest.approx(1.0)  # running for the whole 30 s so far
    gate.release.set()
    await task


async def test_usage_of_a_two_slot_endpoint_is_the_share_of_its_slots() -> None:
    clock = FakeClock()
    sched = InferenceScheduler(clock, concurrency={"deep": 2})

    async def ten_seconds() -> None:
        await clock.sleep(10)

    await asyncio.gather(
        *(sched.submit(ten_seconds, stream=s, endpoint="deep", live=False) for s in ("a", "b"))
    )
    await clock.sleep(50)
    assert sched.usage("deep").busy_share <= 1.0


async def test_calls_without_a_kind_are_counted_as_live_or_background() -> None:
    clock = FakeClock()
    sched = InferenceScheduler(clock, concurrency={"deep": 1})
    await sched.submit(value(1), stream="s", endpoint="deep", live=True)
    await sched.submit(value(1), stream="s", endpoint="deep", live=False)
    await clock.sleep(60)
    assert sched.usage("deep").per_min == {"live": pytest.approx(1.0), "background": pytest.approx(1.0)}


async def test_usage_of_an_endpoint_never_used_is_zero() -> None:
    sched = InferenceScheduler(FakeClock())
    usage = sched.usage("deep")
    assert (usage.busy_share, usage.per_min) == (0.0, {})


async def test_the_usage_record_keeps_only_the_window_without_a_usage_read() -> None:
    clock = FakeClock()
    sched = InferenceScheduler(clock, concurrency={"fast": 1})

    async def one_second() -> None:
        await clock.sleep(1)

    for _ in range(200):  # 200 s of calls; nobody reads usage("fast")
        await sched.submit(one_second, stream="s", endpoint="fast")
    assert len(sched._ran["fast"]) <= 61
