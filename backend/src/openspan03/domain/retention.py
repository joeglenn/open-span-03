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

from openspan03.domain.models import Event, EventKind, Stream

MIN_RETENTION_DAYS = 1  # the floor: never below the low-disk pass's 24 h or an ask's window
MAX_RETENTION_DAYS = 36500  # the API's ceiling; a larger value in a row is read as this
GRACE_SETTING_KEY = "retention.live_since"  # when this version first ran (settings table)
CLOCK_HOLD_KEY = "retention.clock_hold_until"  # retention paused after the clock jumped (settings)
LAST_PASS_SETTING = "retention.last_pass"  # noqa: S105  # a settings key, not a secret; the last pass's time and cutoff per stream (settings)
# When the time limit on unacknowledged alerts first ran on this database (settings): for the
# grace hours after it such alerts are only counted (installs that ran 1.2.0 were told they are kept).
UNACKED_SINCE_KEY = "retention.unacked_since"
UNACKED_EXTRA_DAYS = 30  # unacknowledged alerts are kept this many days past the stream's cutoff
NEWEST_KEPT = timedelta(hours=24)  # never less than this, counted back from now, whatever the setting


def newest_cap(newest: datetime | None, days: int) -> datetime | None:
    """The latest cutoff a stream's own data allows: its newest data minus its retention period
    (N x 24 h). A clock that runs ahead, even across a restart, never leaves less than N days of
    the data the stream actually has; a stopped camera keeps its last N days until new data comes.
    None: the stream has no data, so there is nothing to remove."""
    return None if newest is None else newest - timedelta(days=days)


CLOCK_HOLD = timedelta(hours=24)  # after a clock jump: removal waits this long on a steady clock

TrimKind = Literal["events", "localizations", "frames", "notes"]
TRIM_KINDS: tuple[TrimKind, ...] = ("notes", "events", "localizations", "frames")


def clamp_days(retention_days: int | None) -> int | None:
    """A stored setting as retention reads it: under the floor raised to it, over the ceiling
    lowered to it (a value the API refuses can only come from an old or hand-edited row; a huge one
    must not make every pass fail)."""
    if retention_days is None:
        return None
    return min(max(int(retention_days), MIN_RETENTION_DAYS), MAX_RETENTION_DAYS)


def retention_cutoff(retention_days: int | None, now: datetime) -> datetime | None:
    """Data of a stream older than this goes; None: the stream keeps everything."""
    days = clamp_days(retention_days)
    return None if days is None else now - timedelta(days=days)


def hold_active(hold_until: datetime | None, now: datetime) -> bool:
    return hold_until is not None and now < hold_until


def effective_days(
    retention_days: int | None, held_days: int | None, hold_until: datetime | None, now: datetime
) -> int | None:
    """The days removal works with now. During a cooling-off (a shortened setting, `hold_until`)
    removal keeps going at the setting it had before (`held_days`; None: it kept everything, so
    nothing goes), never shorter than the new one."""
    days = clamp_days(retention_days)
    if days is None or not hold_active(hold_until, now):
        return days
    held = clamp_days(held_days)
    return None if held is None else max(held, days)


def removal_cutoff(
    retention_days: int | None, held_days: int | None, hold_until: datetime | None, now: datetime
) -> datetime | None:
    """The cutoff removal may use now for a stream (its setting, its cooling-off): the bound every
    delete statement also checks itself against the stream's row (adapters/persistence)."""
    return retention_cutoff(effective_days(retention_days, held_days, hold_until, now), now)


def allows(stream: Stream, before: datetime, now: datetime) -> bool:
    """The check each deleting statement makes against the stream's own row (S1; the SQL is
    adapters/persistence/retention_sql.STREAM_ALLOWS): its setting allows the cutoff `before` now."""
    cut = removal_cutoff(stream.retention_days, stream.retention_held_days, stream.retention_hold_until, now)
    return cut is not None and before <= cut


def alert_cutoff(cutoff: datetime | None, extra_days: int) -> datetime | None:
    """Unacknowledged alerts older than this go, with their pictures: the stream's own removal cutoff
    (every rule that bounds it applies: the waiting period, the grace, the dry run, a clock pause, the
    newest data, the 24-hour floor) moved back by `extra_days`. None: they stay (so do they when the
    stream keeps everything)."""
    if cutoff is None:
        return None
    return cutoff - timedelta(days=min(max(int(extra_days), 0), MAX_RETENTION_DAYS))


