"""Monthly partitions of `decisions`."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from openspan03.adapters.persistence.db import ensure_decision_partitions
from openspan03.adapters.persistence.repositories import SqlStore
from tests.contract.suites.repositories import ask, decision, run, stream


async def _partition_of_rows(store: SqlStore) -> list[str]:
    async with store.engine.connect() as conn:
        rows = await conn.execute(text("SELECT tableoid::regclass::text FROM decisions ORDER BY t_media_ms"))
        return list(rows.scalars())


async def test_partitions_created_and_used(sql_store: SqlStore) -> None:
    async with sql_store.engine.begin() as conn:
        for name in ("decisions_y2026m12", "decisions_y2027m01", "decisions_y2027m02"):
            await conn.execute(text(f"DROP TABLE IF EXISTS {name}"))
        created = await ensure_decision_partitions(conn, datetime(2026, 12, 15, tzinfo=UTC), months=2)
        again = await ensure_decision_partitions(conn, datetime(2026, 12, 1, tzinfo=UTC), months=2)
    assert created == ["decisions_y2026m12", "decisions_y2027m01"]
    assert again == []
    s = stream()
    a = ask(s.id)
    r = run(s.id)
    async with sql_store.unit_of_work() as u:
        await u.streams.add(s)
        await u.asks.add(a)
        await u.runs.add(r)
        await u.decisions.add_many(
            [
                decision(r.id, a.id, 0, wall_time=datetime(2026, 12, 31, 23, 59, 59, tzinfo=UTC)),
                decision(r.id, a.id, 1, wall_time=datetime(2027, 1, 1, tzinfo=UTC)),
                decision(r.id, a.id, 2, wall_time=datetime(2027, 2, 1, tzinfo=UTC)),
            ]
        )
        await u.commit()
    assert await _partition_of_rows(sql_store) == [
        "decisions_y2026m12",
        "decisions_y2027m01",
        "decisions_default",
    ]

    # A partition created later takes over the rows parked in the default partition.
    async with sql_store.engine.begin() as conn:
        assert await ensure_decision_partitions(conn, datetime(2027, 2, 1, tzinfo=UTC), months=1) == [
            "decisions_y2027m02"
        ]
    assert (await _partition_of_rows(sql_store))[-1] == "decisions_y2027m02"
    async with sql_store.unit_of_work() as u:
        assert len(await u.decisions.in_range(r.id)) == 3


async def test_concurrent_callers_do_not_race(engine: AsyncEngine) -> None:
    """Two app processes starting at once (finding 18): both succeed, each partition once."""
    async with engine.begin() as conn:
        for name in ("decisions_y2031m05", "decisions_y2031m06"):
            await conn.execute(text(f"DROP TABLE IF EXISTS {name}"))

    async def ensure() -> list[str]:
        async with engine.begin() as conn:
            return await ensure_decision_partitions(conn, datetime(2031, 5, 3, tzinfo=UTC), months=2)

    first, second = await asyncio.gather(ensure(), ensure())
    assert sorted(first + second) == ["decisions_y2031m05", "decisions_y2031m06"]
