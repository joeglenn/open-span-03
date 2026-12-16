"""Retention on live runs against PostgreSQL: the contract suite, the query plans of the delete
statements (they use the run indexes, not a scan of a whole table), and the disk-use figures
against relation sizes."""

# ruff: noqa: S608, E501  # test-owned SQL that builds synthetic data

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from openspan03.adapters.persistence.db import ensure_decision_partitions
from openspan03.adapters.persistence.memory_repo import SqlMemoryRepository
from openspan03.adapters.persistence.repositories import SqlStore
from openspan03.adapters.persistence.retention_repo import UNANALYSED_COUNT_CAP, SqlRetentionRepository
from openspan03.domain.retention import TrimRun
from tests.contract.suites.retention import (
    RetentionBudgetContract,
    RetentionContract,
    RetentionEnv,
    RetentionPartitionDropContract,
    RetentionReadersContract,
    RetentionSafetyContract,
    RetentionUnackedAlertsContract,
    RetentionWaitStoppedContract,
)


class TestPostgresRetention(
    RetentionContract,
    RetentionReadersContract,
    RetentionBudgetContract,
    RetentionSafetyContract,
    RetentionWaitStoppedContract,
    RetentionPartitionDropContract,
    RetentionUnackedAlertsContract,
):
    @pytest.fixture(params=["postgres"])
    def env(self, sql_store: SqlStore, tmp_path: Path) -> RetentionEnv:
        async def ensure(start: datetime, months: int) -> None:
            async with sql_store.engine.begin() as conn:
                await ensure_decision_partitions(conn, start, months)

        return RetentionEnv(
            store=sql_store,
            memory=SqlMemoryRepository(sql_store.engine),
            retention=SqlRetentionRepository(sql_store.engine),
            ensure_partitions=ensure,
            root=tmp_path / "frames",
        )


NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
HOURS = 48
FRAME_MS, LOC_MS = 10_500, 2_880


