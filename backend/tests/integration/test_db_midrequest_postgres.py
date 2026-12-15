"""A connection that dies in the middle of a request, on a real PostgreSQL: at a statement, a
commit, a rollback, a pool checkout (pre-ping) and while the server is away, the API's store
raises `DatabaseUnavailable` (503 with Retry-After), never a driver error. A bug (a violated
constraint) is still a driver error."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from urllib.parse import urlsplit, urlunsplit

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from openspan03.adapters.persistence.crypto import SecretBox
from openspan03.adapters.persistence.db import DbLimits, make_engine
from openspan03.adapters.persistence.repositories import SqlStore
from openspan03.errors import DatabaseUnavailable
from tests.integration.conftest import KEY, database_url
from tests.integration.tcp_proxy import Proxy

LIMITS = DbLimits(acquire_s=3.0, connect_s=1.0, command_s=3.0, statement_s=2.0, lock_s=1.0)


@pytest.fixture
async def proxy(engine: AsyncEngine) -> AsyncIterator[Proxy]:
    parts = urlsplit(database_url())
    p = Proxy(parts.hostname or "127.0.0.1", parts.port or 5432)
    await p.start()
    yield p
    await p.cut()


@pytest.fixture
async def api_store(proxy: Proxy) -> AsyncIterator[SqlStore]:
    parts = urlsplit(database_url())
    netloc = (
        f"{parts.username}:{parts.password}@127.0.0.1:{proxy.port}"
        if parts.password
        else f"127.0.0.1:{proxy.port}"
    )
    engine = make_engine(urlunsplit(parts._replace(netloc=netloc)), limits=LIMITS)
    store = SqlStore(engine, SecretBox(KEY), limits=LIMITS)
    yield store
    await engine.dispose()


async def _terminate(engine: AsyncEngine, pid: int) -> None:
    async with engine.connect() as admin:
        await admin.execute(text("SELECT pg_terminate_backend(:pid)"), {"pid": pid})
        await admin.commit()
    await asyncio.sleep(0.2)


async def _pid(store: SqlStore, uow_conn: object) -> int:
    del store
    return int((await uow_conn.execute(text("SELECT pg_backend_pid()"))).scalar())  # type: ignore[attr-defined]


async def test_a_connection_killed_before_a_statement(engine: AsyncEngine, api_store: SqlStore) -> None:
    with pytest.raises(DatabaseUnavailable):  # noqa: PT012
        async with api_store.unit_of_work() as uow:
            await _terminate(engine, await _pid(api_store, uow.connection))
            await uow.connection.execute(text("SELECT 1"))


async def test_a_connection_killed_during_a_statement(engine: AsyncEngine, api_store: SqlStore) -> None:
    async def kill_soon(uow_conn: object) -> None:
        pid = await _pid(api_store, uow_conn)
        await asyncio.sleep(0.3)
        await _terminate(engine, pid)

    with pytest.raises(DatabaseUnavailable):  # noqa: PT012
        async with api_store.unit_of_work() as uow:
            killer = asyncio.create_task(kill_soon(uow.connection))
            await asyncio.sleep(0)
            await asyncio.sleep(0.05)
            await uow.connection.execute(text("SELECT pg_sleep(1.5)"))
            await killer


async def test_a_connection_killed_before_the_commit(engine: AsyncEngine, api_store: SqlStore) -> None:
    with pytest.raises(DatabaseUnavailable):  # noqa: PT012
        async with api_store.unit_of_work() as uow:
            await uow.connection.execute(text("INSERT INTO settings (key, value) VALUES ('k', '1')"))
            await _terminate(engine, await _pid(api_store, uow.connection))
            await uow.commit()
    async with engine.connect() as check:  # nothing was stored
        assert (await check.execute(text("SELECT count(*) FROM settings WHERE key = 'k'"))).scalar() == 0


async def test_a_connection_killed_before_an_explicit_rollback(
    engine: AsyncEngine, api_store: SqlStore
) -> None:
    with pytest.raises(DatabaseUnavailable):  # noqa: PT012
        async with api_store.unit_of_work() as uow:
            await _terminate(engine, await _pid(api_store, uow.connection))
            await uow.rollback()


async def test_the_work_of_a_request_survives_a_connection_lost_before_the_closing_rollback(
    engine: AsyncEngine, api_store: SqlStore
) -> None:
    """A read that is finished must not become a 503 because the connection dies before the
    unit of work closes: the server rolled the (empty) transaction back by itself."""
    async with api_store.unit_of_work() as uow:
        assert (await uow.connection.execute(text("SELECT 1"))).scalar() == 1
        await _terminate(engine, await _pid(api_store, uow.connection))


async def test_a_pooled_connection_that_died_is_replaced_by_the_pre_ping(
    engine: AsyncEngine, api_store: SqlStore
) -> None:
    async with api_store.unit_of_work() as uow:
        pid = await _pid(api_store, uow.connection)
    await _terminate(engine, pid)  # now idle in the pool, dead
    async with api_store.unit_of_work() as uow:
        assert (await uow.connection.execute(text("SELECT 1"))).scalar() == 1


async def test_a_checkout_while_the_server_is_away(proxy: Proxy, api_store: SqlStore) -> None:
    async with api_store.unit_of_work() as uow:  # one connection is pooled
        await uow.connection.execute(text("SELECT 1"))
    await proxy.cut()
    with pytest.raises(DatabaseUnavailable):  # pre-ping fails, the reconnect is refused
        async with api_store.unit_of_work():
            pass


async def test_a_statement_while_the_server_goes_away(proxy: Proxy, api_store: SqlStore) -> None:
    with pytest.raises(DatabaseUnavailable):  # noqa: PT012
        async with api_store.unit_of_work() as uow:
            await uow.connection.execute(text("SELECT 1"))
            await proxy.cut()
            await uow.connection.execute(text("SELECT 2"))


async def test_the_store_recovers_when_the_server_returns(proxy: Proxy, api_store: SqlStore) -> None:
    async with api_store.unit_of_work() as uow:
        await uow.connection.execute(text("SELECT 1"))
    port = proxy.port
    await proxy.cut()
    with pytest.raises(DatabaseUnavailable):
        async with api_store.unit_of_work() as uow:
            await uow.connection.execute(text("SELECT 1"))
    await proxy.start(port)
    async with api_store.unit_of_work() as uow:
        assert (await uow.connection.execute(text("SELECT 1"))).scalar() == 1


async def test_the_ping_of_the_readiness_probe_reports_a_lost_server(
    proxy: Proxy, api_store: SqlStore
) -> None:
    await api_store.ping()
    await proxy.cut()
    with pytest.raises(DatabaseUnavailable):
        await api_store.ping()


async def test_a_violated_constraint_is_a_bug_and_stays_a_driver_error(api_store: SqlStore) -> None:
    with pytest.raises(IntegrityError):
        async with api_store.unit_of_work() as uow:
            await uow.connection.execute(text("INSERT INTO settings (key, value) VALUES (NULL, '1')"))
