"""A database that dies in the middle of a request answers the coded 503 `database.unavailable`
with Retry-After, not `500 internal` (fault scenario 5, `stop_60s`: `GET /streams`, `/auth/me`).
A real programming error still answers 500 and is logged. The same failures against a real
PostgreSQL connection are in `tests/integration/test_db_midrequest_postgres.py`."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.exc import DBAPIError, IntegrityError, InterfaceError, OperationalError, ProgrammingError

from openspan03.adapters.persistence.failures import database_failure
from openspan03.adapters.persistence.repositories import translate_timeout
from openspan03.api.deps import AuthGate
from openspan03.api.problem import install_problem_handlers
from openspan03.config import Settings
from openspan03.errors import DatabaseUnavailable
from openspan03.services.auth import Principal


class Sqlstate(Exception):  # stands for a driver error that carries a SQLSTATE
    def __init__(self, sqlstate: str, message: str = "x") -> None:
        super().__init__(message)
        self.sqlstate = sqlstate


def _wrapped(cls: type[Exception], orig: BaseException, *, invalidated: bool = False) -> Exception:
    return cls("SELECT 1", {}, orig, connection_invalidated=invalidated)  # type: ignore[call-arg]


LOST = [
    pytest.param(ConnectionResetError("reset by peer"), id="connection-reset"),
    pytest.param(BrokenPipeError(), id="broken-pipe"),
    pytest.param(TimeoutError(), id="client-timeout"),
    pytest.param(OSError("network unreachable"), id="os-error"),
    pytest.param(Sqlstate("08003"), id="connection-does-not-exist"),
    pytest.param(Sqlstate("08006"), id="connection-failure"),
    pytest.param(Sqlstate("57P01"), id="admin-shutdown"),
    pytest.param(Sqlstate("57P02"), id="crash-shutdown"),
    pytest.param(Sqlstate("57P03"), id="cannot-connect-now"),
    pytest.param(Sqlstate("53300"), id="too-many-connections"),
    pytest.param(Sqlstate("57014"), id="statement-timeout"),
    pytest.param(Sqlstate("55P03"), id="lock-timeout"),
    pytest.param(_wrapped(OperationalError, Sqlstate("08006")), id="wrapped-operational"),
    pytest.param(_wrapped(InterfaceError, Exception("connection is closed")), id="wrapped-closed"),
    pytest.param(_wrapped(InterfaceError, Exception("boom"), invalidated=True), id="invalidated"),
    pytest.param(_wrapped(OperationalError, ConnectionResetError()), id="wrapped-reset"),
]

BUGS = [
    pytest.param(Sqlstate("23514"), id="check-violation"),
    pytest.param(Sqlstate("23502"), id="not-null-violation"),
    pytest.param(Sqlstate("42P01"), id="undefined-table"),
    pytest.param(Sqlstate("42703"), id="undefined-column"),
    pytest.param(ValueError("x"), id="value-error"),
    pytest.param(_wrapped(IntegrityError, Sqlstate("23514")), id="wrapped-check-violation"),
    pytest.param(_wrapped(ProgrammingError, Sqlstate("42601")), id="wrapped-syntax-error"),
    pytest.param(_wrapped(InterfaceError, Exception("bad parameter")), id="interface-bug"),
]


@pytest.mark.parametrize("error", LOST)
def test_a_lost_or_unreachable_database_is_database_unavailable(error: BaseException) -> None:
    assert database_failure(error)


@pytest.mark.parametrize("error", BUGS)
def test_a_programming_error_is_not_database_unavailable(error: BaseException) -> None:
    assert not database_failure(error)


@pytest.mark.parametrize("error", LOST)
def test_the_engine_hook_translates_what_the_driver_raised(error: BaseException) -> None:
    context: Any = SimpleNamespace(original_exception=error, chained_exception=None, is_disconnect=False)
    assert isinstance(translate_timeout(context), DatabaseUnavailable)


@pytest.mark.parametrize("error", BUGS)
def test_the_engine_hook_leaves_programming_errors_alone(error: BaseException) -> None:
    context: Any = SimpleNamespace(original_exception=error, chained_exception=None, is_disconnect=False)
    assert translate_timeout(context) is None


def test_the_engine_hook_trusts_the_dialect_about_a_disconnect() -> None:
    context: Any = SimpleNamespace(
        original_exception=Exception("?"), chained_exception=None, is_disconnect=True
    )
    assert isinstance(translate_timeout(context), DatabaseUnavailable)


def _app(*, raises: BaseException | None = None, auth_raises: BaseException | None = None) -> TestClient:
    app = FastAPI()
    install_problem_handlers(app)

    class Auth:
        async def authenticate_bearer(self, token: str) -> Principal:
            if auth_raises is not None:
                raise auth_raises
            return Principal("u1", "admin", "token", "t1")

        authenticate_session = authenticate_bearer

    app.state.settings = Settings(fast_url="http://f")
    app.state.auth = Auth()

    @app.get("/x")
    async def x() -> None:
        if raises is not None:
            raise raises

    app.add_middleware(AuthGate)
    return TestClient(app, raise_server_exceptions=False)


WRAPPED = [p for p in LOST if isinstance(p.values[0], DBAPIError)]


def test_a_bare_os_error_in_a_route_is_not_taken_for_the_database(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.ERROR):
        r = _app(raises=FileNotFoundError("/x")).get("/x", headers={"Authorization": "Bearer osp_x"})
    assert (r.status_code, r.json()["code"]) == (500, "internal")


@pytest.mark.parametrize("error", WRAPPED)
def test_a_raw_driver_error_in_a_route_answers_the_coded_503(error: BaseException) -> None:
    r = _app(raises=error).get("/x", headers={"Authorization": "Bearer osp_x"})
    assert r.status_code == 503, r.text
    assert r.json()["code"] == "database.unavailable"
    assert r.headers["Retry-After"] == "5"


@pytest.mark.parametrize("error", WRAPPED)
def test_a_raw_driver_error_in_the_auth_check_answers_the_coded_503(error: BaseException) -> None:
    """`/auth/me` and every other route first pass the AuthGate: a database that dies inside
    the session or token lookup must not turn into a plain 500 there either."""
    r = _app(auth_raises=error).get("/x", headers={"Authorization": "Bearer osp_x"})
    assert r.status_code == 503, r.text
    assert r.json()["code"] == "database.unavailable"
    assert r.headers["Retry-After"] == "5"


@pytest.mark.parametrize("error", [p for p in BUGS if isinstance(p.values[0], DBAPIError)])
def test_a_programming_error_still_answers_500_and_is_logged(
    error: BaseException, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR):
        r = _app(raises=error).get("/x", headers={"Authorization": "Bearer osp_x"})
    assert r.status_code == 500
    assert r.json()["code"] == "internal"
    assert any(rec.exc_info and rec.levelno >= logging.ERROR for rec in caplog.records)


def test_a_programming_error_in_the_auth_check_is_a_logged_500(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.ERROR):
        r = _app(auth_raises=_wrapped(ProgrammingError, Sqlstate("42P01"))).get(
            "/x", headers={"Authorization": "Bearer osp_x"}
        )
    assert r.status_code == 500
    assert any(rec.exc_info and rec.levelno >= logging.ERROR for rec in caplog.records)


def test_the_engine_hook_does_not_pre_empt_the_pre_ping_reconnect() -> None:
    """SQLAlchemy replaces a pooled connection that fails its pre-ping; a translated error
    there would turn a harmless dead pooled connection into a 503."""
    context: Any = SimpleNamespace(
        original_exception=Exception("connection is closed"),
        chained_exception=None,
        is_disconnect=True,
        is_pre_ping=True,
    )
    assert translate_timeout(context) is None
