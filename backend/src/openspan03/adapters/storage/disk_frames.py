"""Frames on disk (plan 2.6 task): a bounded ring per run plus pinned keyframes.

Layout under `root`:

    <run_id>/ring/<t_media_ms:012d>.jpg     recent frames, evicted oldest first
    <run_id>/pinned/<t_media_ms:012d>.jpg   keyframes moved out of the ring; never evicted

A frame's key (`<run_id>/<t:012d>.jpg`, see adapters.storage.fake.frame_key) does not
change when it is pinned. Each run's ring is bounded by media duration (default 10 min)
and by bytes; pinned frames count against neither. Writes go to a hidden temp file
that is renamed into place, so a reader never sees half a frame. On start the ring
index is rebuilt from the directory and leftover temp files are removed.

File work (writes with fsync, reads, pins, sweeps) runs in `executor` (the app's I/O
pool) or, without one, in asyncio's default pool: never on the event loop. A file's
modification time is set from the Clock, so retention follows the app's clock.
"""

from __future__ import annotations

import asyncio
import bisect
import contextlib
import errno
import functools
import logging
import os
import re
import secrets
import shutil
from collections.abc import Callable, Collection, Sequence, Set
from concurrent.futures import Executor, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from openspan03.clock import Clock, SystemClock
from openspan03.errors import NotFound, ValidationFailed
from openspan03.ports.storage import RunFiles, frame_key

_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_KEY = re.compile(r"(?P<run>[A-Za-z0-9][A-Za-z0-9_-]{0,63})/(?P<t>\d{12})\.jpg")
_FRAME_NAME = re.compile(r"(?P<t>\d{12})\.jpg")
_RING, _PINNED = "ring", "pinned"
_NO_SPACE = frozenset({errno.ENOSPC, errno.EDQUOT})
_log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class RingLimits:
    duration_ms: int = 10 * 60 * 1000
    max_bytes: int = 512 * 1024 * 1024

    def __post_init__(self) -> None:
        if self.duration_ms <= 0:
            raise ValueError("duration_ms must be positive")
        if self.max_bytes <= 0:
            raise ValueError("max_bytes must be positive")


@dataclass(frozen=True, slots=True)
class FrameFile:
    """One stored frame file, for the retention passes (services/frame_retention.py)."""

    key: str  # the frame's key: `<run_id>/<t:012d>.jpg`
    run_id: str
    t_media_ms: int
    mtime: float  # from the app's clock (see put)
    size: int
    pinned: bool


@dataclass(frozen=True, slots=True)
class WriteState:
    """How frame writes are going: `failures` counts frames skipped for lack of space since
    the start; the two times (clock.monotonic) are the last failed and the last good write."""

    failures: int
    last_failure_at: float | None
    last_ok_at: float | None


class _Ring:
    """Index of one run's ring: sorted media times and their sizes."""

    def __init__(self) -> None:
        self.times: list[int] = []
        self.sizes: dict[int, int] = {}
        self.bytes = 0

    def add(self, t: int, size: int) -> None:
        if t in self.sizes:
            self.bytes -= self.sizes[t]
        else:
            bisect.insort(self.times, t)
        self.sizes[t] = size
        self.bytes += size

    def remove(self, t: int) -> None:
        size = self.sizes.pop(t, None)
        if size is not None:
            self.bytes -= size
            self.times.remove(t)

    def over(self, limits: RingLimits) -> int | None:
        """The oldest time to evict, or None when the ring is within its limits."""
        if not self.times:
            return None
        if self.times[-1] - self.times[0] > limits.duration_ms or self.bytes > limits.max_bytes:
            return self.times[0]
        return None


def _check_run(run_id: str) -> str:
    if not _RUN_ID.fullmatch(run_id):
        raise ValidationFailed("run id must be 1-64 letters, digits, '-' or '_'")
    return run_id


def _parse_key(key: str) -> tuple[str, int] | None:
    match = _KEY.fullmatch(key)
    return (match["run"], int(match["t"])) if match else None


