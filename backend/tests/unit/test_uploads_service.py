"""The upload service: multipart parsing, size cap, disk full, probing, crash leftovers."""

from __future__ import annotations

import asyncio
import errno
import itertools
import json
import random
import subprocess
import threading
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest

import openspan03.services.uploads as uploads_module
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.clock import FakeClock
from openspan03.domain.models import Upload
from openspan03.errors import UploadTooLarge
from openspan03.services.executors import Executors
from openspan03.services.uploads import (
    MultipartError,
    MultipartParser,
    PartData,
    PartEnd,
    PartStart,
    ProbeResult,
    UnsupportedUploadType,
    UploadNoSpace,
    UploadService,
    boundary_of,
    clean_filename,
    content_type_of,
    probe_video,
)
from tests.runtime_support import T0, draw, jpeg_of, make_truth_clip

BOUNDARY = b"----boundary7MA4YWxk"
CT = "multipart/form-data; boundary=" + BOUNDARY.decode()


def body(parts: list[tuple[str, str | None, bytes]]) -> bytes:
    out = b"preamble to ignore\r\n"
    for name, filename, data in parts:
        disposition = f'form-data; name="{name}"' + (f'; filename="{filename}"' if filename else "")
        out += b"--" + BOUNDARY + b"\r\nContent-Disposition: " + disposition.encode() + b"\r\n"
        out += b"Content-Type: application/octet-stream\r\n\r\n" + data + b"\r\n"
    return out + b"--" + BOUNDARY + b"--\r\nepilogue"


def parse(raw: bytes, sizes: Iterator[int]) -> list[object]:
    parser = MultipartParser(BOUNDARY)
    events: list[object] = []
    i = 0
    while i < len(raw):
        n = next(sizes)
        events += parser.feed(raw[i : i + n])
        i += n
    parser.finish()
    return events


def merged(events: list[object]) -> list[object]:
    """Adjacent PartData joined, so any chunking compares equal."""
    out: list[object] = []
    for e in events:
        if isinstance(e, PartData) and out and isinstance(out[-1], PartData):
            out[-1] = PartData(out[-1].data + e.data)
        else:
            out.append(e)
    return out


# Data that looks like the delimiter in parts, to catch a parser that splits too eagerly.
TRICKY = b"\r\n--" + BOUNDARY[:-1] + b"X\r\n--\r\n" + bytes(range(256)) * 20


@pytest.mark.parametrize("seed", range(25))
def test_parser_gives_the_same_events_for_any_chunking(seed: int) -> None:
    raw = body([("note", None, "Hall ünïcode".encode()), ("file", "a b.mp4", TRICKY)])
    rng = random.Random(seed)  # noqa: S311  # chunk sizes, not secrets
    expected = [
        PartStart("note", None, "application/octet-stream"),
        PartData("Hall ünïcode".encode()),
        PartEnd(),
        PartStart("file", "a b.mp4", "application/octet-stream"),
        PartData(TRICKY),
        PartEnd(),
    ]
    assert merged(parse(raw, iter(lambda: rng.randint(1, 64), None))) == expected
    assert merged(parse(raw, iter(lambda: 1, None))) == expected


def test_parser_bounds_its_buffer() -> None:
    parser = MultipartParser(BOUNDARY)
    parser.feed(b"--" + BOUNDARY + b'\r\nContent-Disposition: form-data; name="file"\r\n\r\n')
    for _ in range(100):
        parser.feed(b"x" * 10_000)
        assert len(parser._buf) < len(BOUNDARY) + 8


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        (b"--" + BOUNDARY + b"\r\nContent-Disposition: form-data; name=\"a\"\r\n\r\nxx", "ended early"),
        (b"--" + BOUNDARY + b"\r\nX: " + b"y" * 20_000, "too large"),
        (b"--" + BOUNDARY + b"\r\nContent-Disposition: attachment; name=\"a\"\r\n\r\n", "form-data"),
        (b"--" + BOUNDARY + b"\r\nContent-Disposition: form-data\r\n\r\n", "a name"),
        (b"--" + BOUNDARY + b"\r\nno colon here\r\n\r\n", "header"),
        (b"--" + BOUNDARY + b"junk", "delimiter"),
        (b"".join(b"--" + BOUNDARY + b'\r\nContent-Disposition: form-data; name="n"\r\n\r\nv\r\n'
                  for _ in range(9)), "too many"),
    ],
)  # fmt: skip
def test_parser_errors(raw: bytes, message: str) -> None:
    def run() -> None:
        parser = MultipartParser(BOUNDARY)
        parser.feed(raw)
        parser.finish()

    with pytest.raises(MultipartError, match=message):
        run()


