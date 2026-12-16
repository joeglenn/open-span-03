"""Retention of a stream's history (`retention_days`), in one place.

A stream with `retention_days = N` keeps N days of everything it produced: decisions, events,
localizations (heatmaps and boxes), kept frames (rows and files) and scene notes. Older data is
removed by the memory maintenance pass in small batches, also while the run that produced it is
still live. `retention_days` empty keeps everything (the default).

Every delete statement and file removal takes its cutoff from `retention_cutoff`, computed from the
stream's own setting, and is scoped by that stream's id. Data a reader still needs is never
removed: the newest standing event of each ask (it holds the ask's state, and a latch), events that
have not ended, and frames an event or a note that stays points to. Nothing younger than the
floor (one day, `MIN_RETENTION_DAYS`) is ever removed, so the low-disk pass's 24-hour floor and the
longest ask window (10 minutes) are always inside what is kept.

Media time and wall time: events and localizations carry only the run's media time. A run's
`trimmed_to_ms` (table `run_trims`) is the media time of the newest decision (or kept frame)
that retention found older than the cutoff; media time and wall time grow together within a run,
so everything at or before it is older than the cutoff too. Rows of a live run are removed only up
to that mark, and only while the mark's wall time is older than the stream's current cutoff (a
stream whose retention was raised stops trimming until the new cutoff passes the mark).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal

from openspan03.domain.models import Event, EventKind

MIN_RETENTION_DAYS = 1  # the floor: never below the low-disk pass's 24 h or an ask's window
GRACE_SETTING_KEY = "retention.live_since"  # when this version first ran (settings table)

TrimKind = Literal["events", "localizations", "frames", "notes"]
TRIM_KINDS: tuple[TrimKind, ...] = ("notes", "events", "localizations", "frames")


def retention_cutoff(retention_days: int | None, now: datetime) -> datetime | None:
    """Data of a stream older than this goes; None: the stream keeps everything. A setting under
    the floor (the API refuses it, an old row might hold one) is raised to the floor, never used."""
    if retention_days is None:
        return None
    return now - timedelta(days=max(int(retention_days), MIN_RETENTION_DAYS))


def note_cutoff(note_days: int, retention_days: int | None, now: datetime) -> datetime:
    """Scene notes older than this go (once rolled up): the memory rule (`note_days`), or the
    stream's own retention when that is shorter."""
    by_memory = now - timedelta(days=note_days)
    by_stream = retention_cutoff(retention_days, now)
    return by_memory if by_stream is None else max(by_memory, by_stream)


def in_grace(since: datetime | None, grace_hours: float, now: datetime) -> bool:
    """True while the new kinds of retention only report what they would remove: the first
    `grace_hours` after this version first ran (`since`; None: not recorded yet, so it starts now)."""
    if grace_hours <= 0:
        return False
    return since is None or now < since + timedelta(hours=grace_hours)


def is_standing(event: Event) -> bool:
    """A standing state change: what the state readers (domain.memory.history_state) read."""
    return (
        event.kind is EventKind.STATE_CHANGE
        and event.ask_id is not None
        and event.to_state is not None
        and event.confirmed is not False
    )


def event_is_kept(event: Event, newer_same_state: bool) -> bool:
    """Events retention never removes, whatever their age (besides one still going on in a live
    run): an alert nobody has acknowledged, with its picture; and the newest standing change of
    each ask and state (`newer_same_state`: a later standing change of the same ask and state
    exists in the stream, in the order runs started, then media time). Keeping the newest of each
    state, not only the newest of the ask, keeps a latched ask's last ON even after a later OFF:
    the state readers read "any ON" for a latch and "the last" for the others, over the stream's
    recent runs, and both read the same after trimming."""
    if event.kind is EventKind.ALERT and not event.acknowledged:
        return True
    return is_standing(event) and not newer_same_state


@dataclass(frozen=True, slots=True)
class TrimRun:
    """A run of the stream with something past its cutoff: all of it (`whole`, the run ended before
    the cutoff), or its beginning up to `trimmed_to_ms`."""

    run_id: str
    whole: bool
    trimmed_to_ms: int | None
    events: bool = True  # it has events to remove
    localizations: bool = True  # it has heatmap rows to remove


@dataclass(frozen=True, slots=True)
class RunTrim:
    """Where a run's kept history starts: data at or before `trimmed_to_ms` (media time, wall time
    `trimmed_to_at`) may have been removed by retention."""

    run_id: str
    trimmed_to_ms: int
    trimmed_to_at: datetime


@dataclass(frozen=True, slots=True)
class TrimBatch:
    """One statement's result: rows removed (or, dry, rows that would be), and for frames the
    store keys of the files to remove after the rows (run id, key)."""

    count: int
    files: list[tuple[str, str]] = field(default_factory=list)


@dataclass(slots=True)
class StreamTrimReport:
    stream_id: str
    cutoff: datetime
    dry_run: bool
    removed: dict[str, int] = field(default_factory=dict)  # kind -> rows (dry: would be)
    files: int = 0
    more: bool = False  # a batch limit stopped it: the next pass goes on

    def add(self, kind: str, n: int) -> None:
        if n:
            self.removed[kind] = self.removed.get(kind, 0) + n

    @property
    def total(self) -> int:
        return sum(self.removed.values()) + self.files

    def sentence(self) -> str:
        parts = [f"{n} {kind}" for kind, n in sorted(self.removed.items())]
        if self.files:
            parts.append(f"{self.files} frame files")
        what = ", ".join(parts) or "nothing"
        verb = "would remove" if self.dry_run else "removed"
        tail = "; more left, the next pass goes on" if self.more else ""
        cutoff = self.cutoff.isoformat(timespec="seconds")
        return f"stream {self.stream_id}: {verb} {what} older than {cutoff}{tail}"
