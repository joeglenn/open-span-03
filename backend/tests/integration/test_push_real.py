"""The push source on real JPEG frames: camera-trap photos and frames cut from real clips.

Uses OPENSPAN03_BENCH_DIR (mounted at /bench); skipped without it.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import cv2
import numpy as np
import pytest

from openspan03.adapters.sources.push import PushLimits, PushSource
from openspan03.services.executors import Executors

BENCH = Path("/bench")
PHOTOS = sorted((BENCH / "wildlife/clips").glob("*/frame_000.jpg"))[:6]
CLIPS = [
    BENCH / "security/clips/sec004.mp4",
    BENCH / "general/clips/gen007.mp4",
    BENCH / "general/clips/gen005.mp4",
]

pytestmark = pytest.mark.skipif(
    not PHOTOS or not all(c.is_file() for c in CLIPS), reason="no real footage mounted"
)


@pytest.fixture(scope="module")
def real_jpegs(tmp_path_factory: pytest.TempPathFactory) -> list[tuple[str, bytes]]:
    """(name, JPEG) of varied real sizes: 320x240, 1280x720, 4096x2160 frames and camera-trap photos."""
    out = tmp_path_factory.mktemp("real")
    frames: list[tuple[str, bytes]] = []
    for clip in CLIPS:
        target = out / f"{clip.stem}.jpg"
        subprocess.run(  # noqa: S603
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", "3", "-i", str(clip),  # noqa: S607
             "-frames:v", "1", "-q:v", "3", str(target)],
            check=True,
        )  # fmt: skip
        frames.append((clip.name, target.read_bytes()))
    frames += [(f"{p.parent.name}/{p.name}", p.read_bytes()) for p in PHOTOS]
    return frames


def size_of(data: bytes) -> tuple[int, int]:
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    assert img is not None
    return img.shape[1], img.shape[0]


async def test_real_frames_are_accepted_scaled_or_refused_by_size(
    real_jpegs: list[tuple[str, bytes]],
) -> None:
    pools = Executors.create(image_threads=2, io_threads=1)
    limits = PushLimits(max_bytes=8 * 1024 * 1024, max_fps=100, burst=100)
    try:
        for name, data in real_jpegs:
            source = PushSource(limits=limits, executor=pools.image)
            w, h = size_of(data)
            verdict = await source.push(data)
            source.end()
            frames = [f async for f in source.frames()]
            print(f"{name}: {w}x{h}, {len(data) // 1024} KiB -> {verdict.reason or 'accepted'}"
                  + (f", delivered {frames[0].width}x{frames[0].height}" if frames else ""))  # fmt: skip
            if w > limits.max_width or h > limits.max_height:
                assert verdict.reason == "bad_dimensions"
                continue
            assert verdict.accepted
            frame = frames[0]
            assert max(frame.width, frame.height) == min(448, max(w, h))
            assert size_of(frame.jpeg) == (frame.width, frame.height)
    finally:
        pools.shutdown()


async def test_malformed_and_oversized_real_frames(real_jpegs: list[tuple[str, bytes]]) -> None:
    data = next(d for n, d in real_jpegs if n.startswith("gen007"))
    source = PushSource(limits=PushLimits(max_bytes=len(data) + 100, max_fps=100, burst=100))
    assert (await source.push(data[: len(data) // 2])).reason == "not_jpeg"  # cut off mid-scan
    assert (await source.push(data + b"\x00junk")).reason == "not_jpeg"
    assert (await source.push(data[2:])).reason == "not_jpeg"  # no SOI
    big = max((d for _, d in real_jpegs), key=len)
    assert (await source.push(big)).reason == "too_large"
    corrupt = bytearray(data)
    sos = corrupt.find(b"\xff\xda")
    for i in range(sos + 40, len(corrupt) - 2, 97):  # garble the entropy-coded data
        corrupt[i] = 0xFF
    verdict = await source.push(bytes(corrupt))
    assert verdict.reason in ("not_jpeg", None)  # libjpeg may still decode a garbled scan
    assert (await source.push(data)).accepted
