"""Video uploads (plan 2.12, task 2.14): multipart streamed to disk, probed, registered.

- The request body is parsed as it arrives (`MultipartParser`, no temporary copy) and the
  file part goes straight to `<data dir>/uploads/<32 random hex>.video.part`: the name
  never comes from the client, so no path in the request can reach another file.
- The size cap counts the file's bytes while they stream and stops at the first byte
  over it; every other body byte (preamble, padding, part headers) counts too, against
  the cap plus FRAMING_ALLOWANCE, so framing cannot carry unbounded data. Transport
  padding after a delimiter is malformed past MAX_DELIMITER_LINE bytes, so the parser
  never buffers more than that. The partial file is removed. A full disk gives
  `upload.no_space`.
- At most MAX_CONCURRENT_UPLOADS uploads run at once (`upload.busy`, 429, otherwise).
- Writes, fsync, rename, unlink and ffprobe run in the app's upload pool, never in the
  frame I/O pool, so a slow probe or a 2 GiB fsync cannot stall the streams. ffprobe runs
  with a timeout, CPU and address-space limits, bounded probing, a file-only protocol
  whitelist and a container whitelist, so a playlist or an image can never pass as a
  video (`upload.unsupported_type`).
- On success the upload row is stored, not yet attached to a stream: POST /streams with
  `upload_id` creates the `file` stream. `content_type_of` names the container's MIME type.
"""

from __future__ import annotations

import asyncio
import errno
import json
import logging
import os
import re
import secrets
import subprocess
import unicodedata
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import IO, Any, Final

from openspan03.adapters.sources.ffmpeg import VIDEO_FORMAT_WHITELIST
from openspan03.clock import Clock
from openspan03.domain.models import Upload, new_id
from openspan03.errors import (
    Conflict,
    NotFound,
    OpenSpan03Error,
    RateLimited,
    UploadTooLarge,
    ValidationFailed,
)
from openspan03.ports.repositories import Store
from openspan03.services.executors import Executors

_log = logging.getLogger(__name__)

UPLOAD_DIR: Final = "uploads"
STORED_SUFFIX: Final = ".video"
WRITE_CHUNK: Final = 1024 * 1024  # bytes gathered before one write in the I/O pool
MAX_HEADER_BYTES: Final = 16 * 1024  # headers of one multipart part
MAX_PARTS: Final = 8
MAX_DELIMITER_LINE: Final = 1024  # a delimiter's transport padding, up to its CRLF
FRAMING_ALLOWANCE: Final = 64 * 1024  # body bytes beyond the file's: boundaries, headers
MAX_CONCURRENT_UPLOADS: Final = 2
MAX_VIDEO_SIDE: Final = 8192  # px: a pixel bomb declares a frame of billions of pixels in a few KB
UPLOAD_IDLE_S: Final = 60.0  # longest wait for the next piece of an upload body
PROBE_TIMEOUT_S: Final = 30.0
PROBE_MAX_CPU_S: Final = 30  # RLIMIT_CPU of ffprobe
PROBE_MAX_MEMORY: Final = 1024**3  # RLIMIT_AS of ffprobe (real 1080p probes stay under 128 MiB)
PROBE_SIZE: Final = 5_000_000  # bytes ffprobe may read to find the streams (its default)
PROBE_DURATION_US: Final = 5_000_000  # media time it may analyse (its default)
# Container demuxers ffprobe may use. Playlists (hls, concat), image formats and raw
# streams are not on it: they could read other files or are not videos.
FORMAT_WHITELIST: Final = VIDEO_FORMAT_WHITELIST  # also what the decoding ffmpeg may use
_NO_SPACE = frozenset({errno.ENOSPC, errno.EDQUOT})
_BOUNDARY = re.compile(r"^[0-9A-Za-z'()+_,\-./:=? ]{1,70}$")


class UnsupportedUploadType(OpenSpan03Error):
    """The upload is not a video ffprobe can read with the allowed containers."""

    status = 415
    code = "upload.unsupported_type"
    title = "Not a supported video"
    expose = True


