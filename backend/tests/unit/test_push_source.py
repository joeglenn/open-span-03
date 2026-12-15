from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np
import pytest

import openspan03.adapters.sources.push as push_module
from openspan03.adapters.sources.push import (
    ACCEPTED,
    PushHub,
    PushLimits,
    PushSource,
    PushVerdict,
    validate_jpeg,
)
from openspan03.clock import FakeClock
from openspan03.ports.sources import Frame, SourceStatus, SupervisedSource


def jpeg(w: int, h: int, value: int = 0) -> bytes:
    img = np.full((h, w, 3), value, np.uint8)
    img[: h // 2, : w // 2] = (0, 0, 255)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return buf.tobytes()


def test_limits_validate() -> None:
    for kwargs in (
        {"max_bytes": 10},
        {"max_fps": 0},
        {"burst": 0},
        {"min_side": 0},
        {"max_width": 4, "min_side": 16},
        {"max_side": 8},
        {"idle_timeout_s": 0},
    ):
        with pytest.raises(ValueError):  # noqa: PT011
            PushLimits(**kwargs)


def test_verdict_reasons_are_stable() -> None:
    with pytest.raises(ValueError):  # noqa: PT011
        PushVerdict.reject("whatever", "x")
    assert ACCEPTED.accepted


def test_validate_keeps_small_frames_and_scales_big_ones() -> None:
    small = jpeg(320, 240)
    assert validate_jpeg(small, PushLimits()).jpeg == small
    big = validate_jpeg(jpeg(1280, 720), PushLimits())
    assert (big.width, big.height) == (448, 252)
    img = cv2.imdecode(np.frombuffer(big.jpeg, np.uint8), cv2.IMREAD_COLOR)
    assert img is not None
    assert img.shape == (252, 448, 3)


async def test_rejections_with_reasons() -> None:
    clock = FakeClock()
    limits = PushLimits(max_bytes=200_000, max_fps=2, burst=2, max_width=1920, max_height=1080)
    source = PushSource(limits=limits, clock=clock)
    assert (await source.push(b"x" * 200_001)).reason == "too_large"
    assert (await source.push(b"not a jpeg at all")).reason == "not_jpeg"
    assert (await source.push(b"also not")).reason == "not_jpeg"
    assert (await source.push(b"x")).reason == "too_fast"  # the burst of 2 is used up
    clock.advance(1.0)
    assert (await source.push(jpeg(2000, 100))).reason == "bad_dimensions"
    assert (await source.push(jpeg(8, 8))).reason == "bad_dimensions"
    clock.advance(1.0)
    good = jpeg(64, 48)
    assert (await source.push(good + b"trailing")).reason == "not_jpeg"
    assert (await source.push(good[:-10])).reason == "not_jpeg"
    clock.advance(1.0)
    assert (await source.push(good + good)).reason == "not_jpeg"
    # A JPEG whose header is fine but whose data is not decodable.
    broken = bytearray(good)
    sos = broken.find(b"\xff\xda")
    broken[sos + 20 : sos + 60] = b"\xff\x00" * 20
    clock.advance(1.0)
    verdict = await source.push(bytes(broken))
    assert verdict.accepted or verdict.reason == "not_jpeg"
    clock.advance(1.0)
    assert (await source.push(good)).accepted
    assert source.rejected["too_fast"] == 1
    assert source.rejected["not_jpeg"] >= 5
    await source.close()
    assert (await source.push(good)).reason == "closed"


async def test_frames_latest_wins_and_wall_clock_time() -> None:
    clock = FakeClock()
    statuses: list[SourceStatus] = []
    source = PushSource(limits=PushLimits(max_fps=100, burst=100), clock=clock, start_ms=1000)
    source.set_status_listener(statuses.append)
    assert isinstance(source, SupervisedSource)
    assert source.status.reason == "connecting"
    for v in (10, 20, 30):
        assert (await source.push(jpeg(64, 48, v))).accepted
    assert source.dropped == 2
    clock.advance(0.5)
    it = source.frames().__aiter__()
    first = await anext(it)
    assert first.seq == 0
    assert first.t_media_ms == 1500
    clock.advance(0.2)
    assert (await source.push(jpeg(64, 48, 40))).accepted
    second = await anext(it)
    assert second.seq == 1
    assert second.t_media_ms == 1700
    assert [s.state for s in statuses] == ["running"]
    source.end()
    with pytest.raises(StopAsyncIteration):
        await anext(it)
    assert source.status.state == "running"


async def test_idle_timeout_ends_the_source() -> None:
    source = PushSource(limits=PushLimits(idle_timeout_s=0.2))
    frames = [f async for f in source.frames()]
    assert frames == []
    assert (source.status.state, source.status.reason) == ("degraded", "idle")
    with pytest.raises(RuntimeError):
        _ = [f async for f in source.frames()]


async def test_validation_runs_in_the_worker_pool_not_the_loop() -> None:
    pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="openspan03-image")
    seen: list[str] = []
    real = cv2.imdecode

    def spy(*args: object) -> object:
        seen.append(threading.current_thread().name)
        return real(*args)  # type: ignore[call-overload]

    cv2_imdecode = cv2.imdecode
    cv2.imdecode = spy  # type: ignore[assignment]
    try:
        source = PushSource(limits=PushLimits(max_fps=100, burst=100), executor=pool)
        # The loop stays responsive while big frames are validated and scaled.
        big = jpeg(3840, 2160)
        worst = 0.0

        async def ticker() -> None:
            nonlocal worst
            loop = asyncio.get_running_loop()
            while True:
                before = loop.time()
                await asyncio.sleep(0.005)
                worst = max(worst, loop.time() - before)

        tick = asyncio.create_task(ticker())
        verdicts = await asyncio.gather(*(source.push(big) for _ in range(4)))
        tick.cancel()
        assert worst < 0.1  # 4K decodes and downscales ran off the loop
        assert all(v.accepted for v in verdicts)
        assert seen
        assert all(name.startswith("openspan03-image") for name in seen)
        assert source.dropped == 3
    finally:
        cv2.imdecode = cv2_imdecode
        pool.shutdown()


