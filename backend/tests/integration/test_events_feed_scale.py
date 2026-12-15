"""The events feed on PostgreSQL with 200 000 events: correct keyset paging (stable order
with ties, no gaps, no repeats) and the query plan of a page (printed with `-s`)."""

# ruff: noqa: S608  # constants and test-owned text only: the SQL builds synthetic data

from __future__ import annotations

import time
from datetime import datetime

import pytest
from sqlalchemy import text
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncEngine

from openspan03.adapters.persistence.repositories import SqlEvents, SqlStore

STREAMS = 20
RUNS = 2000
EVENTS_PER_RUN = 100  # 200 000 events

SEED = [
    f"""INSERT INTO streams (id, name, kind, cadence_preset, created_at)
        SELECT 's' || lpad(i::text, 3, '0'), 'stream ' || i, 'rtsp', 'balanced', now()
        FROM generate_series(0, {STREAMS - 1}) AS i""",
    # Groups of four runs start at the same instant: events tie on `at` across runs.
    f"""INSERT INTO runs (id, stream_id, mode, models, started_at, stats)
        SELECT 'r' || lpad(i::text, 5, '0'), 's' || lpad((i % {STREAMS})::text, 3, '0'),
               CASE WHEN i % 2 = 0 THEN 'live' ELSE 'batch' END, '{{}}'::jsonb,
               timestamptz '2026-01-01 00:00:00+00' + (i / 4) * interval '1 hour', '{{}}'::jsonb
        FROM generate_series(0, {RUNS - 1}) AS i""",
    # Two events per media time within a run (ties inside a run) and across the tied runs.
    f"""INSERT INTO events (id, run_id, kind, to_state, start_ms, acknowledged)
        SELECT 'e' || lpad(r::text, 5, '0') || lpad(n::text, 3, '0'), 'r' || lpad(r::text, 5, '0'),
               CASE WHEN n % 3 = 0 THEN 'alert' ELSE 'state_change' END, 'on',
               ((n / 2) * 60000)::bigint, n % 7 = 0
        FROM generate_series(0, {RUNS - 1}) AS r, generate_series(0, {EVENTS_PER_RUN - 1}) AS n""",
    "ANALYZE streams, runs, events",
]

FEED_AT = "r.started_at + make_interval(0, 0, 0, 0, 0, 0, e.start_ms / 1000.0)"


@pytest.fixture
async def seeded(engine: AsyncEngine, sql_store: SqlStore) -> SqlStore:
    async with engine.begin() as conn:
        for statement in SEED:
            await conn.execute(text(statement))
    return sql_store


async def reference(engine: AsyncEngine, where: str, params: dict[str, object]) -> list[str]:
    q = (
        "SELECT e.id FROM events e JOIN runs r ON r.id = e.run_id "
        f"WHERE {where} ORDER BY ({FEED_AT}) DESC, e.id DESC"
    )
    async with engine.connect() as conn:
        return [row[0] for row in await conn.execute(text(q), params)]


async def walk(store: SqlStore, limit: int, max_pages: int | None = None, **filters: object) -> list[str]:
    """Pages through the feed like the route does: limit + 1 rows, cursor = the last item."""
    ids: list[str] = []
    before: tuple[datetime, str] | None = None
    pages = 0
    while max_pages is None or pages < max_pages:
        async with store.unit_of_work() as uow:
            rows = await uow.events.feed(before=before, limit=limit + 1, **filters)  # type: ignore[arg-type]
        page = rows[:limit]
        ids += [e.id for e, _, _ in page]
        pages += 1
        if len(rows) <= limit:
            break
        before = (page[-1][2], page[-1][0].id)
    return ids


async def test_walk_matches_the_reference_order_with_ties(seeded: SqlStore, engine: AsyncEngine) -> None:
    streams = ["s003", "s004"]
    want = await reference(engine, "r.stream_id IN ('s003', 's004')", {})
    assert len(want) == 2 * (RUNS // STREAMS) * EVENTS_PER_RUN
    got = await walk(seeded, 200, stream_ids=streams)
    assert got == want  # no gap, no repeat, same order
    assert len(set(got)) == len(got)


async def test_walk_with_filters_and_a_window(seeded: SqlStore, engine: AsyncEngine) -> None:
    where = (
        "r.stream_id = 's007' AND e.kind = 'alert' AND NOT e.acknowledged "
        f"AND ({FEED_AT}) >= timestamptz '2026-01-05 00:00:00+00' "
        f"AND ({FEED_AT}) < timestamptz '2026-01-12 00:00:00+00'"
    )
    want = await reference(engine, where, {})
    assert want
    got = await walk(
        seeded,
        37,
        stream_ids=["s007"],
        kinds=["alert"],
        acknowledged=False,
        since=datetime.fromisoformat("2026-01-05T00:00:00+00:00"),
        until=datetime.fromisoformat("2026-01-12T00:00:00+00:00"),
    )
    assert got == want


async def test_first_pages_of_the_whole_table_are_the_newest(seeded: SqlStore, engine: AsyncEngine) -> None:
    want = (await reference(engine, "true", {}))[:1000]
    assert await walk(seeded, 200, max_pages=5) == want


async def test_page_plans_and_timings(
    seeded: SqlStore, engine: AsyncEngine, capsys: pytest.CaptureFixture[str]
) -> None:
    """Prints EXPLAIN (ANALYZE, BUFFERS) of the first page and of a deep page (use -s)."""
    async with seeded.unit_of_work() as uow:
        assert isinstance(uow.events, SqlEvents)
    deep = (
        datetime.fromisoformat("2026-01-03T00:00:00+00:00"),
        "e99999999",
    )
    cases = {
        "first page, no filter": {},
        "first page, one stream": {"stream_ids": ["s003"]},
        "deep page, no filter": {"before": deep},
        "first page, unacknowledged alerts": {"kinds": ["alert"], "acknowledged": False},
        "window of one day": {
            "since": datetime.fromisoformat("2026-01-10T00:00:00+00:00"),
            "until": datetime.fromisoformat("2026-01-11T00:00:00+00:00"),
        },
    }
    report: list[str] = []
    for name, filters in cases.items():
        query = SqlEvents.feed_query(limit=51, **filters)  # type: ignore[arg-type]
        dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
        sql = str(query.compile(dialect=dialect, compile_kwargs={"literal_binds": True}))
        async with engine.connect() as conn:
            plan = [r[0] for r in await conn.execute(text("EXPLAIN (ANALYZE, BUFFERS) " + sql))]
            started = time.perf_counter()
            await conn.execute(text(sql))
        report.append(f"--- {name}: {1000 * (time.perf_counter() - started):.1f} ms\n" + "\n".join(plan))
    with capsys.disabled():
        print("\n" + "\n".join(report))
