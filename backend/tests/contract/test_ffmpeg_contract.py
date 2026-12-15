"""The FrameSource contract against the ffmpeg file source (real ffmpeg, generated clips)."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from openspan03.adapters.sources.ffmpeg import FfmpegFileSource
from openspan03.ports.sources import FrameSource
from tests.contract.suites.ports import FrameSourceContract


class TestFfmpegFrameSource(FrameSourceContract):
    @pytest.fixture(params=["ffmpeg"])
    def make_source(self, tmp_path: Path) -> Callable[[int], FrameSource]:
        def make(count: int) -> FrameSource:
            clip = tmp_path / f"clip-{count}.mp4"
            subprocess.run(  # noqa: S603
                [  # noqa: S607  # ffmpeg from PATH in the dev container
                    "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", f"testsrc=duration={count / 5}:size=64x48:rate=5",
                    "-c:v", "mpeg4", str(clip),
                ],
                check=True,
            )  # fmt: skip
            return FfmpegFileSource(clip)

        return make