class UploadBusy(RateLimited):
    """MAX_CONCURRENT_UPLOADS uploads are already running."""

    code = "upload.busy"
    title = "Too many uploads at once"
    expose = True


class UploadStalled(OpenSpan03Error):
    """The client stopped sending for `idle_s` seconds with the upload unfinished."""

    status = 408
    code = "upload.stalled"
    title = "Upload stalled"
    expose = True


class UploadAttached(Conflict):
    """The upload belongs to a stream; delete that instead."""

    code = "upload.attached"
    title = "The upload is in use"
    expose = True


class UploadNoSpace(OpenSpan03Error):
    """The disk filled up while the upload was written; nothing was kept."""

    status = 507
    code = "upload.no_space"
    title = "Not enough disk space"
    expose = True


# --- multipart -------------------------------------------------------------------------------


class MultipartError(ValidationFailed):
    """The body is not well-formed multipart/form-data."""

    code = "upload.malformed"
    title = "Malformed upload"


@dataclass(frozen=True, slots=True)
class PartStart:
    name: str
    filename: str | None
    content_type: str | None


@dataclass(frozen=True, slots=True)
class PartData:
    data: bytes


@dataclass(frozen=True, slots=True)
class PartEnd:
    pass


MultipartEvent = PartStart | PartData | PartEnd


def boundary_of(content_type: str | None) -> bytes:
    """The boundary of a `multipart/form-data; boundary=...` header."""
    if not content_type:
        raise MultipartError("send the video as multipart/form-data")
    kind, _, params = content_type.partition(";")
    if kind.strip().lower() != "multipart/form-data":
        raise MultipartError("send the video as multipart/form-data")
    found = _params(params).get("boundary")
    if not found or not _BOUNDARY.match(found) or found.endswith(" "):
        raise MultipartError("multipart/form-data needs a valid boundary")
    return found.encode("ascii")


def _params(text: str) -> dict[str, str]:
    """`; a=b; c="d"` -> {"a": "b", "c": "d"} (quoted strings with backslash escapes)."""
    out: dict[str, str] = {}
    for m in re.finditer(r';?\s*([A-Za-z0-9_*.-]+)\s*=\s*("(?:[^"\\]|\\.)*"|[^;]*)', text):
        key, value = m.group(1).lower(), m.group(2).strip()
        if value.startswith('"') and value.endswith('"') and len(value) >= 2:
            value = re.sub(r"\\(.)", r"\1", value[1:-1])
        out.setdefault(key, value)
    return out


