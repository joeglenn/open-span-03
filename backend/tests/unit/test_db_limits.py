"""Finding F6: an API request must not wait out a frozen database (docs/operations.md,
"What happens when things break"). The limits, the translation of a timeout into
`database.unavailable` and the 503 with Retry-After are proved here without a database;
`tests/integration/test_db_limits_postgres.py` proves the server-side limits on PostgreSQL."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.pool import NullPool

from openspan03.adapters.persistence import db
from openspan03.adapters.persistence.crypto import SecretBox
from openspan03.adapters.persistence.db import DbLimits, make_engine
from openspan03.adapters.persistence.repositories import SqlStore, SqlUnitOfWork, translate_timeout
from openspan03.api.problem import install_problem_handlers
from openspan03.config import Settings
from openspan03.errors import DatabaseUnavailable

KEY = b"0" * 43 + b"="


class HangingEngine:
    """connect() never returns, as against a frozen database."""

    async def connect(self) -> Any:
        await asyncio.sleep(3600)


class PoolFullEngine:
    async def connect(self) -> Any:
        raise PoolTimeout("QueuePool limit reached")


async def test_a_unit_of_work_gives_up_waiting_for_a_connection() -> None:
    uow = SqlUnitOfWork(HangingEngine(), SecretBox(KEY), acquire_s=0.1)  # type: ignore[arg-type]
    started = time.monotonic()
    with pytest.raises(DatabaseUnavailable) as raised:
        async with uow:
            pass
    assert time.monotonic() - started < 1.0
    assert raised.value.retry_after_s == 5.0


async def test_a_full_pool_is_database_unavailable_not_a_500() -> None:
    uow = SqlUnitOfWork(PoolFullEngine(), SecretBox(KEY), acquire_s=1.0)  # type: ignore[arg-type]
    with pytest.raises(DatabaseUnavailable):
        async with uow:
            pass


def _context(original: BaseException) -> Any:
    return SimpleNamespace(original_exception=original, chained_exception=None)


def test_a_client_timeout_and_a_server_cancel_become_database_unavailable() -> None:
    for original in (TimeoutError(), SimpleNamespace_error("57014"), SimpleNamespace_error("55P03")):
        assert isinstance(translate_timeout(_context(original)), DatabaseUnavailable), original


def test_other_errors_are_left_alone() -> None:
    assert translate_timeout(_context(SimpleNamespace_error("23505"))) is None  # the repository maps that
    assert translate_timeout(_context(ValueError("x"))) is None


class SimpleNamespace_error(Exception):  # noqa: N801
    def __init__(self, sqlstate: str) -> None:
        super().__init__(sqlstate)
        self.sqlstate = sqlstate


def test_the_api_engine_has_every_limit_and_the_engine_of_the_runtime_has_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[dict[str, Any]] = []

    def fake_create(url: str, **kwargs: Any) -> Any:
        seen.append(kwargs)
        return SimpleNamespace(sync_engine=SimpleNamespace(dispatch=SimpleNamespace()))

    monkeypatch.setattr(db, "create_async_engine", fake_create)
    make_engine("postgresql://u@h/d", password="pw", limits=DbLimits())
    make_engine("postgresql://u@h/d", password="pw")
    limited, plain = seen
    assert limited["pool_timeout"] == 5.0
    assert limited["connect_args"] == {
        "password": "pw",
        "timeout": 3.0,
        "command_timeout": 8.0,
        "server_settings": {"timezone": "UTC", "statement_timeout": "6000", "lock_timeout": "4000"},
    }
    assert "pool_timeout" not in plain
    # the engine's writes and housekeeping wait; every connection is in UTC
    assert plain["connect_args"] == {"password": "pw", "server_settings": {"timezone": "UTC"}}


def test_limits_with_a_null_pool_do_not_pass_a_pool_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []

    def fake_create(url: str, **kwargs: Any) -> object:
        seen.append(kwargs)
        return object()

    monkeypatch.setattr(db, "create_async_engine", fake_create)
    make_engine("postgresql://u@h/d", poolclass=NullPool, limits=DbLimits())
    assert "pool_timeout" not in seen[0]


def test_limits_must_be_positive() -> None:
    with pytest.raises(ValueError, match="positive"):
        DbLimits(acquire_s=0)


def test_the_settings_default_to_the_limits_of_the_documentation() -> None:
    s = Settings(fast_url="http://f")
    assert (s.db_acquire_timeout_s, s.db_connect_timeout_s, s.db_command_timeout_s) == (5.0, 3.0, 8.0)
    assert (s.db_statement_timeout_s, s.db_lock_timeout_s) == (6.0, 4.0)


def test_a_store_made_with_limits_translates_and_one_without_does_not() -> None:
    engine = make_engine("postgresql://u@h/d", limits=DbLimits())
    limited = SqlStore(engine, SecretBox(KEY), limits=DbLimits())
    assert limited.unit_of_work()._acquire_s == 5.0
    plain = SqlStore(make_engine("postgresql://u@h/d"), SecretBox(KEY))
    assert plain.unit_of_work()._acquire_s is None
    assert limited.limited(engine, DbLimits(acquire_s=2.0)).unit_of_work()._acquire_s == 2.0


def test_database_unavailable_answers_503_with_retry_after() -> None:
    app = FastAPI()
    install_problem_handlers(app)

    @app.get("/x")
    async def x() -> None:
        raise DatabaseUnavailable("no database connection in time", retry_after_s=4.2)

    r = TestClient(app).get("/x")
    assert r.status_code == 503
    assert r.headers["Retry-After"] == "5"  # rounded up, a whole second count
    assert r.json()["code"] == "database.unavailable"
    assert "no database connection" not in r.text  # the message stays out of the answer (expose=False)
