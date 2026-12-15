"""ffmpeg file source (plan 2.5): decode a video file to 5 fps JPEG frames.

ffmpeg runs as a supervised child process (no shell): it samples the video with the
`fps` filter, scales it so neither side exceeds `max_side`, and writes MJPEG to its
stdout, which MjpegParser splits into frames. Media timestamps come from the frame
index (start_ms + index * 1000 / fps), so they are exact and never drift.

Real-time mode (`-re`) reads the file at its native speed, as a camera would deliver
it; fast mode decodes as fast as the machine allows (batch analysis).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import deque
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path

from openspan03.clock import Clock, SystemClock
from openspan03.errors import SourceError
from openspan03.logging import redact
from openspan03.ports.sources import Frame

log = logging.getLogger("openspan03.sources.ffmpeg")

# The containers an uploaded video may be in (the upload's ffprobe uses the same list) and the one
# protocol the file source may open. Without them ffmpeg picks the best-scoring demuxer of all it has,
# and a file that passed the probe as one container could be read as another (a playlist, a
# session description) that opens other files or network addresses.
VIDEO_FORMAT_WHITELIST = "mov,matroska,webm,avi,mpegts,mpeg,flv,asf,ogg,ivf,h264,hevc,m4v,mxf,nut"

_SOI = b"\xff\xd8"
_EOI_MARKER = 0xD9
_SOS_MARKER = 0xDA
# Markers without a length field: TEM, RST0-7 (SOI and EOI are handled on their own).
_STANDALONE = frozenset({0x01, *range(0xD0, 0xD8)})
# Start-of-frame markers carry the image size (C4 DHT, C8 JPG and CC DAC do not).
_SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}


class MjpegError(ValueError):
    """The MJPEG byte stream cannot be framed (a frame is too large)."""


@dataclass(frozen=True, slots=True)
class JpegFrame:
    jpeg: bytes
    width: int
    height: int


class MjpegParser:
    """Incremental SOI/EOI framing of concatenated JPEGs (ffmpeg's image2pipe output).

    The parser walks the header segments by their lengths and looks for EOI only in the
    entropy-coded data (where 0xFF is always stuffed or a marker), so FF D9 bytes inside a
    header segment cannot end a frame. Markers split across chunks are handled: unparsed
    bytes stay in the buffer until the next `feed`. Bytes outside frames, and frames that
    are malformed or carry no size, are skipped and counted in `skipped_bytes`.
    """

    def __init__(self, *, max_frame_bytes: int = 32 * 1024 * 1024) -> None:
        self._max = max_frame_bytes
        self._buf = bytearray()
        self._in_frame = False
        self._in_scan = False
        self._pos = 0
        self._size: tuple[int, int] | None = None
        self.skipped_bytes = 0

    @property
    def pending_bytes(self) -> int:
        return len(self._buf)

    def feed(self, data: bytes) -> list[JpegFrame]:
        self._buf += data
        frames: list[JpegFrame] = []
        while self._step(frames):
            pass
        if self._in_frame and len(self._buf) > self._max:
            raise MjpegError(f"a frame is larger than {self._max} bytes")
        return frames

    def _skip(self, n: int) -> None:
        self.skipped_bytes += n
        del self._buf[:n]

    def _resync(self) -> None:
        """The frame at the buffer start is malformed: drop its SOI and look for the next."""
        self._skip(2)
        self._in_frame = False

    def _step(self, frames: list[JpegFrame]) -> bool:
        """Make progress; False when more bytes are needed."""
        if not self._in_frame:
            return self._seek()
        if self._in_scan:
            return self._scan(frames)
        return self._header()

    def _seek(self) -> bool:
        start = self._buf.find(_SOI)
        if start < 0:
            keep = 1 if self._buf.endswith(b"\xff") else 0  # may be the first half of an SOI
            self._skip(len(self._buf) - keep)
            return False
        self._skip(start)
        self._in_frame, self._in_scan, self._pos, self._size = True, False, 2, None
        return True

    def _header(self) -> bool:
        buf, pos = self._buf, self._pos
        if pos + 2 > len(buf):
            return False
        marker = buf[pos + 1]
        # Not a marker, or EOI / a second SOI before any scan: this frame is malformed.
        if buf[pos] != 0xFF or marker in (_EOI_MARKER, 0xD8):
            self._resync()
            return True
        if marker == 0xFF:  # fill byte
            self._pos += 1
            return True
        if marker in _STANDALONE:
            self._pos += 2
            return True
        return self._segment(marker)

    def _segment(self, marker: int) -> bool:
        """A header segment with a length field; False until all of it is buffered."""
        buf, pos = self._buf, self._pos
        if pos + 4 > len(buf):
            return False
        length = int.from_bytes(buf[pos + 2 : pos + 4], "big")
        if length < 2:
            self._resync()
            return True
        end = pos + 2 + length
        if end > len(buf):
            return False
        if marker in _SOF and length >= 7:
            height = int.from_bytes(buf[pos + 5 : pos + 7], "big")
            width = int.from_bytes(buf[pos + 7 : pos + 9], "big")
            self._size = (width, height)
        self._pos = end
        self._in_scan = marker == _SOS_MARKER
        return True

    def _scan(self, frames: list[JpegFrame]) -> bool:
        buf = self._buf
        i = buf.find(b"\xff", self._pos)
        if i < 0 or i + 1 >= len(buf):
            self._pos = len(buf) if i < 0 else i
            return False
        marker = buf[i + 1]
        if marker == 0x00 or 0xD0 <= marker <= 0xD7:  # stuffed byte or restart marker
            self._pos = i + 2
        elif marker == 0xFF:  # fill byte
            self._pos = i + 1
        elif marker == _EOI_MARKER:
            end = i + 2
            if end > self._max:
                raise MjpegError(f"a frame is larger than {self._max} bytes")
            self._in_frame = False
            if self._size is None or 0 in self._size:
                self._skip(end)
                return True
            frames.append(JpegFrame(bytes(buf[:end]), *self._size))
            del buf[:end]
        else:  # a header segment between scans (progressive JPEG, DHT, ...)
            self._pos = i
            self._in_scan = False
        return True


@dataclass(frozen=True, slots=True)
class FfmpegOptions:
    fps: int = 5
    max_side: int = 448
    realtime: bool = False  # -re: read at native speed
    start_ms: int = 0  # start offset in the media
    quality: int = 5  # MJPEG -q:v, 2 (best) to 31
    ffmpeg: str = "ffmpeg"  # executable name or path

    def __post_init__(self) -> None:
        if not 1 <= self.fps <= 30:
            raise ValueError("fps must be between 1 and 30")
        if self.max_side < 16:
            raise ValueError("max_side must be at least 16")
        if self.start_ms < 0:
            raise ValueError("start_ms must not be negative")
        if not 2 <= self.quality <= 31:
            raise ValueError("quality must be between 2 and 31")


def build_command(path: Path, options: FfmpegOptions) -> list[str]:
    """The ffmpeg argument list (executed without a shell)."""
    cmd = [options.ffmpeg, "-hide_banner", "-nostdin", "-nostats", "-loglevel", "error"]
    if options.realtime:
        # Frame threading holds back one frame per decoder thread: at 5 fps on a many-core
        # host that is seconds of delay before the first frame. Slice threads add none.
        cmd += ["-re", "-thread_type", "slice"]
    if options.start_ms:
        cmd += ["-ss", f"{options.start_ms / 1000:.3f}"]
    # "file:" makes ffmpeg read a plain file whatever the name looks like (a leading
    # dash, a colon, a protocol prefix).
    cmd += ["-protocol_whitelist", "file", "-format_whitelist", VIDEO_FORMAT_WHITELIST]
    cmd += ["-i", f"file:{path.absolute()}"]
    side = options.max_side
    scale = f"scale=w='min({side},iw)':h='min({side},ih)':force_original_aspect_ratio=decrease"
    cmd += ["-map", "0:v:0", "-an", "-sn", "-dn", "-vf", f"fps={options.fps},{scale}"]
    cmd += ["-fps_mode", "passthrough", "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", str(options.quality)]
    # Write each frame out at once: without it small frames wait in ffmpeg's 32 KiB output
    # buffer, seconds behind in real-time mode (and the stall watchdog fires).
    cmd += ["-flush_packets", "1"]
    cmd.append("pipe:1")
    return cmd


# Stable SourceError.reason values raised by this source.
REASONS = frozenset({"not_found", "ffmpeg_missing", "exited", "killed", "bad_stream"})


def source_error(reason: str, message: str) -> SourceError:
    if reason not in REASONS:
        raise ValueError(f"unknown reason {reason!r}")
    return SourceError(message, reason=reason)


class FfmpegFileSource:
    """FrameSource for a video file, decoded by a supervised ffmpeg process."""

    def __init__(
        self,
        path: Path,
        *,
        options: FfmpegOptions | None = None,
        clock: Clock | None = None,
        live: bool | None = None,
        read_size: int = 64 * 1024,
        stop_timeout_s: float = 2.0,
        stderr_tail: int = 5,
    ) -> None:
        self._path = path
        self._options = options or FfmpegOptions()
        self._clock = clock or SystemClock()
        # A file replayed in real time stands in for a camera: it is live (latest wins).
        self._live = self._options.realtime if live is None else live
        self._read_size = read_size
        self._stop_timeout = stop_timeout_s
        self._stderr: deque[str] = deque(maxlen=stderr_tail)
        self._proc: asyncio.subprocess.Process | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._started = False
        self._closed = False

    @property
    def options(self) -> FfmpegOptions:
        return self._options

    @property
    def live(self) -> bool:
        return self._live

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc else None

    @property
    def returncode(self) -> int | None:
        return self._proc.returncode if self._proc else None

    async def frames(self) -> AsyncIterator[Frame]:
        if self._started:
            raise RuntimeError("frames() may be iterated once")
        self._started = True
        if not self._path.is_file():
            raise source_error("not_found", f"video file not found: {self._path.name}")
        try:
            await self._spawn()
            assert self._proc is not None  # noqa: S101  # set by _spawn
            assert self._proc.stdout is not None  # noqa: S101
            parser = MjpegParser()
            step_ms = 1000 / self._options.fps
            index = 0
            while not self._closed:
                chunk = await self._proc.stdout.read(self._read_size)
                if not chunk:
                    break
                try:
                    parsed = parser.feed(chunk)
                except MjpegError as exc:
                    raise source_error("bad_stream", str(exc)) from None
                for jf in parsed:
                    if self._closed:
                        return
                    yield Frame(
                        seq=index,
                        t_media_ms=self._options.start_ms + round(index * step_ms),
                        wall_time=self._clock.now(),
                        width=jf.width,
                        height=jf.height,
                        jpeg=jf.jpeg,
                    )
                    index += 1
            code = await self._proc.wait()
            if self._stderr_task is not None:
                await self._stderr_task
            if self._closed or code == 0:
                return
            tail = " | ".join(self._stderr)
            reason = "killed" if code < 0 else "exited"
            raise source_error(reason, redact(f"ffmpeg ended with status {code}: {tail}".rstrip(": ")))
        finally:
            await self._stop()

    async def _spawn(self) -> None:
        cmd = build_command(self._path, self._options)
        log.debug("starting ffmpeg", extra={"command": " ".join(cmd)})
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except (FileNotFoundError, PermissionError) as exc:
            raise source_error("ffmpeg_missing", f"cannot run ffmpeg: {exc.strerror}") from None
        self._stderr_task = asyncio.create_task(self._pump_stderr())

    async def _pump_stderr(self) -> None:
        assert self._proc is not None  # noqa: S101
        assert self._proc.stderr is not None  # noqa: S101
        async for raw in self._proc.stderr:
            line = redact(raw.decode("utf-8", "replace").rstrip())
            if line:
                self._stderr.append(line)
                log.warning("ffmpeg: %s", line)

    async def _stop(self) -> None:
        proc = self._proc
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), self._stop_timeout)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()
        task = self._stderr_task
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(task, self._stop_timeout)
            except TimeoutError:
                task.cancel()

    async def close(self) -> None:
        self._closed = True
        await self._stop()