class MultipartParser:
    """Incremental multipart/form-data parser: feed() bytes as they arrive, get events.

    Memory stays bounded: part data is handed out as it is found, only a tail shorter than
    the delimiter is held back, and part headers are capped at MAX_HEADER_BYTES.
    """

    def __init__(self, boundary: bytes) -> None:
        self._delim = b"\r\n--" + boundary
        self._buf = bytearray(b"\r\n")  # so the first delimiter looks like the others
        self._state = "preamble"
        self._parts = 0

    @property
    def done(self) -> bool:
        return self._state == "done"

    def feed(self, chunk: bytes) -> list[MultipartEvent]:
        if self._state == "done":
            return []  # the epilogue is ignored
        self._buf += chunk
        events: list[MultipartEvent] = []
        while True:
            before = (self._state, len(self._buf))
            self._step(events)
            if self._state == "done" or (self._state, len(self._buf)) == before:
                return events

    def finish(self) -> None:
        if self._state != "done":
            raise MultipartError("the multipart body ended early")

    def _step(self, events: list[MultipartEvent]) -> None:
        {
            "preamble": self._preamble,
            "after_delim": self._after_delim,
            "headers": self._headers,
            "body": self._body,
        }[self._state](events)

    def _preamble(self, events: list[MultipartEvent]) -> None:
        buf, delim = self._buf, self._delim
        at = buf.find(delim)
        if at < 0:
            del buf[: max(0, len(buf) - len(delim))]
            return
        del buf[: at + len(delim)]
        self._state = "after_delim"

    def _after_delim(self, events: list[MultipartEvent]) -> None:
        buf = self._buf
        if len(buf) < 2:
            return
        if buf[:2] == b"--":
            self._state = "done"
            buf.clear()
            return
        # Transport padding (spaces, tabs) up to the CRLF; only a bounded window is looked at.
        end = buf.find(b"\r\n", 0, MAX_DELIMITER_LINE + 2)
        line = buf[: end if end >= 0 else MAX_DELIMITER_LINE + 1]
        if line.rstrip(b"\r").strip(b" \t"):
            raise MultipartError("malformed multipart delimiter")
        if end < 0:
            if len(buf) > MAX_DELIMITER_LINE:
                raise MultipartError("transport padding after a multipart delimiter is too long")
            return
        del buf[: end + 2]
        self._state = "headers"

    def _headers(self, events: list[MultipartEvent]) -> None:
        buf = self._buf
        end = buf.find(b"\r\n\r\n")
        if end < 0:
            if len(buf) > MAX_HEADER_BYTES:
                raise MultipartError("multipart part headers are too large")
            return
        self._parts += 1
        if self._parts > MAX_PARTS:
            raise MultipartError("too many multipart parts")
        events.append(self._part_start(bytes(buf[:end])))
        del buf[: end + 4]
        self._state = "body"

    def _body(self, events: list[MultipartEvent]) -> None:
        buf, delim = self._buf, self._delim
        at = buf.find(delim)
        if at >= 0:
            if at:
                events.append(PartData(bytes(buf[:at])))
            events.append(PartEnd())
            del buf[: at + len(delim)]
            self._state = "after_delim"
            return
        keep = len(delim) - 1
        if len(buf) > keep:
            events.append(PartData(bytes(buf[: len(buf) - keep])))
            del buf[: len(buf) - keep]

    @staticmethod
    def _part_start(raw: bytes) -> PartStart:
        headers: dict[str, str] = {}
        for line in raw.decode("utf-8", "replace").split("\r\n"):
            key, sep, value = line.partition(":")
            if not sep:
                raise MultipartError("malformed multipart part header")
            headers[key.strip().lower()] = value.strip()
        disposition = headers.get("content-disposition", "")
        kind, _, params = disposition.partition(";")
        if kind.strip().lower() != "form-data":
            raise MultipartError("each part needs Content-Disposition: form-data")
        fields = _params(params)
        name = fields.get("name")
        if not name:
            raise MultipartError("each part needs a name")
        return PartStart(name=name, filename=fields.get("filename"), content_type=headers.get("content-type"))


def clean_filename(filename: str | None) -> str:
    """A display name from the client's file name: last path segment, no control
    characters, at most 200 characters. Only ever shown, never used as a path."""
    if not filename:
        return "upload"
    base = PureWindowsPath(PurePosixPath(filename).name).name
    text = "".join(ch for ch in unicodedata.normalize("NFC", base) if unicodedata.category(ch)[0] != "C")
    text = text.strip().strip(".")
    return text[:200] or "upload"


# --- probing ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ProbeResult:
    format_name: str
    video_codec: str | None
    width: int | None
    height: int | None
    duration_ms: int | None


_LIMITS: Final = f'ulimit -v {PROBE_MAX_MEMORY // 1024} && ulimit -t {PROBE_MAX_CPU_S} && exec "$@"'