def _write_atomic(path: Path, data: bytes, mtime: float | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{secrets.token_hex(4)}")
    try:
        with tmp.open("wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if mtime is not None:
            os.utime(tmp, (mtime, mtime))
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _unlink_all(paths: list[Path]) -> None:
    for path in paths:
        path.unlink(missing_ok=True)


class DiskFrameStore:
    """FrameStore on a local directory, with a bounded ring per run and pinning."""

    def __init__(
        self,
        root: Path,
        *,
        limits: RingLimits | None = None,
        clock: Clock | None = None,
        executor: Executor | None = None,
    ) -> None:
        self._root = root
        self._limits = limits or RingLimits()
        self._clock = clock or SystemClock()
        self._executor = executor
        # The disk-use walk (every 30 minutes, possibly millions of files) has its own thread, so
        # it never holds up ring writes on the shared I/O pool.
        self._walker: ThreadPoolExecutor | None = None
        self._rings: dict[str, _Ring] = {}
        self._lock = asyncio.Lock()
        self.write_failures = 0  # frames not kept because the disk was full
        self._last_failure_at: float | None = None
        self._last_ok_at: float | None = None
        root.mkdir(parents=True, exist_ok=True)
        self._recover()

    async def _run[T](self, fn: Callable[..., T], *args: object) -> T:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, functools.partial(fn, *args))

    # ---- paths -------------------------------------------------------------------

    def _path(self, run_id: str, t: int, area: str) -> Path:
        return self._root / run_id / area / f"{t:012d}.jpg"

    # ---- recovery ----------------------------------------------------------------

    def _recover(self) -> None:
        for run_dir in self._root.iterdir():
            if not run_dir.is_dir() or not _RUN_ID.fullmatch(run_dir.name):
                continue
            for area in (_RING, _PINNED):
                for leftover in (run_dir / area).glob(".*.tmp-*"):
                    leftover.unlink(missing_ok=True)
            ring = _Ring()
            for path in (run_dir / _RING).glob("*.jpg"):
                match = _FRAME_NAME.fullmatch(path.name)
                if match:
                    ring.add(int(match["t"]), path.stat().st_size)
            if ring.times:
                self._rings[run_dir.name] = ring
                self._evict(run_dir.name)

    def _evict(self, run_id: str) -> None:
        for path in self._evict_index(run_id):
            path.unlink(missing_ok=True)

    def _evict_index(self, run_id: str) -> list[Path]:
        """Drop the oldest ring entries over the limits; returns their files to delete."""
        ring = self._rings.get(run_id)
        paths: list[Path] = []
        while ring is not None and (t := ring.over(self._limits)) is not None:
            paths.append(self._path(run_id, t, _RING))
            ring.remove(t)
        return paths

    # ---- FrameStore port -----------------------------------------------------------

    async def put(self, run_id: str, t_media_ms: int, jpeg: bytes) -> str:
        _check_run(run_id)
        if t_media_ms < 0:
            raise ValidationFailed("t_media_ms must not be negative")
        mtime = self._clock.now().timestamp()
        try:
            async with self._lock:
                pinned = self._path(run_id, t_media_ms, _PINNED)
                if await self._run(pinned.exists):
                    await self._run(_write_atomic, pinned, jpeg, mtime)
                else:
                    await self._run(_write_atomic, self._path(run_id, t_media_ms, _RING), jpeg, mtime)
                    self._rings.setdefault(run_id, _Ring()).add(t_media_ms, len(jpeg))
                    evicted = self._evict_index(run_id)
                    if evicted:
                        await self._run(_unlink_all, evicted)
            self._last_ok_at = self._clock.monotonic()
        except OSError as exc:
            if exc.errno not in _NO_SPACE:
                raise
            # A full disk must not stop the analysis: the beat goes on without its picture
            # (a frame row that points at it answers 404); the next write tries again.
            self.write_failures += 1
            self._last_failure_at = self._clock.monotonic()
            if self.write_failures == 1 or self.write_failures % 100 == 0:
                _log.warning("frame store: disk full, %d frame(s) not kept so far", self.write_failures)
        return frame_key(run_id, t_media_ms)

    async def get(self, key: str) -> bytes:
        parsed = _parse_key(key)
        if parsed is not None:
            run_id, t = parsed
            for area in (_PINNED, _RING):
                with contextlib.suppress(FileNotFoundError):
                    return await self._run(self._path(run_id, t, area).read_bytes)
        raise NotFound(f"frame {key}")

    async def delete(self, key: str) -> None:
        parsed = _parse_key(key)
        if parsed is None:
            return
        run_id, t = parsed
        async with self._lock:
            await self._run(self._unlink_both, run_id, t)
            if run_id in self._rings:
                self._rings[run_id].remove(t)

    async def delete_run(self, run_id: str) -> int:
        _check_run(run_id)
        async with self._lock:
            return await self._run(self._remove_run, run_id)

    async def pin(self, key: str) -> bool:
        """Move a frame out of the ring so eviction never removes it.

        True when the frame is pinned (now or already); False when it does not exist.
        """
        parsed = _parse_key(key)
        if parsed is None:
            return False
        run_id, t = parsed
        async with self._lock:
            moved = await self._run(self._move_to_pinned, run_id, t)
            if moved is None:
                return False
            if moved and run_id in self._rings:
                self._rings[run_id].remove(t)
            return True

    async def sweep(self, *, max_age_s: float, keep: Set[str] = frozenset()) -> int:
        """Retention: remove every run (ring and pinned) whose newest file is older than
        `max_age_s`, except the runs in `keep`. Returns the number of frames removed."""
        cutoff = self._clock.now().timestamp() - max_age_s
        async with self._lock:
            return await self._run(self._sweep, cutoff, frozenset(keep))

    def write_state(self) -> WriteState:
        return WriteState(self.write_failures, self._last_failure_at, self._last_ok_at)

    @property
    def root(self) -> Path:
        return self._root

    async def scan(
        self,
        *,
        only_runs: Collection[str] | None = None,
        skip_runs: Collection[str] = (),
    ) -> list[FrameFile]:
        """Every frame file, oldest first (by modification time, then key), in a worker
        thread. `only_runs`: just these runs; `skip_runs`: leave these out
        (the runs that are writing now)."""
        return await self._run(
            self._scan,
            frozenset(only_runs) if only_runs is not None else None,
            frozenset(skip_runs),
        )

    async def usage(self, *, since: float) -> dict[str, RunFiles]:
        """Bytes and files per run, and the bytes of kept frames written since `since` (clock
        seconds), from one walk of the directory in its own thread (the disk-use figures)."""
        if self._walker is None:
            self._walker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="openspan03-frames-usage")
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._walker, functools.partial(self._usage, since))

    def close(self) -> None:
        """Stop the disk-use walk's thread (app shutdown): a walk in progress is not waited for."""
        if self._walker is not None:
            self._walker.shutdown(wait=False, cancel_futures=True)
            self._walker = None

    async def remove_files(self, files: Sequence[FrameFile]) -> int:
        """Delete these frame files (retention); returns the bytes freed. A file that is
        gone already counts as nothing; emptied directories are removed."""
        if not files:
            return 0
        async with self._lock:
            return await self._run(self._remove_files, tuple(files))

    # ---- blocking helpers (run in the executor) ---------------------------------------

    def _scan(self, only: frozenset[str] | None, skip: frozenset[str]) -> list[FrameFile]:
        found: list[FrameFile] = []
        # Named runs: just their dirs (retention scans one run at a time; listing all is O(runs^2)).
        run_dirs = self._root.iterdir() if only is None else (self._root / r for r in only if _RUN_ID.fullmatch(r))
        for run_dir in run_dirs:
            run_id = run_dir.name
            if not run_dir.is_dir() or not _RUN_ID.fullmatch(run_id) or run_id in skip:
                continue
            for area in (_RING, _PINNED):
                try:
                    entries = list(os.scandir(run_dir / area))
                except FileNotFoundError:
                    continue
                for entry in entries:
                    match = _FRAME_NAME.fullmatch(entry.name)
                    if match is None:
                        continue
                    try:
                        st = entry.stat()
                    except FileNotFoundError:
                        continue
                    t = int(match["t"])
                    found.append(
                        FrameFile(frame_key(run_id, t), run_id, t, st.st_mtime, st.st_size, area == _PINNED)
                    )
        found.sort(key=lambda f: (f.mtime, f.key))
        return found

    def _usage(self, since: float) -> dict[str, RunFiles]:
        out: dict[str, RunFiles] = {}
        for run_dir in self._root.iterdir():
            run_id = run_dir.name
            if not run_dir.is_dir() or not _RUN_ID.fullmatch(run_id):
                continue
            size = files = recent = 0
            oldest: float | None = None
            for area in (_RING, _PINNED):
                try:
                    entries = list(os.scandir(run_dir / area))
                except FileNotFoundError:
                    continue
                for entry in entries:
                    if _FRAME_NAME.fullmatch(entry.name) is None:
                        continue
                    try:
                        st = entry.stat()
                    except FileNotFoundError:
                        continue
                    size += st.st_size
                    files += 1
                    oldest = st.st_mtime if oldest is None else min(oldest, st.st_mtime)
                    if area == _PINNED and st.st_mtime >= since:
                        recent += st.st_size
            out[run_id] = RunFiles(size, files, recent, oldest)
        return out

    def _remove_files(self, files: tuple[FrameFile, ...]) -> int:
        freed = 0
        runs: set[str] = set()
        for f in files:
            path = self._path(f.run_id, f.t_media_ms, _PINNED if f.pinned else _RING)
            try:
                size = path.stat().st_size
                path.unlink()
                freed += size
            except FileNotFoundError:
                pass
            if not f.pinned and f.run_id in self._rings:
                self._rings[f.run_id].remove(f.t_media_ms)
            runs.add(f.run_id)
        for run_id in runs:
            for area in (_RING, _PINNED, ""):
                with contextlib.suppress(OSError):  # not empty: stays
                    (self._root / run_id / area if area else self._root / run_id).rmdir()
            if run_id in self._rings and not self._rings[run_id].times:
                del self._rings[run_id]
        return freed

    def _unlink_both(self, run_id: str, t: int) -> None:
        self._path(run_id, t, _PINNED).unlink(missing_ok=True)
        self._path(run_id, t, _RING).unlink(missing_ok=True)

    def _move_to_pinned(self, run_id: str, t: int) -> bool | None:
        """True: moved now; False: already pinned; None: no such frame."""
        pinned = self._path(run_id, t, _PINNED)
        if pinned.exists():
            return False
        ring_path = self._path(run_id, t, _RING)
        if not ring_path.exists():
            return None
        pinned.parent.mkdir(parents=True, exist_ok=True)
        os.replace(ring_path, pinned)  # same file system: atomic
        return True

    def _sweep(self, cutoff: float, keep: frozenset[str]) -> int:
        removed = 0
        for run_dir in list(self._root.iterdir()):
            run_id = run_dir.name
            if not run_dir.is_dir() or not _RUN_ID.fullmatch(run_id) or run_id in keep:
                continue
            mtimes = [p.stat().st_mtime for p in run_dir.rglob("*.jpg")]
            if not mtimes or max(mtimes) < cutoff:
                removed += self._remove_run(run_id)
        return removed

    # ---- extras beyond the port ------------------------------------------------------

    def ring_bytes(self, run_id: str) -> int:
        ring = self._rings.get(run_id)
        return ring.bytes if ring else 0

    def ring_span_ms(self, run_id: str) -> int:
        ring = self._rings.get(run_id)
        return ring.times[-1] - ring.times[0] if ring and ring.times else 0

    def _remove_run(self, run_id: str) -> int:
        run_dir = self._root / run_id
        count = sum(1 for area in (_RING, _PINNED) for _ in (run_dir / area).glob("*.jpg"))
        shutil.rmtree(run_dir, ignore_errors=True)
        self._rings.pop(run_id, None)
        return count