def test_parser_accepts_short_transport_padding() -> None:
    raw = (
        b"--"
        + BOUNDARY
        + b' \t \r\nContent-Disposition: form-data; name="a"\r\n\r\nv\r\n--'
        + BOUNDARY
        + b"--"
    )
    assert merged(parse(raw, iter(lambda: 3, None))) == [
        PartStart("a", None, None),
        PartData(b"v"),
        PartEnd(),
    ]


def test_transport_padding_is_bounded() -> None:
    """H2: padding after a delimiter is malformed past 1 KiB, and the buffer
    never holds more than that while it arrives (no unbounded growth, no quadratic strip)."""
    parser = MultipartParser(BOUNDARY)
    parser.feed(b"--" + BOUNDARY)
    with pytest.raises(MultipartError, match="padding"):  # noqa: PT012  # fed until refused
        for _ in range(64):  # up to 4 MiB of spaces in 64 KiB chunks
            parser.feed(b" " * 65536)
            assert len(parser._buf) < 2048, len(parser._buf)
    small = MultipartParser(BOUNDARY)
    small.feed(b"--" + BOUNDARY)
    with pytest.raises(MultipartError, match="padding"):  # noqa: PT012  # fed until refused
        for _ in range(4096):  # byte-sized chunks reach the bound too
            small.feed(b" ")
            assert len(small._buf) < 2048, len(small._buf)


def test_parser_ignores_the_epilogue_once_done() -> None:
    parser = MultipartParser(BOUNDARY)
    parser.feed(b"--" + BOUNDARY + b"--")
    assert parser.done
    assert parser.feed(b"--" + BOUNDARY + b"\r\n") == []


@pytest.mark.parametrize(
    ("header", "boundary"),
    [
        (CT, BOUNDARY),
        ('multipart/form-data; charset=utf-8; boundary="a b:c"', b"a b:c"),
        ("Multipart/Form-Data;boundary=x", b"x"),
    ],
)
def test_boundary_of(header: str, boundary: bytes) -> None:
    assert boundary_of(header) == boundary


@pytest.mark.parametrize(
    "header",
    [
        None,
        "",
        "application/json",
        "multipart/form-data",
        "multipart/form-data; boundary=",
        "multipart/form-data; boundary=" + "x" * 71,
        "multipart/mixed; boundary=x",
    ],
)
def test_boundary_of_rejects(header: str | None) -> None:
    with pytest.raises(MultipartError):
        boundary_of(header)


@pytest.mark.parametrize(
    ("name", "clean"),
    [
        ("clip.mp4", "clip.mp4"),
        ("../../etc/passwd", "passwd"),
        ("C:\\Users\\me\\Videos\\holiday.mov", "holiday.mov"),
        ("bad\x00name\x1b[31m.mp4", "badname[31m.mp4"),
        ("..", "upload"),
        ("", "upload"),
        (None, "upload"),
        ("x" * 300, "x" * 200),
    ],
)
def test_clean_filename(name: str | None, clean: str) -> None:
    assert clean_filename(name) == clean


# --- probing with the shipped ffprobe ----------------------------------------------------------