def probe_video(path: Path, *, ffprobe: str = "ffprobe", timeout_s: float = PROBE_TIMEOUT_S) -> ProbeResult:
    """ffprobe the file (blocking: call it in a worker thread). Raises
    UnsupportedUploadType unless it is a container on the whitelist with a video stream
    that is not just cover art."""
    command = [
        # The shell only sets the limits, then is replaced by ffprobe; the arguments are
        # passed as "$@", never parsed by it.
        "/bin/sh", "-c", _LIMITS, "ffprobe",
        ffprobe, "-v", "error", "-hide_banner",
        "-protocol_whitelist", "file",
        "-format_whitelist", FORMAT_WHITELIST,
        "-probesize", str(PROBE_SIZE), "-analyzeduration", str(PROBE_DURATION_US),
        "-print_format", "json", "-show_format", "-show_streams",
        str(path),
    ]  # fmt: skip
    try:
        done = subprocess.run(  # noqa: S603  # fixed argument list, the file path as "$@"
            command, capture_output=True, timeout=timeout_s, check=False
        )
    except subprocess.TimeoutExpired:
        raise UnsupportedUploadType(f"the file could not be read within {timeout_s:g} s") from None
    if done.returncode in (126, 127):  # the shell could not run ffprobe: a server problem
        raise RuntimeError(f"ffprobe could not be started: {done.stderr.decode(errors='replace')[:200]}")
    if done.returncode != 0:
        raise UnsupportedUploadType("the file is not a video in a supported container")
    try:
        info: dict[str, Any] = json.loads(done.stdout)
    except ValueError:
        raise UnsupportedUploadType("the file could not be probed") from None
    streams = [
        s
        for s in info.get("streams", [])
        if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")
    ]
    fmt = info.get("format") or {}
    if not streams or not fmt.get("format_name"):
        raise UnsupportedUploadType("the file has no video stream")
    video = streams[0]
    width, height = _positive_int(video.get("width")), _positive_int(video.get("height"))
    if max(width or 0, height or 0) > MAX_VIDEO_SIDE:
        raise UnsupportedUploadType(
            f"the video is {width}x{height}, larger than the {MAX_VIDEO_SIDE}x{MAX_VIDEO_SIDE} limit"
        )
    duration = _float(fmt.get("duration"))
    return ProbeResult(
        format_name=str(fmt["format_name"])[:200],
        video_codec=str(video["codec_name"]) if video.get("codec_name") else None,
        width=width,
        height=height,
        duration_ms=round(duration * 1000) if duration is not None and duration >= 0 else None,
    )


_CONTENT_TYPES: Final = (
    ("mp4", "video/mp4"),
    ("mov", "video/quicktime"),
    ("avi", "video/x-msvideo"),
    ("mpegts", "video/mp2t"),
    ("mpeg", "video/mpeg"),
    ("flv", "video/x-flv"),
    ("asf", "video/x-ms-asf"),
    ("ogg", "video/ogg"),
    ("mxf", "application/mxf"),
)


def content_type_of(upload: Upload) -> str:
    """The MIME type to serve an upload with, from the container ffprobe found."""
    names = upload.format_name.split(",")
    if "matroska" in names:  # ffprobe names both "matroska,webm"; WebM is VP8/VP9/AV1
        return "video/webm" if upload.video_codec in {"vp8", "vp9", "av1"} else "video/x-matroska"
    for name, mime in _CONTENT_TYPES:
        if name in names:
            return mime
    return "application/octet-stream"


def _float(value: object) -> float | None:
    try:
        return float(value)  # type: ignore[arg-type]
    except TypeError, ValueError:
        return None


def _positive_int(value: object) -> int | None:
    return value if isinstance(value, int) and value > 0 else None


# --- the service -----------------------------------------------------------------------------


def _write(handle: IO[bytes], data: bytes) -> None:
    handle.write(data)


def _close(handle: IO[bytes], *, sync: bool) -> None:
    try:
        if sync:
            handle.flush()
            os.fsync(handle.fileno())
    finally:
        handle.close()


def _unlink(path: Path) -> None:
    path.unlink(missing_ok=True)


def _open_new(path: Path) -> IO[bytes]:
    # O_EXCL: a name collision (2^-128) fails instead of overwriting; 0600: only the app.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    return os.fdopen(fd, "wb")


@dataclass(frozen=True, slots=True)
class _Spooled:
    filename: str
    size: int