async def test_older_frame_validated_late_does_not_replace_a_newer_one() -> None:
    source = PushSource(limits=PushLimits(max_fps=100, burst=100))
    real = push_module.validate_jpeg
    calls = 0

    def slow_first(data: bytes, limits: PushLimits):
        nonlocal calls
        calls += 1
        if calls == 1:
            time.sleep(0.2)
        return real(data, limits)

    push_module.validate_jpeg = slow_first
    try:
        old, new = jpeg(64, 48, 1), jpeg(64, 48, 200)
        first = asyncio.create_task(source.push(old))
        await asyncio.sleep(0.05)
        assert (await source.push(new)).accepted
        assert (await first).accepted
        source.end()
        frames: list[Frame] = [f async for f in source.frames()]
        assert [f.jpeg for f in frames] == [new]
    finally:
        push_module.validate_jpeg = real


async def test_hub_routes_to_the_current_source() -> None:
    hub = PushHub(limits=PushLimits(max_fps=100, burst=100))
    assert (await hub.push("s1", jpeg(64, 48))).reason == "not_watching"
    first = hub.open("s1")
    assert hub.source("s1") is first
    assert (await hub.push("s1", jpeg(64, 48))).accepted
    second = hub.open("s1")  # the run restarted: the old source ends
    assert (await first.push(jpeg(64, 48))).reason == "closed"
    assert (await hub.push("s1", jpeg(64, 48))).accepted
    await second.close()
    assert hub.source("s1") is None
    third = hub.open("s1")
    await hub.close("s1")
    assert third.status.state == "closed"
    await hub.close("unknown")
