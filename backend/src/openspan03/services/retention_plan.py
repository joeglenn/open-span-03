"""Where retention may cut each stream's history now: one plan per pass, shared by the jobs that
remove data (services.retention's maintenance pass and services.frame_retention's age pass).

For every stream with a `retention_days`:

- `target`: the cutoff of the setting itself (what will go: counted and logged while removal waits);
- `remove`: the cutoff removal uses now, or None (nothing of the stream is removed this pass):
  - during the stream's cooling-off (a shortened setting: `Stream.retention_hold_until`), the setting
    it had before (domain.retention.effective_days; None when it kept everything);
  - never later than the stream's newest data minus the days removal works with (the held setting
    during a cooling-off: every term of `remove` uses the effective days; `target` uses the stored
    setting), over all of its runs, nor later than now minus 24 hours: a
    stream that stopped keeps its last N days of data, and a clock that runs ahead of the data
    never leaves less than N days of it; a stream with no data has nothing to remove;
  - None while retention is paused after a clock jump (below);
- `trim`: `remove` for the kinds this version added (events, heatmaps, kept frames, scene notes);
  during the install's grace period after the upgrade and with OPENSPAN03_RETENTION_DRY_RUN both
  are None: nothing at all is removed (decisions included, which older versions removed already;
  for the one day of the grace period they wait too), so no run's mark moves; it is only counted.
- `alerts`: the cutoff for alerts nobody has acknowledged (they are kept `unacked_extra_days`, 30,
  past the stream's cutoff, then go like everything else): `trim` moved back by the extra days, so
  every rule above applies to it as well (domain.retention.alert_cutoff). None while `trim` is None,
  and during the one-time grace of this rule: for `grace_hours` after it first ran on the database
  (`UNACKED_SINCE_KEY`; installs that ran 1.2.0 were told unacknowledged alerts are kept) such
  alerts are only counted (`alerts_would`).

Clock jumps. Each plan compares how far the wall clock moved since the previous plan in this
process with the monotonic clock. When the wall clock moved more than `slack` further (it jumped
forward: a wrong NTP step, an RTC reset, a restored VM), removal pauses for 24 hours on a steady
clock (`CLOCK_HOLD_KEY` in the settings table, so a restart keeps the pause), with a WARNING in the
log and a note in the system status. A clock that goes back needs nothing: cutoffs only move back.
A jump while the app was not running cannot be told from the time it was off; the newest-data rule
above is what protects that case (N days back from the newest data the stream recorded are kept).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from openspan03.clock import Clock
from openspan03.domain.retention import (
    CLOCK_HOLD,
    CLOCK_HOLD_KEY,
    GRACE_SETTING_KEY,
    LAST_PASS_SETTING,
    NEWEST_KEPT,
    UNACKED_EXTRA_DAYS,
    UNACKED_SINCE_KEY,
    alert_cutoff,
    clamp_days,
    effective_days,
    hold_active,
    in_grace,
)
from openspan03.ports.repositories import Store
from openspan03.ports.retention import RetentionRepository

_log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class StreamPlan:
    stream_id: str
    days: int | None  # the setting, as retention reads it (domain.retention.clamp_days)
    target: datetime | None  # the setting's own cutoff
    remove: datetime | None  # decisions and ended runs' frames: the cutoff used now (None: none)
    trim: datetime | None  # events, heatmaps, kept frames, scene notes: the cutoff used now
    hold_until: datetime | None = None  # the stream's cooling-off, while it lasts
    held_days: int | None = None
    alerts: datetime | None = None  # unacknowledged alerts older than this go now (None: none)
    alerts_would: datetime | None = None  # during this rule's one-time grace: only counted

    @property
    def counting(self) -> bool:
        """Removal waits (cooling-off, grace period, dry run, clock): what the setting would
        remove is counted and logged."""
        return self.target is not None and (self.trim is None or self.trim < self.target) and self.waits

    waits: bool = False


@dataclass(slots=True)
class RetentionPlan:
    now: datetime
    streams: list[StreamPlan] = field(default_factory=list)
    install_dry: bool = False  # the grace period after the upgrade, or the dry-run setting
    grace_until: datetime | None = None
    clock_hold_until: datetime | None = None  # removal paused after a clock jump
    unacked_extra_days: int = UNACKED_EXTRA_DAYS  # unacknowledged alerts: kept this long past the cutoff
    unacked_grace_until: datetime | None = None  # until then they are only counted (once per database)

    def of(self, stream_id: str) -> StreamPlan | None:
        return next((s for s in self.streams if s.stream_id == stream_id), None)


class RetentionPlanner:
    def __init__(
        self,
        store: Store,
        repo: RetentionRepository,
        clock: Clock,
        *,
        grace_hours: float = 24.0,
        dry_run: bool = False,
        slack_s: float = 3 * 300.0 + 3600.0,
        unacked_extra_days: int = UNACKED_EXTRA_DAYS,
    ) -> None:
        self._store = store
        self._repo = repo
        self._clock = clock
        self.grace_hours = grace_hours  # after the upgrade, and the cooling-off after a shortened setting
        self.dry_run = dry_run
        self.slack_s = slack_s
        if unacked_extra_days < 0:
            raise ValueError("unacked_extra_days must not be negative")
        self.unacked_extra_days = unacked_extra_days
        self._since: datetime | None = None
        self._unacked_since: datetime | None = None
        self._last: tuple[datetime, float] | None = None  # (wall, monotonic) of the previous plan
        self.last: RetentionPlan | None = None

    async def plan(self) -> RetentionPlan:
        now = self._clock.now()
        hold = await self._clock_hold(now, self._clock.monotonic())
        since = await self._grace_since(now)
        unacked_since = await self._first_run(now)
        out = RetentionPlan(now=now, clock_hold_until=hold, unacked_extra_days=self.unacked_extra_days)
        out.install_dry = self.dry_run or in_grace(since, self.grace_hours, now)
        out.grace_until = (
            since + timedelta(hours=self.grace_hours) if since and self.grace_hours > 0 else None
        )
        unacked_waits = in_grace(unacked_since, self.grace_hours, now)
        if unacked_waits:
            out.unacked_grace_until = unacked_since + timedelta(hours=self.grace_hours)
        async with self._store.unit_of_work() as uow:
            streams = await uow.streams.list_all()
        newest = await self._repo.newest_data()
        for s in streams:
            days = clamp_days(s.retention_days)
            if days is None:
                out.streams.append(StreamPlan(s.id, None, None, None, None))
                continue
            # Two settings: `days` (the stored one) only for the "would remove" count (`target`);
            # removal uses the EFFECTIVE days in every term (the held value during a wait, none at
            # all after empty -> N), so the newest-data cap never cuts deeper than the held setting.
            eff = effective_days(s.retention_days, s.retention_held_days, s.retention_hold_until, now)
            newest_at = newest.get(s.id)
            if newest_at is None:  # no data at all: nothing to remove
                target = remove = None
            else:
                # never within N days of the stream's newest data, nor within 24 h of now
                floor = now - NEWEST_KEPT
                target = min(now - timedelta(days=days), newest_at - timedelta(days=days), floor)
                remove = (
                    None
                    if eff is None
                    else min(now - timedelta(days=eff), newest_at - timedelta(days=eff), floor)
                )
            if hold is not None or out.install_dry:
                # paused after a clock jump, or only counting (the grace period after the upgrade,
                # the dry-run setting): nothing at all goes, decisions included, and no run's mark
                # (where its kept history starts) moves
                remove = None
            held = hold_active(s.retention_hold_until, now)
            trim = None if out.install_dry else remove
            # unacknowledged alerts: the same cutoff, the extra days further back (never a cutoff
            # of its own from the clock), and only counted during this rule's one-time grace
            alerts = alert_cutoff(trim, self.unacked_extra_days)
            out.streams.append(
                StreamPlan(
                    s.id,
                    days,
                    target,
                    remove,
                    trim,
                    hold_until=s.retention_hold_until if held else None,
                    held_days=s.retention_held_days if held else None,
                    alerts=None if unacked_waits else alerts,
                    alerts_would=alerts if unacked_waits else None,
                    waits=held or out.install_dry or hold is not None,
                )
            )
        self.last = out
        await self._remember(out)
        return out

    # --- the clock ----------------------------------------------------------------------------

    async def _clock_hold(self, now: datetime, mono: float) -> datetime | None:
        """When removal may start again after a clock jump (None: no pause)."""
        jumped: float | None = None
        if self._last is not None:
            wall_s = (now - self._last[0]).total_seconds()
            real_s = mono - self._last[1]
            if wall_s - real_s > self.slack_s:
                jumped = wall_s - real_s
        self._last = (now, mono)
        async with self._store.unit_of_work() as uow:
            raw = await uow.settings.get(CLOCK_HOLD_KEY)
            until = _parse(raw)
            if jumped is not None:
                until = now + CLOCK_HOLD
                _log.warning(
                    "retention: the clock moved %.0f s further than the time that passed; nothing is "
                    "removed until %s (24 hours on a steady clock)",
                    jumped,
                    until.isoformat(timespec="seconds"),
                )
                await uow.settings.set(CLOCK_HOLD_KEY, until.isoformat())
                await uow.commit()
            elif until is not None and until - now > CLOCK_HOLD:
                # the clock went back since (it was put right): 24 hours from now, not from the jump
                until = now + CLOCK_HOLD
                await uow.settings.set(CLOCK_HOLD_KEY, until.isoformat())
                await uow.commit()
        return until if until is not None and now < until else None

    async def _grace_since(self, now: datetime) -> datetime | None:
        """When this version first ran: read from (or, the first time, written to) the settings
        table, so a restart does not start the grace period again."""
        if self._since is not None:
            return self._since
        async with self._store.unit_of_work() as uow:
            self._since = _parse(await uow.settings.get(GRACE_SETTING_KEY))
            if self._since is None:
                self._since = now
                await uow.settings.set(GRACE_SETTING_KEY, now.isoformat())
                await uow.commit()
        return self._since

    async def _first_run(self, now: datetime) -> datetime:
        """When the time limit on unacknowledged alerts first ran on this database: read from (or,
        the first time, written to) the settings table, so its one-time grace is not started again
        by a restart. An unreadable value starts it again (the safe direction)."""
        if self._unacked_since is not None:
            return self._unacked_since
        async with self._store.unit_of_work() as uow:
            since = _parse(await uow.settings.get(UNACKED_SINCE_KEY))
            if since is None:
                since = now
                await uow.settings.set(UNACKED_SINCE_KEY, now.isoformat())
                await uow.commit()
        self._unacked_since = since
        return since

    async def _remember(self, plan: RetentionPlan) -> None:
        """The pass's time and the cutoff used per stream, for the system status and the log."""
        cutoffs = {s.stream_id: s.remove.isoformat() for s in plan.streams if s.remove is not None}
        async with self._store.unit_of_work() as uow:
            await uow.settings.set(LAST_PASS_SETTING, {"at": plan.now.isoformat(), "cutoffs": cutoffs})
            await uow.commit()


def _parse(raw: object) -> datetime | None:
    if not isinstance(raw, str):
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None
