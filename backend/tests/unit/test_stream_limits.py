"""What limits a live stream's reading rate, reproduced with a fake clock and fake model.

The deployed case: a camera whose picture hardly changes, two yes/no asks at 1 and 0.5
checks a second. The readings are carried on unchanged frames, so fewer fresh readings come
than the asks want; the old status called that an overload. These tests drive a live
runtime with a source that moves the fake clock, so every rate is exact and repeatable.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import replace
from datetime import datetime, timedelta

import numpy as np
import pytest

from openspan03.clock import FakeClock
from openspan03.domain.asks import AskSpec
from openspan03.domain.models import RunMode
from openspan03.ports.sources import Frame
from openspan03.services.executors import Executors
from openspan03.services.stream_runtime import StreamRuntime, StreamStatus
from tests.runtime_support import (
    FAST_CONFIG,
    RED,
    T0,
    TruthBackend,
    draw,
    jpeg_of,
    make_deps,
    new_run,
    runtime_asks,
    stream_and_asks,
    truth_of,
)


@pytest.fixture
def executors() -> Iterator[Executors]:
    pools = Executors.create(image_threads=4, io_threads=2)
    yield pools
    pools.shutdown()


class ClockedSource:
    """A live source of `n` frames, one every `interval_s` of fake time (media time follows)."""

    live = True

    def __init__(
        self, clock: FakeClock, *, interval_s: float, n: int, still: bool, processed: Callable[[], int]
    ) -> None:
        self._clock, self._interval, self._n, self._still = clock, interval_s, n, still
        self._processed = processed  # lockstep: wait for the beat stage

    async def frames(self) -> AsyncIterator[Frame]:
        rng = np.random.default_rng(3)
        base = draw(0)
        for i in range(self._n):
            while self._processed() < i:
                await asyncio.sleep(0.001)
            self._clock.advance(self._interval)
            t = round((i + 1) * self._interval * 1000)
            img = base if self._still else (base + rng.integers(0, 90, base.shape, dtype=np.uint8))
            yield Frame(
                seq=i,
                t_media_ms=t,
                wall_time=T0 + timedelta(milliseconds=t),
                width=320,
                height=240,
                jpeg=jpeg_of(img),
            )
            await asyncio.sleep(0)

    async def close(self) -> None:
        return None


class ScaledClock:
    """Real time run `scale` times faster: a test lives through seconds of stream time in a
    few hundred milliseconds, and a call that really waits (the fake model) takes stream time."""

    def __init__(self, scale: float) -> None:
        self.scale = scale
        self._t0 = time.monotonic()
        self._start = T0

    def now(self) -> datetime:
        return self._start + timedelta(seconds=self.monotonic())

    def monotonic(self) -> float:
        return (time.monotonic() - self._t0) * self.scale

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(max(0.0, seconds) / self.scale)


class PacedSource:
    """A live source of `n` frames, one every `interval_s` of stream time, like a camera: it
    does not wait for the beat stage. Media time is the stream time of the frame."""

    live = True

    def __init__(
        self,
        clock: ScaledClock,
        *,
        interval_s: float,
        n: int,
        still: bool,
        change_at_s: float | None = None,
    ) -> None:
        self._clock, self._interval, self._n, self._still = clock, interval_s, n, still
        self._change_at = change_at_s  # a still picture turns into another one at this media time

    async def frames(self) -> AsyncIterator[Frame]:
        rng = np.random.default_rng(3)
        base = draw(0)
        for i in range(self._n):
            await self._clock.sleep((i + 1) * self._interval - self._clock.monotonic())  # no drift
            img = base if self._still else (base + rng.integers(0, 90, base.shape, dtype=np.uint8))
            t = round((i + 1) * self._interval * 1000)
            if self._change_at is not None and t >= self._change_at * 1000:
                img = draw(4000)
            yield Frame(
                seq=i,
                t_media_ms=t,
                wall_time=T0 + timedelta(milliseconds=t),
                width=320,
                height=240,
                jpeg=jpeg_of(img),
            )

    async def close(self) -> None:
        return None


def ask(spec: AskSpec, hz: float) -> AskSpec:
    return spec.model_copy(update={"cadence_hz": hz})


async def run_live(
    executors: Executors,
    *,
    interval_s: float,
    n: int,
    still: bool,
    rates: tuple[float, ...],
) -> StreamStatus:
    clock = FakeClock()
    stream, asks = stream_and_asks(tuple(ask(RED, hz) for hz in rates))
    holder: list[StreamRuntime] = []

    def processed() -> int:
        return holder[0].stats.beats + holder[0].stats.failed_beats

    deps = make_deps(TruthBackend(), executors=executors, clock=clock)
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=new_run(stream, RunMode.LIVE),
        asks=runtime_asks(asks),
        source_factory=lambda start: ClockedSource(
            clock, interval_s=interval_s, n=n, still=still, processed=processed
        ),
        deps=deps,
        config=replace(FAST_CONFIG, max_carry_s=2.0),
    )
    holder.append(runtime)
    await runtime.start()
    await asyncio.wait_for(runtime.wait(), 60)
    return runtime.status()


async def test_still_picture_two_asks_is_scene_limited_not_overloaded(executors: Executors) -> None:
    status = await run_live(executors, interval_s=0.2, n=150, still=True, rates=(1.0, 0.5))
    assert status.demand_hz == 1.5
    assert status.answers_hz < 0.85 * status.demand_hz  # fewer fresh readings than asked
    assert status.carried_hz > 0
    assert status.source_hz == pytest.approx(5.0, abs=0.3)
    assert status.limited_by == "scene"


async def test_moving_picture_gets_every_reading_its_cadence_asks_for(executors: Executors) -> None:
    status = await run_live(executors, interval_s=0.2, n=150, still=False, rates=(1.0, 0.5))
    assert status.answers_hz == pytest.approx(1.5, abs=0.25)
    assert status.limited_by == "cadence"


async def test_slow_source_is_source_limited(executors: Executors) -> None:
    status = await run_live(executors, interval_s=2.5, n=20, still=False, rates=(1.0,))
    assert status.source_hz == pytest.approx(0.4, abs=0.1)
    assert status.limited_by == "source"


async def test_a_model_that_cannot_keep_up_is_model_limited(executors: Executors) -> None:
    # Five asks a second on a 5 fps camera and a model that needs 0.47 s a beat: every beat is
    # due, so a replaced frame is a lost reading, and the model is out all the time.
    status, runtime, _ = await run_paced(
        executors, interval_s=0.2, n=180, still=False, rates=(5.0,), model_s=0.47
    )
    assert status.stats["dropped_beats"] > 0
    assert runtime.model_busy_share() >= 0.5
    assert status.limited_by == "model"


# --- the deployed case: a model that is idle most of the time must not be called the limit ----

SCALE = 10.0  # stream seconds per real second


async def run_paced(
    executors: Executors,
    *,
    interval_s: float,
    n: int,
    still: bool,
    rates: tuple[float, ...],
    model_s: float,
    change_at_s: float | None = None,
) -> tuple[StreamStatus, StreamRuntime, TruthBackend]:
    """A live source at its own pace (no lockstep) and a model that takes `model_s` of stream time
    per beat. Both run on one clock that is `SCALE` times real time."""
    clock = ScaledClock(SCALE)
    backend = TruthBackend(delay_s=model_s / SCALE, stamp_with=clock)
    stream, asks = stream_and_asks(tuple(ask(RED, hz) for hz in rates))
    deps = make_deps(backend, executors=executors, clock=clock)
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=new_run(stream, RunMode.LIVE),
        asks=runtime_asks(asks),
        source_factory=lambda start: PacedSource(
            clock, interval_s=interval_s, n=n, still=still, change_at_s=change_at_s
        ),
        deps=deps,
        config=replace(FAST_CONFIG, max_carry_s=2.0),
    )
    await runtime.start()
    await asyncio.wait_for(runtime.wait(), 60)
    return runtime.status(), runtime, backend


async def test_idle_model_on_a_still_picture_is_scene_limited_not_model_limited(executors: Executors) -> None:
    # The deployed stream: 5 frames a second, a still picture, asks at 1 and 0.5 a second, a model
    # that needs 0.47 s a beat. Frames that arrive while a beat is out are replaced, but no ask was
    # due on them: the model is idle about three quarters of the time and nothing was lost.
    status, runtime, _ = await run_paced(
        executors, interval_s=0.2, n=180, still=True, rates=(1.0, 0.5), model_s=0.47
    )
    assert status.stats["dropped_beats"] > 0  # frames were replaced ...
    assert runtime.model_busy_share() < 0.5  # ... while the model idled between beats
    assert status.carried_hz > 0
    assert status.limited_by == "scene"


async def test_idle_model_on_a_moving_picture_gets_its_readings(executors: Executors) -> None:
    # The same camera and model, but the picture moves: nothing is carried, every due ask is
    # asked about on its own beat, and the stream is limited by what the asks want.
    status, runtime, _ = await run_paced(
        executors, interval_s=0.2, n=180, still=False, rates=(1.0, 0.5), model_s=0.47
    )
    assert status.answers_hz == pytest.approx(1.5, abs=0.3)
    assert runtime.model_busy_share() < 0.7  # about half: busy, but every due ask was served on time
    assert status.limited_by == "cadence"


async def test_a_change_on_a_still_picture_is_read_within_one_period_of_the_fastest_ask(
    executors: Executors,
) -> None:
    # The carried readings are a saving, not a blind spot: the change gate compares each frame with
    # the last one the model saw, so a changed picture is evaluated at the next beat an ask is due
    # (at most 1 s with a 1 Hz ask), not when the 2 s carry window ends.
    change_at = 20.3
    status, _, backend = await run_paced(
        executors,
        interval_s=0.2,
        n=180,
        still=True,
        rates=(1.0, 0.5),
        model_s=0.47,
        change_at_s=change_at,
    )
    assert status.limited_by in ("scene", "cadence")
    seen = [r.images[-1] for r in backend.requests]
    first_new = next(i for i, jpeg in enumerate(seen) if truth_of(jpeg) != truth_of(seen[0]))
    first_new_t = backend.request_times[first_new]
    assert change_at <= first_new_t <= change_at + 1.5  # one period of the 1 Hz ask, plus the model's time
