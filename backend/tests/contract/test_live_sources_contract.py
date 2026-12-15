"""The FrameSource contract against the camera source (real ffmpeg, local HLS) and the push source.

The camera source reads a generated clip as HLS VOD from a local HTTP server (fMP4
segments: ffmpeg cannot size a tiny mpeg4 stream in MPEG-TS). HLS is paced in real time
and keeps its timestamps, so the frame count is exact.
These are contract checks of exact counts; the real-footage checks are in
tests/integration/test_camera_sources.py.
"""

from __future__ import annotations

import asyncio
import functools
import subprocess
import threading
from collections.abc import Callable, Iterator
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import cv2
import numpy as np
import pytest

from openspan03.adapters.sources.network import NetworkOptions, NetworkSource
from openspan03.adapters.sources.push import PushLimits, PushSource
from openspan03.adapters.sources.url_policy import UrlPolicy
from openspan03.ports.sources import FrameSource
from tests.contract.suites.ports import FrameSourceContract


class _Quiet(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture(scope="module")
def http_root(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Path, str]]:
    root = tmp_path_factory.mktemp("hls")
    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Quiet, directory=str(root)))
    thread = threading.Thread(target=server.serve_forever, name="test-http", daemon=True)
    thread.start()
    yield root, f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def make_hls(root: Path, count: int) -> str:
    """A VOD playlist that the camera source reads as `count` frames.

    Through the `movie` filter ffmpeg loses the very last frame of a finite input (the
    fps filter sees the end at the last frame's timestamp), so the clip has one more.
    Live cameras never end, so this only affects finite HTTP inputs (docs/sources.md).
    """
    out = root / f"c{count}"
    out.mkdir(exist_ok=True)
    subprocess.run(  # noqa: S603
        [  # noqa: S607  # ffmpeg from PATH in the dev container
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
            "-i", f"testsrc=duration={(count + 1) / 5}:size=64x48:rate=5", "-c:v", "mpeg4", "-g", "5",
            "-f", "hls", "-hls_time", "1", "-hls_segment_type", "fmp4", "-hls_playlist_type", "vod",
            str(out / "index.m3u8"),
        ],
        check=True,
    )  # fmt: skip
    return f"c{count}/index.m3u8"


class TestNetworkFrameSource(FrameSourceContract):
    @pytest.fixture(params=["hls"])
    def make_source(self, http_root: tuple[Path, str]) -> Callable[[int], FrameSource]:
        root, base = http_root

        def make(count: int) -> FrameSource:
            path = make_hls(root, count)
            # The test server listens on loopback, which camera URLs may reach only with
            # OPENSPAN03_ALLOW_LOOPBACK_SOURCES (a restreamer on the same host).
            policy = UrlPolicy.for_streams(allow_loopback=True)
            return NetworkSource(f"{base}/{path}", options=NetworkOptions(on_end="finish"), policy=policy)

        return make


def _jpeg(i: int) -> bytes:
    img = np.full((48, 64, 3), (i * 7) % 255, np.uint8)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return buf.tobytes()


class TestPushFrameSource(FrameSourceContract):
    @pytest.fixture(params=["push"])
    def make_source(self) -> Callable[[int], FrameSource]:
        tasks: list[asyncio.Task[None]] = []

        def make(count: int) -> FrameSource:
            source = PushSource(limits=PushLimits(max_fps=200, burst=10, idle_timeout_s=5))

            async def produce() -> None:
                for i in range(count):
                    verdict = await source.push(_jpeg(i))
                    if not verdict.accepted:
                        return
                    await asyncio.sleep(0.02)  # the consumer takes each before the next
                source.end()

            tasks.append(asyncio.get_running_loop().create_task(produce()))
            return source

        return make
