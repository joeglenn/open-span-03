"""Refuse to run this release on a database that a newer release has migrated.

Migrations are not guaranteed to work with older code, so an older release must never
start quietly on a newer schema. `python -m openspan03.adapters.persistence.revision_guard`
(run by deploy/api-start.sh before `alembic upgrade head`) reads the database's migration
revision and compares it with the revisions this release knows:

    exit 0   the database is new, or its revision is one this release knows
    exit 78  the database is at a revision this release does not know (EX_CONFIG): one plain
             message on stderr says what to do

`tools/deploy` makes the same comparison before it switches releases.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.pool import NullPool

from openspan03.adapters.persistence.db import async_url, make_engine

EXIT_UNKNOWN_REVISION = 78


def _alembic_ini() -> Path:
    """alembic.ini of the working directory (where `alembic upgrade` runs), else the source tree's."""
    here = Path.cwd() / "alembic.ini"
    return here if here.is_file() else Path(__file__).resolve().parents[4] / "alembic.ini"


def known_revisions(config: Config | None = None) -> tuple[frozenset[str], str]:
    """Every revision of this release's migrations, and its head."""
    script = ScriptDirectory.from_config(config or Config(str(_alembic_ini())))
    revisions = frozenset(rev.revision for rev in script.walk_revisions())
    return revisions, script.get_current_head() or ""


async def database_revision(url: str, password: str | None = None) -> str | None:
    """The revision recorded in the database, or None when it has none (a new database)."""
    engine = make_engine(async_url(url), password=password, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            try:
                value = await conn.scalar(text("select version_num from alembic_version limit 1"))
                return None if value is None else str(value)
            except ProgrammingError:  # no alembic_version table: nothing migrated yet
                return None
    finally:
        await engine.dispose()


def refusal(revision: str, head: str) -> str:
    return (
        f"openspan03: this release will not start: the database is at migration revision {revision}, "
        f"which this release (head {head}) does not know. A newer release migrated it, and "
        "migrations are not guaranteed to work with older code. Nothing was changed. "
        "To go back to this release, restore the archive that tools/deploy took before the "
        "upgrade (<data dir>/backups/openspan03-backup-<time>.tar) with the restore command of "
        "this release's checkout: "
        "tools/openspan03-backup restore --force <archive> --env-file <env file> --project <project>. "
        "Otherwise deploy the newer release again."
    )


def check(revision: str | None, known: frozenset[str], head: str) -> str | None:
    """The refusal message, or None when this release can run on that database."""
    if revision is None or revision in known:
        return None
    return refusal(revision, head)


def main() -> int:
    url = os.environ.get("OPENSPAN03_DATABASE_URL")
    if not url:
        print("openspan03: set OPENSPAN03_DATABASE_URL to check the database revision", file=sys.stderr)
        return 1
    password_file = os.environ.get("OPENSPAN03_DATABASE_PASSWORD_FILE")
    password = Path(password_file).read_text(encoding="utf-8").strip() if password_file else None
    revision = asyncio.run(database_revision(url, password))
    known, head = known_revisions()
    message = check(revision, known, head)
    if message is None:
        return 0
    print(message, file=sys.stderr)
    return EXIT_UNKNOWN_REVISION


if __name__ == "__main__":
    raise SystemExit(main())
