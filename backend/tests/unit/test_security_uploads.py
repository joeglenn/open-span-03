"""Security review (task 8.3): an upload that stops sending does not hold one of the two upload
slots for ever (slow-loris from a signed-in client or a token holder)."""

from __future__ import annotations

import asyncio
import itertools
import json
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest

from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.sources.ffmpeg import FfmpegOptions, build_command
from openspan03.clock import FakeClock
from openspan03.services.executors import Executors
from openspan03.services.uploads import (
    FORMAT_WHITELIST,
    ProbeResult,
    UnsupportedUploadType,
    UploadService,
    probe_video,
)
from tests.unit.test_uploads_service import CT, body, fake_ffprobe


@pytest.fixture
def executors() -> Iterator[Executors]:
    pools = Executors.create(image_threads=1, io_threads=2)
    yield pools
    pools.shutdown()


async def stalls_after(first: bytes) -> AsyncIterator[bytes]:
    yield first
    await asyncio.sleep(3600)  # the client stops sending and keeps the connection open
    yield b""


async def test_a_client_that_stops_sending_is_cut_off_and_frees_its_slot(
    tmp_path: Path, executors: Executors
) -> None:
    service = UploadService(
        data_dir=tmp_path,
        store=InMemoryStore(),
        executors=executors,
        clock=FakeClock(),
        max_bytes=1 << 20,
        probe=lambda path: ProbeResult("fake", "x", 4, 4, 1000),
        idle_s=0.3,
    )
    await service.open()
    raw = body([("file", "a.mp4", b"VID0" * 100)])
    with pytest.raises(Exception, match="stopped sending") as raised:
        await asyncio.wait_for(
            service.receive(stalls_after(raw[: len(raw) // 2]), content_type=CT, content_length=None), 5
        )
    assert getattr(raised.value, "status", None) == 408
    assert service._running == 0  # the slot is free again
    assert not list((tmp_path / "uploads").glob("*.part"))  # and nothing is left on disk


def _video_json(width: int, height: int) -> str:
    return json.dumps(
        {
            "streams": [{"codec_type": "video", "codec_name": "h264", "width": width, "height": height}],
            "format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": "2.0"},
        }
    )


@pytest.mark.parametrize(
    ("width", "height"), [(30_000, 30_000), (65_535, 65_535), (8_193, 8_193), (200_000, 100)]
)
def test_a_video_with_pixel_bomb_dimensions_is_refused(tmp_path: Path, width: int, height: int) -> None:
    """A few kilobytes of H.264 can declare a frame of billions of pixels; decoding it takes
    gigabytes. The probe knows the size before anything decodes."""
    clip = tmp_path / "bomb.video"
    clip.write_bytes(b"x")
    with pytest.raises(UnsupportedUploadType, match="larger than"):
        probe_video(clip, ffprobe=str(fake_ffprobe(tmp_path, stdout=_video_json(width, height))))


@pytest.mark.parametrize(
    ("width", "height"), [(1920, 1080), (3840, 2160), (7680, 4320), (8192, 8192), (100, 8000)]
)
def test_real_video_sizes_up_to_8k_pass(tmp_path: Path, width: int, height: int) -> None:
    clip = tmp_path / "ok.video"
    clip.write_bytes(b"x")
    result = probe_video(clip, ffprobe=str(fake_ffprobe(tmp_path, stdout=_video_json(width, height))))
    assert (result.width, result.height) == (width, height)


def test_the_decoding_ffmpeg_may_open_only_files_and_only_the_containers_the_probe_allows() -> None:
    """The probe accepts a file as one of a few containers; the ffmpeg that later decodes it must not
    be free to read the same bytes as another format (a playlist or a session description names
    other files and network addresses)."""
    cmd = build_command(Path("/data/uploads/a.video"), FfmpegOptions())
    pairs = dict(itertools.pairwise(cmd))
    assert pairs["-protocol_whitelist"] == "file"
    assert pairs["-format_whitelist"] == FORMAT_WHITELIST
    assert cmd.index("-format_whitelist") < cmd.index("-i")  # an input option: before the input
