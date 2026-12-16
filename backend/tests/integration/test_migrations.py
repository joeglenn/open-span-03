"""The baseline migration: matches tables.py, and downgrades and upgrades cleanly."""

from __future__ import annotations

import asyncio

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import AsyncEngine

from openspan03.adapters.persistence.db import include_name
from openspan03.adapters.persistence.tables import Vector, metadata


def _diff(connection: Connection) -> list[object]:
    context = MigrationContext.configure(
        connection, opts={"compare_type": True, "include_name": include_name}
    )
    return list(compare_metadata(context, metadata))


@pytest.mark.filterwarnings("ignore:Did not recognize type 'vector':sqlalchemy.exc.SAWarning")
async def test_migration_matches_tables(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        diff = await conn.run_sync(_diff)
    assert diff == []


async def test_vector_columns_match_tables(engine: AsyncEngine) -> None:
    """Alembic cannot reflect pgvector's type, so compare_metadata skips these columns."""
    expected = {
        (table.name, column.name): column.type.get_col_spec()
        for table in metadata.sorted_tables
        for column in table.columns
        if isinstance(column.type, Vector)
    }
    assert expected  # memory_notes.embedding at least
    query = text(
        "SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod) FROM pg_attribute a "
        "JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND NOT a.attisdropped "
        "AND format_type(a.atttypid, NULL) = 'vector' AND c.relname NOT LIKE 'decisions\\_%'"
    )
    async with engine.connect() as conn:
        actual = {(table, column): spec for table, column, spec in await conn.execute(query)}
    assert actual == expected


async def test_downgrade_base_then_upgrade_head(migrated: Config, engine: AsyncEngine) -> None:
    await asyncio.to_thread(command.downgrade, migrated, "base")
    async with engine.connect() as conn:
        left = await conn.scalar(text("SELECT count(*) FROM pg_tables WHERE schemaname = 'public'"))
        assert left == 1  # only alembic_version
    await asyncio.to_thread(command.upgrade, migrated, "head")
    async with engine.connect() as conn:
        tables = set(
            (
                await conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))
            ).scalars()
        )
    assert {t.name for t in metadata.sorted_tables} | {"alembic_version", "decisions_default"} <= tables


async def test_downgrade_of_0014_forgets_the_upgrade_grace(migrated: Config, engine: AsyncEngine) -> None:
    """A later upgrade must get its 24-hour grace again: the downgrade removes the key that
    records when 1.2.0 first ran (and the clock pause and last pass, and when the time limit on
    unacknowledged alerts of 1.2.1 first ran); other settings stay."""
    ours = (
        "retention.live_since",
        "retention.clock_hold_until",
        "retention.last_pass",
        "retention.unacked_since",
    )
    async with engine.begin() as conn:
        for key in (*ours, "keep.me"):
            await conn.execute(
                text("INSERT INTO settings (key, value) VALUES (:k, CAST(:v AS jsonb))"),
                {"k": key, "v": '"2026-12-16T00:00:00+00:00"'},
            )
    await asyncio.to_thread(command.downgrade, migrated, "0013")
    async with engine.connect() as conn:
        keys = set((await conn.execute(text("SELECT key FROM settings"))).scalars())
    assert "keep.me" in keys
    assert not keys & set(ours)
    await asyncio.to_thread(command.upgrade, migrated, "head")
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM settings WHERE key = 'keep.me'"))
