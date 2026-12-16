"""What the data disk is doing, as health data (findings F10 and F11).

`StorageHealth` answers three questions about the volume that holds the frames:

- Are frame writes failing? The frame store records every write that fails for lack of
  space and the last one that worked (adapters.storage.disk_frames.WriteState). Writes
  count as failing from the first failure until a write has worked again and
  `clear_after_s` (3 s) have passed since the last failure, so a disk that hovers at
  full does not flap. While they fail, `problem()` and `note()` say so: the stream runtime
  asks them at every beat (StreamManager hands them in as optional problems), so the stream
  shows `degraded` with the note `disk_full` within one beat, and drops it when writes work.
- How much is free? `refresh()` reads the volume's free space in a worker thread; the
  status shows it with a warning threshold before the disk is full (`warn_free_percent`,
  default 10 %).
- What does the emergency pass do? `services.frame_retention` frees the oldest frames when
  free space falls under `low_water_percent` (default 5 %), down to `high_water_percent`
  (default 8 %); its counters live here so system status shows them in one place.

The marks are percentages of the volume with an absolute ceiling each (`min(percent, ceiling)`):
5 % of a 4 TB disk is 200 GB, far more than anyone wants kept free for Open-Span-03's sake, while on
a small disk the percentage is the lower of the two and the same defaults still fit. The emergency
pass also refuses to delete when Open-Span-03's own frames could not reach the target (the disk is
being filled by something else) and keeps frames younger than a floor: both are explained in
services/frame_retention.py; their verdict is the status `note` kept here.
"""

from __future__ import annotations

import asyncio
import contextlib
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal, Protocol

from openspan03.adapters.storage.disk_frames import WriteState
from openspan03.clock import Clock
from openspan03.services.health_cause import HealthNote

DISK_FULL = "disk_full"
StorageLevel = Literal["ok", "low", "full", "unknown"]


@dataclass(frozen=True, slots=True)
class StorageConfig:
    warn_free_percent: float = 10.0  # status shows `low` under this much free space
    low_water_percent: float = 5.0  # the emergency pass starts under this
    high_water_percent: float = 8.0  # ... and frees frames until this much is free
    check_s: float = 30.0  # between looks at the volume (and emergency passes)
    clear_after_s: float = 3.0  # writes failing ends this long after the last failure
    emergency: bool = True  # off-switch of the emergency pass
    last_resort: bool = False  # the emergency pass may also delete frames events or notes use
    age_pass_s: float = 3600.0  # between passes that apply each stream's `retention_days`
    chunk: int = 500  # files looked at per database question
    # Absolute ceilings of the three marks (bytes): the mark is min(percent of the volume, ceiling).
    low_water_max_bytes: int = 20 * 10**9
    high_water_max_bytes: int = 30 * 10**9
    warn_max_bytes: int = 50 * 10**9
    keep_recent_hours: float = 24.0  # the emergency pass never deletes frames younger than this (0: no floor)
    delete_anyway: bool = False  # delete even when Open-Span-03's frames could not reach the high-water mark
    pass_max_frames: int = 20_000  # one emergency pass deletes at most this many frames ...
    pass_max_bytes: int = 10 * 10**9  # ... or bytes; the next check continues
    recheck_s: float = 300.0  # after a pass that decided not to delete, look again after this long

    def low_bytes(self, total: int) -> int:
        return min(int(total * self.low_water_percent / 100.0), self.low_water_max_bytes)

    def high_bytes(self, total: int) -> int:
        return min(int(total * self.high_water_percent / 100.0), self.high_water_max_bytes)

    def warn_bytes(self, total: int) -> int:
        return min(int(total * self.warn_free_percent / 100.0), self.warn_max_bytes)

    def __post_init__(self) -> None:
        if not 0 < self.low_water_percent < self.high_water_percent <= self.warn_free_percent <= 50:
            raise ValueError(
                "disk thresholds must satisfy 0 < low-water < high-water <= warn <= 50 (percent free)"
            )
        if min(self.check_s, self.clear_after_s, self.age_pass_s, self.recheck_s) <= 0 or self.chunk < 1:
            raise ValueError("disk intervals must be positive")
        if not 0 < self.low_water_max_bytes < self.high_water_max_bytes <= self.warn_max_bytes:
            raise ValueError("disk ceilings must satisfy 0 < low-water < high-water <= warn (bytes)")
        if self.keep_recent_hours < 0 or self.pass_max_frames < 1 or self.pass_max_bytes < 1:
            raise ValueError("disk keep-recent hours must be >= 0 and the pass caps >= 1")


@dataclass(frozen=True, slots=True)
class DiskUsage:
    total: int
    free: int

    @property
    def free_percent(self) -> float:
        return 100.0 * self.free / self.total if self.total else 0.0


class WriteStateSource(Protocol):
    def write_state(self) -> WriteState: ...


@dataclass(slots=True)
class EmergencyStats:
    """What the emergency pass has done since the app started."""

    passes: int = 0
    frames_deleted: int = 0
    bytes_freed: int = 0
    last_resort_frames: int = 0  # frames of events or notes (only with `last_resort`)
    last_at: datetime | None = None
    last_result: str | None = None  # one plain sentence