@pytest.fixture(scope="module")
def clip(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_truth_clip(tmp_path_factory.mktemp("probe") / "clip.mp4", seconds=2)


def test_probe_reads_a_video(clip: Path) -> None:
    result = probe_video(clip)
    assert "mp4" in result.format_name
    assert (result.video_codec, result.width, result.height) == ("mpeg4", 320, 240)
    assert result.duration_ms is not None
    assert 1500 <= result.duration_ms <= 2500


@pytest.mark.parametrize(
    "content",
    [
        b"#EXTM3U\n#EXTINF:1,\nfile:///etc/passwd\n",  # a playlist could read other files
        b"ffconcat version 1.0\nfile '/etc/passwd'\n",
        b"plain text",
        b"",
        None,  # a JPEG
    ],
)
def test_probe_rejects_what_is_not_a_video(tmp_path: Path, content: bytes | None) -> None:
    path = tmp_path / "upload.video"
    path.write_bytes(content if content is not None else jpeg_of(draw(0)))
    with pytest.raises(UnsupportedUploadType):
        probe_video(path)


def test_probe_timeout_and_missing_binary(tmp_path: Path, clip: Path) -> None:
    slow = tmp_path / "slow-ffprobe"
    slow.write_text("#!/bin/sh\nsleep 5\n")
    slow.chmod(0o700)
    with pytest.raises(UnsupportedUploadType, match="within"):
        probe_video(clip, ffprobe=str(slow), timeout_s=0.2)
    garbage = tmp_path / "garbage-ffprobe"
    garbage.write_text("#!/bin/sh\necho not json\n")
    garbage.chmod(0o700)
    with pytest.raises(UnsupportedUploadType, match="probed"):
        probe_video(clip, ffprobe=str(garbage))
    audio = tmp_path / "audio-ffprobe"
    audio.write_text(
        '#!/bin/sh\necho \'{"streams":[{"codec_type":"audio"}],"format":{"format_name":"mp3"}}\'\n'
    )
    audio.chmod(0o700)
    with pytest.raises(UnsupportedUploadType, match="no video"):
        probe_video(clip, ffprobe=str(audio))


VIDEO_JSON = json.dumps(
    {
        "streams": [{"codec_type": "video", "codec_name": "h264", "width": 8, "height": 8}],
        "format": {"format_name": "mov,mp4"},
    }
)


def fake_ffprobe(tmp_path: Path, *, stdout: str = VIDEO_JSON, exit_code: int = 0) -> Path:
    """A stand-in ffprobe that records its arguments and limits, prints `stdout`, exits `exit_code`."""
    script = tmp_path / "fake-ffprobe"
    script.write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$@" > "{tmp_path}/argv"\n'
        f'{{ ulimit -v; ulimit -t; }} > "{tmp_path}/limits"\n'
        f"echo '{stdout}'\n"
        f"exit {exit_code}\n"
    )
    script.chmod(0o700)
    return script


def test_a_probe_without_a_duration_gives_no_duration(tmp_path: Path, clip: Path) -> None:
    """ffprobe prints `duration=N/A` (no duration key in the JSON) for some containers: the
    upload is kept and its duration is unknown, not 0 and not an error."""
    no_duration = json.dumps(
        {
            "streams": [{"codec_type": "video", "codec_name": "h264", "width": 8, "height": 8}],
            "format": {"format_name": "mov,mp4", "duration": "N/A"},
        }
    )
    result = probe_video(clip, ffprobe=str(fake_ffprobe(tmp_path, stdout=no_duration)))
    assert result.duration_ms is None
    assert (result.width, result.height) == (8, 8)
    bare = json.loads(VIDEO_JSON)  # no duration key at all
    assert "duration" not in bare["format"]
    assert probe_video(clip, ffprobe=str(fake_ffprobe(tmp_path, stdout=VIDEO_JSON))).duration_ms is None


def test_probe_rejects_a_file_ffprobe_fails_on(tmp_path: Path, clip: Path) -> None:
    """U1: a non-zero exit is a rejection even when the output parses as a video."""
    assert probe_video(clip, ffprobe=str(fake_ffprobe(tmp_path))).video_codec == "h264"
    with pytest.raises(UnsupportedUploadType, match="not a video"):
        probe_video(clip, ffprobe=str(fake_ffprobe(tmp_path, exit_code=1)))


