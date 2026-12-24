"""Reads that must not grow with the length of a run (PostgreSQL): the rows the database touches for
a camera's current answers and for the frames events use."""

# ruff: noqa: S608  # constants only: the SQL builds synthetic data

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator
from typing import Any

import pytest
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncEngine

from openspan03.adapters.persistence.memory_repo import SqlMemoryRepository
from openspan03.adapters.persistence.repositories import SqlStore
from openspan03.domain.asks import AskSpec
from openspan03.ports.repositories import UnitOfWork
from openspan03.ports.storage import frame_key
from openspan03.services.memory import event_history

BEATS = 20_000

SEED = [
    """INSERT INTO streams (id, name, kind, cadence_preset, created_at)
       SELECT 's' || i, 's' || i, 'rtsp', 'balanced', now() FROM generate_series(1, 2) AS i""",
    """INSERT INTO asks (id, stream_id, question, enabled, position, created_at, archived_at)
       SELECT 'a' || i || k, 's' || i, 'q', k = 'on', 0, now(), CASE k WHEN 'archived' THEN now() END
       FROM generate_series(1, 2) AS i, unnest(ARRAY['on', 'off', 'archived', 'seldom']) AS k""",
    """INSERT INTO runs (id, stream_id, mode, models, started_at, stats)
       SELECT 'r' || i, 's' || i, 'live', '{}', now(), '{}' FROM generate_series(1, 2) AS i""",
    f"""INSERT INTO decisions (run_id, ask_id, t_media_ms, wall_time, answer, confidence, probs, state,
                               latency_ms, carried)
       SELECT r.id, a.id, n, now(), 'no', 0.9, '{{}}', 'off', 1, false
       FROM runs r JOIN asks a USING (stream_id), generate_series(1, {BEATS}) AS n
       WHERE a.id NOT LIKE '%seldom'""",
    f"""INSERT INTO events (id, run_id, ask_id, kind, to_state, start_ms, confirmed, frame_id, acknowledged)
       SELECT a.id || n, r.id, a.id, 'state_change', (ARRAY['on', 'off', 'unknown'])[1 + n % 3], n / 2,
              CASE n % 5 WHEN 0 THEN false END,
              'f' || r.id || n, false
       FROM runs r JOIN asks a USING (stream_id), generate_series(1, {BEATS}) AS n
       WHERE a.id NOT LIKE '%seldom'""",
    """INSERT INTO events (id, run_id, ask_id, kind, to_state, start_ms, acknowledged)
       SELECT 'once' || i, 'r' || i, 'a' || i || 'seldom', 'state_change', 'on', 0, false
       FROM generate_series(1, 2) AS i""",
    f"""INSERT INTO frames (id, run_id, t_media_ms, wall_time, path)
       SELECT 'f' || r.id || n, r.id, n, now(), r.id || '/' || lpad(n::text, 12, '0') || '.jpg'
       FROM runs r, generate_series(1, {BEATS}) AS n""",
    "ANALYZE",
]


@pytest.fixture
async def long_runs(engine: AsyncEngine, sql_store: SqlStore) -> SqlStore:
    async with engine.begin() as conn:
        for statement in SEED:
            await conn.execute(text(statement))
    return sql_store


@pytest.fixture
def statements(engine: AsyncEngine) -> Iterator[list[tuple[str, Any]]]:
    seen: list[tuple[str, Any]] = []

    def record(conn: object, cursor: object, statement: str, parameters: Any, *rest: object) -> None:
        seen.append((statement, parameters))

    event.listen(engine.sync_engine, "before_cursor_execute", record)
    yield seen
    event.remove(engine.sync_engine, "before_cursor_execute", record)


def rows_touched(node: dict[str, Any], table: str | None) -> float:
    """Rows the plan's scans (of `table`) read, those a filter threw away included."""
    own = 0.0
    if "Scan" in node["Node Type"] and table in (None, node.get("Relation Name")):
        own = (node["Actual Rows"] + node.get("Rows Removed by Filter", 0)) * node["Actual Loops"]
    return own + sum(rows_touched(child, table) for child in node.get("Plans", ()))


