"""`/readyz` against a frozen database (fault scenario 5, `pause_30s`: 14.1 s to report not ready
against a documented 12 s). The probe itself must answer within READY_TIMEOUT_S plus a short
margin, however long the frozen connection takes to unwind (the driver's own limit is 8 s)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from urllib.parse import urlsplit, urlunsplit

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from openspan03.adapters.persistence.crypto import SecretBox
from openspan03.adapters.persistence.db import DbLimits, make_engine
from openspan03.adapters.persistence.repositories import SqlStore
from openspan03.api.routers.system import READY_TIMEOUT_S, database_ready
from tests.integration.conftest import KEY, database_url
from tests.integration.tcp_proxy import Proxy

LIMITS = DbLimits()  # the shipped limits: 5 s acquire, 8 s command


@pytest.fixture
async def frozen_setup(engine: AsyncEngine) -> AsyncIterator[tuple[Proxy, SqlStore]]:
    parts = urlsplit(database_url())
    proxy = Proxy(parts.hostname or "127.0.0.1", parts.port or 5432)
    await proxy.start()
    auth = f"{parts.username}:{parts.password}@" if parts.password else ""
    api_engine = make_engine(
        urlunsplit(parts._replace(netloc=f"{auth}127.0.0.1:{proxy.port}")), limits=LIMITS
    )
    store = SqlStore(api_engine, SecretBox(KEY), limits=LIMITS)
    yield proxy, store
    proxy.frozen.clear()
    await proxy.cut()
    await api_engine.dispose()


async def test_the_probe_answers_within_its_own_limit_while_the_database_is_frozen(
    frozen_setup: tuple[Proxy, SqlStore],
) -> None:
    proxy, store = frozen_setup
    async with store.unit_of_work() as uow:  # a pooled connection that will be frozen
        await uow.connection.execute(text("SELECT 1"))
    assert await database_ready(store, READY_TIMEOUT_S)
    proxy.frozen.set()
    started = time.monotonic()
    assert not await database_ready(store, READY_TIMEOUT_S)
    assert time.monotonic() - started < READY_TIMEOUT_S + 0.5


async def test_probes_during_a_freeze_do_not_pile_up(frozen_setup: tuple[Proxy, SqlStore]) -> None:
    proxy, store = frozen_setup
    async with store.unit_of_work() as uow:
        await uow.connection.execute(text("SELECT 1"))
    proxy.frozen.set()
    before = len(asyncio.all_tasks())
    for _ in range(5):
        started = time.monotonic()
        assert not await database_ready(store, 0.5)
        assert time.monotonic() - started < 1.0
    assert len(asyncio.all_tasks()) - before <= 2  # one probe in flight, not five