async def _seed_live_run(engine: AsyncEngine, sid: str) -> str:
    """One stream with a live run of two days: kept frames with their events, and localizations
    (the soak's rates), the run's mark set at the middle."""
    rid = f"{sid}-run"
    start = NOW - timedelta(hours=HOURS)
    end = HOURS * 3_600_000
    async with engine.begin() as conn:
        await ensure_decision_partitions(conn, start - timedelta(days=31), 3)
        await conn.execute(
            text(
                "INSERT INTO streams (id, name, kind, cadence_preset, retention_days, created_at) "
                "VALUES (:s, :s, 'rtsp', 'balanced', 1, :at)"
            ),
            {"s": sid, "at": start},
        )
        await conn.execute(
            text(
                "INSERT INTO asks (id, stream_id, question, enabled, position, created_at) VALUES (:a, :s, 'q?', true, 0, :at)"
            ),
            {"a": f"{sid}-ask", "s": sid, "at": start},
        )
        await conn.execute(
            text(
                "INSERT INTO runs (id, stream_id, mode, models, started_at, stats) "
                "VALUES (:r, :s, 'live', '{}'::jsonb, :at, '{}'::jsonb)"
            ),
            {"r": rid, "s": sid, "at": start},
        )
        await conn.execute(
            text(
                "INSERT INTO frames (id, run_id, t_media_ms, wall_time, path) SELECT :r || 'f' || t, :r, t, "
                "CAST(:at AS timestamptz) + t * interval '1 millisecond', :r || '/' || lpad(t::text, 12, '0') || '.jpg' "
                "FROM generate_series(0, :end, :step) t"
            ),
            {"r": rid, "at": start, "end": end, "step": FRAME_MS},
        )
        await conn.execute(
            text(
                "INSERT INTO events (id, run_id, ask_id, kind, from_state, to_state, start_ms, end_ms, confirmed, "
                "frame_id, acknowledged) SELECT :r || 'e' || t, :r, :a, 'state_change', 'off', "
                "CASE WHEN (t / CAST(:step AS bigint)) % 2 = 0 THEN 'on' ELSE 'off' END, t, t + CAST(:step AS bigint), "
                "true, :r || 'f' || t, false FROM generate_series(0, CAST(:last AS bigint), CAST(:step AS bigint)) t"
            ),
            {"r": rid, "a": f"{sid}-ask", "last": end - FRAME_MS, "step": FRAME_MS},
        )
        await conn.execute(
            text(
                "INSERT INTO localizations (id, run_id, ask_id, t_media_ms, w, h, grid, boxes, tracks, count) "
                "SELECT :r || 'l' || t, :r, :a, t, 32, 32, convert_to(repeat(md5(t::text), 32), 'UTF8'), "
                "'[[0.1, 0.2, 0.3, 0.4]]'::jsonb, '[]'::jsonb, 1 FROM generate_series(0, :end, :step) t"
            ),
            {"r": rid, "a": f"{sid}-ask", "end": end, "step": LOC_MS},
        )
        await conn.execute(
            text(
                "INSERT INTO run_trims (run_id, trimmed_to_ms, trimmed_to_at, updated_at) "
                "VALUES (:r, CAST(:ms AS bigint), CAST(:at AS timestamptz) + CAST(:ms AS bigint) * interval '1 millisecond', now())"
            ),
            {"r": rid, "ms": end // 2 - 3_600_000, "at": start},
        )
        await conn.execute(text("ANALYZE frames, events, localizations, run_trims, runs"))
    return rid


def _capture(engine: AsyncEngine) -> dict[str, tuple[str, object]]:
    seen: dict[str, tuple[str, object]] = {}

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def _keep(conn, cursor, statement, parameters, context, executemany):  # noqa: PLR0917
        m = re.search(r"\bDELETE FROM (\w+)", statement)
        if m:
            seen.setdefault(m.group(1), (statement, parameters))
        elif "AS has_events" in statement:
            seen.setdefault("trim_runs", (statement, parameters))
        elif statement.lstrip().startswith("WITH r AS") and "events x" in statement:
            seen.setdefault("count_older_events", (statement, parameters))

    return seen


async def _plan(engine: AsyncEngine, statement: str, parameters: object) -> str:
    async with engine.connect() as conn:
        tx = await conn.begin()
        rows = (await conn.exec_driver_sql("EXPLAIN (COSTS OFF) " + statement, parameters)).all()  # type: ignore[arg-type]
        await tx.rollback()
    return "\n".join(r[0] for r in rows)


async def test_delete_plans_read_the_run_index_and_never_scan_a_whole_table(sql_store: SqlStore) -> None:
    engine = sql_store.engine
    rid = await _seed_live_run(engine, "plan-a")
    await _seed_live_run(engine, "plan-b")  # another stream's rows the statements must not read
    repo = SqlRetentionRepository(engine)
    before = NOW - timedelta(days=1)
    seen = _capture(engine)
    run = TrimRun(rid, whole=False, trimmed_to_ms=HOURS * 3_600_000 // 2 - 3_600_000)
    assert (await repo.trim_events("plan-a", run, before=before, now=NOW, limit=50)).count == 50
    assert (await repo.trim_localizations("plan-a", run, before=before, now=NOW, limit=50)).count == 50
    assert (await repo.trim_frames("plan-a", before=before, now=NOW, limit=50)).count > 0
    assert [r.run_id for r in await repo.trim_runs("plan-a", before=before)] == [rid]
    await repo.count_older("plan-a", before=before, cap=20_000)
    assert set(seen) >= {"events", "localizations", "frames", "trim_runs", "count_older_events"}
    # the would-remove count works out each run's mark once (it ran a frames lookup per event: 19 s
    # for 20000 events on real data)
    count_plan = await _plan(engine, *seen["count_older_events"])
    assert "CTE r" in count_plan, count_plan
    for table, (statement, parameters) in seen.items():
        plan = await _plan(engine, statement, parameters)
        print(f"--- {table}\n{plan}")  # the plans, with -s
        for big in ("events", "localizations", "frames"):
            assert f"Seq Scan on {big}" not in plan, (table, plan)


async def test_row_bytes_do_not_grow_when_retention_leaves_free_space(sql_store: SqlStore) -> None:
    engine = sql_store.engine
    rid = await _seed_live_run(engine, "size-a")
    repo = SqlRetentionRepository(engine)
    first = await repo.table_sizes()
    async with engine.begin() as conn:  # half the rows go, the files keep their size
        for table, col in (("localizations", "t_media_ms"), ("events", "start_ms"), ("frames", "t_media_ms")):
            await conn.execute(
                text(f"DELETE FROM {table} WHERE run_id = :r AND {col} < :half"),
                {"r": rid, "half": HOURS * 1_800_000},
            )
    async with engine.connect() as plain:
        auto = await plain.execution_options(isolation_level="AUTOCOMMIT")
        await auto.execute(text("VACUUM ANALYZE localizations, events, frames"))
    second = await repo.table_sizes()
    for name in ("localizations", "events", "frames"):
        a, b = first[name], second[name]
        assert a.row_bytes is not None
        assert b.row_bytes is not None
        assert b.bytes / b.rows > 1.5 * a.bytes / a.rows  # the file size per row grew
        assert abs(b.row_bytes - a.row_bytes) / a.row_bytes < 0.1, name  # the estimate did not
        # and it is close to the file size per row of the fresh table (no free space yet)
        assert 0.7 < a.row_bytes / (a.bytes / a.rows) < 1.1, (name, a)


async def test_table_sizes_never_count_a_table_that_was_not_analysed(sql_store: SqlStore) -> None:
    """S5: right after a restore (or on a new table) the planner has no row estimate
    (reltuples = -1); the figures then count at most UNANALYSED_COUNT_CAP rows, never a whole table
    that may be huge (and never show such a table as empty)."""
    engine = sql_store.engine
    await _seed_live_run(engine, "size-b")
    async with engine.begin() as conn:
        # what pg_restore leaves: data without statistics
        await conn.execute(text("UPDATE pg_class SET reltuples = -1 WHERE relname = 'localizations'"))
    seen: list[str] = []

    def spy(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        seen.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", spy)
    try:
        sizes = await SqlRetentionRepository(engine).table_sizes()
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", spy)
    seeded = sizes["localizations"].rows
    assert 0 < seeded <= UNANALYSED_COUNT_CAP  # counted, but only up to the cap
    assert not [
        q for q in seen if re.search(r"count\(\*\) from (localizations|events|frames|decisions)", q.lower())
    ]
    assert [q for q in seen if "limit" in q.lower() and "from localizations" in q.lower()]
    async with engine.connect() as plain:
        auto = await plain.execution_options(isolation_level="AUTOCOMMIT")
        await auto.execute(text("ANALYZE localizations"))
    assert (await SqlRetentionRepository(engine).table_sizes())["localizations"].rows > 0


DST_NOW = datetime(2026, 11, 5, 18, 0, tzinfo=UTC)  # four days after the US autumn change


async def _seed_hourly_decisions(engine: AsyncEngine, sid: str, *, days: int, retention: int) -> str:
    rid = f"{sid}-run"
    start = DST_NOW - timedelta(days=days)
    async with engine.begin() as conn:
        await ensure_decision_partitions(conn, start - timedelta(days=31), 3)
        await conn.execute(
            text(
                "INSERT INTO streams (id, name, kind, cadence_preset, retention_days, created_at) "
                "VALUES (:s, :s, 'rtsp', 'balanced', :d, :at)"
            ),
            {"s": sid, "d": retention, "at": start},
        )
        await conn.execute(
            text(
                "INSERT INTO asks (id, stream_id, question, enabled, position, created_at) VALUES (:a, :s, 'q?', true, 0, :at)"
            ),
            {"a": f"{sid}-ask", "s": sid, "at": start},
        )
        await conn.execute(
            text(
                "INSERT INTO runs (id, stream_id, mode, models, started_at, stats) VALUES (:r, :s, 'live', '{}'::jsonb, :at, '{}'::jsonb)"
            ),
            {"r": rid, "s": sid, "at": start},
        )
        await conn.execute(
            text(
                "INSERT INTO decisions (run_id, ask_id, t_media_ms, wall_time, answer, confidence, probs, state, "
                "latency_ms, carried, covered_mass, readout_route, state_source) "
                "SELECT :r, :a, h * 3600000, CAST(:at AS timestamptz) + h * interval '1 hour', 'no', 0.9, "
                "'{\"no\": 0.9}'::jsonb, 'off', 40, false, 0.99, 'logit_bias', 'model' "
                "FROM generate_series(0, :n) h"
            ),
            {"r": rid, "a": f"{sid}-ask", "at": start, "n": days * 24},
        )
    return rid


async def test_the_app_talks_to_postgresql_in_utc(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        assert await conn.scalar(text("SHOW timezone")) == "UTC"


async def test_a_session_in_a_daylight_saving_zone_still_removes_after_the_autumn_change(
    engine: AsyncEngine,
) -> None:
    """S-A: the statement's own bound is N x 24 h, like the Python cutoff. With `days =>` it was
    an hour earlier for N days after the autumn change in America/Chicago, and every statement
    refused its cutoff."""
    rid = await _seed_hourly_decisions(engine, "dst", days=12, retention=7)
    chicago = create_async_engine(
        engine.url.render_as_string(hide_password=False),
        poolclass=NullPool,
        connect_args={"server_settings": {"timezone": "America/Chicago"}},
    )
    try:
        async with chicago.connect() as conn:
            assert await conn.scalar(text("SHOW timezone")) == "America/Chicago"
        cutoff = DST_NOW - timedelta(days=7)
        deleted = await SqlMemoryRepository(chicago).delete_decisions(
            "dst", before=cutoff, limit=10_000, now=DST_NOW
        )
        assert deleted == 5 * 24  # every hour older than exactly 7 x 24 h, none newer
        async with chicago.connect() as conn:
            oldest = await conn.scalar(
                text("SELECT min(wall_time) FROM decisions WHERE run_id = :r"), {"r": rid}
            )
        assert oldest == cutoff
        # a cutoff one hour later than the setting allows is still refused
        later = cutoff + timedelta(hours=1)
        assert (
            await SqlMemoryRepository(chicago).delete_decisions(
                "dst", before=later, limit=10_000, now=DST_NOW
            )
            == 0
        )
    finally:
        await chicago.dispose()


async def test_two_patches_of_one_stream_do_not_lose_a_cancelled_wait(sql_store: SqlStore) -> None:
    """L-c: the PATCH routes read the stream FOR UPDATE, so a second read-modify-write waits for
    the first and starts from its result: a cancelled shortening cannot come back."""
    import asyncio  # noqa: PLC0415

    from openspan03.domain.retention import hold_update  # noqa: PLC0415
    from tests.contract.suites.repositories import stream  # noqa: PLC0415

    s = stream(name="race", retention_days=7).model_copy(
        update={"retention_held_days": 30, "retention_hold_until": NOW + timedelta(hours=12)}
    )
    async with sql_store.unit_of_work() as u:
        await u.streams.add(s)
        await u.commit()
    first_read = asyncio.Event()

    async def cancel() -> None:  # the user sets it back to 30: the wait ends
        async with sql_store.unit_of_work() as u:
            cur = await u.streams.get(s.id, for_update=True)
            assert cur is not None
            first_read.set()
            await asyncio.sleep(0.3)  # the other PATCH arrives meanwhile
            await u.streams.update(cur.model_copy(update=hold_update(cur, 30, NOW, 24.0)))
            await u.commit()

    async def toggle() -> None:  # a monitor switch, from a model read after the first one
        await first_read.wait()
        async with sql_store.unit_of_work() as u:
            cur = await u.streams.get(s.id, for_update=True)
            assert cur is not None
            await u.streams.update(cur.model_copy(update={"name": "race (renamed)"}))
            await u.commit()

    await asyncio.gather(cancel(), toggle())
    async with sql_store.unit_of_work() as u:
        final = await u.streams.get(s.id)
    assert final is not None
    assert final.name == "race (renamed)"
    assert (final.retention_days, final.retention_held_days, final.retention_hold_until) == (30, None, None)
