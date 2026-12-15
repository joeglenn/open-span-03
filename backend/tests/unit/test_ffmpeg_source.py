from pathlib import Path

import cv2
import numpy as np
import pytest

from openspan03.adapters.sources.ffmpeg import (
    FfmpegFileSource,
    FfmpegOptions,
    MjpegError,
    MjpegParser,
    build_command,
    source_error,
)
from openspan03.errors import SourceError


def jpeg(width: int, height: int, value: int = 128) -> bytes:
    rng = np.random.default_rng(value)
    img = rng.integers(0, 255, (height, width, 3), dtype=np.uint8)  # noise: entropy data has 0xFF bytes
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 95])
    assert ok
    data: bytes = buf.tobytes()
    return data


def feed_all(parser: MjpegParser, data: bytes, chunk: int) -> list[tuple[bytes, int, int]]:
    out = []
    for i in range(0, len(data), chunk):
        out += [(f.jpeg, f.width, f.height) for f in parser.feed(data[i : i + chunk])]
    return out


# ---- command builder ------------------------------------------------------------


def test_fast_command() -> None:
    cmd = build_command(Path("/videos/a clip.mp4"), FfmpegOptions())
    assert cmd[0] == "ffmpeg"
    assert "-re" not in cmd
    assert "-ss" not in cmd
    assert cmd[cmd.index("-i") + 1] == "file:/videos/a clip.mp4"  # one argument, no shell
    vf = cmd[cmd.index("-vf") + 1]
    assert vf.startswith("fps=5,scale=")
    assert "min(448,iw)" in vf
    assert "force_original_aspect_ratio=decrease" in vf
    assert cmd[cmd.index("-f") + 1] == "image2pipe"
    assert cmd[cmd.index("-flush_packets") + 1] == "1"
    assert cmd[cmd.index("-c:v") + 1] == "mjpeg"
    assert cmd[-1] == "pipe:1"
    assert "-nostdin" in cmd


def test_realtime_and_offset_command() -> None:
    cmd = build_command(
        Path("/v.mkv"), FfmpegOptions(realtime=True, start_ms=12_345, max_side=640, fps=2, ffmpeg="/opt/ff")
    )
    assert cmd[0] == "/opt/ff"
    # -re and -ss are input options: they come before -i.
    assert cmd.index("-re") < cmd.index("-i")
    assert cmd[cmd.index("-thread_type") + 1] == "slice"  # no frame-threading delay in real time
    assert cmd.index("-thread_type") < cmd.index("-i")
    assert cmd[cmd.index("-ss") + 1] == "12.345"
    assert cmd.index("-ss") < cmd.index("-i")
    assert cmd[cmd.index("-vf") + 1].startswith("fps=2,scale=w='min(640,iw)'")


@pytest.mark.parametrize(
    "kwargs", [{"fps": 0}, {"fps": 31}, {"max_side": 15}, {"start_ms": -1}, {"quality": 0}, {"quality": 32}]
)
def test_options_validate(kwargs: dict[str, int]) -> None:
    with pytest.raises(ValueError):  # noqa: PT011  # each field has its own message
        FfmpegOptions(**kwargs)  # type: ignore[arg-type]