class _FileSink:
    """Multipart events of one upload -> the partial file (and the `name` field)."""

    def __init__(self, service: UploadService, partial: Path) -> None:
        self._service = service
        self._partial = partial
        self._handle: IO[bytes] | None = None
        self._pending = bytearray()
        self._current: PartStart | None = None
        self.filename: str | None = None
        self.size = 0

    async def handle(self, event: MultipartEvent) -> None:
        if isinstance(event, PartStart):
            await self._start(event)
        elif isinstance(event, PartData):
            await self._data(event.data)
        else:  # PartEnd
            self._current = None

    async def _start(self, event: PartStart) -> None:
        self._current = event
        if event.name == "file":
            if self.filename is not None:
                raise MultipartError("send exactly one file part")
            self.filename = clean_filename(event.filename)
            self._handle = await self._service.executors.run_upload(_open_new, self._partial)
        else:
            raise MultipartError(f"unexpected multipart field {event.name!r}")

    async def _data(self, data: bytes) -> None:
        if self._current is None:
            return  # nothing outside a part
        self.size += len(data)
        if self.size > self._service.max_bytes:
            raise UploadTooLarge(f"a video may have at most {self._service.max_bytes} bytes")
        self._pending += data
        if len(self._pending) >= WRITE_CHUNK:
            await self._flush()

    async def _flush(self) -> None:
        if self._pending and self._handle is not None:
            data = bytes(self._pending)
            self._pending.clear()
            await _disk_io(self._service.executors, _write, self._handle, data)

    async def finish(self) -> _Spooled:
        if self._handle is None or self.filename is None:
            raise MultipartError("the request has no file part")
        await self._flush()
        handle, self._handle = self._handle, None
        await _disk_io(self._service.executors, _close, handle, sync=True)
        if self.size == 0:
            raise UnsupportedUploadType("the file is empty")
        return _Spooled(filename=self.filename, size=self.size)

    async def abort(self) -> None:
        if self._handle is not None:
            handle, self._handle = self._handle, None
            await self._service.executors.run_upload(_close, handle, sync=False)


async def _disk_io[**P](
    executors: Executors, fn: Callable[P, None], *args: P.args, **kwargs: P.kwargs
) -> None:
    """Run a file write in the upload pool; a full disk becomes upload.no_space."""
    try:
        await executors.run_upload(fn, *args, **kwargs)
    except OSError as exc:
        if exc.errno in _NO_SPACE:
            raise UploadNoSpace("the disk is full; the upload was not kept") from None
        raise