def test_probe_reads_files_only_with_limits(tmp_path: Path, clip: Path) -> None:
    """U3 and L11: file protocol only, the container whitelist, bounded probing, and
    address-space and CPU limits on the ffprobe process."""
    probe_video(clip, ffprobe=str(fake_ffprobe(tmp_path)))
    argv = (tmp_path / "argv").read_text().splitlines()
    pairs = dict(itertools.pairwise(argv))
    assert pairs["-protocol_whitelist"] == "file"
    assert pairs["-format_whitelist"] == uploads_module.FORMAT_WHITELIST
    assert int(pairs["-probesize"]) <= 50_000_000
    assert int(pairs["-analyzeduration"]) <= 50_000_000
    assert argv[-1] == str(clip)
    memory_kib, cpu_s = (tmp_path / "limits").read_text().split()
    assert int(memory_kib) * 1024 == uploads_module.PROBE_MAX_MEMORY
    assert int(cpu_s) == uploads_module.PROBE_MAX_CPU_S


def test_probe_rejects_audio_with_cover_art(tmp_path: Path, clip: Path) -> None:
    """U13: a picture attached to an audio file is not a video stream."""
    cover = json.dumps(
        {
            "streams": [
                {"codec_type": "audio"},
                {"codec_type": "video", "codec_name": "mjpeg", "disposition": {"attached_pic": 1}},
            ],
            "format": {"format_name": "mov,mp4,m4a"},
        }
    )
    with pytest.raises(UnsupportedUploadType, match="no video"):
        probe_video(clip, ffprobe=str(fake_ffprobe(tmp_path, stdout=cover)))


def test_probe_rejects_a_real_mp4_holding_only_cover_art(tmp_path: Path) -> None:
    """U13 with the shipped ffmpeg and ffprobe: an MP4 whose only picture is cover art
    (`attached_pic`, as music files carry) is not a video."""
    picture = tmp_path / "cover.jpg"
    picture.write_bytes(jpeg_of(draw(0)))
    song = tmp_path / "song.m4a"
    subprocess.run(  # noqa: S603  # fixed arguments, test files
        ["ffmpeg", "-v", "error", "-y", "-i", str(picture), "-c:v", "mjpeg",  # noqa: S607  # ffmpeg on PATH
         "-disposition:v", "attached_pic", "-f", "mp4", str(song)],
        check=True, timeout=60,
    )  # fmt: skip
    with pytest.raises(UnsupportedUploadType, match="no video"):
        probe_video(song)


# --- the service -------------------------------------------------------------------------------


def fake_probe(path: Path) -> ProbeResult:
    if path.read_bytes()[:4] != b"VID0":
        raise UnsupportedUploadType("not a video")
    return ProbeResult(format_name="fake", video_codec="x", width=4, height=4, duration_ms=1000)


@pytest.fixture
def executors() -> Iterator[Executors]:
    pools = Executors.create(image_threads=1, io_threads=2)
    yield pools
    pools.shutdown()


def service(tmp_path: Path, executors: Executors, *, max_bytes: int = 1 << 20) -> UploadService:
    return UploadService(
        data_dir=tmp_path,
        store=InMemoryStore(),
        executors=executors,
        clock=FakeClock(),
        max_bytes=max_bytes,
        probe=fake_probe,
    )


async def chunks(raw: bytes, size: int = 1000) -> AsyncIterator[bytes]:
    for i in range(0, len(raw), size):
        yield raw[i : i + size]


class Counted:
    """A request body that counts the bytes the service has read from it."""

    def __init__(self, raw: bytes, size: int = 65536) -> None:
        self.raw, self.size, self.fed = raw, size, 0

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for i in range(0, len(self.raw), self.size):
            chunk = self.raw[i : i + self.size]
            self.fed += len(chunk)
            yield chunk


async def test_receive_refuses_long_padding_after_a_few_kib(tmp_path: Path, executors: Executors) -> None:
    """H2: padding is refused as malformed long before the body ends, and nothing is kept."""
    svc = service(tmp_path, executors, max_bytes=1_000_000)
    await svc.open()
    raw = Counted(b"--" + BOUNDARY + b" " * (10 << 20))
    with pytest.raises(MultipartError, match="padding"):
        await svc.receive(aiter(raw), content_type=CT, content_length=None)
    assert raw.fed <= 128 * 1024, raw.fed
    assert list((tmp_path / "uploads").iterdir()) == []


