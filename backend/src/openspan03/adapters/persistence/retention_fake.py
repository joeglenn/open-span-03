"""In-memory RetentionRepository for tests: the same contract as retention_repo, no database.

It reads and writes the InMemoryStore's committed tables (like memory_fake); writes apply at once.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from openspan03.adapters.persistence.fake import InMemoryStore, Tables
from openspan03.domain.models import Decision, Event, EventKind, FrameRecord, Localization, Run
from openspan03.domain.retention import (
    MAX_RETENTION_DAYS,
    RunTrim,
    TrimBatch,
    TrimRun,
    allows,
    allows_alerts,
    event_is_kept,
    is_standing,
)
from openspan03.ports.retention import CountedTable, RunInfo, TableSize


def _time(table: str, row: Any) -> int:  # noqa: ANN401  # a row of any of the four tables
    return int(row.start_ms if table == "events" else row.t_media_ms)


FAKE_ROW_BYTES = {"decisions": 200, "events": 300, "localizations": 1500, "frames": 400, "notes": 2000}


class InMemoryRetentionRepository:
    def __init__(self, store: InMemoryStore) -> None:
        self._store = store

    @property
    def _t(self) -> Tables:
        return self._store.tables

    def _runs(self, stream_id: str) -> dict[str, Run]:
        return {r.id: r for r in self._t["runs"].values() if r.stream_id == stream_id}

    def _past(self, run: Run, older: bool, before: datetime) -> bool:
        """The same rule as retention_repo._past: the run ended before the cutoff, or the row is at
        or before the mark and the mark is older than the cutoff."""
        if run.ended_at is not None and run.ended_at < before:
            return True
        mark: RunTrim | None = self._t["run_trims"].get(run.id)
        return mark is not None and mark.trimmed_to_at < before and older

    # --- marks --------------------------------------------------------------------------

    def _allows(self, stream_id: str, before: datetime, now: datetime) -> bool:
        """The check the SQL statements make themselves (retention_sql.STREAM_ALLOWS)."""
        stream = self._t["streams"].get(stream_id)
        return stream is not None and allows(stream, before, now)

    async def advance_trims_from_frames(self, stream_id: str, *, before: datetime, now: datetime) -> int:
        if not self._allows(stream_id, before, now):
            return 0
        moved = 0
        for run_id in self._runs(stream_id):
            mark: RunTrim | None = self._t["run_trims"].get(run_id)
            floor = mark.trimmed_to_ms if mark else -1
            frames = sorted(
                (f for f in self._t["frames"].values() if f.run_id == run_id and f.t_media_ms > floor),
                key=lambda f: f.t_media_ms,
            )
            best: FrameRecord | None = None
            for f in frames:  # up to the first one that is not older than the cutoff
                if f.wall_time >= before:
                    break
                best = f
            if best is not None:
                self._t["run_trims"][run_id] = RunTrim(run_id, best.t_media_ms, best.wall_time)
                moved += 1
        return moved

    async def trim_runs(
        self, stream_id: str, *, before: datetime, alerts_before: datetime | None = None
    ) -> list[TrimRun]:
        out = []
        for run in sorted(self._runs(stream_id).values(), key=lambda r: (r.started_at, r.id)):
            mark: RunTrim | None = self._t["run_trims"].get(run.id)
            whole = run.ended_at is not None and run.ended_at < before
            if whole or (mark is not None and mark.trimmed_to_at < before):
                candidate = TrimRun(run.id, whole, mark.trimmed_to_ms if mark else None)
                # only runs a batch would find something in (the same rule as the SQL; a probe, so
                # with a `now` any setting allows `before` at)
                probe = before + timedelta(days=MAX_RETENTION_DAYS)
                ev = (
                    await self.trim_events(
                        stream_id,
                        candidate,
                        before=before,
                        now=probe,
                        limit=1,
                        dry_run=True,
                        alerts_before=alerts_before,
                    )
                ).count
                locs = (
                    await self.trim_localizations(
                        stream_id, candidate, before=before, now=probe, limit=1, dry_run=True
                    )
                ).count
                if ev or locs:
                    out.append(TrimRun(run.id, whole, candidate.trimmed_to_ms, bool(ev), bool(locs)))
        return out

    async def run_trims(self, run_ids: Sequence[str]) -> dict[str, RunTrim]:
        marks = self._t["run_trims"]
        return {i: marks[i] for i in run_ids if i in marks}

    async def marked_runs(self) -> list[tuple[str, str, int]]:
        keeps = {s.id: s.retention_days for s in self._t["streams"].values()}
        out: list[tuple[str, str, int]] = []
        for mark in sorted(self._t["run_trims"].values(), key=lambda m: m.run_id):
            run = self._t["runs"].get(mark.run_id)
            if run is not None and keeps.get(run.stream_id) is not None:
                out.append((mark.run_id, run.stream_id, mark.trimmed_to_ms))
        return out

    # --- deletes ------------------------------------------------------------------------

    def _newest_standing(self, stream_id: str) -> set[str]:
        """Ids of the newest standing change of each (ask, state) of the stream."""
        runs = self._runs(stream_id)
        best: dict[tuple[str, str], tuple[Any, ...]] = {}
        for e in self._t["events"].values():
            run = runs.get(e.run_id)
            if run is None or not is_standing(e):
                continue
            key = (run.started_at, run.id, e.start_ms, e.id)
            slot = (str(e.ask_id), str(e.to_state))
            if slot not in best or best[slot][0] < key:
                best[slot] = (key, e.id)
        return {v[1] for v in best.values()}

    def _alert_old(self, run: Run, event: Event, alerts_before: datetime | None) -> bool:
        """The same rule as retention_repo._ALERT_OLD: the run ended before the alert cutoff, or the
        first kept frame of the run at or after the alert's media time is older than it."""
        if alerts_before is None:
            return False
        if run.ended_at is not None and run.ended_at < alerts_before:
            return True
        at = event.end_ms if event.end_ms is not None else event.start_ms
        after = [f for f in self._t["frames"].values() if f.run_id == run.id and f.t_media_ms >= at]
        if not after:
            return False
        first: FrameRecord = min(after, key=lambda f: (f.t_media_ms, f.id))
        return first.wall_time < alerts_before

    def _take(self, table: str, keys: list[Any], *, dry_run: bool) -> int:
        if not dry_run:
            for key in keys:
                self._t[table].pop(key, None)
        return len(keys)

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
        row = self._runs(stream_id).get(run.run_id)
        if row is None or limit <= 0 or not self._allows(stream_id, before, now):
            return TrimBatch(0)
        stream = self._t["streams"].get(stream_id)
        if alerts_before is not None and (
            stream is None or not allows_alerts(stream, alerts_before, max(alert_extra_days, 0), now)
        ):
            alerts_before = None  # the stream's row refuses the alert cutoff: such alerts stay
        newest = self._newest_standing(stream_id)
        mark: RunTrim | None = self._t["run_trims"].get(row.id)
        whole = row.ended_at is not None and row.ended_at < before
        doomed: list[Event] = []
        for e in self._t["events"].values():
            if e.run_id != row.id or event_is_kept(
                e, e.id not in newest, alert_past=self._alert_old(row, e, alerts_before)
            ):
                continue
            older = (
                mark is not None and (e.end_ms if e.end_ms is not None else e.start_ms) <= mark.trimmed_to_ms
            )
            if not self._past(row, older, before):
                continue
            if (
                e.kind is EventKind.STATE_CHANGE
                and e.end_ms is None
                and e.confirmed is not False
                and not whole
            ):
                continue
            doomed.append(e)
        doomed.sort(key=lambda e: (e.start_ms, e.id))
        return TrimBatch(self._take("events", [e.id for e in doomed[:limit]], dry_run=dry_run))

    async def trim_localizations(
        self,
        stream_id: str,
        run: TrimRun,
        *,
        before: datetime,
        now: datetime,
        limit: int,
        dry_run: bool = False,
    ) -> TrimBatch:
        row = self._runs(stream_id).get(run.run_id)
        if row is None or limit <= 0 or not self._allows(stream_id, before, now):
            return TrimBatch(0)
        mark: RunTrim | None = self._t["run_trims"].get(row.id)
        doomed: list[Localization] = [
            x
            for x in self._t["localizations"].values()
            if x.run_id == row.id
            and self._past(row, mark is not None and x.t_media_ms <= mark.trimmed_to_ms, before)
        ]
        doomed.sort(key=lambda x: (x.t_media_ms, x.id))
        return TrimBatch(self._take("localizations", [x.id for x in doomed[:limit]], dry_run=dry_run))

    async def trim_frames(
        self, stream_id: str, *, before: datetime, now: datetime, limit: int, dry_run: bool = False
    ) -> TrimBatch:
        if limit <= 0 or not self._allows(stream_id, before, now):
            return TrimBatch(0)
        return self._frames(stream_id, before=before, limit=limit, dry_run=dry_run)

    def _frames(self, stream_id: str, *, before: datetime, limit: int, dry_run: bool) -> TrimBatch:
        runs = self._runs(stream_id)
        used = {e.frame_id for e in self._t["events"].values() if e.frame_id}
        used |= {n.keyframe_id for n in self._t["notes"].values() if n.keyframe_id}
        doomed: list[FrameRecord] = sorted(
            (
                f
                for f in self._t["frames"].values()
                if f.run_id in runs and f.wall_time < before and f.id not in used
            ),
            key=lambda f: (f.wall_time, f.id),
        )[:limit]
        count = self._take("frames", [f.id for f in doomed], dry_run=dry_run)
        return TrimBatch(count, [] if dry_run else sorted((f.run_id, f.path) for f in doomed))

    async def count_older(
        self, stream_id: str, *, before: datetime, cap: int, alerts_before: datetime | None = None
    ) -> dict[str, int]:
        runs = self._runs(stream_id)
        out = {
            "decisions": sum(
                1
                for d in self._t["decisions"].values()
                if isinstance(d, Decision) and d.run_id in runs and d.wall_time < before
            )
        }
        newest = self._newest_standing(stream_id)
        events = locs = 0
        for run in runs.values():
            whole = run.ended_at is not None and run.ended_at < before
            stored: RunTrim | None = self._t["run_trims"].get(run.id)
            by_frames = [
                f.t_media_ms
                for f in self._t["frames"].values()
                if f.run_id == run.id and f.wall_time < before
            ]
            estimate = (
                max(by_frames) if by_frames else int((before - run.started_at) / timedelta(milliseconds=1))
            )
            mark = max(stored.trimmed_to_ms if stored else -1, estimate)
            for e in self._t["events"].values():
                if e.run_id != run.id or event_is_kept(
                    e, e.id not in newest, alert_past=self._alert_old(run, e, alerts_before)
                ):
                    continue
                end = e.end_ms if e.end_ms is not None else e.start_ms
                open_ = e.kind is EventKind.STATE_CHANGE and e.end_ms is None and e.confirmed is not False
                if whole or (end <= mark and not open_):
                    events += 1
            locs += sum(
                1
                for x in self._t["localizations"].values()
                if x.run_id == run.id and (whole or x.t_media_ms <= mark)
            )
        out["events"], out["localizations"] = events, locs
        out["frames"] = self._frames(stream_id, before=before, limit=cap, dry_run=True).count
        return {k: min(v, cap) for k, v in out.items()}

    async def count_unacked_alerts(self, stream_id: str, *, before: datetime, cap: int) -> int:
        runs = self._runs(stream_id)
        n = sum(
            1
            for e in self._t["events"].values()
            if e.kind is EventKind.ALERT
            and not e.acknowledged
            and e.run_id in runs
            and self._alert_old(runs[e.run_id], e, before)
        )
        return min(n, cap)

    async def newest_data(self) -> dict[str, datetime]:
        streams = {r.id: r.stream_id for r in self._t["runs"].values()}
        out: dict[str, datetime] = {}
        rows: list[Decision | FrameRecord] = [
            *(d for d in self._t["decisions"].values() if isinstance(d, Decision)),
            *self._t["frames"].values(),
        ]
        for x in rows:
            sid = streams.get(x.run_id)
            if sid is not None and (sid not in out or x.wall_time > out[sid]):
                out[sid] = x.wall_time
        return out

    async def existing_frame_keys(self, keys: Sequence[str]) -> set[str]:
        wanted = set(keys)
        return {f.path for f in self._t["frames"].values() if f.path in wanted}

    # --- disk-use figures -----------------------------------------------------------------

    async def usage_runs(self) -> list[RunInfo]:
        out = []
        for run in sorted(self._t["runs"].values(), key=lambda r: r.id):
            head = run.stats.get("last_t_media_ms", -1)
            out.append(
                RunInfo(
                    run.id, run.stream_id, run.started_at, run.ended_at, head if isinstance(head, int) else -1
                )
            )
        return out

    async def count_rows(
        self, table: CountedTable, run_id: str, *, after_ms: int | None, upto_ms: int | None
    ) -> int:
        return sum(
            1
            for x in self._t[table].values()
            if x.run_id == run_id
            and (after_ms is None or _time(table, x) > after_ms)
            and (upto_ms is None or _time(table, x) <= upto_ms)
        )

    async def note_counts(self, *, since: datetime) -> dict[str, tuple[int, int]]:
        out: dict[str, tuple[int, int]] = {}
        for n in self._t["notes"].values():
            total, recent = out.get(n.stream_id, (0, 0))
            out[n.stream_id] = (total + 1, recent + (1 if n.created_at >= since else 0))
        return out

    async def oldest_kept(self) -> dict[str, datetime]:
        runs = {r.id: r.stream_id for r in self._t["runs"].values()}
        out: dict[str, datetime] = {}
        rows: list[Decision | FrameRecord] = [
            *(d for d in self._t["decisions"].values() if isinstance(d, Decision)),
            *self._t["frames"].values(),
        ]
        for x in rows:
            stream = runs.get(x.run_id)
            if stream is not None and (stream not in out or x.wall_time < out[stream]):
                out[stream] = x.wall_time
        return out

    async def table_sizes(self) -> dict[str, TableSize]:
        """Fixed bytes per row: the fake has no relation sizes."""
        out = {}
        total = 0
        for name, size in FAKE_ROW_BYTES.items():
            rows = len(self._t[name])
            out[name] = TableSize(rows * size, rows)
            total += rows * size
        out["database"] = TableSize(total, 0)
        return out