class UploadService:
    def __init__(
        self,
        *,
        data_dir: Path,
        store: Store,
        executors: Executors,
        clock: Clock,
        max_bytes: int,
        probe: Callable[[Path], ProbeResult] = probe_video,
        max_concurrent: int = MAX_CONCURRENT_UPLOADS,
        idle_s: float = UPLOAD_IDLE_S,
    ) -> None:
        if max_bytes < 1:
            raise ValueError("max_bytes must be positive")
        if max_concurrent < 1:
            raise ValueError("max_concurrent must be positive")
        self.directory = data_dir / UPLOAD_DIR
        self._store = store
        self.executors = executors
        self._clock = clock
        self.max_bytes = max_bytes
        self._probe = probe
        self._max_concurrent = max_concurrent
        self._idle_s = idle_s
        self._running = 0  # uploads in progress (only touched on the event loop)

    async def open(self) -> None:
        """Create the directory and remove partial files a crash left behind."""

        def prepare() -> int:
            self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            stale = list(self.directory.glob(f"*{STORED_SUFFIX}.part"))
            for path in stale:
                path.unlink(missing_ok=True)
            return len(stale)

        removed = await self.executors.run_upload(prepare)
        if removed:
            _log.info("uploads: removed %d partial files", removed)

    def path_of(self, upload: Upload) -> Path:
        return self.directory / upload.stored_name

    async def receive(
        self,
        body: AsyncIterator[bytes],
        *,
        content_type: str | None,
        content_length: int | None,
    ) -> Upload:
        """Stream a multipart body with one `file` part; the upload is not attached to a
        stream yet (POST /streams with `upload_id` does that)."""
        boundary = boundary_of(content_type)
        if content_length is not None and content_length > self.max_bytes + FRAMING_ALLOWANCE:
            raise UploadTooLarge(f"a video may have at most {self.max_bytes} bytes")
        if self._running >= self._max_concurrent:
            raise UploadBusy(
                f"{self._max_concurrent} uploads are already running; try again when one is done",
                retry_after_s=5,
            )
        self._running += 1
        try:
            return await self._receive(body, boundary)
        finally:
            self._running -= 1

    async def _receive(self, body: AsyncIterator[bytes], boundary: bytes) -> Upload:
        stored_name = secrets.token_hex(16) + STORED_SUFFIX
        final = self.directory / stored_name
        partial = final.with_name(stored_name + ".part")
        try:
            spooled = await self._spool(body, boundary, partial)
            probed = await self.executors.run_upload(self._probe, partial)
            await self.executors.run_upload(os.replace, partial, final)
            return await self._register(stored_name, spooled, probed)
        except BaseException:
            await self.executors.run_upload(_unlink, partial)
            await self.executors.run_upload(_unlink, final)
            raise

    async def _spool(self, body: AsyncIterator[bytes], boundary: bytes, partial: Path) -> _Spooled:
        parser = MultipartParser(boundary)
        sink = _FileSink(self, partial)
        received = 0
        try:
            async for chunk in self._within_idle(body):
                received += len(chunk)  # every body byte, not only the file's
                if received > self.max_bytes + FRAMING_ALLOWANCE:
                    raise UploadTooLarge(f"a video may have at most {self.max_bytes} bytes")
                for event in parser.feed(chunk):
                    await sink.handle(event)
                if parser.done:
                    break
            parser.finish()
            return await sink.finish()
        finally:
            await sink.abort()

    async def _within_idle(self, body: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
        """The body's chunks; a pause longer than `idle_s` ends the upload. Without this a client
        that sends a byte a minute holds one of the few upload slots for as long as it likes."""
        chunks = body.__aiter__()
        while True:
            try:
                chunk = await asyncio.wait_for(chunks.__anext__(), self._idle_s)
            except StopAsyncIteration:
                return
            except TimeoutError:
                raise UploadStalled(f"the client stopped sending for {self._idle_s:g} s") from None
            yield chunk

    async def _register(self, stored_name: str, spooled: _Spooled, probed: ProbeResult) -> Upload:
        upload = Upload(
            id=new_id(),
            original_name=spooled.filename,
            stored_name=stored_name,
            size_bytes=spooled.size,
            format_name=probed.format_name,
            video_codec=probed.video_codec,
            width=probed.width,
            height=probed.height,
            duration_ms=probed.duration_ms,
            created_at=self._clock.now(),
        )
        async with self._store.unit_of_work() as uow:
            await uow.uploads.add(upload)
            await uow.commit()
        _log.info("upload %s stored (%d bytes, %s)", upload.id, spooled.size, probed.format_name)
        return upload

    async def delete_file(self, upload: Upload) -> None:
        await self.executors.run_upload(_unlink, self.path_of(upload))

    async def discard(self, upload_id: str) -> None:
        """Delete an upload nothing uses (NotFound when unknown, UploadAttached when a stream
        holds it: that one goes with its stream)."""
        async with self._store.unit_of_work() as uow:
            upload = await uow.uploads.get(upload_id)
            if upload is None:
                raise NotFound(f"upload {upload_id}")
            if not await uow.uploads.delete_unattached(upload_id):
                raise UploadAttached(f"upload {upload_id} belongs to a stream")
            await uow.commit()
        await self.delete_file(upload)

    async def sweep_unattached(self, older_than: timedelta, *, batch: int = 200) -> tuple[int, int]:
        """Delete the uploads no stream uses that are older than `older_than`; returns
        (files deleted, bytes). The row goes first, in one statement that re-checks that nothing
        took it meanwhile; a crash between row and file leaves a file the next start cannot see,
        which is why the file is removed right after."""
        cutoff = self._clock.now() - older_than
        removed = freed = 0
        while True:
            async with self._store.unit_of_work() as uow:
                found = await uow.uploads.list_unattached(cutoff, batch)
            gone = 0
            for upload in found:
                async with self._store.unit_of_work() as uow:
                    deleted = await uow.uploads.delete_unattached(upload.id)
                    await uow.commit()
                if deleted:
                    await self.delete_file(upload)
                    gone += 1
                    freed += upload.size_bytes
            removed += gone
            if len(found) < batch or gone == 0:
                break
        if removed:
            _log.info("uploads: deleted %d unattached upload(s), %d bytes", removed, freed)
        return removed, freed