async def test_bytes_outside_the_file_part_count_against_the_cap(
    tmp_path: Path, executors: Executors
) -> None:
    """H2: every body byte counts (preamble, padding, headers), not only the file's bytes:
    a 10 MiB preamble before a small valid file is 413 within the cap plus one chunk."""
    svc = service(tmp_path, executors, max_bytes=1_000_000)
    await svc.open()
    raw = Counted(b"x" * (10 << 20) + body([("file", "a.mp4", b"VID0" + b"x" * 100)]))
    with pytest.raises(UploadTooLarge):
        await svc.receive(aiter(raw), content_type=CT, content_length=None)
    assert raw.fed <= 1_000_000 + uploads_module.FRAMING_ALLOWANCE + 65536, raw.fed
    assert list((tmp_path / "uploads").iterdir()) == []


async def test_a_declared_length_over_the_cap_is_refused_before_reading(
    tmp_path: Path, executors: Executors
) -> None:
    """U6: Content-Length over the cap: nothing is read and nothing touches the disk."""
    svc = service(tmp_path, executors, max_bytes=5000)
    await svc.open()
    raw = Counted(body([("file", "a.mp4", b"VID0" + b"x" * 100_000)]))
    with pytest.raises(UploadTooLarge):
        await svc.receive(aiter(raw), content_type=CT, content_length=len(raw.raw))
    assert raw.fed == 0
    assert list((tmp_path / "uploads").iterdir()) == []
    ok = Counted(body([("file", "a.mp4", b"VID0" + b"x" * 10)]))
    assert (await svc.receive(aiter(ok), content_type=CT, content_length=len(ok.raw))).size_bytes == 14


@pytest.mark.loop_timing
async def test_uploads_have_their_own_pool_and_a_concurrency_limit(
    tmp_path: Path, executors: Executors
) -> None:
    """M9: probing and upload writes run in the upload pool, never in the frame I/O pool,
    so frame writes stay fast while uploads are probed; a third upload at once is 429."""
    release = threading.Event()
    probing: list[str] = []

    def slow_probe(path: Path) -> ProbeResult:
        probing.append(threading.current_thread().name)
        release.wait(10)  # blocking, as ffprobe on a big file is
        return fake_probe(path)

    svc = UploadService(
        data_dir=tmp_path, store=InMemoryStore(), executors=executors, clock=FakeClock(),
        max_bytes=1 << 20, probe=slow_probe,
    )  # fmt: skip
    await svc.open()
    raw = body([("file", "a.mp4", b"VID0")])
    first = [
        asyncio.create_task(svc.receive(chunks(raw), content_type=CT, content_length=None)) for _ in range(2)
    ]
    try:
        async with asyncio.timeout(10):
            while len(probing) < 2:
                await asyncio.sleep(0.01)
        assert all(name.startswith("openspan03-upload") for name in probing), probing
        started = time.perf_counter()
        await executors.run_io(lambda: None)  # a frame write meanwhile
        assert time.perf_counter() - started < 0.1
        with pytest.raises(uploads_module.UploadBusy) as busy:
            await svc.receive(chunks(raw), content_type=CT, content_length=None)
        assert (busy.value.status, busy.value.code) == (429, "upload.busy")
    finally:
        release.set()
    assert len({u.id for u in await asyncio.gather(*first)}) == 2
    await svc.receive(chunks(raw), content_type=CT, content_length=None)  # slots are free again


async def test_receive_stores_under_a_random_name(tmp_path: Path, executors: Executors) -> None:
    svc = service(tmp_path, executors)
    await svc.open()
    data = b"VID0" + bytes(range(256)) * 100
    raw = body([("file", "../../../etc/cron.d/evil", data)])
    upload = await svc.receive(chunks(raw), content_type=CT, content_length=len(raw))
    files = list((tmp_path / "uploads").iterdir())
    assert files == [svc.path_of(upload)]
    assert files[0].read_bytes() == data
    assert (upload.original_name, upload.size_bytes, upload.stream_id) == ("evil", len(data), None)
    assert not (tmp_path / "etc").exists()
    async with svc._store.unit_of_work() as uow:
        assert await uow.uploads.get(upload.id) == upload


