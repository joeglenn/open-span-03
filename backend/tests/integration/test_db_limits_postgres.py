"""Finding F6 on PostgreSQL: the API's engine gives up on a slow statement and a lock wait with
`database.unavailable`, the engine's own store does not (rollups, retention, migrations and
backups must be able to run for minutes), and a database that has stopped answering costs a request
seconds, not the whole outage. A frozen container is proved by `./x fault-test 5`."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from openspan03.adapters.persistence.crypto import SecretBox
from openspan03.adapters.persistence.db import DbLimits, make_engine
from openspan03.adapters.persistence.memory_repo import SqlMemoryRepository
from openspan03.adapters.persistence.repositories import SqlStore
from openspan03.domain.memory import EmbeddedVector, EmbedderId
from openspan03.errors import DatabaseUnavailable
from openspan03.ports.memory import MemoryFilters
from tests.contract.suites.memory import T0, scene, seed_stream
from tests.integration.conftest import KEY, database_url

SHORT = DbLimits(acquire_s=2.0, connect_s=2.0, command_s=5.0, statement_s=0.4, lock_s=0.4)


@pytest.fixture
async def limited(engine: AsyncEngine) -> AsyncIterator[SqlStore]:
    api_engine = make_engine(database_url(), limits=SHORT)
    store = SqlStore(api_engine, SecretBox(KEY), limits=SHORT)
    yield store
    await api_engine.dispose()


async def test_a_statement_past_the_server_limit_answers_database_unavailable(limited: SqlStore) -> None:
    started = time.monotonic()
    with pytest.raises(DatabaseUnavailable):
        async with limited.unit_of_work() as uow:
            await uow.connection.execute(text("SELECT pg_sleep(5)"))
    assert time.monotonic() - started < 2.0
    async with limited.unit_of_work() as uow:  # the pool is fine afterwards
        assert (await uow.connection.execute(text("SELECT 1"))).scalar() == 1


async def test_the_engines_own_store_may_run_as_long_as_it_takes(
    engine: AsyncEngine, sql_store: SqlStore
) -> None:
    assert sql_store.limits is None
    async with sql_store.unit_of_work() as uow:
        await uow.connection.execute(text("SELECT pg_sleep(1.0)"))  # longer than the API's 0.4 s limit


async def test_a_lock_that_is_held_is_not_waited_for(engine: AsyncEngine, limited: SqlStore) -> None:
    async with engine.connect() as holder:
        await holder.execute(text("LOCK TABLE audit_log IN ACCESS EXCLUSIVE MODE"))
        started = time.monotonic()
        with pytest.raises(DatabaseUnavailable):
            async with limited.unit_of_work() as uow:
                await uow.connection.execute(text("SELECT count(*) FROM audit_log"))
        assert time.monotonic() - started < 2.0
        await holder.rollback()


async def test_the_search_of_the_api_has_the_same_limits(engine: AsyncEngine) -> None:
    api_engine = make_engine(database_url(), limits=SHORT)
    try:
        SqlStore(api_engine, SecretBox(KEY), limits=SHORT)  # registers the translation of timeouts
        repo = SqlMemoryRepository(api_engine, acquire_s=SHORT.acquire_s)
        async with engine.connect() as holder:
            await holder.execute(text("LOCK TABLE memory_notes IN ACCESS EXCLUSIVE MODE"))
            with pytest.raises(DatabaseUnavailable):
                await repo.search_text("van", MemoryFilters(), limit=5)
            await holder.rollback()
    finally:
        await api_engine.dispose()


async def test_a_database_that_accepts_and_never_answers_costs_a_request_a_few_seconds() -> None:
    """What a frozen container looks like from outside: the TCP connection opens, nothing comes back."""

    async def silent(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await asyncio.sleep(30)

    server = await asyncio.start_server(silent, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    limits = DbLimits(acquire_s=1.5, connect_s=1.0, command_s=1.0, statement_s=1.0, lock_s=1.0)
    frozen = make_engine(f"postgresql://u:p@127.0.0.1:{port}/d", limits=limits)
    store = SqlStore(frozen, SecretBox(KEY), limits=limits)
    started = time.monotonic()
    try:
        with pytest.raises(DatabaseUnavailable) as raised:
            async with store.unit_of_work():
                pass
        assert time.monotonic() - started < 3.0
        assert raised.value.retry_after_s == 5.0
    finally:
        await frozen.dispose()
        server.close()


async def test_adding_vectors_does_not_hold_the_event_loop(engine: AsyncEngine, sql_store: SqlStore) -> None:
    """The vector text of a batch (16 notes x 1024 numbers, here 64) is made in a worker thread."""
    s, _ = await seed_stream(sql_store)
    repo = SqlMemoryRepository(engine)
    notes = [scene(s.id, f"note {i}", T0) for i in range(64)]
    for n in notes:
        await repo.add_note(n)
    embedder = EmbedderId("big", 1024)
    pairs = [
        (n.id, EmbeddedVector(embedder, tuple(float(i + j) / 100 for j in range(1024))))
        for i, n in enumerate(notes)
    ]
    gaps: list[float] = []

    async def ticker() -> None:
        last = time.perf_counter()
        while True:
            await asyncio.sleep(0.005)
            now = time.perf_counter()
            gaps.append(now - last)
            last = now

    task = asyncio.create_task(ticker())
    stored = await repo.add_note_vectors(pairs)
    task.cancel()
    assert stored == 64
    assert max(gaps) < 0.1, max(gaps)
    assert (await repo.vector_backlog(embedder)).waiting == 0
