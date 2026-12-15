"""Cameras that share one model slot: the slot's time must go to answers, not to beats thrown away.

The real install showed three cameras (8 asks) getting 0.6 beats/s in total where one camera
with two asks gets 2. Per-call data from a scratch copy (docs/operations.md, "Cameras sharing the
model") ruled out lost picture reuse (later asks evaluated about 80 tokens, the picture came from
the cache) and found the cause: a live beat was cut off at its 3 s deadline while it ran, after
waiting about 2 s behind the other cameras, so two beats in three were abandoned after the
model had spent its time on them. These tests run the scheduler against a stand-in slot that
charges for the picture on a cache miss (tests/slot_server.py), in virtual time.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace
from functools import partial
from typing import Any

import pytest

from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.domain.models import RunMode
from openspan03.errors import InferenceTimeout
from openspan03.ports.inference import DecisionRequest, DecisionResult
from openspan03.services.executors import Executors
from openspan03.services.inference_scheduler import InferenceScheduler
from openspan03.services.stream_runtime import StreamRuntime
from tests.runtime_support import (
    FAST_CONFIG,
    ListSource,
    TruthBackend,
    make_deps,
    new_run,
    runtime_asks,
    scene_frames,
    stream_and_asks,
)
from tests.slot_server import LoopClock, Served, SlotServer, run_virtual

DEADLINE_S = 3.0
RUN_LIMIT_S = 6.0


def _deep_busy(t: float) -> bool:
    """The deep model answered during about a third of the time in the scratch run (escalations, notes)."""
    return t % 8.0 < 2.8


CAMERAS = (("calgary", 2), ("shibuya", 3), ("abbey", 3))  # asks per camera on the real install


@dataclass
class Camera:
    name: str
    asks: int
    beats_ok: int = 0
    beats_missed: int = 0
    answers: int = 0
    ages: list[float] = field(default_factory=list)


async def _watch(
    cam: Camera,
    sched: InferenceScheduler,
    server: SlotServer,
    clock: LoopClock,
    until: float,
    *,
    bounded: bool,
) -> None:
    """One camera: a beat in flight at a time, the newest frame each time (StreamRuntime's loop)."""
    beat = 0
    while clock.monotonic() < until:
        beat += 1
        submitted = clock.monotonic()
        extra: dict[str, Any] = {"run_limit_s": RUN_LIMIT_S} if bounded else {}
        try:
            await sched.submit(
                partial(server.decide, cam.name, beat, cam.asks),
                stream=cam.name,
                endpoint="fast",
                live=True,
                beat=beat,
                deadline_s=DEADLINE_S,
                answers=cam.asks,
                **extra,
            )
        except InferenceTimeout:
            cam.beats_missed += 1
            await asyncio.sleep(0.2)  # the next frame of a 5 fps camera
            continue
        cam.beats_ok += 1
        cam.answers += cam.asks
        cam.ages.append(clock.monotonic() - submitted)


def _three_cameras(seconds: float, *, bounded: bool) -> tuple[list[Camera], SlotServer]:
    async def scenario(clock: LoopClock) -> tuple[list[Camera], SlotServer]:
        sched = InferenceScheduler(clock, concurrency={"fast": 1})
        server = SlotServer(clock, deep_busy=_deep_busy)
        cams = [Camera(n, k) for n, k in CAMERAS]
        until = clock.monotonic() + seconds
        await asyncio.gather(*(_watch(c, sched, server, clock, until, bounded=bounded) for c in cams))
        await sched.aclose()
        return cams, server

    return run_virtual(scenario)


def _wasted(server: SlotServer) -> float:
    return sum(r.ended - r.started for r in server.served if r.abandoned)


def test_the_stand_in_charges_for_the_picture_only_on_a_miss() -> None:
    async def scenario(clock: LoopClock) -> list[Served]:
        server = SlotServer(clock)
        rows = await server.decide("a", 1, 3)
        rows += await server.decide("b", 1, 1)  # another camera's picture replaces the cached one
        rows += await server.decide("a", 2, 1)  # a new beat is a new picture
        return rows

    rows = run_virtual(scenario)
    assert [(r.prompt_n > 100) for r in rows] == [True, False, False, True, True]
    assert [round(r.ended - r.started, 2) for r in rows] == [0.56, 0.17, 0.17, 0.56, 0.56]


def test_an_abandoned_request_still_occupies_the_stand_in_slot() -> None:
    async def scenario(clock: LoopClock) -> tuple[float, bool]:
        server = SlotServer(clock)
        task = asyncio.ensure_future(server.decide("a", 1, 3))
        await asyncio.sleep(0.1)
        task.cancel()
        await asyncio.sleep(0)
        t0 = clock.monotonic()
        await server.decide("b", 1, 1)  # waits for the abandoned ask to end
        return clock.monotonic() - t0, server.served[0].abandoned

    waited, abandoned = run_virtual(scenario)
    assert waited == pytest.approx((0.56 - 0.1) + 0.56, abs=0.01)
    assert abandoned


def test_a_beat_that_is_running_is_not_cut_off_by_the_queue_deadline() -> None:
    """The deadline is how long a beat may wait for the slot; once it has the slot it is allowed to
    finish (up to the run limit): its work is done either way."""
    cams, server = _three_cameras(180, bounded=True)
    assert _wasted(server) == 0
    assert sum(c.beats_ok for c in cams) >= 150  # 3 min, about 1 beat/s in all
    assert all(c.beats_ok >= 40 for c in cams)  # nobody is starved


def test_before_the_fix_most_of_the_slot_time_went_to_abandoned_beats() -> None:
    """With the deadline also cutting running beats the stand-in loses a sixth of the slot's time to
    beats nobody received and a third of the beats (the real install lost more: its calls also
    waited for the perception service and the deep model, which this stand-in only models as
    slower asks)."""
    cams, server = _three_cameras(180, bounded=False)
    busy = sum(r.ended - r.started for r in server.served)
    assert _wasted(server) > 0.12 * busy
    assert sum(c.beats_missed for c in cams) > 25


def _slow_three_cameras(seconds: float) -> list[Camera]:
    """The scratch run after the first fix: the deep model kept the GPU busy most of the time, so a
    beat took about 1.6 s and a camera waited 3.2 s for its turn behind the other two."""

    async def scenario(clock: LoopClock) -> list[Camera]:
        sched = InferenceScheduler(clock, concurrency={"fast": 1})
        server = SlotServer(clock, picture_s=1.12, reuse_s=0.24)  # wall times of that run
        cams = [Camera(n, k) for n, k in CAMERAS]
        until = clock.monotonic() + seconds
        await asyncio.gather(*(_watch(c, sched, server, clock, until, bounded=True) for c in cams))
        await sched.aclose()
        return cams

    return run_virtual(scenario)


def test_cameras_that_wait_a_full_round_for_their_turn_are_not_skipped() -> None:
    """With three cameras a beat's turn comes after two other beats: the wait grows with the number
    of cameras, so the deadline for the turn does too. With one fixed deadline one camera in three
    kept running out of time just before its turn (16 and 19 missed beats against 1 on the
    scratch run) and was shown as slow while the model was only shared."""
    cams = _slow_three_cameras(180)
    assert sum(c.beats_missed for c in cams) <= 3
    beats = [c.beats_ok for c in cams]
    assert min(beats) >= 0.8 * max(beats)  # nobody is starved


def test_one_camera_alone_keeps_the_plain_deadline() -> None:
    async def scenario(clock: LoopClock) -> bool:
        sched = InferenceScheduler(clock, concurrency={"fast": 1})
        server = SlotServer(clock, picture_s=5.0, reuse_s=5.0)
        blocker = asyncio.ensure_future(  # something else holds the slot: a batch call
            sched.submit(partial(server.decide, "batch", 1, 1), stream="g", endpoint="fast", live=False)
        )
        await asyncio.sleep(0)
        try:
            await sched.submit(
                partial(server.decide, "a", 1, 1),
                stream="a",
                endpoint="fast",
                beat=1,
                deadline_s=DEADLINE_S,
                run_limit_s=RUN_LIMIT_S,
            )
        except InferenceTimeout:
            await blocker
            return True
        return False

    assert run_virtual(scenario)


def test_a_beat_pays_for_its_picture_once_however_many_cameras_share_the_slot() -> None:
    """Interleaving at a finer grain than a beat would show as later asks paying for the picture
    again (prompt tokens evaluated near the size of the picture). One job is one request: its
    asks run back to back."""
    _, server = _three_cameras(60, bounded=True)
    later = [r for r in server.served if r.ask > 0 and not r.abandoned]
    assert later
    assert all(r.prompt_n < 100 and r.cache_n > 400 for r in later)


def test_a_waiting_beat_still_expires_at_its_deadline_and_costs_the_slot_nothing() -> None:
    async def scenario(clock: LoopClock) -> tuple[bool, float]:
        sched = InferenceScheduler(clock, concurrency={"fast": 1})
        server = SlotServer(clock, picture_s=20.0, reuse_s=20.0)
        first = asyncio.ensure_future(
            sched.submit(lambda: server.decide("a", 1, 1), stream="a", endpoint="fast", beat=1)
        )
        await asyncio.sleep(0)
        expired = False
        try:
            await sched.submit(
                lambda: server.decide("b", 1, 1),
                stream="b",
                endpoint="fast",
                beat=1,
                deadline_s=DEADLINE_S,
                run_limit_s=RUN_LIMIT_S,
            )
        except InferenceTimeout:
            expired = True
        await first
        await sched.aclose()
        return expired, sum(r.ended - r.started for r in server.served if r.stream == "b")

    expired, spent = run_virtual(scenario)
    assert expired
    assert spent == 0


def test_a_beat_that_runs_past_the_run_limit_is_cut_off() -> None:
    async def scenario(clock: LoopClock) -> float:
        sched = InferenceScheduler(clock, concurrency={"fast": 1})

        async def hang() -> None:
            await asyncio.sleep(3600)

        t0 = clock.monotonic()
        with pytest.raises(InferenceTimeout, match="while running"):
            await sched.submit(hang, stream="a", endpoint="fast", deadline_s=1.0, run_limit_s=2.5)
        return clock.monotonic() - t0

    assert run_virtual(scenario) == pytest.approx(2.5)


# --- the runtime hands the scheduler the run limit ---------------------------------------------


async def test_a_live_beat_that_gets_its_turn_is_answered_even_when_it_outlasts_the_deadline() -> None:
    """A model that needs 0.5 s per request with a 0.3 s deadline and nobody else on it: the beat is
    not queued behind anyone, so it runs, and its answer counts (before: cut off at 0.3 s, never
    answered)."""

    class Slow(TruthBackend):
        async def decide(self, request: DecisionRequest) -> DecisionResult:
            await asyncio.sleep(0.5)
            return await super().decide(request)

    pools = Executors.create(image_threads=4, io_threads=2)
    try:
        stream, asks = stream_and_asks()
        runtime = StreamRuntime(
            stream_id=stream.id,
            run=new_run(stream, RunMode.LIVE),
            asks=runtime_asks(asks),
            source_factory=lambda start: ListSource(
                scene_frames() * 10, live=True, interval_s=0.05, start_ms=0
            ),
            deps=make_deps(Slow(), executors=pools, bus=InMemoryEventBus()),
            config=replace(FAST_CONFIG, live_deadline_s=0.3, slow_after_misses=100),
        )
        await runtime.start()
        try:
            async with asyncio.timeout(10):
                while runtime.stats.answers == 0:
                    await asyncio.sleep(0.02)
            assert runtime.stats.failed_beats == 0
        finally:
            await runtime.stop()
    finally:
        pools.shutdown()