def allows_alerts(stream: Stream, alerts_before: datetime, extra_days: int, now: datetime) -> bool:
    """The check each statement that may remove an unacknowledged alert makes against the stream's
    row (SQL: retention_sql.STREAM_ALLOWS_ALERTS): its setting allows `alerts_before` moved forward
    by the extra days, so such an alert never goes sooner than N + extra days, N the effective days."""
    return allows(stream, alerts_before + timedelta(days=extra_days), now)


def shortens(before: int | None, after: int | None) -> bool:
    """True when `after` keeps less history than `before` (a number after none, or fewer days)."""
    if after is None:
        return False
    return before is None or clamp_days(after) < clamp_days(before)  # type: ignore[operator]


def next_hold(
    *,
    old_days: int | None,
    held_days: int | None,
    hold_until: datetime | None,
    new_days: int | None,
    now: datetime,
    cooling_off_hours: float,
) -> tuple[int | None, datetime | None]:
    """The cooling-off after a change of a stream's setting: (held_days, hold_until), or (None,
    None) for none. Shortening it (or setting a number where there was none) only counts and logs
    what would go for `cooling_off_hours`; removal keeps the previous setting meanwhile. Compared
    with the setting removal works with now (the held one during a cooling-off): a change still
    shorter than that starts the period again, except a raise (7 -> 14 while 30 is held), which
    keeps the period's end; raising it to that or more, or clearing it, ends it."""
    active = hold_active(hold_until, now)
    reference = held_days if active else old_days
    if not shortens(reference, new_days):
        return None, None
    if active and old_days is not None and new_days is not None and new_days > old_days:
        # raised during a wait, still shorter than the held setting: the wait keeps its end
        return reference, hold_until
    if cooling_off_hours <= 0:
        return None, None
    return reference, now + timedelta(hours=cooling_off_hours)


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


def hold_update(
    stream: Stream, new_days: int | None, now: datetime, cooling_off_hours: float
) -> dict[str, object]:
    """The fields of `stream` that change with a new `retention_days` (a PATCH of the stream or its
    monitor): the setting and its cooling-off. The same value again changes nothing."""
    if new_days == stream.retention_days:
        return {}
    held, until = next_hold(
        old_days=stream.retention_days,
        held_days=stream.retention_held_days,
        hold_until=stream.retention_hold_until,
        new_days=new_days,
        now=now,
        cooling_off_hours=cooling_off_hours,
    )
    return {"retention_days": new_days, "retention_held_days": held, "retention_hold_until": until}


def active_hold(stream: Stream, now: datetime) -> tuple[int | None, datetime | None]:
    """(held days, until) of the stream's cooling-off while it lasts, else (None, None)."""
    if hold_active(stream.retention_hold_until, now):
        return stream.retention_held_days, stream.retention_hold_until
    return None, None


def is_standing(event: Event) -> bool:
    """A standing state change: what the state readers (domain.memory.history_state) read."""
    return (
        event.kind is EventKind.STATE_CHANGE
        and event.ask_id is not None
        and event.to_state is not None
        and event.confirmed is not False
    )


def event_is_kept(event: Event, newer_same_state: bool, *, alert_past: bool = False) -> bool:
    """Events retention does not remove at the stream's cutoff (besides one still going on in a live
    run): an alert nobody has acknowledged, with its picture, until it is past the alert cutoff
    (`alert_past`: older than `alert_cutoff`, N + 30 days by default); and, whatever their age, the
    newest standing change of each ask and state (`newer_same_state`: a later standing change of the
    same ask and state exists in the stream, in the order runs started, then media time). Keeping the
    newest of each state, not only the newest of the ask, keeps a latched ask's last ON even after a
    later OFF: the state readers read "any ON" for a latch and "the last" for the others, over the
    stream's recent runs, and both read the same after trimming."""
    if event.kind is EventKind.ALERT and not event.acknowledged and not alert_past:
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


@dataclass(slots=True)
class RemovalLedger:
    """Rows retention removed per (table, run) since the disk-use figures last took them
    (services.storage_usage): the figures subtract them instead of counting a trimmed run again.
    A dropped decision partition removes rows of unknown runs: their decisions are recounted."""

    rows: dict[tuple[str, str], int] = field(default_factory=dict)
    recount_decisions: bool = False

    def add(self, table: str, run_id: str, n: int) -> None:
        if n > 0:
            self.rows[(table, run_id)] = self.rows.get((table, run_id), 0) + n

    def add_files(self, files: list[tuple[str, str]]) -> None:
        """Kept-frame rows removed, one (run id, key) per row."""
        for run_id, _ in files:
            self.add("frames", run_id, 1)

    def drain(self) -> tuple[dict[tuple[str, str], int], bool]:
        out, again = self.rows, self.recount_decisions
        self.rows, self.recount_decisions = {}, False
        return out, again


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
