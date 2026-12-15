"""bench/scripts/frame_rates.py: the frames it measures are the ones the product's file source
hands to the model (same sizes, never enlarged); no GPU involved."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from importlib import import_module
from pathlib import Path
from types import ModuleType

import pytest

from openspan03.adapters.sources.ffmpeg import MjpegParser
from tests.runtime_support import make_truth_clip

SCRIPTS = Path(__file__).resolve().parents[3] / "bench" / "scripts"


@pytest.fixture(name="rates")
def rates_fixture() -> Iterator[ModuleType]:
    sys.path.insert(0, str(SCRIPTS))
    try:
        yield import_module("frame_rates")
    finally:
        sys.path.remove(str(SCRIPTS))
        for name in ("frame_rates", "_common", "h3_latency"):
            sys.modules.pop(name, None)


@pytest.fixture(name="clip", scope="module")
def clip_fixture(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_truth_clip(tmp_path_factory.mktemp("rates") / "truth.mp4", seconds=4)  # 320 x 240


def test_the_script_reads_a_jpegs_size_like_the_product_does(
    rates: ModuleType, clip: Path, tmp_path: Path
) -> None:
    frames = rates.cut_frames(clip, 224, 5, tmp_path / "a", "ffmpeg")
    parsed = MjpegParser(max_frame_bytes=len(frames[0]) + 1).feed(frames[0])
    assert rates.jpeg_size(frames[0]) == (parsed[0].width, parsed[0].height) == (224, 168)


def test_a_size_above_the_clips_own_gives_the_clips_size(
    rates: ModuleType, clip: Path, tmp_path: Path
) -> None:
    for side in (448, 1280):
        frames = rates.cut_frames(clip, side, 5, tmp_path / str(side), "ffmpeg")
        assert len(frames) == 5
        assert rates.jpeg_size(frames[0]) == (320, 240)  # nothing is enlarged


def test_a_clip_that_is_too_short_is_refused_with_the_numbers(
    rates: ModuleType, clip: Path, tmp_path: Path
) -> None:
    with pytest.raises(SystemExit, match="need 500"):
        rates.cut_frames(clip, 448, 500, tmp_path / "b", "ffmpeg")


def test_not_a_jpeg_is_refused(rates: ModuleType) -> None:
    with pytest.raises(ValueError, match="not a JPEG"):
        rates.jpeg_size(b"\xff\xd8\xff\xd9")
