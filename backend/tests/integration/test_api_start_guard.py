# ruff: noqa: PT018, PLC0415, S603, S607
"""deploy/api-start.sh refuses a database that a newer release migrated (Postgres, ./x test-int).

An older release must not run its code on a newer schema, and must not crash with alembic's
"Can't locate revision" either: one plain message, exit 78, the database untouched.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from .conftest import BACKEND, database_url

START = BACKEND.parent / "deploy" / "api-start.sh"
FUTURE = "9999_from_a_newer_release"
EXIT_UNKNOWN_REVISION = 78  # EX_CONFIG


def _run_start(*args: str) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "OPENSPAN03_DATABASE_URL": database_url(),
        "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
    }
    env.pop("OPENSPAN03_DATABASE_PASSWORD_FILE", None)
    return subprocess.run(
        ["sh", str(START), *args],
        cwd=BACKEND,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


@pytest.fixture
async def future_revision(migrated: Config, engine: AsyncEngine) -> AsyncIterator[str]:
    """The database stamped with a revision this code does not have; put back afterwards."""
    async with engine.begin() as conn:
        real = await conn.scalar(text("select version_num from alembic_version"))
        await conn.execute(text("update alembic_version set version_num = :v"), {"v": FUTURE})
    yield FUTURE
    async with engine.begin() as conn:
        await conn.execute(text("update alembic_version set version_num = :v"), {"v": real})


async def test_start_refuses_a_revision_it_does_not_know(future_revision: str, engine: AsyncEngine) -> None:
    done = await asyncio.to_thread(_run_start, "migrate")
    assert done.returncode == EXIT_UNKNOWN_REVISION, done.stderr
    assert "Can't locate revision" not in done.stderr
    assert done.stderr.count("openspan03:") == 1  # one message, no traceback
    assert future_revision in done.stderr
    assert "openspan03-backup restore --force" in done.stderr
    async with engine.connect() as conn:
        assert await conn.scalar(text("select version_num from alembic_version")) == future_revision


async def test_start_still_migrates_an_older_database(migrated: Config, engine: AsyncEngine) -> None:
    """A revision this release knows (here: the very first) is migrated forward as before."""
    from alembic import command

    async with engine.connect() as conn:
        head = await conn.scalar(text("select version_num from alembic_version"))
    await asyncio.to_thread(command.downgrade, migrated, "-1")
    try:
        done = await asyncio.to_thread(_run_start, "migrate")
        assert done.returncode == 0, done.stderr
    finally:
        await asyncio.to_thread(command.upgrade, migrated, "head")
    async with engine.connect() as conn:
        assert await conn.scalar(text("select version_num from alembic_version")) == head


def test_check_decides_on_known_revisions() -> None:
    from openspan03.adapters.persistence import revision_guard

    known = frozenset({"a", "b"})
    assert revision_guard.check(None, known, "b") is None  # new database
    assert revision_guard.check("a", known, "b") is None
    message = revision_guard.check("zz", known, "b")
    assert message is not None and "zz" in message and "head b" in message