async def test_receive_cap_counts_file_bytes_while_streaming(tmp_path: Path, executors: Executors) -> None:
    svc = service(tmp_path, executors, max_bytes=5000)
    await svc.open()
    fed = 0

    async def counting(raw: bytes) -> AsyncIterator[bytes]:
        nonlocal fed
        async for c in chunks(raw):
            fed += len(c)
            yield c

    raw = body([("file", "a.mp4", b"VID0" + b"x" * 100_000)])
    with pytest.raises(UploadTooLarge):
        await svc.receive(counting(raw), content_type=CT, content_length=None)
    assert fed < 10_000  # stopped at the cap, not after reading everything
    assert list((tmp_path / "uploads").iterdir()) == []
    exact = body([("file", "a.mp4", b"VID0" + b"x" * 4996)])
    assert (await svc.receive(chunks(exact), content_type=CT, content_length=None)).size_bytes == 5000


async def test_receive_disk_full_keeps_nothing(
    tmp_path: Path, executors: Executors, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = service(tmp_path, executors)
    await svc.open()

    def full(handle: object, data: bytes) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(uploads_module, "_write", full)
    raw = body([("file", "a.mp4", b"VID0" + b"x" * 10)])
    with pytest.raises(UploadNoSpace):
        await svc.receive(chunks(raw), content_type=CT, content_length=None)
    assert list((tmp_path / "uploads").iterdir()) == []


async def test_receive_rejects_and_cleans_up(tmp_path: Path, executors: Executors) -> None:
    svc = service(tmp_path, executors)
    await svc.open()
    for raw, error in (
        (body([("file", "a.mp4", b"not a video")]), UnsupportedUploadType),
        (body([("file", "a.mp4", b"")]), UnsupportedUploadType),
        (body([("name", None, b"x")]), MultipartError),
        (body([("file", "a", b"VID0"), ("file", "b", b"VID0")]), MultipartError),
    ):
        with pytest.raises(error):
            await svc.receive(chunks(raw), content_type=CT, content_length=None)
        assert list((tmp_path / "uploads").iterdir()) == []


async def test_open_removes_partial_files_of_a_crash(tmp_path: Path, executors: Executors) -> None:
    (tmp_path / "uploads").mkdir()
    (tmp_path / "uploads" / ("a" * 32 + ".video.part")).write_bytes(b"half")
    kept = tmp_path / "uploads" / ("b" * 32 + ".video")
    kept.write_bytes(b"whole")
    await service(tmp_path, executors).open()
    assert list((tmp_path / "uploads").iterdir()) == [kept]


def test_service_needs_a_positive_cap(tmp_path: Path, executors: Executors) -> None:
    with pytest.raises(ValueError, match="positive"):
        service(tmp_path, executors, max_bytes=0)


@pytest.mark.parametrize(
    ("format_name", "codec", "filename", "mime"),
    [
        ("mov,mp4,m4a,3gp,3g2,mj2", "h264", "a.mov", "video/mp4"),
        ("matroska,webm", "vp9", "a.webm", "video/webm"),
        ("matroska,webm", "h264", "a.mkv", "video/x-matroska"),
        ("mpegts", "h264", "a.ts", "video/mp2t"),
        ("avi", "mpeg4", "a.avi", "video/x-msvideo"),
        ("nut", "ffv1", "a.nut", "application/octet-stream"),
    ],
)
def test_content_type_of(format_name: str, codec: str, filename: str, mime: str) -> None:
    upload = Upload(
        id="u", original_name=filename, stored_name="0" * 32 + ".video", size_bytes=1,
        format_name=format_name, video_codec=codec, created_at=T0,
    )  # fmt: skip
    assert content_type_of(upload) == mime
