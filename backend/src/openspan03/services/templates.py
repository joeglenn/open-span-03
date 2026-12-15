"""Demo clips (task 7.2; once called templates, and the names stay): five ready-made scenarios,
each a set of hand-checked asks plus a public demo clip that is downloaded on demand.

- The templates live in `demos/manifest.json` (validated here: every spec through the
  domain AskSpec, every download https with a size and a sha256, the total under the
  manifest's cap). Nothing in a request ever names a URL: a fetch takes a template id and
  downloads exactly the parts the manifest lists for it (the allow-list).
- Clips go to `<data dir>/demos/<file>` (OPENSPAN03_DEMO_CLIPS_DIR overrides). Parts are
  kept in `<clips dir>/.parts/<template>/` until the clip is built, so a broken download
  resumes with an HTTP Range request; each part is checked against its size and sha256
  before use, and removed when it does not match.
- Building a clip from its parts uses the app's LGPL ffmpeg: `copy` (as downloaded),
  `remux` (timestamps rescaled, stream copy), `trim` (stream copy of a time range) or
  `stills` (photos held N seconds, encoded with the native `mpeg4` encoder).
- Generated clips (the screen recording) cannot be downloaded: the manifest names the
  command that records one, and the clip counts as present once the file is there.
- `run()` turns a template into a `file` stream (the clip hard-linked into the uploads
  dir as an upload), adds the asks with their specs and starts a batch or live run. A
  second run of the same template reuses its stream (matched by name) unless a new one
  is asked for; see docs/demos.md.

Blocking work (file writes, hashing, ffprobe, linking) runs in the app's upload pool;
downloads are async (httpx) and ffmpeg runs as an async subprocess. At most
MAX_CONCURRENT_FETCHES clips download at once.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import errno
import hashlib
import logging
import os
import re
import secrets
import shutil
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Annotated, Any, Final, Literal, Self
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from openspan03.clock import Clock
from openspan03.domain.asks import AskSpec
from openspan03.domain.models import Ask, Run, RunMode, Stream, StreamKind, Upload, new_id
from openspan03.errors import Conflict, NotFound, OpenSpan03Error, ValidationFailed
from openspan03.ports.repositories import Store
from openspan03.services.executors import Executors
from openspan03.services.stream_manager import StreamManager
from openspan03.services.stream_runtime import StreamStatus
from openspan03.services.uploads import STORED_SUFFIX, ProbeResult, UploadService, probe_video

__all__ = [
    "ClipMissing",
    "ClipNotDownloadable",
    "FetchStatus",
    "Manifest",
    "RunResult",
    "Template",
    "TemplateNotFound",
    "TemplateService",
    "find_manifest",
    "load_manifest",
]

_log = logging.getLogger(__name__)

MANIFEST_NAME: Final = "manifest.json"
CLIPS_SUBDIR: Final = "demos"
PARTS_SUBDIR: Final = ".parts"
MAX_CONCURRENT_FETCHES: Final = 2
CHUNK: Final = 1024 * 1024  # bytes gathered before one write in the upload pool
CONNECT_TIMEOUT_S: Final = 20.0
READ_TIMEOUT_S: Final = 60.0  # no byte for this long: the attempt fails (resumable)
FFMPEG_TIMEOUT_S: Final = 600.0
MAX_ATTEMPTS: Final = 4  # per part, on HTTP 429/503 (honouring Retry-After)
MAX_RETRY_AFTER_S: Final = 30.0
USER_AGENT: Final = "Open-Span-03 demo fetcher (+demos/ATTRIBUTIONS.md)"
DEMO_SUFFIX: Final = " (demo)"
FETCH_HINT: Final = "POST /api/v1/templates/{id}/fetch, or run demos/fetch {id}"

_ID = r"^[a-z][a-z0-9-]{0,31}$"
_FILE = r"^[a-z0-9][a-z0-9-]{0,62}\.(mp4|webm|mov|mkv)$"
_SHA256 = r"^[0-9a-f]{64}$"


# --- manifest ---------------------------------------------------------------------------------


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ClipSource(_Frozen):
    """Where a clip comes from and under which licence (shown in the gallery and docs)."""

    title: Annotated[str, Field(min_length=1, max_length=300)]
    page_url: Annotated[str, Field(min_length=1, max_length=500)]
    author: Annotated[str, Field(min_length=1, max_length=300)]
    license: Annotated[str, Field(min_length=1, max_length=80)]
    license_url: Annotated[str, Field(pattern=r"^https://")]
    license_quote: Annotated[str, Field(min_length=1, max_length=500)]
    checked: Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]  # when the licence was read
    changes: Annotated[str, Field(min_length=1, max_length=500)]


class ClipPart(_Frozen):
    """One file to download. With `range_start` only `size` bytes from there are fetched."""

    url: Annotated[str, Field(min_length=8, max_length=1000)]
    size: Annotated[int, Field(gt=0)]
    sha256: Annotated[str, Field(pattern=_SHA256)]
    range_start: Annotated[int, Field(ge=0)] | None = None

    def suffix(self) -> str:
        ext = Path(urlsplit(self.url).path).suffix.lower()
        return ext if re.fullmatch(r"\.[a-z0-9]{1,5}", ext) else ".part"


class ClipBuild(_Frozen):
    kind: Literal["copy", "remux", "trim", "stills"]
    itsscale: Annotated[float, Field(gt=0, le=100)] | None = None  # remux: timestamp factor
    start_s: Annotated[float, Field(ge=0)] | None = None  # trim
    duration_s: Annotated[float, Field(gt=0, le=600)] | None = None  # trim
    hold_s: Annotated[float, Field(gt=0, le=30)] | None = None  # stills: seconds per photo
    width: Annotated[int, Field(ge=16, le=4096)] | None = None  # stills: output size
    height: Annotated[int, Field(ge=16, le=4096)] | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.kind == "remux" and self.itsscale is None:
            raise ValueError("a remux build needs itsscale")
        if self.kind == "trim" and (self.start_s is None or self.duration_s is None):
            raise ValueError("a trim build needs start_s and duration_s")
        if self.kind == "stills" and None in (self.hold_s, self.width, self.height):
            raise ValueError("a stills build needs hold_s, width and height")
        return self


class ClipVideo(_Frozen):
    """What the built clip is (checked by the tests and the live run)."""

    codec: Annotated[str, Field(min_length=1, max_length=40)]
    width: Annotated[int, Field(ge=1)]
    height: Annotated[int, Field(ge=1)]
    duration_s: Annotated[float, Field(ge=20, le=90)]  # demo clips are 20-90 s


class TemplateClip(_Frozen):
    file: Annotated[str, Field(pattern=_FILE)]
    origin: Literal["download", "generated"]
    video: ClipVideo
    parts: list[ClipPart] = Field(default_factory=list)
    build: ClipBuild | None = None
    generate: Annotated[str, Field(max_length=300)] | None = None  # how to make a generated clip
    sources: Annotated[list[ClipSource], Field(min_length=1)]

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.origin == "download":
            if not self.parts or self.build is None:
                raise ValueError("a downloaded clip needs parts and a build step")
            if self.build.kind != "stills" and len(self.parts) != 1:
                raise ValueError(f"a {self.build.kind} build takes exactly one part")
        elif self.parts or self.generate is None:
            raise ValueError("a generated clip has no parts and names its generate command")
        return self

    def download_bytes(self) -> int:
        return sum(p.size for p in self.parts)


class AskExpectation(_Frozen):
    """What accuracy to expect, from the measured benchmark cells only (docs/benchmarks)."""

    measured: bool
    cell: Annotated[str, Field(max_length=80)] | None = None  # e.g. "wildlife choice"
    accuracy: dict[str, float] = Field(default_factory=dict)  # run name -> accuracy in %
    n: Annotated[int, Field(ge=1)] | None = None
    note: Annotated[str, Field(max_length=500)] = ""

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.measured != (self.cell is not None and bool(self.accuracy)):
            raise ValueError(
                "a measured expectation names its cell and accuracies; an unmeasured one neither"
            )
        if any(not 0 <= v <= 100 for v in self.accuracy.values()):
            raise ValueError("accuracies are percentages")
        return self


class TemplateAsk(_Frozen):
    question: Annotated[str, Field(min_length=1, max_length=500)]
    spec: AskSpec
    expect: AskExpectation


class Template(_Frozen):
    id: Annotated[str, Field(pattern=_ID)]
    name: Annotated[str, Field(min_length=1, max_length=80)]
    category: Annotated[str, Field(pattern=_ID)]
    description: Annotated[str, Field(min_length=1, max_length=500)]
    cadence_preset: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")]
    asks: Annotated[list[TemplateAsk], Field(min_length=3, max_length=5)]
    clip: TemplateClip | None = None  # None: no verifiably licensed clip, asks only

    def stream_name(self, n: int = 1) -> str:
        return f"{self.name}{DEMO_SUFFIX}" if n == 1 else f"{self.name} (demo {n})"


class Manifest(_Frozen):
    version: Literal[1]
    max_total_bytes: Annotated[int, Field(gt=0, le=1024**3)]
    templates: Annotated[list[Template], Field(min_length=1)]

    @model_validator(mode="after")
    def _check(self) -> Self:
        ids = [t.id for t in self.templates]
        if len(set(ids)) != len(ids):
            raise ValueError("template ids must be unique")
        files = [t.clip.file for t in self.templates if t.clip is not None]
        if len(set(files)) != len(files):
            raise ValueError("clip files must be unique")
        total = sum(t.clip.download_bytes() for t in self.templates if t.clip is not None)
        if total > self.max_total_bytes:
            raise ValueError(f"the clips download {total} bytes, over max_total_bytes {self.max_total_bytes}")
        return self

    def get(self, template_id: str) -> Template:
        for t in self.templates:
            if t.id == template_id:
                return t
        raise TemplateNotFound(f"template {template_id}")

    def check_urls(self, schemes: Sequence[str]) -> None:
        for t in self.templates:
            for part in t.clip.parts if t.clip is not None else ():
                parts = urlsplit(part.url)
                if parts.scheme not in schemes or not parts.hostname or parts.username or parts.password:
                    raise ValueError(
                        f"template {t.id}: download URLs must be {'/'.join(schemes)} without "
                        f"credentials: {part.url}"
                    )


def load_manifest(path: Path, *, schemes: Sequence[str] = ("https",)) -> Manifest:
    """Read and validate the manifest (blocking: call it in a worker thread). Raises
    ValueError (with pydantic's message) when anything in it is invalid."""
    try:
        manifest = Manifest.model_validate_json(path.read_bytes())
    except ValidationError as exc:
        raise ValueError(f"{path}: {exc}") from None
    manifest.check_urls(schemes)
    return manifest


def find_manifest(configured: Path | None = None) -> Path | None:
    """The configured manifest, else `demos/manifest.json` in the source tree or next to
    the installed package (production image: /app/demos/manifest.json)."""
    if configured is not None:
        return configured if configured.is_file() else None
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / "demos" / MANIFEST_NAME
        if candidate.is_file():
            return candidate
    return None


# --- errors -------------------------------------------------------------------------------------


class TemplateNotFound(NotFound):
    code = "template.not_found"
    title = "No such template"


class ClipMissing(Conflict):
    """The template's demo clip has not been downloaded (or recorded) yet."""

    code = "template.clip_missing"
    title = "The demo clip is not on this server yet"


class ClipNotDownloadable(Conflict):
    """The clip is generated locally (the screen recording), not downloaded."""

    code = "template.clip_not_downloadable"
    title = "This demo clip is recorded locally, not downloaded"


class FetchFailed(OpenSpan03Error):
    """A download or build step failed; the message says which and why."""

    status = 502
    code = "template.fetch_failed"
    title = "The demo clip could not be fetched"
    expose = True


class ChecksumMismatch(FetchFailed):
    code = "template.checksum_mismatch"
    title = "A downloaded part does not match its checksum"


class RetryLater(Exception):  # control flow inside the fetcher, never raised to callers
    def __init__(self, after_s: float) -> None:
        super().__init__(f"retry after {after_s:g} s")
        self.after_s = after_s


def _retry_after(value: str | None) -> float:
    """Seconds from a Retry-After header (numbers only), clamped to 1-MAX_RETRY_AFTER_S."""
    try:
        seconds = float(value) if value is not None else 5.0
    except ValueError:
        seconds = 5.0
    return min(MAX_RETRY_AFTER_S, max(1.0, seconds))


class SizeExceeded(FetchFailed):
    code = "template.download_too_large"
    title = "A download is larger than the manifest says"


# --- fetching -----------------------------------------------------------------------------------

FetchState = Literal["idle", "queued", "downloading", "building", "done", "failed"]


@dataclass(frozen=True, slots=True)
class FetchStatus:
    template_id: str
    state: FetchState
    bytes_done: int = 0
    bytes_total: int = 0
    error: str | None = None
    started_at: float | None = None  # monotonic seconds
    finished_at: float | None = None


def sha256_file(path: Path) -> str:
    """sha256 of a file (blocking; hashlib releases the GIL on large buffers)."""
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return 0


def _open_part(path: Path, *, append: bool) -> Any:  # a binary file handle  # noqa: ANN401
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path.open("ab" if append else "wb")


def _write(handle: Any, data: bytes) -> None:  # noqa: ANN401
    handle.write(data)


def _close(handle: Any) -> None:  # noqa: ANN401
    handle.flush()
    os.fsync(handle.fileno())
    handle.close()


def _unlink(path: Path) -> None:
    path.unlink(missing_ok=True)


def _rmtree(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)


def _link_or_copy(src: Path, dst: Path) -> None:
    """Hard link (no extra space) or, across file systems, copy."""
    dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.link(src, dst)
    except OSError as exc:
        if exc.errno not in (errno.EXDEV, errno.EPERM, errno.EMLINK, errno.ENOTSUP):
            raise
        shutil.copyfile(src, dst)


Progress = Callable[[int], None]


class ClipFetcher:
    """Downloads the parts of one clip (resumable, size-capped, checksummed) and builds it.

    Only the URLs of the clip it is given are ever requested; redirects are not followed.
    """

    def __init__(
        self,
        clips_dir: Path,
        executors: Executors,
        *,
        client: httpx.AsyncClient | None = None,
        ffmpeg: str = "ffmpeg",
    ) -> None:
        self.clips_dir = clips_dir
        self._executors = executors
        self._client = client
        self._ffmpeg = ffmpeg

    def parts_dir(self, template_id: str) -> Path:
        return self.clips_dir / PARTS_SUBDIR / template_id

    def part_path(self, template_id: str, index: int, part: ClipPart) -> Path:
        return self.parts_dir(template_id) / f"{index:03d}{part.suffix()}"

    async def fetch(self, template: Template, progress: Progress, on_building: Callable[[], None]) -> Path:
        clip = template.clip
        if clip is None or clip.origin != "download" or clip.build is None:
            raise ClipNotDownloadable(f"template {template.id} has no downloadable clip")
        final = self.clips_dir / clip.file
        client = self._client or httpx.AsyncClient(
            timeout=httpx.Timeout(READ_TIMEOUT_S, connect=CONNECT_TIMEOUT_S),
            follow_redirects=False,
            headers={"User-Agent": USER_AGENT},
        )
        try:
            paths = []
            for i, part in enumerate(clip.parts):
                path = self.part_path(template.id, i, part)
                for attempt in range(1, MAX_ATTEMPTS + 1):
                    try:
                        await self._download(client, part, path, progress)
                        break
                    except RetryLater as busy:
                        if attempt == MAX_ATTEMPTS:
                            raise FetchFailed(
                                f"{part.url}: the server is busy (HTTP 429/503); try later"
                            ) from None
                        await asyncio.sleep(busy.after_s)
                paths.append(path)
        finally:
            if self._client is None:
                await client.aclose()
        on_building()
        await self._build(template.id, clip.build, paths, final)
        await self._executors.run_upload(_rmtree, self.parts_dir(template.id))
        with contextlib.suppress(OSError):  # the last fetch leaves no empty .parts behind
            await self._executors.run_upload((self.clips_dir / PARTS_SUBDIR).rmdir)
        return final

    async def _verified(self, path: Path, part: ClipPart) -> bool:
        if await self._executors.run_upload(sha256_file, path) == part.sha256:
            return True
        await self._executors.run_upload(_unlink, path)
        return False

    async def _resume_from(self, part: ClipPart, path: Path, progress: Progress) -> int | None:
        """Bytes of the part already on disk; None when the whole part is there and checks."""
        have = await self._executors.run_upload(_size, path)
        if have > part.size:
            await self._executors.run_upload(_unlink, path)
            have = 0
        if have == part.size:
            if await self._verified(path, part):
                progress(part.size)
                return None
            have = 0
        progress(have)
        return have

    async def _download(
        self, client: httpx.AsyncClient, part: ClipPart, path: Path, progress: Progress
    ) -> None:
        have = await self._resume_from(part, path, progress)
        if have is None:
            return
        base = part.range_start or 0
        # Always a range request, the whole file included: some hosts (Wikimedia's) answer
        # plain GETs of large media with 429 but serve ranges.
        headers = {"Range": f"bytes={base + have}-{base + part.size - 1}"}
        async with client.stream("GET", part.url, headers=headers) as response:
            if response.status_code in (429, 503):
                raise RetryLater(_retry_after(response.headers.get("retry-after")))
            if response.status_code == 206:
                if not response.headers.get("content-range", "").startswith(f"bytes {base + have}-"):
                    raise FetchFailed(f"{part.url}: the server sent a different range")
            elif response.status_code == 200:
                if part.range_start:
                    raise FetchFailed(f"{part.url}: the server ignored the byte range")
                progress(-have)  # no resume support: start over
                have = 0
            else:
                raise FetchFailed(f"{part.url}: HTTP {response.status_code}")
            received = await self._save(response, part, path, have, progress)
        if received != part.size:
            raise FetchFailed(
                f"{part.url}: got {received} of {part.size} bytes (run the fetch again to resume)"
            )
        if not await self._verified(path, part):
            raise ChecksumMismatch(f"{part.url}: sha256 does not match the manifest; the file was removed")

    async def _save(
        self, response: httpx.Response, part: ClipPart, path: Path, have: int, progress: Progress
    ) -> int:
        """Append the body to the part file in the upload pool; the bytes it now holds."""
        handle: Any = await self._executors.run_upload(_open_part, path, append=have > 0)
        buffer = bytearray()
        received = have
        try:
            async for chunk in response.aiter_bytes():
                received += len(chunk)
                if received > part.size:  # the size cap: stop at the first byte over it
                    await self._executors.run_upload(_close, handle)
                    handle = None
                    await self._executors.run_upload(_unlink, path)
                    raise SizeExceeded(f"{part.url}: more than the expected {part.size} bytes; removed")
                buffer += chunk
                progress(len(chunk))
                if len(buffer) >= CHUNK:
                    await self._executors.run_upload(_write, handle, bytes(buffer))
                    buffer.clear()
        finally:  # keep what arrived (also on a broken connection): the next fetch resumes
            if handle is not None:
                if buffer:
                    await self._executors.run_upload(_write, handle, bytes(buffer))
                await self._executors.run_upload(_close, handle)
        return received

    def _head(self) -> list[str]:
        return [self._ffmpeg, "-nostdin", "-hide_banner", "-v", "error", "-y", "-protocol_whitelist", "file"]

    def scale_command(self, build: ClipBuild, photo: Path, out: Path) -> list[str]:
        """Stills: one photo to the output size first. ffmpeg drops frames when the input
        size changes inside an image sequence, and camera-trap photos differ in size."""
        return [*self._head(), "-i", str(photo), "-vf", f"scale={build.width}:{build.height}",
                "-c:v", "mjpeg", "-q:v", "2", str(out)]  # fmt: skip

    def build_command(self, build: ClipBuild, parts: Sequence[Path], out: Path) -> list[str] | None:
        """The ffmpeg command that makes the clip, or None for `copy` (LGPL build: native
        encoders only, file protocol only). Stills take the scaled photos (000.jpg, ...)."""
        head = self._head()
        if build.kind == "copy":
            return None
        if build.kind == "remux":
            return [*head, "-itsscale", f"{build.itsscale:g}", "-i", str(parts[0]),
                    "-map", "0:v:0", "-c", "copy", "-movflags", "+faststart", str(out)]  # fmt: skip
        if build.kind == "trim":
            return [*head, "-ss", f"{build.start_s:g}", "-i", str(parts[0]), "-t", f"{build.duration_s:g}",
                    "-map", "0:v:0", "-c", "copy", "-movflags", "+faststart", str(out)]  # fmt: skip
        assert build.hold_s is not None  # validated by ClipBuild  # noqa: S101
        pattern = parts[0].parent / "%03d.jpg"
        return [*head, "-framerate", f"1/{build.hold_s:g}", "-start_number", "0", "-i", str(pattern),
                "-vf", "fps=5,format=yuv420p",
                "-c:v", "mpeg4", "-q:v", "3", "-movflags", "+faststart", str(out)]  # fmt: skip

    async def _build(self, template_id: str, build: ClipBuild, parts: Sequence[Path], final: Path) -> None:
        tmp = final.with_name(f".{final.stem}.{secrets.token_hex(4)}{final.suffix}")
        scaled = self.parts_dir(template_id) / "scaled"
        try:
            if build.kind == "stills":
                await self._executors.run_upload(scaled.mkdir, parents=True, exist_ok=True)
                inputs = [scaled / f"{i:03d}.jpg" for i in range(len(parts))]
                for photo, out in zip(parts, inputs, strict=True):
                    await self._run_ffmpeg(self.scale_command(build, photo, out), template_id)
                parts = inputs
            command = self.build_command(build, parts, tmp)
            if command is None:
                await self._executors.run_upload(_link_or_copy, parts[0], tmp)
            else:
                await self._run_ffmpeg(command, template_id)
            await self._executors.run_upload(os.replace, tmp, final)
        finally:
            await self._executors.run_upload(_unlink, tmp)
            await self._executors.run_upload(_rmtree, scaled)

    async def _run_ffmpeg(self, command: list[str], template_id: str) -> None:
        try:
            proc = await asyncio.create_subprocess_exec(
                *command, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )  # fmt: skip
        except OSError as exc:
            raise FetchFailed(f"ffmpeg could not be started: {exc.strerror}") from None
        try:
            async with asyncio.timeout(FFMPEG_TIMEOUT_S):
                _, stderr = await proc.communicate()
        except TimeoutError:
            proc.kill()
            await proc.wait()
            raise FetchFailed(f"building the {template_id} clip took over {FFMPEG_TIMEOUT_S:g} s") from None
        except BaseException:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
            raise
        if proc.returncode != 0:
            tail = stderr.decode(errors="replace").strip().splitlines()[-3:]
            raise FetchFailed(f"building the {template_id} clip failed: {' / '.join(tail)[:300]}")


# --- the service --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RunResult:
    template_id: str
    stream_id: str
    run_id: str
    mode: RunMode
    reused_stream: bool
    already_running: bool
    status: StreamStatus | None  # None: the run is not in memory (it already finished)


@dataclass(slots=True)
class _Job:
    status: FetchStatus
    task: asyncio.Task[None] | None = None


LockFor = Callable[[str], asyncio.Lock]


class TemplateService:
    """The template gallery, clip fetches and template runs (one per app)."""

    def __init__(
        self,
        manifest: Manifest | None,
        *,
        clips_dir: Path,
        executors: Executors,
        clock: Clock,
        client: httpx.AsyncClient | None = None,
        ffmpeg: str = "ffmpeg",
        probe: Callable[[Path], ProbeResult] = probe_video,
        max_concurrent: int = MAX_CONCURRENT_FETCHES,
    ) -> None:
        self.manifest = manifest
        self.clips_dir = clips_dir
        self._executors = executors
        self._clock = clock
        self._probe = probe
        self.fetcher = ClipFetcher(clips_dir, executors, client=client, ffmpeg=ffmpeg)
        self._slots = asyncio.Semaphore(max_concurrent)
        self._jobs: dict[str, _Job] = {}
        self._closed = False

    # --- gallery ---------------------------------------------------------------------------

    def templates(self) -> list[Template]:
        return list(self.manifest.templates) if self.manifest is not None else []

    def get(self, template_id: str) -> Template:
        if self.manifest is None:
            raise TemplateNotFound(f"template {template_id} (no demos/manifest.json on this server)")
        return self.manifest.get(template_id)

    def clip_path(self, template: Template) -> Path | None:
        return self.clips_dir / template.clip.file if template.clip is not None else None

    async def clip_available(self, template: Template) -> bool:
        path = self.clip_path(template)
        return path is not None and await self._executors.run_upload(_size, path) > 0

    async def availability(self) -> dict[str, bool]:
        return {t.id: await self.clip_available(t) for t in self.templates()}

    def fetch_hint(self, template: Template) -> str:
        clip = template.clip
        if clip is not None and clip.origin == "generated":
            return f"record it with `{clip.generate}`"
        return FETCH_HINT.format(id=template.id)

    # --- fetch -----------------------------------------------------------------------------

    async def fetch_status(self, template_id: str) -> FetchStatus:
        template = self.get(template_id)
        job = self._jobs.get(template_id)
        if job is not None and job.status.state in ("queued", "downloading", "building"):
            return job.status
        total = template.clip.download_bytes() if template.clip is not None else 0
        if await self.clip_available(template):
            return FetchStatus(template_id, "done", total, total)
        if job is not None and job.status.state == "failed":
            return job.status
        return FetchStatus(template_id, "idle", 0, total)  # never fetched, or the clip was removed

    async def fetch(self, template_id: str) -> FetchStatus:
        """Start downloading the clip in the background (idempotent: a running or finished
        fetch is reported, not started again)."""
        if self._closed:
            raise ValidationFailed("the app is shutting down")
        template = self.get(template_id)
        clip = template.clip
        if clip is None:
            raise ClipNotDownloadable(f"template {template_id} ships without a clip")
        if clip.origin != "download":
            raise ClipNotDownloadable(
                f"the {template_id} clip is recorded locally: {self.fetch_hint(template)}, "
                f"then it appears as {clip.file} in the demo clips directory"
            )
        current = await self.fetch_status(template_id)
        if current.state in ("queued", "downloading", "building", "done"):
            return current
        status = FetchStatus(
            template_id, "queued", 0, clip.download_bytes(), started_at=self._clock.monotonic()
        )
        job = _Job(status)
        self._jobs[template_id] = job
        job.task = asyncio.create_task(self._fetch_job(template, job), name=f"openspan03-fetch-{template_id}")
        return status

    async def wait_fetch(self, template_id: str) -> FetchStatus:
        """Wait for the running fetch of a template to end (CLI and tests)."""
        job = self._jobs.get(template_id)
        if job is not None and job.task is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.shield(job.task)
        return await self.fetch_status(template_id)

    async def _fetch_job(self, template: Template, job: _Job) -> None:
        def update(**changes: Any) -> None:  # noqa: ANN401
            job.status = replace(job.status, **changes)

        def progress(n: int) -> None:
            update(bytes_done=max(0, job.status.bytes_done + n))

        try:
            async with self._slots:
                update(state="downloading")
                await self.fetcher.fetch(template, progress, lambda: update(state="building"))
            update(state="done", finished_at=self._clock.monotonic())
            _log.info("demo clip %s fetched", template.id)
        except asyncio.CancelledError:
            update(state="failed", error="cancelled", finished_at=self._clock.monotonic())
            raise
        except OpenSpan03Error as exc:
            update(state="failed", error=str(exc), finished_at=self._clock.monotonic())
            _log.warning("demo clip %s: %s", template.id, exc)
        except (httpx.HTTPError, OSError) as exc:
            reason = f"{type(exc).__name__}: {exc}"[:300]
            update(state="failed", error=f"download failed ({reason}); run the fetch again to resume",
                   finished_at=self._clock.monotonic())  # fmt: skip
            _log.warning("demo clip %s: %s", template.id, reason)

    async def aclose(self) -> None:
        """Cancel running fetches (their parts stay for a later resume)."""
        self._closed = True
        tasks = [j.task for j in self._jobs.values() if j.task is not None and not j.task.done()]
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    # --- run -------------------------------------------------------------------------------

    async def run(
        self,
        template_id: str,
        *,
        mode: RunMode,
        new_stream: bool,
        store: Store,
        streams: StreamManager,
        uploads: UploadService,
        lock_for: LockFor,
    ) -> RunResult:
        """Watch the template's clip with its asks (module docstring)."""
        template = self.get(template_id)
        clip = self.clip_path(template)
        if clip is None or not await self.clip_available(template):
            name = template.clip.file if template.clip is not None else "none"
            raise ClipMissing(
                f"the {template_id} demo clip ({name}) is not on this server; {self.fetch_hint(template)}"
            )
        stream, reused = (None, False) if new_stream else (await self._existing(store, template), True)
        if stream is None:
            stream, reused = await self._create(template, clip, store, uploads), False
        async with lock_for(stream.id):
            runtime = streams.runtime(stream.id)
            if runtime is not None and not runtime.done:
                return RunResult(template.id, stream.id, runtime.run_id, runtime.run.mode, reused, True,
                                 runtime.status())  # fmt: skip
            asks = await self._asks(store, template, stream)
            async with store.unit_of_work() as uow:
                runs = await uow.runs.list_for_stream(stream.id)
            waiting = _waiting_run(runs, mode)
            if waiting is not None:
                status = await streams.resume(stream, asks, waiting.id)
            else:
                status = await streams.start(stream, asks, mode=mode)
        return RunResult(template.id, stream.id, status.run_id, status.mode, reused, False, status)

    async def _existing(self, store: Store, template: Template) -> Stream | None:
        """The template's stream from an earlier run, if its video is still there."""
        async with store.unit_of_work() as uow:
            for stream in await uow.streams.list_all():
                if stream.name == template.stream_name() and stream.kind is StreamKind.FILE:
                    if stream.uri and await self._executors.run_upload(_size, Path(stream.uri)) > 0:
                        return stream
                    return None
        return None

    async def _create(self, template: Template, clip: Path, store: Store, uploads: UploadService) -> Stream:
        stored = secrets.token_hex(16) + STORED_SUFFIX
        target = uploads.directory / stored
        await self._executors.run_upload(_link_or_copy, clip, target)
        try:
            probed = await self._executors.run_upload(self._probe, target)
            size = await self._executors.run_upload(_size, target)
            now = self._clock.now()
            upload = Upload(
                id=new_id(),
                original_name=clip.name,
                stored_name=stored,
                size_bytes=size,
                format_name=probed.format_name,
                video_codec=probed.video_codec,
                width=probed.width,
                height=probed.height,
                duration_ms=probed.duration_ms,
                created_at=now,
            )
            async with store.unit_of_work() as uow:
                taken = {s.name for s in await uow.streams.list_all()}
                n = 1
                while template.stream_name(n) in taken:
                    n += 1
                stream = Stream(
                    id=new_id(),
                    name=template.stream_name(n),
                    kind=StreamKind.FILE,
                    uri=str(target),
                    cadence_preset=template.cadence_preset,
                    created_at=now,
                )
                await uow.uploads.add(upload)
                await uow.streams.add(stream)
                await uow.uploads.attach(upload.id, stream.id)
                for i, ask in enumerate(template.asks):
                    await uow.asks.add(_ask(stream.id, ask, i, now))
                await uow.commit()
        except BaseException:
            await self._executors.run_upload(_unlink, target)
            raise
        return stream

    async def _asks(self, store: Store, template: Template, stream: Stream) -> list[Ask]:
        """The stream's asks; the template's again if none is enabled (all were deleted)."""
        async with store.unit_of_work() as uow:
            asks = await uow.asks.list_for_stream(stream.id)
            if any(a.enabled and a.spec is not None for a in asks):
                return asks
            now = self._clock.now()
            start = max((a.position for a in asks), default=-1) + 1
            added = [_ask(stream.id, ask, start + i, now) for i, ask in enumerate(template.asks)]
            for a in added:
                await uow.asks.add(a)
            await uow.commit()
        return [*asks, *added]


def _ask(stream_id: str, ask: TemplateAsk, position: int, now: Any) -> Ask:  # noqa: ANN401  # datetime
    return Ask(
        id=new_id(),
        stream_id=stream_id,
        question=ask.question,
        spec=ask.spec,
        enabled=True,
        position=position,
        created_at=now,
    )


def _waiting_run(runs: Sequence[Run], mode: RunMode) -> Run | None:
    """The newest run if it never processed a frame and has not ended (as POST /start does)."""
    if not runs:
        return None
    run = runs[0]
    if run.mode is mode and run.ended_at is None and not run.stats.get("frames"):
        return run
    return None


# --- CLI: demos/fetch ---------------------------------------------------------------------------


def _human(n: int) -> str:
    return f"{n / 1e6:.1f} MB"


async def _cli_fetch(manifest: Manifest, clips_dir: Path, ids: Sequence[str]) -> int:
    from openspan03.clock import SystemClock  # noqa: PLC0415  # the CLI only

    executors = Executors.create(image_threads=1)
    service = TemplateService(manifest, clips_dir=clips_dir, executors=executors, clock=SystemClock())
    failed = 0
    try:
        for template_id in ids:
            template = service.get(template_id)
            if template.clip is None or template.clip.origin != "download":
                print(f"{template_id}: not downloadable ({service.fetch_hint(template)})")
                continue
            status = await service.fetch(template_id)
            while status.state not in ("done", "failed"):
                await asyncio.sleep(1.0)
                status = await service.fetch_status(template_id)
                done, total = _human(status.bytes_done), _human(status.bytes_total)
                print(f"\r{template_id}: {status.state} {done} / {total}", end="", flush=True)
            print(
                f"\r{template_id}: {status.state}" + (f" ({status.error})" if status.error else "") + " " * 20
            )
            failed += status.state == "failed"
    finally:
        await service.aclose()
        executors.shutdown(wait=True)
    return 1 if failed else 0


def main(argv: Sequence[str] | None = None) -> int:
    """`python -m openspan03.services.templates {list|fetch} [ids]` (demos/fetch calls this)."""
    ap = argparse.ArgumentParser(
        prog="demos/fetch", description="Download the demo clips (demos/manifest.json)."
    )
    ap.add_argument("command", choices=("list", "fetch"))
    ap.add_argument("ids", nargs="*", help="template ids (default: every downloadable clip)")
    ap.add_argument("--manifest", type=Path, default=None)
    ap.add_argument("--clips-dir", type=Path, default=None,
                    help="default: $OPENSPAN03_DEMO_CLIPS_DIR, else $OPENSPAN03_DATA_DIR/demos")  # fmt: skip
    args = ap.parse_args(argv)
    path = find_manifest(args.manifest)
    if path is None:
        print("demos/manifest.json not found (use --manifest)", file=sys.stderr)
        return 2
    manifest = load_manifest(path)
    clips_dir = args.clips_dir or Path(
        os.environ.get("OPENSPAN03_DEMO_CLIPS_DIR")
        or Path(os.environ.get("OPENSPAN03_DATA_DIR", "/data")) / CLIPS_SUBDIR
    )
    ids = list(args.ids) or [t.id for t in manifest.templates]
    if args.command == "list":
        for t in manifest.templates:
            present = t.clip is not None and (clips_dir / t.clip.file).is_file()
            size = _human(t.clip.download_bytes()) if t.clip is not None else "-"
            print(f"{t.id:10} {'present' if present else 'missing':8} {size:>9}  {t.name}")
        return 0
    started = time.monotonic()
    code = asyncio.run(_cli_fetch(manifest, clips_dir, ids))
    print(f"clips in {clips_dir} ({time.monotonic() - started:.0f} s)")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
