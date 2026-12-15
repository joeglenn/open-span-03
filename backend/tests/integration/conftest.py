"""Integration tests run against the throwaway PostgreSQL of deploy/compose.test.yml (./x test-int)."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.pool import NullPool

from openspan03.adapters.persistence.crypto import SecretBox
from openspan03.adapters.persistence.db import make_engine
from openspan03.adapters.persistence.repositories import SqlStore
from openspan03.adapters.persistence.tables import metadata

BACKEND = Path(__file__).resolve().parents[2]
KEY = b"0" * 43 + b"="  # a fixed Fernet key, for tests only


def database_url() -> str:
    url = os.environ.get("OPENSPAN03_DATABASE_URL")
    if not url:
        pytest.fail("OPENSPAN03_DATABASE_URL is not set: run integration tests with ./x test-int")
    return url


def alembic_config() -> Config:
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", database_url())
    return cfg


@pytest.fixture(scope="session")
def migrated() -> Config:
    """The schema at head, created once per test session (sync: alembic runs its own loop)."""
    cfg = alembic_config()
    command.upgrade(cfg, "head")
    return cfg


@pytest.fixture
async def engine(migrated: Config) -> AsyncIterator[AsyncEngine]:
    engine = make_engine(database_url(), poolclass=NullPool)
    async with engine.begin() as conn:
        names = ", ".join(table.name for table in metadata.sorted_tables)
        await conn.execute(text(f"TRUNCATE {names} CASCADE"))
    yield engine
    await engine.dispose()


@pytest.fixture
def box() -> SecretBox:
    return SecretBox(KEY)


@pytest.fixture
def sql_store(engine: AsyncEngine, box: SecretBox) -> SqlStore:
    return SqlStore(engine, box)
