"""Disk use per stream (task: retention on live runs), computed in the background and cached.

Every `interval_s` (30 minutes; the first time a minute after start) one refresh collects:

- **Frames on disk**: one walk of the frame directory in a worker thread (bytes and files per run,
  and the bytes of kept frames written in the last 24 hours). The ring of each run is a bounded
  constant (10 minutes), so it counts in the bytes but not in the growth.
- **Database share, about**: rows per stream of `decisions`, `events`, `localizations` and
  `frames` times the measured average row size of each table (its size on disk with indexes,
  divided by the planner's row estimate), plus memory notes the same way. Rows are counted by
  index per run and kept between refreshes: a run is counted in full once (at the first refresh,
  and again after retention trimmed it), and after that only its new rows. A run that ended and
  was not trimmed is never counted again. No COUNT over a whole table, no walk per request.
- **Growth per day**: what the stream added in the last 24 hours of wall time (kept frames written,
  rows of the runs that were running then, by media time back from each run's head). A stream with
  less than 24 hours of data is scaled up from what it has, once it has at least an hour; before
  that the figure is null ("not measured yet").
- **Oldest data kept**: the oldest kept decision or frame of the stream.

The API returns the last snapshot with its time (`as_of`): figures are at most one interval old.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Protocol

from openspan03.clock import Clock
from openspan03.ports.repositories import Store
from openspan03.ports.retention import COUNTED_TABLES, CountedTable, RetentionRepository, RunInfo, TableSize
from openspan03.ports.storage import RunFiles

_log = logging.getLogger(__name__)

DAY = timedelta(hours=24)
MIN_MEASURED = timedelta(hours=1)  # less data than this: no rate yet
SETTLE_MS = 60_000  # rows of a live run younger than this (media time) may still be in the writer


class FrameUsageSource(Protocol):
    async def usage(self, *, since: float) -> dict[str, RunFiles]: ...


@dataclass(frozen=True, slots=True)
class StreamUsage:
    stream_id: str
    name: str
    retention_days: int | None
    frames_bytes: int
    frame_files: int
    database_bytes: int  # about: rows x average row size
    rows: dict[str, int]
    per_day_bytes: int | None  # None: not measured yet
    measured_hours: float | None  # the span the rate comes from (24, or less for a new stream)
    oldest_at: datetime | None

    @property
    def total_bytes(self) -> int:
        return self.frames_bytes + self.database_bytes


@dataclass(frozen=True, slots=True)
class UsageSnapshot:
    as_of: datetime
    took_s: float
    streams: list[StreamUsage]
    frames_bytes: int  # the whole frame directory
    unattributed_frames_bytes: int  # frames of runs the database no longer has
    database_bytes: int  # the whole database


@dataclass(slots=True)
class _Count:
    rows: int
    upto_ms: int | None  # counted up to this media time (None: the whole run, which ended)
    mark: int | None  # the run's retention mark when counted


@dataclass(slots=True)
class _Cache:
    counts: dict[tuple[str, str], _Count] = field(default_factory=dict)


class StorageUsage:
    def __init__(
        self,
        repo: RetentionRepository,
        store: Store,
        clock: Clock,
        *,
        files: FrameUsageSource | None,
        interval_s: float = 1800.0,
        first_delay_s: float = 60.0,
        heads: Callable[[], Mapping[str, int]] = dict,
    ) -> None:
        self._repo = repo
        self._store = store
        self._clock = clock
        self._files = files
        self.interval_s = interval_s
        self.first_delay_s = first_delay_s
        self._heads = heads  # run id -> newest media time of the runs the engine is running now
        self._cache = _Cache()
        self.snapshot: UsageSnapshot | None = None
        self.refreshes = 0

    async def run(self) -> None:
        await asyncio.sleep(self.first_delay_s)
        while True:
            try:
                await self.refresh()
            except asyncio.CancelledError:
                raise
            except Exception:
                _log.exception("disk use per stream: refresh failed")
            await asyncio.sleep(self.interval_s)

    def per_stream(self) -> dict[str, StreamUsage]:
        snap = self.snapshot
        return {} if snap is None else {s.stream_id: s for s in snap.streams}

    async def refresh(self) -> UsageSnapshot:
        started = time.monotonic()
        now = self._clock.now()
        since = now - DAY
        files = await self._files.usage(since=since.timestamp()) if self._files is not None else {}
        runs = await self._repo.usage_runs()
        live = self._heads()
        marks = await self._repo.run_trims([r.run_id for r in runs])
        sizes = await self._repo.table_sizes()
        notes = await self._repo.note_counts(since=since)
        oldest = await self._repo.oldest_kept()
        async with self._store.unit_of_work() as uow:
            streams = await uow.streams.list_all()
        known = {r.run_id for r in runs}
        rows: dict[str, dict[str, int]] = {}
        recent: dict[str, dict[str, int]] = {}
        frames_by_stream: dict[str, RunFiles] = {}
        for run in runs:
            head = max(run.head_ms, live.get(run.run_id, -1))
            mark = marks[run.run_id].trimmed_to_ms if run.run_id in marks else None
            per = rows.setdefault(run.stream_id, {})
            last = recent.setdefault(run.stream_id, {})
            for table in COUNTED_TABLES:
                per[table] = per.get(table, 0) + await self._count(table, run, head, mark)
                n = await self._recent(table, run, head, now)
                if n:
                    last[table] = last.get(table, 0) + n
            f = files.get(run.run_id)
            if f is not None:
                was = frames_by_stream.get(run.stream_id, RunFiles())
                frames_by_stream[run.stream_id] = RunFiles(
                    was.bytes + f.bytes, was.files + f.files, was.recent_pinned_bytes + f.recent_pinned_bytes
                )
        self._cache.counts = {k: v for k, v in self._cache.counts.items() if k[1] in known}
        avg = {name: _average(size) for name, size in sizes.items()}
        out: list[StreamUsage] = []
        for stream in streams:
            per = rows.get(stream.id, {})
            total_notes, recent_notes = notes.get(stream.id, (0, 0))
            db = sum(int(n * avg.get(t, 0.0)) for t, n in per.items()) + int(
                total_notes * avg.get("notes", 0.0)
            )
            day_db = sum(int(n * avg.get(t, 0.0)) for t, n in recent.get(stream.id, {}).items())
            day_db += int(recent_notes * avg.get("notes", 0.0))
            f = frames_by_stream.get(stream.id, RunFiles())
            rate, hours = _rate(day_db + f.recent_pinned_bytes, oldest.get(stream.id), stream.created_at, now)
            out.append(
                StreamUsage(
                    stream_id=stream.id,
                    name=stream.name,
                    retention_days=stream.retention_days,
                    frames_bytes=f.bytes,
                    frame_files=f.files,
                    database_bytes=db,
                    rows={**per, "notes": total_notes},
                    per_day_bytes=rate,
                    measured_hours=hours,
                    oldest_at=oldest.get(stream.id),
                )
            )
        out.sort(key=lambda s: (-s.total_bytes, s.name))
        snap = UsageSnapshot(
            as_of=now,
            took_s=round(time.monotonic() - started, 3),
            streams=out,
            frames_bytes=sum(f.bytes for f in files.values()),
            unattributed_frames_bytes=sum(f.bytes for run_id, f in files.items() if run_id not in known),
            database_bytes=sizes["database"].bytes if "database" in sizes else 0,
        )
        self.snapshot = snap
        self.refreshes += 1
        _log.info(
            "disk use per stream: %d stream(s), frames %d B, database %d B, in %.2f s",
            len(out),
            snap.frames_bytes,
            snap.database_bytes,
            snap.took_s,
        )
        return snap

    async def _count(self, table: CountedTable, run: RunInfo, head: int, mark: int | None) -> int:
        """The run's rows of `table`: counted in full once (and after retention trimmed the run),
        then only the rows added since."""
        key = (table, run.run_id)
        cached = self._cache.counts.get(key)
        ended = run.ended_at is not None
        upto = None if ended else head - SETTLE_MS
        if cached is not None and cached.mark == mark:
            if cached.upto_ms is None:
                return cached.rows  # an ended run, counted after it ended
            if upto is not None and upto <= cached.upto_ms:
                return cached.rows
            more = await self._repo.count_rows(table, run.run_id, after_ms=cached.upto_ms, upto_ms=upto)
            cached.rows += more
            cached.upto_ms = upto
            return cached.rows
        rows = await self._repo.count_rows(table, run.run_id, after_ms=None, upto_ms=upto)
        self._cache.counts[key] = _Count(rows, upto, mark)
        return rows

    async def _recent(self, table: CountedTable, run: RunInfo, head: int, now: datetime) -> int:
        """Rows the run added in the last 24 hours of wall time, by media time back from its head
        (media time and wall time run together within a run; outages only make it smaller)."""
        since = now - DAY
        end = run.ended_at or now
        if end <= since or head < 0:
            return 0
        overlap_ms = int((end - max(run.started_at, since)).total_seconds() * 1000)
        if overlap_ms <= 0:
            return 0
        return await self._repo.count_rows(table, run.run_id, after_ms=head - overlap_ms, upto_ms=None)


def _average(size: TableSize) -> float:
    if size.row_bytes is not None:
        return size.row_bytes
    return size.bytes / size.rows if size.rows > 0 else 0.0


def _rate(
    day_bytes: int, oldest: datetime | None, created: datetime, now: datetime
) -> tuple[int | None, float | None]:
    """Bytes a day from what the last 24 hours added; a stream with less history than that is
    scaled up from what it has (at least an hour of it), else None."""
    span = now - (oldest if oldest is not None else created)
    if span >= DAY:
        return day_bytes, 24.0
    if span < MIN_MEASURED:
        return None, None
    hours = span.total_seconds() / 3600.0
    return int(day_bytes * 24.0 / hours), round(hours, 2)
