"""Engine creation and the monthly partitions of `decisions`."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool, Pool

DEFAULT_PARTITION = "decisions_default"
# pg_advisory_xact_lock key that serialises partition maintenance across processes.
PARTITION_LOCK_KEY = 0x6F73_7031  # "osp1"


def include_name(name: str | None, type_: str, parent_names: object) -> bool:
    """Alembic autogenerate filter: partitions of `decisions` and the per-embedder vector
    indexes (`ixv_*`, adapters.persistence.memory_repo) are managed at run time."""
    if name is not None and type_ == "index" and name.startswith("ixv_"):
        return False
    return not (type_ == "table" and name is not None and name.startswith("decisions_"))


def async_url(url: str) -> str:
    """postgresql://... -> postgresql+asyncpg://... (settings accept either)."""
    if url.startswith("postgresql://"):
        return "postgresql+asyncpg://" + url.removeprefix("postgresql://")
    return url


@dataclass(frozen=True, slots=True)
class DbLimits:
    """How long a request that waits for the database may wait (docs/operations.md).

    The API's own engine has these limits: a request must answer 503 `database.unavailable`
    with `Retry-After` instead of waiting out a frozen or overloaded database. The engine's
    own writes, the memory writers and the housekeeping use an engine without limits (they
    must wait, not give up): backups, migrations, retention sweeps and rollups can run for
    minutes. `command_s` is the client-side limit (it also works when the server is frozen
    and cannot answer); `statement_s` and `lock_s` are server-side (the server cancels the
    statement, so the connection stays usable); `acquire_s` bounds getting a connection.
    """

    acquire_s: float = 5.0  # a free connection from the pool, including its check
    connect_s: float = 3.0  # opening a new connection
    command_s: float = 8.0  # one statement, as seen by the client
    statement_s: float = 6.0  # one statement, as seen by the server
    lock_s: float = 4.0  # waiting for a row or table lock

    def __post_init__(self) -> None:
        if min(self.acquire_s, self.connect_s, self.command_s, self.statement_s, self.lock_s) <= 0:
            raise ValueError("database limits must be positive")


def make_engine(
    url: str,
    *,
    password: str | None = None,
    poolclass: type[Pool] | None = None,
    limits: DbLimits | None = None,
) -> AsyncEngine:
    """Async engine for `url`. `password` (from a secret file) is handed to asyncpg directly,
    so it is neither in the URL nor in the process environment. With `limits` the engine
    gives up waiting (see DbLimits); without, it waits as long as it takes."""
    connect_args: dict[str, Any] = {} if password is None else {"password": password}
    # UTC on every connection, whatever the server's TimeZone: no statement may depend on a local
    # day (retention's bounds are N x 24 h; partitions have UTC bounds already).
    server_settings: dict[str, str] = {"timezone": "UTC"}
    kwargs: dict[str, Any] = {}
    if poolclass is not None:
        kwargs["poolclass"] = poolclass
    if limits is not None:
        connect_args |= {
            "timeout": limits.connect_s,
            "command_timeout": limits.command_s,
        }
        server_settings |= {
            "statement_timeout": str(int(limits.statement_s * 1000)),
            "lock_timeout": str(int(limits.lock_s * 1000)),
        }
        if poolclass is None or poolclass is not NullPool:
            kwargs["pool_timeout"] = limits.acquire_s
    connect_args["server_settings"] = server_settings
    return create_async_engine(async_url(url), pool_pre_ping=True, connect_args=connect_args, **kwargs)


def _month_start(day: date) -> date:
    return date(day.year, day.month, 1)


def _next_month(day: date) -> date:
    return date(day.year + day.month // 12, day.month % 12 + 1, 1)


def partition_name(month: date) -> str:
    return f"decisions_y{month.year:04d}m{month.month:02d}"


async def ensure_decision_partitions(conn: AsyncConnection, start: datetime, months: int = 2) -> list[str]:
    """Create monthly partitions of `decisions` covering `months` months from `start`.

    Rows that already landed in the default partition for one of those months are
    moved into the new partition. Returns the names of the partitions created.
    Run it inside a transaction (the caller commits). Callers in other processes wait
    for each other (a transaction-scoped advisory lock), so it is safe to run at every
    start and periodically.
    """
    if months < 1:
        raise ValueError("months must be >= 1")
    await conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": PARTITION_LOCK_KEY})
    created: list[str] = []
    month = _month_start(start.astimezone(UTC).date())
    for _ in range(months):
        upper = _next_month(month)
        name = partition_name(month)
        exists = await conn.scalar(text("SELECT to_regclass(:n) IS NOT NULL"), {"n": name})
        if not exists:
            await _create_partition(conn, name, month, upper)
            created.append(name)
        month = upper
    return created


async def _create_partition(conn: AsyncConnection, name: str, lower: date, upper: date) -> None:
    # Names and bounds are generated from dates above, never from user input.
    bounds = {
        "lo": datetime(lower.year, lower.month, 1, tzinfo=UTC),
        "hi": datetime(upper.year, upper.month, 1, tzinfo=UTC),
    }
    in_range = "wall_time >= :lo AND wall_time < :hi"
    create = (
        f"CREATE TABLE {name} PARTITION OF decisions "
        f"FOR VALUES FROM ('{lower.isoformat()} 00:00+00') TO ('{upper.isoformat()} 00:00+00')"
    )
    count_stray = f"SELECT count(*) FROM {DEFAULT_PARTITION} WHERE {in_range}"  # noqa: S608  # table names are constants, values are bound
    if not await conn.scalar(text(count_stray), bounds):
        await conn.execute(text(create))
        return
    # Rows for this month sit in the default partition: move them over.
    move = f"INSERT INTO decisions SELECT * FROM {DEFAULT_PARTITION} WHERE {in_range}"  # noqa: S608  # table names are constants, values are bound
    purge = f"DELETE FROM {DEFAULT_PARTITION} WHERE {in_range}"  # noqa: S608  # table names are constants, values are bound
    await conn.execute(text(f"ALTER TABLE decisions DETACH PARTITION {DEFAULT_PARTITION}"))
    await conn.execute(text(create))
    await conn.execute(text(move), bounds)
    await conn.execute(text(purge), bounds)
    await conn.execute(text(f"ALTER TABLE decisions ATTACH PARTITION {DEFAULT_PARTITION} DEFAULT"))
