"""Rollups and retention against PostgreSQL (task 4.4): partitions dropped, rows and
keyframes deleted, rollups kept, a second pass changes nothing."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.adapters.inference.memory_embedders import WordTextEmbedder
from openspan03.adapters.persistence.db import ensure_decision_partitions
from openspan03.adapters.persistence.memory_repo import SqlMemoryRepository
from openspan03.adapters.persistence.repositories import SqlStore
from openspan03.adapters.storage.fake import InMemoryFrameStore
from openspan03.clock import FakeClock
from openspan03.domain.memory import RetentionPolicy
from openspan03.domain.models import FrameRecord, new_id
from openspan03.services.memory import MemoryDeps
from openspan03.services.retention import MaintenanceConfig, MemoryMaintenance
from tests.contract.suites.memory import scene, seed_stream
from tests.contract.suites.repositories import ask, decision

MONDAY = datetime(2026, 6, 1, tzinfo=UTC)


async def test_three_days_on_postgres(sql_store: SqlStore) -> None:
    async with sql_store.engine.begin() as conn:
        await ensure_decision_partitions(conn, datetime(2026, 3, 1, tzinfo=UTC), months=4)
    repo = SqlMemoryRepository(sql_store.engine)
    frames = InMemoryFrameStore()
    clock = FakeClock(MONDAY)
    deps = MemoryDeps(
        repo=repo,
        bus=InMemoryEventBus(),
        frame_store=frames,
        clock=clock,
        text_embedder=WordTextEmbedder(),
        store=sql_store,
    )
    job = MemoryMaintenance(deps, MaintenanceConfig(policy=RetentionPolicy(note_days=1), batch=50))
    s, run_id = await seed_stream(sql_store, retention_days=40)
    other, other_run = await seed_stream(sql_store, retention_days=10)
    async with sql_store.unit_of_work() as u:
        for st, r in ((s, run_id), (other, other_run)):
            q = ask(st.id)
            await u.asks.add(q)
            days_ago = (90, 60, 20, 1)
            await u.decisions.add_many(
                [decision(r, q.id, i, wall_time=MONDAY - timedelta(days=d)) for i, d in enumerate(days_ago)]
            )
        await u.commit()
    note_times = [MONDAY + timedelta(minutes=30 * k) for k in range(3 * 48)]
    for at in note_times:
        t_ms = int((at - MONDAY).total_seconds() * 1000)
        key = await frames.put(run_id, t_ms, b"jpeg")
        await frames.pin(key)
        frame = FrameRecord(id=new_id(), run_id=run_id, t_media_ms=t_ms, wall_time=at, path=key)
        await repo.put_keyframe(frame)
        await repo.add_note(scene(s.id, "A van parks.", at, run_id=run_id, keyframe_id=frame.id))
    clock.advance(3 * 86400 + 300)
    report = await job.run_once()
    assert report.complete
    assert "decisions_y2026m03" in report.partitions_dropped
    assert report.decisions_deleted == 3
    assert report.rollups == {1: 3 * 48, 2: 3 * 24, 3: 3}
    cutoff = clock.now() - timedelta(days=1)
    kept = sum(1 for t in note_times if t >= cutoff)
    counts = await repo.counts()
    assert counts.notes == {0: kept, 1: 3 * 48, 2: 3 * 24, 3: 3}
    assert counts.frames == kept
    assert len(frames.pinned) == kept
    assert counts.decisions == 3
    again = await job.run_once()
    assert (again.rollups, again.notes_deleted, again.decisions_deleted) == ({}, 0, 0)
    assert (await repo.counts()) == counts