async def touched(engine: AsyncEngine, statements: list[tuple[str, Any]], table: str | None = None) -> float:
    total = 0.0
    async with engine.connect() as conn:
        for statement, parameters in list(statements):
            plan = await conn.exec_driver_sql(f"EXPLAIN (ANALYZE, FORMAT JSON) {statement}", parameters)
            total += rows_touched(plan.scalar_one()[0]["Plan"], table)
    return total


async def test_the_frames_events_use_are_not_found_by_reading_every_frame(
    long_runs: SqlStore, engine: AsyncEngine, statements: list[tuple[str, Any]]
) -> None:
    keys = [frame_key("r1", t) for t in range(1, 101)]
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE events SET frame_id = NULL WHERE frame_id = 'fr17'"))
    statements.clear()
    used = await SqlMemoryRepository(engine).referenced_frame_paths(keys)
    assert used == set(keys) - {frame_key("r1", 7)}
    frames = [s for s in statements if "FROM frames" in s[0]]
    assert await touched(engine, frames, "frames") <= 200  # of 40 000


Read = Callable[[UnitOfWork], Awaitable[Any]]


@pytest.mark.parametrize(
    "read",
    [
        lambda u: u.decisions.last_for_run("r1"),
        lambda u: u.decisions.last_for_runs(["r1", "r2"]),
        lambda u: u.events.latest_state_changes(["r1", "r2"]),
        lambda u: u.events.newest_changes("r1", "a1on", limit=100),
        lambda u: u.events.newest_changes("r1", "a1seldom", limit=100),
    ],
    ids=["last_for_run", "last_for_runs", "latest_state_changes", "newest_changes", "newest_changes_seldom"],
)
async def test_the_newest_row_of_each_ask_is_not_found_by_reading_the_run(
    long_runs: SqlStore, engine: AsyncEngine, statements: list[tuple[str, Any]], read: Read
) -> None:
    async with long_runs.unit_of_work() as uow:
        assert await read(uow)
    assert await touched(engine, statements) < 500  # of 120 000


async def test_a_resume_does_not_read_every_event_of_the_run(
    long_runs: SqlStore, engine: AsyncEngine, statements: list[tuple[str, Any]]
) -> None:
    plain, latched = (
        AskSpec.model_validate(
            {
                "kind": "bool",
                "probe": "Is the door open?",
                "options": [{"label": "A", "key": "yes"}, {"label": "B", "key": "no"}],
                "aggregate": {"type": "hysteresis", "latch": latch},
            }
        )
        for latch in (False, True)
    )
    asks = [("a1on", plain), ("a1off", latched), ("a1seldom", latched)]
    # n = 19 999 is the last one that stands: (ARRAY[on, off, unknown])[1 + 19 999 % 3]
    assert await event_history(long_runs, "s1", asks, run_id="r1") == {
        "a1on": "off",
        "a1off": "on",
        "a1seldom": "on",
    }
    assert await touched(engine, statements) < 500  # of 60 000


async def test_the_newest_rows_are_those_of_every_ask_archived_or_not(long_runs: SqlStore) -> None:
    async with long_runs.unit_of_work() as uow:
        last = await uow.decisions.last_for_runs(["r2", "r1", "none"])
        changes = await uow.events.latest_state_changes(["r2", "r1", "none"])
    asks = {f"r{i}": [f"a{i}archived", f"a{i}off", f"a{i}on"] for i in (1, 2)}
    assert {r: [d.ask_id for d in ds] for r, ds in last.items()} == asks | {"none": []}
    assert {d.t_media_ms for ds in last.values() for d in ds} == {BEATS}
    # n = 20 000 was rejected; 19 999 and 19 998 start at different times, so the later one it is
    assert [(e.run_id, e.id) for e in changes] == [
        (f"r{i}", id_) for i in (1, 2) for id_ in [*(f"{a}{BEATS - 1}" for a in asks[f"r{i}"]), f"once{i}"]
    ]