@dataclass(frozen=True, slots=True)
class DiskNote:
    """Why the emergency pass is not (or not fully) helping: a code, one plain sentence."""

    code: str
    text: str
    since: datetime


OTHER_DATA = (
    "disk_full_other_data"  # Open-Span-03's frames are too few to matter: something else fills the disk
)
RECENT_FLOOR = "disk_recent_floor"  # the keep-recent floor stops the pass short of its target


@dataclass(slots=True)
class AgeStats:
    """What the age pass (each stream's `retention_days`) has done since the app started."""

    passes: int = 0
    runs: int = 0
    frames_deleted: int = 0
    bytes_freed: int = 0
    last_at: datetime | None = None
    last_failure: str | None = None  # the last age pass failed: its error (None after a clean pass)
    last_failure_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class StorageSnapshot:
    level: StorageLevel
    path: str
    total_bytes: int | None
    free_bytes: int | None
    free_percent: float | None
    warn_free_percent: float
    low_water_percent: float
    high_water_percent: float
    warn_free_bytes: int | None
    low_water_bytes: int | None
    high_water_bytes: int | None
    keep_recent_hours: float
    delete_anyway: bool
    note: DiskNote | None
    writes_failing: bool
    frames_skipped: int
    emergency_enabled: bool
    last_resort: bool
    emergency: EmergencyStats
    age: AgeStats


def read_usage(path: Path) -> DiskUsage:
    usage = shutil.disk_usage(path)
    return DiskUsage(total=usage.total, free=usage.free)


def human_bytes(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1000 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" or size >= 100 else f"{size:.1f} {unit}"
        size /= 1000
    raise AssertionError("unreachable")  # pragma: no cover


class StorageHealth:
    def __init__(
        self,
        store: WriteStateSource,
        clock: Clock,
        path: Path,
        config: StorageConfig | None = None,
        *,
        gauge: Callable[[Path], DiskUsage] = read_usage,
    ) -> None:
        self._store = store
        self._clock = clock
        self._path = path
        self.config = config or StorageConfig()
        self._gauge = gauge
        self.usage: DiskUsage | None = None
        self.emergency = EmergencyStats()
        self.age = AgeStats()
        self.note_now: DiskNote | None = None  # set by the emergency pass (frame_retention)

    async def refresh(self) -> DiskUsage | None:
        """Read the volume's free space (a worker thread); keeps the last reading on failure."""
        with contextlib.suppress(OSError):
            self.usage = await asyncio.to_thread(self._gauge, self._path)
        return self.usage

    def writes_failing(self) -> bool:
        state = self._store.write_state()
        failed = state.last_failure_at
        if failed is None:
            return False
        if state.last_ok_at is None or state.last_ok_at < failed:
            return True
        return self._clock.monotonic() - failed < self.config.clear_after_s

    def problem(self) -> str | None:
        """The line for the stream's `reason` (the runtime's optional problems)."""
        return "data disk full: frames are not being kept" if self.writes_failing() else None

    def note(self) -> HealthNote | None:
        if not self.writes_failing():
            return None
        state = self._store.write_state()
        usage = self.usage
        space = f" ({human_bytes(usage.free)} free of {human_bytes(usage.total)})" if usage else ""
        raw = (
            f"No space left on device (ENOSPC): {state.failures} frame(s) skipped since the app started; "
            f"emergency pass {'on' if self.config.emergency else 'off'}, "
            f"low-water mark {self.config.low_water_percent:g} % free "
            f"(at most {human_bytes(self.config.low_water_max_bytes)})"
        )
        return HealthNote(
            DISK_FULL,
            f"The data disk is full{space}: new frames are skipped, so new events have no picture. "
            "The analysis goes on; frames are kept again as soon as there is space.",
            raw,
        )

    def snapshot(self) -> StorageSnapshot:
        cfg, usage = self.config, self.usage
        failing = self.writes_failing()
        level: StorageLevel = "unknown"
        if failing:
            level = "full"
        elif usage is not None:
            level = "low" if usage.free < cfg.warn_bytes(usage.total) else "ok"
        return StorageSnapshot(
            level=level,
            path=str(self._path),
            total_bytes=usage.total if usage else None,
            free_bytes=usage.free if usage else None,
            free_percent=round(usage.free_percent, 2) if usage else None,
            warn_free_percent=cfg.warn_free_percent,
            low_water_percent=cfg.low_water_percent,
            high_water_percent=cfg.high_water_percent,
            warn_free_bytes=cfg.warn_bytes(usage.total) if usage else None,
            low_water_bytes=cfg.low_bytes(usage.total) if usage else None,
            high_water_bytes=cfg.high_bytes(usage.total) if usage else None,
            keep_recent_hours=cfg.keep_recent_hours,
            delete_anyway=cfg.delete_anyway,
            note=self.note_now,
            writes_failing=failing,
            frames_skipped=self._store.write_state().failures,
            emergency_enabled=cfg.emergency,
            last_resort=cfg.last_resort,
            emergency=self.emergency,
            age=self.age,
        )
