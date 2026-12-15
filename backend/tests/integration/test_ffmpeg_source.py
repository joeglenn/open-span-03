"""The ffmpeg file source against the real ffmpeg of the dev container."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import subprocess
import time
from pathlib import Path

import cv2
import numpy as np
import pytest

from openspan03.adapters.sources.ffmpeg import FfmpegFileSource, FfmpegOptions
from openspan03.errors import SourceError
from openspan03.ports.sources import Frame


def make_clip(path: Path, *, seconds: float, rate: int, size: str = "640x360") -> Path:
    """A generated testsrc clip (nothing committed)."""
    subprocess.run(  # noqa: S603
        [  # noqa: S607  # ffmpeg from PATH in the dev container
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
            "-i", f"testsrc=duration={seconds}:size={size}:rate={rate}",
            "-c:v", "mpeg4", "-q:v", "5", str(path),
        ],
        check=True,
    )  # fmt: skip
    return path


@pytest.fixture(scope="module")
def clip(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_clip(tmp_path_factory.mktemp("clips") / "testsrc-4s.mp4", seconds=4, rate=30)


async def collect(source: FfmpegFileSource) -> list[Frame]:
    return [f async for f in source.frames()]


async def test_four_seconds_at_30_fps_give_20_frames(clip: Path) -> None:
    started = time.perf_counter()
    frames = await collect(FfmpegFileSource(clip))
    fast_s = time.perf_counter() - started
    assert len(frames) == 20
    assert [f.t_media_ms for f in frames] == list(range(0, 4000, 200))
    assert [f.seq for f in frames] == list(range(20))
    assert {(f.width, f.height) for f in frames} == {(448, 252)}  # 640x360 scaled to a 448 px max side
    for f in frames[:3]:
        img = cv2.imdecode(np.frombuffer(f.jpeg, np.uint8), cv2.IMREAD_COLOR)
        assert img is not None
        assert img.shape == (252, 448, 3)
    print(f"fast mode: 20 frames in {fast_s:.2f} s")
    assert fast_s < 2.0


async def test_realtime_mode_takes_the_clip_length(clip: Path) -> None:
    source = FfmpegFileSource(clip, options=FfmpegOptions(realtime=True))
    assert source.live
    started = time.perf_counter()
    frames = await collect(source)
    elapsed = time.perf_counter() - started
    print(f"real-time mode: {len(frames)} frames in {elapsed:.2f} s")
    assert len(frames) == 20
    # -re lets ffmpeg read an initial burst (0.5 s by default), so a little under 4 s.
    assert 3.0 <= elapsed <= 6.0


async def test_start_offset(clip: Path) -> None:
    frames = await collect(FfmpegFileSource(clip, options=FfmpegOptions(start_ms=1000)))
    assert [f.t_media_ms for f in frames] == list(range(1000, 4000, 200))


async def test_small_video_is_not_upscaled(tmp_path: Path) -> None:
    small = make_clip(tmp_path / "small.mp4", seconds=1, rate=10, size="160x120")
    frames = await collect(FfmpegFileSource(small))
    assert len(frames) == 5
    assert {(f.width, f.height) for f in frames} == {(160, 120)}


async def test_killing_ffmpeg_mid_stream_raises(clip: Path) -> None:
    source = FfmpegFileSource(clip, options=FfmpegOptions(realtime=True))
    got = 0

    async def consume() -> None:
        nonlocal got
        async for _ in source.frames():
            got += 1
            if got == 3:
                assert source.pid is not None
                os.kill(source.pid, signal.SIGKILL)

    with pytest.raises(SourceError) as info:
        await consume()
    assert info.value.code == "stream.source_unreachable"
    assert info.value.reason == "killed"
    assert got < 20
    assert source.returncode == -signal.SIGKILL


async def test_close_stops_ffmpeg_without_a_zombie(clip: Path) -> None:
    source = FfmpegFileSource(clip, options=FfmpegOptions(realtime=True))
    frames = source.frames()
    await anext(frames)
    pid = source.pid
    assert pid is not None
    await source.close()
    assert [f async for f in frames] == []  # the iteration ends, without an error
    assert source.returncode is not None  # reaped: no zombie left
    assert not Path(f"/proc/{pid}").exists()
    await source.close()


async def test_close_from_another_task_ends_iteration(clip: Path) -> None:
    source = FfmpegFileSource(clip, options=FfmpegOptions(realtime=True))
    got: list[Frame] = []

    async def consume() -> None:
        async for frame in source.frames():
            got.append(frame)

    task = asyncio.ensure_future(consume())
    while not got:
        await asyncio.sleep(0.05)
    await source.close()
    await asyncio.wait_for(task, 5.0)  # ends quietly: no SourceError after close()
    assert 1 <= len(got) < 20


async def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(SourceError) as info:
        await collect(FfmpegFileSource(tmp_path / "missing.mp4"))
    assert info.value.code == "stream.source_unreachable"
    assert info.value.reason == "not_found"


async def test_unreadable_video_reports_redacted_stderr(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    bad = tmp_path / "password=hunter2.mp4"
    bad.write_bytes(b"this is not a video" * 100)
    caplog.set_level(logging.WARNING, logger="openspan03.sources.ffmpeg")
    with pytest.raises(SourceError) as info:
        await collect(FfmpegFileSource(bad))
    assert info.value.reason == "exited"
    assert "ffmpeg ended with status" in str(info.value)
    assert "hunter2" not in str(info.value)
    assert caplog.records, "ffmpeg's stderr goes to the log"
    assert all("hunter2" not in r.getMessage() for r in caplog.records)
