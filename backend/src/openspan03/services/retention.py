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
   Streams without a retention keep decisions forever (and keep partitions).
4. Rollups are kept forever. The frame ring (L0) has its own bounds (storage.disk_frames).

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
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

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
from openspan03.errors import InferenceError, NotFound
from openspan03.services.memory import NOTES_TOPIC, MemoryDeps, notes_topic
from openspan03.services.stream_runtime import DEEP

_log = logging.getLogger(__name__)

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

    def __post_init__(self) -> None:
        if self.batch < 1 or self.max_batches < 1:
            raise ValueError("batch and max_batches must be >= 1")
        if self.interval_s <= 0:
            raise ValueError("interval_s must be positive")


@dataclass(slots=True)
class MaintenanceReport:
    at: datetime
    rollups: dict[int, int] = field(default_factory=dict)  # level -> written (levels with writes)
    fallback_rollups: int = 0
    notes_deleted: int = 0
    frames_unpinned: int = 0
    decisions_deleted: int = 0
    partitions_dropped: list[str] = field(default_factory=list)
    complete: bool = True  # False: a limit cut the pass short; the next pass resumes


class MemoryMaintenance:
    def __init__(self, deps: MemoryDeps, config: MaintenanceConfig | None = None) -> None:
        self._deps = deps
        self.config = config or MaintenanceConfig()
        self.passes = 0
        self.last: MaintenanceReport | None = None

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
        now = self._deps.clock.now()
        report = MaintenanceReport(at=now)
        if await self._rollups(now, report):
            await self._expire_notes(now, report)
        await self._expire_decisions(now, report)
        self.passes += 1
        self.last = report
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

    async def _expire_decisions(self, now: datetime, report: MaintenanceReport) -> None:
        repo = self._deps.repo
        streams = await repo.stream_retention()
        cutoffs = {stream_id: decision_cutoff(days, now) for stream_id, days in streams}
        partitions = await repo.decision_partitions()
        for name in droppable_partitions(partitions, list(cutoffs.values())):
            await repo.drop_decision_partition(name)
            report.partitions_dropped.append(name)
        for stream_id, cutoff in cutoffs.items():
            if cutoff is None:
                continue
            for _ in range(self.config.max_batches):
                deleted = await repo.delete_decisions(stream_id, before=cutoff, limit=self.config.batch)
                report.decisions_deleted += deleted
                await asyncio.sleep(0)
                if deleted < self.config.batch:
                    break
            else:
                report.complete = False