def test_relative_paths_become_absolute(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    cmd = build_command(Path("-weird.mp4"), FfmpegOptions())
    assert cmd[cmd.index("-i") + 1] == f"file:{tmp_path}/-weird.mp4"


# ---- MJPEG pipe parser ------------------------------------------------------------


def test_parses_whole_frames_with_dimensions() -> None:
    a, b = jpeg(64, 48, 1), jpeg(32, 16, 2)
    parser = MjpegParser()
    frames = parser.feed(a + b)
    assert [(f.jpeg, f.width, f.height) for f in frames] == [(a, 64, 48), (b, 32, 16)]
    assert parser.skipped_bytes == 0
    assert parser.pending_bytes == 0


@pytest.mark.parametrize("chunk", [1, 2, 3, 7, 64, 1000])
def test_markers_split_across_chunks(chunk: int) -> None:
    frames = [jpeg(40, 30, i) for i in range(4)]
    data = b"".join(frames)
    got = feed_all(MjpegParser(), data, chunk)
    assert [g[0] for g in got] == frames
    assert {(g[1], g[2]) for g in got} == {(40, 30)}


def test_every_split_point_of_the_markers() -> None:
    a, b = jpeg(24, 24, 5), jpeg(24, 24, 6)
    data = a + b
    for cut in range(1, len(data)):
        parser = MjpegParser()
        got = parser.feed(data[:cut]) + parser.feed(data[cut:])
        assert [f.jpeg for f in got] == [a, b], cut


def test_garbage_before_between_and_after() -> None:
    a, b = jpeg(16, 16, 7), jpeg(16, 16, 8)
    parser = MjpegParser()
    got = parser.feed(b"junk\xff" + a + b"\x00\xff\x00more" + b)
    got += parser.feed(b"trailing garbage \xff")
    assert [f.jpeg for f in got] == [a, b]
    assert parser.skipped_bytes == len(b"junk\xff") + len(b"\x00\xff\x00more") + len(b"trailing garbage ")
    # A lone 0xFF at the end may start an SOI: it is held back, not counted yet.
    assert parser.pending_bytes == 1


def test_truncated_frame_stays_pending() -> None:
    a = jpeg(16, 16, 9)
    parser = MjpegParser()
    assert parser.feed(a[:-1]) == []
    assert parser.pending_bytes == len(a) - 1
    assert [f.jpeg for f in parser.feed(a[-1:])] == [a]


def test_eoi_bytes_inside_a_header_segment_do_not_end_the_frame() -> None:
    # An APP segment whose payload contains FF D9 (as an EXIF thumbnail would).
    a = jpeg(16, 16, 10)
    payload = b"Exif\x00\x00\xff\xd8\xff\xd9junk"
    app1 = b"\xff\xe1" + (len(payload) + 2).to_bytes(2, "big") + payload
    framed = a[:2] + app1 + a[2:]
    got = MjpegParser().feed(framed)
    assert [f.jpeg for f in got] == [framed]


def test_fill_bytes_restart_markers_and_second_scan() -> None:
    # Hand-made stream: SOF0, a scan with stuffed bytes and RST markers, a second scan, EOI.
    sof = b"\xff\xc0\x00\x0b\x08\x00\x10\x00\x20\x01\x01\x11\x00"  # 32x16
    sos = b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00"
    scan1 = b"\x12\xff\x00\x34\xff\xd0\x56\xff\xd7"
    dht = b"\xff\xc4\x00\x04\x00\x00"
    scan2 = b"\x78\xff\xff\x00"  # a fill byte before a stuffed zero
    data = b"\xff\xd8\xff" + sof + sos + scan1 + dht + sos + scan2 + b"\xff\xd9"
    for chunk in (1, 2, len(data)):
        got = feed_all(MjpegParser(), data, chunk)
        assert got == [(data, 32, 16)]


def test_frame_without_size_is_skipped() -> None:
    no_sof = b"\xff\xd8\xff\xda\x00\x02\x01\x02\xff\xd9"
    a = jpeg(8, 8, 11)
    parser = MjpegParser()
    assert [f.jpeg for f in parser.feed(no_sof + a)] == [a]
    assert parser.skipped_bytes == len(no_sof)


def test_bad_segment_resyncs() -> None:
    a = jpeg(8, 8, 12)
    parser = MjpegParser()
    got = parser.feed(b"\xff\xd8\x12\x34" + a)  # SOI not followed by a marker
    got += parser.feed(b"\xff\xd8\xff\xe0\x00\x01" + a)  # segment length below 2
    got += parser.feed(b"\xff\xd8\xff\xd9" + a)  # EOI before any scan
    assert [f.jpeg for f in got] == [a, a, a]


def test_oversized_frame_raises() -> None:
    parser = MjpegParser(max_frame_bytes=100)
    with pytest.raises(MjpegError, match="larger"):
        parser.feed(jpeg(64, 64, 13))


# ---- source object (no process started) ------------------------------------------


def test_source_error_is_typed() -> None:
    err = source_error("not_found", "no such file")
    assert isinstance(err, SourceError)
    assert err.code == "stream.source_unreachable"
    assert err.reason == "not_found"
    assert str(err) == "no such file"
    assert SourceError("x").reason == "unreachable"
    with pytest.raises(ValueError, match="reason"):
        source_error("whatever", "x")


async def test_missing_file_is_source_unreachable(tmp_path: Path) -> None:
    source = FfmpegFileSource(tmp_path / "nope.mp4")
    with pytest.raises(SourceError) as info:
        [f async for f in source.frames()]
    assert info.value.code == "stream.source_unreachable"
    assert info.value.reason == "not_found"
    await source.close()


async def test_missing_ffmpeg_binary(tmp_path: Path) -> None:
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"not really a video")
    source = FfmpegFileSource(clip, options=FfmpegOptions(ffmpeg=str(tmp_path / "no-ffmpeg")))
    with pytest.raises(SourceError) as info:
        [f async for f in source.frames()]
    assert info.value.reason == "ffmpeg_missing"


async def test_frames_iterates_once(tmp_path: Path) -> None:
    source = FfmpegFileSource(tmp_path / "nope.mp4")
    assert source.live is False
    assert FfmpegFileSource(tmp_path / "x.mp4", options=FfmpegOptions(realtime=True)).live is True
    assert (
        FfmpegFileSource(tmp_path / "x.mp4", live=False, options=FfmpegOptions(realtime=True)).live is False
    )
    with pytest.raises(SourceError):
        [f async for f in source.frames()]
    with pytest.raises(RuntimeError, match="once"):
        [f async for f in source.frames()]
