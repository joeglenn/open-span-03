"""Retention and disk-use port: the statements the retention pass and the storage figures need.

Implementations: adapters.persistence.retention_repo (PostgreSQL) and
adapters.persistence.retention_fake (in memory, for tests). Every deleting method takes the
stream id and the cutoff (domain.retention.retention_cutoff of that stream's own setting) and
touches only rows of that stream's runs that are older than the cutoff; `dry_run` counts the
same rows (at most `limit`) and changes nothing.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

from openspan03.domain.retention import RunTrim, TrimBatch, TrimRun

CountedTable = Literal["decisions", "events", "localizations", "frames"]
COUNTED_TABLES: tuple[CountedTable, ...] = ("decisions", "events", "localizations", "frames")


@dataclass(frozen=True, slots=True)
class RunInfo:
    """A run as the disk-use figures see it: `head_ms` is the newest media time it stored."""

    run_id: str
    stream_id: str
    started_at: datetime
    ended_at: datetime | None
    head_ms: int


@dataclass(frozen=True, slots=True)
class TableSize:
    """A table's bytes on disk (with indexes and TOAST; a partitioned table with its
    partitions) and the planner's row estimate."""

    bytes: int
    rows: int
    # Bytes a live row really takes (row and indexes), without the free space deleted rows left
    # in the files; None: not known (no statistics yet), use bytes / rows.
    row_bytes: float | None = None


class RetentionRepository(Protocol):
    # --- the mark where a run's kept history starts ---------------------------------------

    async def advance_trims_from_frames(self, stream_id: str, *, before: datetime, now: datetime) -> int:
        """Move each run's mark of this stream up to its newest kept frame older than `before`
        (never back); returns the runs whose mark moved. Kept frames carry their wall time, so
        this also gives a mark to runs whose old decisions went before the mark existed."""
        ...

    async def trim_runs(
        self, stream_id: str, *, before: datetime, alerts_before: datetime | None = None
    ) -> list[TrimRun]:
        """The stream's runs with history older than `before`: ended before it (all of it), or
        with a mark whose wall time is older than it (with `alerts_before`: counting the
        unacknowledged alerts older than that as removable, as trim_events does)."""
        ...

    async def run_trims(self, run_ids: Sequence[str]) -> dict[str, RunTrim]: ...

    async def marked_runs(self) -> list[tuple[str, str, int]]:
        """(run id, stream id, trimmed_to_ms) of every run with a mark whose stream keeps a
        retention: the frame files at or before the mark are checked for leftovers."""
        ...

    # --- deletes, one bounded statement each ------------------------------------------------
    # Every deleting (or mark-writing) statement checks the stream's own row as well (S1): it
    # removes nothing unless the stream still keeps a retention that allows `before` at `now`
    # (domain.retention.allows; adapters/persistence/retention_sql.STREAM_ALLOWS).

    async def trim_events(
        self,
        stream_id: str,
        run: TrimRun,
        *,
        before: datetime,
        now: datetime,
        limit: int,
        dry_run: bool = False,
        alerts_before: datetime | None = None,
        alert_extra_days: int = 0,
    ) -> TrimBatch:
        """Events of `run` (a run of this stream) that ended at or before its mark (all of a
        `whole` run), oldest first. Never removed (domain.retention.event_is_kept): a standing
        change that has not ended (it is still going on) and the newest standing change of each ask
        and state (the state readers read it: a latch, an ask's last state). An alert nobody has
        acknowledged is removed only when `alerts_before` is given (domain.retention.alert_cutoff),
        the alert is provably older than it (its run ended before it, or a kept frame of the run at
        or after the alert's media time is older than it: media time and wall time grow together),
        and the stream's own row allows `alerts_before` plus `alert_extra_days` at `now`
        (retention_sql.STREAM_ALLOWS_ALERTS); otherwise it stays."""
        ...

    async def trim_localizations(
        self,
        stream_id: str,
        run: TrimRun,
        *,
        before: datetime,
        now: datetime,
        limit: int,
        dry_run: bool = False,
    ) -> TrimBatch: ...

    async def trim_frames(
        self, stream_id: str, *, before: datetime, now: datetime, limit: int, dry_run: bool = False
    ) -> TrimBatch:
        """Kept-frame rows of the stream's runs with a wall time before `before` that no event and
        no note points to any more; `files` are their store keys, to remove after the rows."""
        ...

    async def count_older(
        self, stream_id: str, *, before: datetime, cap: int, alerts_before: datetime | None = None
    ) -> dict[str, int]:
        """What retention would remove of the stream with the cutoff `before`, per kind
        (decisions, events, localizations, frames), each counted up to `cap`; nothing is written.
        A run without a mark is counted up to the newest kept frame older than `before` (where
        its mark would be). Kept frames whose event would go in the same pass are not counted.
        Unacknowledged alerts count among the events only when older than `alerts_before`."""
        ...

    async def count_unacked_alerts(self, stream_id: str, *, before: datetime, cap: int) -> int:
        """Alerts of the stream nobody has acknowledged that are provably older than `before` (by
        the rule of trim_events), up to `cap`; nothing is written."""
        ...

    async def newest_data(self) -> dict[str, datetime]:
        """Per stream, the wall time of its newest decision or kept frame (of its three newest runs)."""
        ...

    async def existing_frame_keys(self, keys: Sequence[str]) -> set[str]:
        """Of these store keys, the ones a `frames` row still has."""
        ...

    # --- disk-use figures (services.storage_usage) ------------------------------------------

    async def usage_runs(self) -> list[RunInfo]: ...

    async def count_rows(
        self, table: CountedTable, run_id: str, *, after_ms: int | None, upto_ms: int | None
    ) -> int:
        """Rows of one run with after_ms < media time <= upto_ms (None: open end), by index."""
        ...

    async def note_counts(self, *, since: datetime) -> dict[str, tuple[int, int]]:
        """Memory notes (every level) per stream: all of them, and those that start at or after
        `since`."""
        ...

    async def oldest_kept(self) -> dict[str, datetime]:
        """Per stream, the wall time of its oldest kept decision or kept frame."""
        ...

    async def table_sizes(self) -> dict[str, TableSize]:
        """`decisions`, `events`, `localizations`, `frames` (with `frame_vectors`), `notes` (the
        three memory note tables) and `database` (the whole database, rows 0)."""
        ...
