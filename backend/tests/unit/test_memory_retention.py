"""Rollups and retention (task 4.4): clock-driven, idempotent, resumable; a simulated
week ends with the row counts of the documented retention model; the event loop stays
responsive during a pass."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.adapters.inference.memory_embedders import WordTextEmbedder
from openspan03.adapters.inference.prompts_memory import ROLLUP_INSTRUCTION
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.persistence.memory_fake import InMemoryMemoryRepository
from openspan03.adapters.persistence.retention_fake import InMemoryRetentionRepository
from openspan03.adapters.storage.fake import InMemoryFrameStore
from openspan03.clock import FakeClock
from openspan03.domain.memory import NoteLevel, RetentionPolicy
from openspan03.domain.models import FrameRecord, new_id
from openspan03.errors import InferenceUnavailable
from openspan03.ports.inference import ChatMessage
from openspan03.ports.storage import frame_key
from openspan03.services.executors import Executors
from openspan03.services.memory import MemoryDeps
from openspan03.services.retention import MaintenanceConfig, MemoryMaintenance
from tests.contract.suites.memory import scene, seed_stream
from tests.contract.suites.repositories import ask, decision

MONDAY = datetime(2026, 6, 1, tzinfo=UTC)  # a Monday, 00:00 UTC


class RollupChat:
    def __init__(self) -> None:
        self.calls: list[Sequence[ChatMessage]] = []
        self.fail: Exception | None = None
        self.delay_s = 0.0

    async def complete(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int = 512,
        json_schema: dict[str, Any] | None = None,
    ) -> str:
        self.calls.append(messages)
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        if self.fail is not None:
            raise self.fail
        data = json.loads(messages[-1].text)
        return json.dumps(
            {"text": f"{len(data['notes'])} notes in the {data['window']}.", "entities": ["van"]}
        )

    async def stream(self, messages: Sequence[ChatMessage], *, max_tokens: int = 512) -> AsyncIterator[str]:
        raise NotImplementedError
        yield ""  # an async generator, like the port


class World:
    def __init__(self, *, policy: RetentionPolicy | None = None, batch: int = 500) -> None:
        self.store = InMemoryStore()
        self.repo = InMemoryMemoryRepository(self.store)
        self.frames = InMemoryFrameStore()
        self.clock = FakeClock(MONDAY)
        self.chat = RollupChat()
        self.deep_up = True
        self.deps = MemoryDeps(
            repo=self.repo,
            bus=InMemoryEventBus(),
            frame_store=self.frames,
            clock=self.clock,
            chat=lambda: self.chat if self.deep_up else None,
            text_embedder=WordTextEmbedder(),
            store=self.store,
        )
        self.job = MemoryMaintenance(
            self.deps, MaintenanceConfig(policy=policy or RetentionPolicy(), batch=batch, max_batches=1000)
        )

    async def note(self, stream_id: str, run_id: str, at: datetime, text: str = "A van parks.") -> None:
        t_ms = int((at - MONDAY).total_seconds() * 1000)
        key = await self.frames.put(run_id, t_ms, b"jpeg")
        await self.frames.pin(key)
        frame = FrameRecord(id=new_id(), run_id=run_id, t_media_ms=t_ms, wall_time=at, path=key)
        await self.repo.put_keyframe(frame)
        await self.repo.add_note(
            scene(stream_id, text, at, run_id=run_id, keyframe_id=frame.id, start_ms=t_ms, end_ms=t_ms)
        )


# --- rollups --------------------------------------------------------------------------------


async def test_rollups_from_the_layer_below_by_the_deep_model() -> None:
    w = World()
    s, run_id = await seed_stream(w.store)
    for minute in range(0, 120, 5):
        await w.note(s.id, run_id, MONDAY + timedelta(minutes=minute))
    w.clock.advance(2 * 3600 + 300)
    report = await w.job.run_once()
    assert report.rollups == {1: 12, 2: 2}
    tens = await w.repo.recent(s.id, level=NoteLevel.TEN_MINUTES, limit=50)
    assert {n.text for n in tens} == {"2 notes in the 10 minutes."}
    assert all((n.sources, n.trigger, n.run_id) == (2, "model", None) for n in tens)
    hours = await w.repo.recent(s.id, level=NoteLevel.HOUR, limit=5)
    assert [h.text for h in hours] == ["6 notes in the hour."] * 2
    assert hours[0].wall_end - hours[0].wall_start == timedelta(hours=1)
    assert w.chat.calls[0][0].text == ROLLUP_INSTRUCTION
    assert (await w.repo.counts()).note_vectors == 14  # rollups are searchable by vector too


async def test_fallback_rollup_when_the_deep_model_is_down() -> None:
    w = World()
    s, run_id = await seed_stream(w.store)
    await w.note(s.id, run_id, MONDAY + timedelta(minutes=1), "A van parks.")
    await w.note(s.id, run_id, MONDAY + timedelta(minutes=2), "A van parks. The gate opens.")
    w.chat.fail = InferenceUnavailable("deep down")
    w.clock.advance(900)
    report = await w.job.run_once()
    (ten,) = await w.repo.recent(s.id, level=NoteLevel.TEN_MINUTES, limit=5)
    assert ten.text == "A van parks. The gate opens."
    assert ten.trigger == "fallback"
    assert report.fallback_rollups == 1
    w.deep_up = False
    await w.note(s.id, run_id, MONDAY + timedelta(minutes=16), "A cat.")
    w.clock.advance(900)
    await w.job.run_once()
    assert len(await w.repo.recent(s.id, level=NoteLevel.TEN_MINUTES, limit=5)) == 2


async def test_a_pass_is_idempotent_and_resumable() -> None:
    w = World(batch=2)
    w.job.config = MaintenanceConfig(batch=2, max_batches=1)
    s, run_id = await seed_stream(w.store)
    for minute in range(0, 60, 5):
        await w.note(s.id, run_id, MONDAY + timedelta(minutes=minute))
    w.clock.advance(3600 + 300)
    first = await w.job.run_once()
    assert not first.complete
    assert first.rollups[1] == 2
    passes = 1
    while not (await w.job.run_once()).complete:
        passes += 1
    assert passes >= 3
    counts = (await w.repo.counts()).notes
    assert counts == {0: 12, 1: 6, 2: 1}
    again = await w.job.run_once()
    assert again.complete
    assert sum(again.rollups.values()) == 0
    assert (await w.repo.counts()).notes == counts


# --- retention ----------------------------------------------------------------------------------


async def test_simulated_week_matches_the_retention_model() -> None:
    """One week, clock-driven, maintenance every hour. Two streams: `short` keeps
    decisions 3 days, `forever` keeps them; scene notes are kept 2 days (scaled from
    the default 30 so the week shows it)."""
    note_days, decision_days = 2, 3
    w = World(policy=RetentionPolicy(note_days=note_days))
    short, short_run = await seed_stream(w.store, retention_days=decision_days)
    forever, forever_run = await seed_stream(w.store, retention_days=None)
    asks = {}
    async with w.store.unit_of_work() as u:
        for s in (short, forever):
            asks[s.id] = ask(s.id)
            await u.asks.add(asks[s.id])
        await u.commit()
    note_every, decide_every = timedelta(minutes=10), timedelta(minutes=30)
    note_times: list[datetime] = []
    decision_times: list[datetime] = []
    for hour in range(7 * 24):
        start = MONDAY + timedelta(hours=hour)
        for k in range(6):
            at = start + k * note_every
            note_times.append(at)
            await w.note(short.id, short_run, at)
        async with w.store.unit_of_work() as u:
            for k in range(2):
                at = start + k * decide_every
                decision_times.append(at)
                for s, r in ((short, short_run), (forever, forever_run)):
                    t_ms = int((at - MONDAY).total_seconds() * 1000)
                    await u.decisions.add_many([decision(r, asks[s.id].id, t_ms, wall_time=at)])
            await u.commit()
        w.clock.advance(3600)
        await w.job.run_once()
    w.clock.advance(300)  # the last window's grace
    await w.job.run_once()
    now = w.clock.now()
    note_cutoff = now - timedelta(days=note_days)
    decision_cutoff = now - timedelta(days=decision_days)
    counts = await w.repo.counts()
    assert counts.notes == {
        0: sum(1 for t in note_times if t >= note_cutoff),  # L2 scene notes: the last note_days
        1: 7 * 24 * 6,  # 10-minute rollups: every window, kept
        2: 7 * 24,  # hourly rollups: kept
        3: 7,  # daily rollups: kept
    }
    assert counts.frames == counts.notes[0]  # keyframes of deleted notes are gone too
    assert len(w.frames.pinned) == counts.notes[0]
    expected_decisions = len(decision_times) + sum(1 for t in decision_times if t >= decision_cutoff)
    assert counts.decisions == expected_decisions
    assert counts.decisions < 2 * len(decision_times)


async def test_partitions_are_dropped_when_every_stream_lets_go() -> None:
    w = World()
    a, a_run = await seed_stream(w.store, retention_days=40)
    b, b_run = await seed_stream(w.store, retention_days=10)
    async with w.store.unit_of_work() as u:
        for s, r in ((a, a_run), (b, b_run)):
            q = ask(s.id)
            await u.asks.add(q)
            await u.decisions.add_many(
                [
                    decision(r, q.id, i, wall_time=MONDAY - timedelta(days=d))
                    for i, d in enumerate((90, 60, 20, 1))
                ]
            )
        await u.commit()
    report = await w.job.run_once()
    assert report.partitions_dropped == ["decisions_y2026m03"]  # March: older than 40 days for both
    assert report.decisions_deleted == 3  # a: April; b: April and May 12
    assert (await w.repo.counts()).decisions == 8 - 2 - 3


async def test_run_loops_on_the_clock() -> None:
    w = World()
    s, run_id = await seed_stream(w.store)
    await w.note(s.id, run_id, MONDAY)
    w.job.config = MaintenanceConfig(interval_s=600)
    await w.job.run(rounds=3)
    assert w.clock.now() == MONDAY + timedelta(seconds=1800)
    assert len(await w.repo.recent(s.id, level=NoteLevel.TEN_MINUTES, limit=5)) == 1
    assert w.job.passes == 3


# --- threading rule ----------------------------------------------------------------------------


@pytest.mark.loop_timing
async def test_event_loop_stays_responsive_during_a_rollup_and_retention_pass() -> None:
    w = World(policy=RetentionPolicy(note_days=1), batch=100)
    pools = Executors.create(image_threads=2, io_threads=2)
    w.deps.executors = pools
    w.chat.delay_s = 0.001  # the deep model is I/O for the app
    s, run_id = await seed_stream(w.store)
    for minute in range(0, 3 * 24 * 60, 2):  # three days, a note every two minutes
        await w.note(s.id, run_id, MONDAY + timedelta(minutes=minute))
    w.clock.advance(3 * 86400 + 300)
    gaps: list[float] = []
    stop = asyncio.Event()

    async def ticker() -> None:
        last = time.perf_counter()
        while not stop.is_set():
            await asyncio.sleep(0.005)
            now = time.perf_counter()
            gaps.append(now - last)
            last = now

    # The loop_timing marker collects and freezes the session's heap first (tests/unit/
    # conftest.py): this measures the job, not a full GC pass over earlier tests' objects.
    task = asyncio.create_task(ticker())
    try:
        report = await w.job.run_once()
    finally:
        stop.set()
        await task
    pools.shutdown()
    assert report.rollups[1] == 3 * 144
    assert report.notes_deleted > 1000
    assert len(gaps) > 10
    # A health request would answer within 100 ms (measured: the longest slice of the pass
    # is about 20-30 ms, nearly all of it the in-memory repository's scans).
    assert max(gaps) < 0.1
    assert frame_key(run_id, 0) not in w.frames.pinned


# --- the three counting modes and a failing plan (third review S-2, S-5, L-3) ---------------


def _with_planner(w: World, retention: Any, **cfg: Any) -> MemoryMaintenance:
    return MemoryMaintenance(
        w.deps,
        MaintenanceConfig(
            policy=RetentionPolicy(note_days=1), batch=500, max_batches=1000, trim_pause_s=0.0, **cfg
        ),
        retention=retention,
    )


async def _old_notes(w: World) -> tuple[str, str]:
    s, run_id = await seed_stream(w.store, retention_days=1)
    for minute in range(0, 120, 10):
        await w.note(s.id, run_id, MONDAY + timedelta(minutes=minute))
    w.clock.advance(3 * 86400)  # the notes are three days old, past note_days=1
    return s.id, run_id


async def test_the_dry_run_setting_keeps_the_old_scene_notes_too() -> None:
    """OPENSPAN03_RETENTION_DRY_RUN=true: nothing at all is deleted, the 30-day note rule (here 1
    day) and its keyframes included; the rollups still run."""
    w = World()
    await _old_notes(w)
    job = _with_planner(w, InMemoryRetentionRepository(w.store), dry_run=True, grace_hours=0.0)
    report = await job.run_once()
    assert report.rollups  # the summaries are written
    assert report.notes_deleted == 0
    assert (await w.repo.counts()).notes[0] == 12
    assert len(w.frames.pinned) == 12


async def test_the_upgrade_grace_keeps_the_note_rule_of_before() -> None:
    """During the grace after the upgrade the memory rule runs as it did in 1.1.3 (old scene notes
    go once rolled up, with their keyframes); retention itself removes nothing."""
    w = World()
    s_id, run_id = await _old_notes(w)
    async with w.store.unit_of_work() as u:
        q = ask(s_id)
        await u.asks.add(q)
        await u.decisions.add_many([decision(run_id, q.id, 0, wall_time=MONDAY)])
        await u.commit()
    job = _with_planner(w, InMemoryRetentionRepository(w.store), grace_hours=24.0)
    report = await job.run_once()
    assert report.notes_deleted == 12
    assert report.decisions_deleted == 0  # retention waits: decisions included
    assert job.retention_stats.dry_run


async def test_a_failing_plan_does_not_stop_the_rollups_and_the_note_rule() -> None:
    w = World()
    await _old_notes(w)
    repo = InMemoryRetentionRepository(w.store)
    newest = repo.newest_data

    async def broken() -> Any:
        raise RuntimeError("the newest-data lookup timed out")

    repo.newest_data = broken  # type: ignore[method-assign]
    job = _with_planner(w, repo, grace_hours=0.0)
    report = await job.run_once()
    assert report.rollups
    assert report.notes_deleted == 12
    assert report.decisions_deleted == 0  # nothing of retention ran
    assert not report.trims
    stats = job.retention_stats
    # Fourth review S-3: a failed plan is its own state, not "1 stream failed": no stream's
    # retention ran at all
    assert stats.failures == 0
    assert stats.plan_failure is not None
    assert "timed out" in stats.plan_failure
    assert "timed out" in (stats.last_failure or "")
    assert stats.last_failure_at == w.clock.now()
    repo.newest_data = newest  # type: ignore[method-assign]
    w.clock.advance(300)
    await job.run_once()
    assert stats.failures == 0  # a clean pass: the count is per pass
    assert stats.plan_failure is None  # the plan ran
    assert "timed out" in (stats.last_failure or "")  # the last one is kept, with its time
