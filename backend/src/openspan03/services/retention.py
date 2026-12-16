"""Rollups and retention (plan 2.7, task 4.4): one clock-driven job, safe to run again.

Each pass, at `now = clock.now()`:

1. Rollups, level by level (10 minutes, hour, day): every window that ended at least
   `rollup_grace_s` ago, holds notes of the level below and has no rollup yet gets one.
   The deep model summarises the notes (JSON `{text, entities}`); when it is absent or
   fails, a deterministic fallback joins the notes' sentences (each once) and cuts the
   result to size. A higher level waits until the level below has no window left, so an
   hour is never summarised from half its 10-minute rollups.
2. Scene notes older than `note_days` are deleted once their 10-minute window has a
   rollup (they live on inside it). Keyframes no other note or event uses are deleted
   with them, row and file: unpinned frames are past the ring's age, so unpinning one
   means removing it.
3. Decisions older than each stream's retention: whole monthly partitions are dropped
   when every stream lets go of them; the rest are deleted in batches per stream.
   Streams without a retention keep decisions forever (and keep partitions). Each delete
   moves the run's mark (domain.retention) in the same transaction.
4. The rest of a stream's history older than its retention, also on a run that is still live
   (`_trim_streams`, with a RetentionRepository): scene notes (when the stream keeps fewer days
   than `note_days`), events (never one still going on or the newest standing one of an ask and
   state; an alert nobody acknowledged only once it is `unacked_extra_days` (30) older than the
   cutoff: domain.retention.event_is_kept, alert_cutoff), localizations,
   then kept-frame rows nothing points to any more, and last their files.
   Rows go before files: a pass cut short between the two leaves files without a row, which
   the frame retention's age pass removes (services.frame_retention); never a row without its
   file. For `retention_grace_hours` after this version first ran (and always with
   `retention_dry_run`) this step only logs what it would remove.
5. Rollups are kept forever. The frame ring (L0) has its own bounds (storage.disk_frames).

Every step works in bounded batches (`batch` rows per statement, `max_batches` per pass)
and is idempotent: rollup windows are unique, deletes are by condition. A pass that is
cut short (crash, limits) is completed by the next one. Database and model calls are
async; the CPU part of the fallback runs in the app's image pool; the job yields to the
event loop between windows and batches, and holds no lock across streams.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial

from openspan03.adapters.inference.prompts_memory import ROLLUP_SCHEMA, rollup_messages
from openspan03.domain.memory import (
    MAX_ROLLUP_CHARS,
    ROLLUP_LEVELS,
    EmbeddedVector,
    Note,
    NoteLevel,
    RetentionPolicy,
    clean_entities,
    decision_cutoff,
    droppable_partitions,
    fallback_rollup,
    parse_note_draft,
    window_end,
)
from openspan03.domain.models import new_id
from openspan03.domain.retention import (
    RemovalLedger,
    StreamTrimReport,
    TrimBatch,
    TrimRun,
    alert_cutoff,
    clamp_days,
    note_cutoff,
)
from openspan03.errors import InferenceError, NotFound
from openspan03.ports.retention import RetentionRepository
from openspan03.ports.storage import parse_frame_key
from openspan03.services.memory import NOTES_TOPIC, MemoryDeps, notes_topic
from openspan03.services.retention_plan import RetentionPlan, RetentionPlanner, StreamPlan
from openspan03.services.stream_runtime import DEEP

_log = logging.getLogger(__name__)

_BatchCall = Callable[[int], Awaitable[TrimBatch]]  # one bounded statement, given its row limit

LEVEL_NAMES = {NoteLevel.TEN_MINUTES: "10 minutes", NoteLevel.HOUR: "hour", NoteLevel.DAY: "day"}
MAINTENANCE_STREAM = "memory-maintenance"  # the scheduler's queue name for rollup calls


@dataclass(frozen=True, slots=True)
class MaintenanceConfig:
    policy: RetentionPolicy = field(default_factory=RetentionPolicy)
    interval_s: float = 300.0  # between passes
    batch: int = 200  # windows, notes or decisions per statement
    max_batches: int = 50  # per step and pass; the next pass carries on
    rollup_timeout_s: float = 120.0
    rollup_max_tokens: int = 300
    # Retention of events, localizations, frames and notes (step 4): rows per statement, and
    # statements per kind and stream in one pass, shared by all the stream's runs (so at most
    # trim_batch x trim_max_batches = 20000 rows of each kind per stream every 5 minutes), and a
    # pause after each statement that removed something: a first pass over months of history
    # spreads over many passes instead of loading the database.
    trim_batch: int = 1000
    trim_max_batches: int = 20
    trim_pause_s: float = 0.05
    frames_mark_every: int = 12  # passes between marks taken from kept frames (the first pass too)
    grace_hours: float = 24.0  # after this version first ran, step 4 only reports (0: none)
    dry_run: bool = False  # step 4 always only reports
    unacked_extra_days: int = 30  # unacknowledged alerts: kept this many days past the cutoff

    def __post_init__(self) -> None:
        if self.batch < 1 or self.max_batches < 1:
            raise ValueError("batch and max_batches must be >= 1")
        if self.interval_s <= 0:
            raise ValueError("interval_s must be positive")
        if self.trim_batch < 1 or self.trim_max_batches < 1 or self.frames_mark_every < 1:
            raise ValueError("trim_batch, trim_max_batches and frames_mark_every must be >= 1")
        if self.trim_pause_s < 0 or self.grace_hours < 0 or self.unacked_extra_days < 0:
            raise ValueError("trim_pause_s, grace_hours and unacked_extra_days must not be negative")


@dataclass(slots=True)
class MaintenanceReport:
    at: datetime
    rollups: dict[int, int] = field(default_factory=dict)  # level -> written (levels with writes)
    fallback_rollups: int = 0
    notes_deleted: int = 0
    frames_unpinned: int = 0
    decisions_deleted: int = 0
    partitions_dropped: list[str] = field(default_factory=list)
    trims: list[StreamTrimReport] = field(default_factory=list)  # step 4, per stream with a retention
    complete: bool = True  # False: a limit cut the pass short; the next pass resumes


@dataclass(slots=True)
class RetentionStats:
    """What step 4 has done since the app started (system status `storage.retention`)."""

    passes: int = 0
    removed: dict[str, int] = field(default_factory=dict)  # kind -> rows, plus "files"
    would_remove: dict[str, int] = field(default_factory=dict)  # the last dry pass, kind -> rows
    dry_run: bool = False  # the last pass only reported
    grace_until: datetime | None = None
    paused_until: datetime | None = None  # removal paused after a clock jump (services.retention_plan)
    backlog: bool = False  # the last pass stopped at its limits: more is waiting
    unacked_extra_days: int = 30  # unacknowledged alerts are kept this many days past the cutoff
    unacked_grace_until: datetime | None = None  # until then such alerts are only counted (once)
    unacked_would_remove: int = 0  # the last pass: unacknowledged alerts that grace keeps for now
    last_at: datetime | None = None
    last: list[str] = field(default_factory=list)  # one sentence per stream of the last pass
    # What failed in the last COMPLETED pass (published when the pass ends, so a pass under way
    # never hides the previous pass's failures): streams whose retention failed, plus a month
    # partition drop that failed (each logged); 0 after a clean pass.
    failures: int = 0
    # The plan itself failed in the last completed pass: no retention ran for any stream (the
    # error, None when the plan ran).
    plan_failure: str | None = None
    last_failure: str | None = None  # "stream S: <error>" of the newest failure, kept after it
    last_failure_at: datetime | None = None  # when it happened


class MemoryMaintenance:
    def __init__(
        self,
        deps: MemoryDeps,
        config: MaintenanceConfig | None = None,
        *,
        retention: RetentionRepository | None = None,
        planner: RetentionPlanner | None = None,
    ) -> None:
        self._deps = deps
        self.config = config or MaintenanceConfig()
        self._retention = retention
        if planner is None and retention is not None and deps.store is not None:
            planner = RetentionPlanner(
                deps.store,
                retention,
                deps.clock,
                grace_hours=self.config.grace_hours,
                dry_run=self.config.dry_run,
                slack_s=3 * self.config.interval_s + 3600.0,
                unacked_extra_days=self.config.unacked_extra_days,
            )
        self._planner = planner
        self._trimming: set[str] = set()  # streams step 4 removed from in the last pass
        self.ledger = RemovalLedger()  # rows removed per run, for the disk-use figures
        self.after_pass: list[Callable[[], Awaitable[None]]] = []  # e.g. the figures take the ledger
        self.passes = 0
        self.last: MaintenanceReport | None = None
        self.retention_stats = RetentionStats()
        self._pass_failures = 0  # counted during a pass, published at its end

    async def run(self, *, rounds: int | None = None) -> None:
        """A pass every `interval_s` on the clock, until cancelled (or `rounds` passes).
        A failing pass is logged; the next one retries."""
        done = 0
        while rounds is None or done < rounds:
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                _log.exception("memory maintenance pass failed")
            done += 1
            await self._deps.clock.sleep(self.config.interval_s)

    async def run_once(self) -> MaintenanceReport:
        # Failures are counted during the pass and published when it ends: the status always
        # shows the last pass that finished (a fixed failure stops showing after a clean pass).
        self._pass_failures = 0
        plan_failure: str | None = None
        plan: RetentionPlan | None = None
        planned = True
        if self._planner is not None:
            try:
                plan = await self._planner.plan()
            except Exception as err:  # the rollups and the note rule do not depend on retention
                planned = False
                self._failed("the plan", err, None, count=False)
                plan_failure = f"{type(err).__name__}: {err}"[:500]
        # one time for the whole pass: the cutoffs come from the plan's `now`, and every statement
        # checks its cutoff against the same `now` (a later reading would refuse them)
        now = plan.now if plan is not None else self._deps.clock.now()
        report = MaintenanceReport(at=now)
        if not planned:
            report.complete = False
        rolled_up = await self._rollups(now, report)
        paused = plan is not None and plan.clock_hold_until is not None
        # The memory rule (scene notes older than `note_days`, once rolled up, with their
        # keyframes) is older than retention and runs during the upgrade grace as it did before;
        # OPENSPAN03_RETENTION_DRY_RUN stops it too: with that switch nothing at all is deleted.
        if rolled_up and not paused and not self.config.dry_run:
            await self._expire_notes(now, report)
        if planned:  # without a plan nothing of retention runs (no fallback to older rules)
            await self._expire_decisions(now, report, plan)
        if self._retention is not None and plan is not None:
            await self._trim_streams(now, report, self._retention, plan, notes=rolled_up)
        self.passes += 1
        self.last = report
        stats = self.retention_stats
        stats.failures, stats.plan_failure = self._pass_failures, plan_failure
        for listener in self.after_pass:
            try:
                await listener()
            except Exception:  # the figures are a report: they never fail the pass
                _log.exception("retention: a listener after the pass failed")
        return report

    # --- rollups --------------------------------------------------------------------------

    async def _rollups(self, now: datetime, report: MaintenanceReport) -> bool:
        """True when every level is up to date."""
        before = now - timedelta(seconds=self.config.policy.rollup_grace_s)
        for level in ROLLUP_LEVELS:
            for _ in range(self.config.max_batches):
                windows = await self._deps.repo.rollup_candidates(
                    level, before=before, limit=self.config.batch
                )
                for stream_id, start in windows:
                    if await self._rollup(stream_id, level, start, now, report):
                        report.rollups[int(level)] = report.rollups.get(int(level), 0) + 1
                    await asyncio.sleep(0)  # yield between windows
                if len(windows) < self.config.batch:
                    break
            else:
                report.complete = False
                return False  # the level below is not finished: higher levels wait
        return True

    async def _rollup(
        self, stream_id: str, level: NoteLevel, start: datetime, now: datetime, report: MaintenanceReport
    ) -> bool:
        end = window_end(start, level)
        children = await self._deps.repo.in_window(
            stream_id, level=NoteLevel(level - 1), start=start, end=end
        )
        if not children:
            return False
        text, entities, how = await self._summarise(level, start, end, children)
        if how == "fallback":
            report.fallback_rollups += 1
        note = Note(
            id=new_id(),
            stream_id=stream_id,
            level=level,
            text=text,
            entities=entities,
            wall_start=start,
            wall_end=end,
            trigger=how,
            sources=len(children),
            created_at=now,
        )
        try:
            written = await self._deps.repo.add_note(note, await self._vector(text))
        except NotFound:  # the stream was deleted meanwhile
            return False
        if written:
            self._deps.bus.publish(notes_topic(stream_id), note)
            self._deps.bus.publish(NOTES_TOPIC, note)
        return written

    async def _summarise(
        self, level: NoteLevel, start: datetime, end: datetime, children: Sequence[Note]
    ) -> tuple[str, list[str], str]:
        chat = self._deps.chat()
        if chat is not None:
            messages = rollup_messages(
                LEVEL_NAMES[level],
                start.isoformat(timespec="seconds"),
                end.isoformat(timespec="seconds"),
                [(n.wall_start.isoformat(timespec="seconds"), n.text) for n in children],
            )

            async def ask() -> str:
                return await chat.complete(
                    messages, max_tokens=self.config.rollup_max_tokens, json_schema=ROLLUP_SCHEMA
                )

            try:
                scheduler = self._deps.scheduler
                if scheduler is not None:
                    answer = await scheduler.submit(
                        ask,
                        stream=MAINTENANCE_STREAM,
                        endpoint=DEEP,
                        live=False,
                        deadline_s=self.config.rollup_timeout_s,
                    )
                else:
                    answer = await asyncio.wait_for(ask(), self.config.rollup_timeout_s)
                draft = parse_note_draft(json.loads(answer), max_chars=MAX_ROLLUP_CHARS, sentences=3)
            except (InferenceError, ValueError, TimeoutError) as exc:
                _log.info("rollup %s %s: deep model not used (%s); fallback", LEVEL_NAMES[level], start, exc)
            else:
                return draft.text, draft.entities, "model"
        texts = [n.text for n in children]
        executors = self._deps.executors
        if executors is not None:
            text = await executors.run_image(fallback_rollup, texts, max_chars=MAX_ROLLUP_CHARS)
        else:
            text = fallback_rollup(texts, max_chars=MAX_ROLLUP_CHARS)
        return text, clean_entities(e for n in children for e in n.entities), "fallback"

    async def _vector(self, text: str) -> EmbeddedVector | None:
        embedder = self._deps.text_embedder
        try:
            if embedder is not None and await embedder.identity() is not None:
                return (await embedder.embed_documents([text]))[0]
        except InferenceError as exc:
            _log.info("rollup stored without a text vector: %s", exc)
        return None

    # --- retention --------------------------------------------------------------------------

    async def _expire_notes(self, now: datetime, report: MaintenanceReport) -> None:
        cutoff = now - timedelta(days=self.config.policy.note_days)
        for _ in range(self.config.max_batches):
            expired = await self._deps.repo.expire_scene_notes(cutoff, limit=self.config.batch)
            report.notes_deleted += expired.deleted
            for path in expired.frame_paths:  # after the rows are gone: never a note without its frame
                await self._deps.frame_store.delete(path)
                report.frames_unpinned += 1
            await asyncio.sleep(0)
            if expired.deleted < self.config.batch:
                return
        report.complete = False

    async def _expire_decisions(
        self, now: datetime, report: MaintenanceReport, plan: RetentionPlan | None
    ) -> None:
        repo = self._deps.repo
        if plan is not None:  # the cutoff removal may use now (cooling-off, newest day, clock)
            cutoffs = {s.stream_id: s.remove for s in plan.streams}
        else:
            cutoffs = {
                sid: decision_cutoff(clamp_days(days), now) for sid, days in await repo.stream_retention()
            }
        try:
            partitions = await repo.decision_partitions()
        except Exception as err:  # the row-by-row deletes below still run
            self._failed("the list of month partitions", err, report)
            partitions = []
        for name in droppable_partitions(partitions, list(cutoffs.values())):
            try:
                dropped = await repo.drop_decision_partition(name, now=now)
            except Exception as err:  # the other months and the row-by-row deletes go on
                self._failed(f"the month partition drop {name}", err, report)
                continue
            if not dropped:
                _log.info("retention: %s kept: a stream's setting no longer lets go of that month", name)
                continue
            report.partitions_dropped.append(name)
            self.ledger.recount_decisions = True
        for stream_id, cutoff in cutoffs.items():
            if cutoff is None:
                continue
            try:
                await self._expire_stream_decisions(stream_id, cutoff, now, report)
            except Exception as err:  # one stream's failure does not stop the others
                self._failed(f"stream {stream_id}", err, report)

    async def _expire_stream_decisions(
        self, stream_id: str, cutoff: datetime, now: datetime, report: MaintenanceReport
    ) -> None:
        repo = self._deps.repo
        for _ in range(self.config.max_batches):
            per_run: dict[str, int] = {}
            deleted = await repo.delete_decisions(
                stream_id, before=cutoff, limit=self.config.batch, now=now, per_run=per_run
            )
            for run_id, n in per_run.items():
                self.ledger.add("decisions", run_id, n)
            report.decisions_deleted += deleted
            await asyncio.sleep(0)
            if deleted < self.config.batch:
                return
        report.complete = False

    def _failed(
        self, what: str, err: Exception, report: MaintenanceReport | None, *, count: bool = True
    ) -> str:
        """Log a failure of one part of the pass (`what`: "stream S", a month partition drop, the
        plan), keep it as the newest failure, and count it for this pass (published at its end).
        Returns the sentence."""
        stats = self.retention_stats
        if count:
            self._pass_failures += 1
        sentence = f"{what}: {type(err).__name__}: {err}"[:500]
        stats.last_failure = sentence
        stats.last_failure_at = self._deps.clock.now()
        if report is not None:
            report.complete = False
        _log.exception("retention: %s failed in this pass; the rest of the pass goes on", what)
        return sentence

    # --- retention of the rest of a stream's history (step 4) ------------------------------------

    async def _trim_streams(
        self,
        now: datetime,
        report: MaintenanceReport,
        repo: RetentionRepository,
        plan: RetentionPlan,
        *,
        notes: bool,
    ) -> None:
        stats = self.retention_stats
        stats.dry_run = plan.install_dry
        stats.grace_until = plan.grace_until
        stats.paused_until = plan.clock_hold_until
        stats.unacked_extra_days = plan.unacked_extra_days
        stats.unacked_grace_until = plan.unacked_grace_until
        stats.unacked_would_remove = 0
        stats.last, stats.backlog = [], False
        stats.would_remove = {}
        cfg = self.config
        cap = cfg.trim_batch * cfg.trim_max_batches
        trimming: set[str] = set()
        for sp in plan.streams:
            if sp.target is None:
                continue  # keeps everything: nothing of this stream is ever touched here
            try:
                await self._plan_stream(
                    now, report, repo, sp, notes=notes, cap=cap, trimming=trimming, plan=plan
                )
            except Exception as err:  # one stream's failure does not stop the others
                self._failed(f"stream {sp.stream_id}", err, report)
        self._trimming = trimming
        stats.passes += 1
        stats.last_at = now

    async def _plan_stream(
        self,
        now: datetime,
        report: MaintenanceReport,
        repo: RetentionRepository,
        sp: StreamPlan,
        *,
        notes: bool,
        cap: int,
        trimming: set[str],
        plan: RetentionPlan,
    ) -> None:
        cfg = self.config
        extra = plan.unacked_extra_days
        if sp.trim is not None:  # the one cutoff every statement below gets
            trimming.add(sp.stream_id)
            trim = StreamTrimReport(sp.stream_id, sp.trim, False)
            await self._trim_stream(now, trim, repo, days=sp.days, notes=notes, alerts=sp.alerts, extra=extra)
            self._record(report, trim)
        if sp.alerts_would is not None:  # this rule's one-time grace: unacknowledged alerts only counted
            n = await repo.count_unacked_alerts(sp.stream_id, before=sp.alerts_would, cap=cap)
            self.retention_stats.unacked_would_remove += n
            if n:
                until = (
                    plan.unacked_grace_until.isoformat(timespec="seconds")
                    if plan.unacked_grace_until
                    else "?"
                )
                _log.info(
                    "retention: stream %s: would remove %d unacknowledged alerts older than %s "
                    "(kept until %s: the first day of this rule on this database)",
                    sp.stream_id,
                    n,
                    sp.alerts_would.isoformat(timespec="seconds"),
                    until,
                )
        if sp.counting and sp.target is not None:  # removal waits: say what the setting would remove
            would = StreamTrimReport(sp.stream_id, sp.target, True)
            counts = await repo.count_older(
                sp.stream_id, before=sp.target, cap=cap, alerts_before=alert_cutoff(sp.target, extra)
            )
            if sp.remove is not None and sp.remove >= sp.target:
                counts.pop("decisions", None)  # decisions go now (old behaviour)
            for kind, n in counts.items():
                would.add(kind, n)
            if notes:
                notes_before = note_cutoff(cfg.policy.note_days, sp.days, now)
                would.add(
                    "notes",
                    (
                        await self._deps.repo.expire_scene_notes(
                            notes_before, limit=cap, stream_id=sp.stream_id, dry_run=True
                        )
                    ).deleted,
                )
            self._record(report, would)

    def _record(self, report: MaintenanceReport, trim: StreamTrimReport) -> None:
        stats = self.retention_stats
        report.trims.append(trim)
        if trim.more:
            report.complete = False
            stats.backlog = True
        target = stats.would_remove if trim.dry_run else stats.removed
        for kind, n in trim.removed.items():
            target[kind] = target.get(kind, 0) + n
        if trim.files and not trim.dry_run:
            stats.removed["files"] = stats.removed.get("files", 0) + trim.files
        if trim.total:
            sentence = trim.sentence()
            stats.last.append(sentence)
            _log.info("retention: %s", sentence)

    async def _pause(self) -> None:
        await asyncio.sleep(self.config.trim_pause_s)  # rate limit: the app keeps answering

    async def _trim_stream(
        self,
        now: datetime,
        trim: StreamTrimReport,
        repo: RetentionRepository,
        *,
        days: int | None,
        notes: bool,
        alerts: datetime | None = None,
        extra: int = 0,
    ) -> None:
        cfg, stream_id, cutoff, dry = self.config, trim.stream_id, trim.cutoff, trim.dry_run
        # Marks from the kept frames: every few passes, and on the first pass that removes from this
        # stream (a run whose old decisions an older version removed has no mark yet).
        if self.passes % cfg.frames_mark_every == 0 or stream_id not in self._trimming:
            await repo.advance_trims_from_frames(stream_id, before=cutoff, now=now)
        # Scene notes, when this stream keeps fewer days than memory does (and rollups are done).
        notes_before = min(note_cutoff(self.config.policy.note_days, days, now), cutoff)
        if notes and notes_before > now - timedelta(days=self.config.policy.note_days):
            for _ in range(cfg.trim_max_batches):
                expired = await self._deps.repo.expire_scene_notes(
                    notes_before, limit=cfg.trim_batch, stream_id=stream_id, now=now
                )
                trim.add("notes", expired.deleted)
                trim.files += await self._remove_files([(None, p) for p in expired.frame_paths])
                if expired.deleted:
                    await self._pause()
                if expired.deleted < cfg.trim_batch:
                    break
            else:
                trim.more = True
        # Only the runs with something left to remove (trim_runs checks that in one statement): a
        # run retention has emptied is not visited again, however old the install.
        runs = await repo.trim_runs(stream_id, before=cutoff, alerts_before=alerts)
        target = _Target(repo, stream_id, cutoff, now, dry, alerts, extra)
        # One budget per kind for the whole stream in this pass, shared by its runs.
        budgets = {
            kind: _Budget(cfg.trim_max_batches, cfg.trim_batch * cfg.trim_max_batches) for kind in _RUN_KINDS
        }
        for run in runs:
            if all(b.spent for b in budgets.values()):
                trim.more = True
                break
            if run.events:
                await self._loop(trim, "events", partial(target.events, run), budgets["events"], run.run_id)
            if run.localizations:
                await self._loop(
                    trim,
                    "localizations",
                    partial(target.localizations, run),
                    budgets["localizations"],
                    run.run_id,
                )
        # Kept frames last: removing events above may have freed theirs. Rows first, then files.
        frames = _Budget(cfg.trim_max_batches, cfg.trim_batch * cfg.trim_max_batches)
        await self._loop(trim, "frames", target.frames, frames)

    async def _loop(
        self, trim: StreamTrimReport, kind: str, batch: _BatchCall, budget: _Budget, run_id: str | None = None
    ) -> None:
        """Statements of one kind for one run (or the stream's frames) until nothing is left or the
        stream's budget for the kind in this pass is spent. A dry pass counts with one statement."""
        cfg = self.config
        if budget.spent:
            trim.more = True
            return
        if trim.dry_run:
            n = (await batch(budget.rows)).count
            budget.take(n)
            trim.add(kind, n)
            if budget.spent:
                trim.more = True
            return
        while not budget.spent:
            limit = min(cfg.trim_batch, budget.rows)
            done = await batch(limit)
            budget.take(done.count)
            trim.add(kind, done.count)
            if run_id is not None:
                self.ledger.add(kind, run_id, done.count)
            else:  # kept frames: one (run, key) per row
                self.ledger.add_files(done.files)
            if done.files:
                trim.files += await self._remove_files(done.files)
            if done.count:
                await self._pause()  # only after a batch that removed something
            if done.count < limit:
                return
        trim.more = True

    async def _remove_files(self, files: Sequence[tuple[str | None, str]]) -> int:
        """Remove frame files whose rows are gone. A key is used only when it is a well-formed
        frame key (no directory part, no `..`) of the row's own run; the store confines it to
        its frame directory again."""
        removed = 0
        for run_id, key in files:
            parsed = parse_frame_key(key)
            if parsed is None or (run_id is not None and parsed[0] != run_id):
                _log.warning(
                    "retention: frame key %r of run %s not removed (not a frame key of that run)", key, run_id
                )
                continue
            await self._deps.frame_store.delete(key)
            removed += 1
        return removed


_RUN_KINDS = ("events", "localizations")


@dataclass(slots=True)
class _Budget:
    """What one kind may still do for one stream in this pass: statements and rows."""

    statements: int
    rows: int

    @property
    def spent(self) -> bool:
        return self.statements <= 0 or self.rows <= 0

    def take(self, rows: int) -> None:
        self.statements -= 1
        self.rows -= rows


@dataclass(frozen=True, slots=True)
class _Target:
    """One stream's statements in one pass: its id and cutoff, given to every statement."""

    repo: RetentionRepository
    stream_id: str
    before: datetime
    now: datetime
    dry: bool
    alerts_before: datetime | None = None  # unacknowledged alerts older than this go too
    alert_extra_days: int = 0

    async def events(self, run: TrimRun, limit: int) -> TrimBatch:
        return await self.repo.trim_events(
            self.stream_id,
            run,
            before=self.before,
            now=self.now,
            limit=limit,
            dry_run=self.dry,
            alerts_before=self.alerts_before,
            alert_extra_days=self.alert_extra_days,
        )

    async def localizations(self, run: TrimRun, limit: int) -> TrimBatch:
        return await self.repo.trim_localizations(
            self.stream_id, run, before=self.before, now=self.now, limit=limit, dry_run=self.dry
        )

    async def frames(self, limit: int) -> TrimBatch:
        return await self.repo.trim_frames(
            self.stream_id, before=self.before, now=self.now, limit=limit, dry_run=self.dry
        )
