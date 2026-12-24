"""App factory, health endpoints and auth (plan 2.12).

These tests run twice: here against the in-memory store, and through
tests/integration/test_api_postgres.py against PostgreSQL (the `make_store` fixture).
"""

from __future__ import annotations

import asyncio
import logging
import os
import stat
import threading
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from starlette.types import Message, Receive, Scope, Send
from starlette.websockets import WebSocketDisconnect

import openspan03.api.app as app_module
from openspan03.adapters.inference.endpoints import EndpointRegistry
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.api.app import create_app
from openspan03.api.deps import SECURE_SESSION_COOKIE, SESSION_COOKIE
from openspan03.api.problem import PROBLEM_MEDIA_TYPE
from openspan03.clock import FakeClock
from openspan03.config import Settings
from openspan03.domain.models import ApiToken, Session, User
from openspan03.errors import NotFound
from openspan03.ports.repositories import SessionRepository, Store, UnitOfWork
from openspan03.services.auth import SETUP_CODE_FILE, AuthService, sha256

PASSWORD = "correct horse battery"
FAST_HASHER = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)  # fast for tests
OTHER_PORT = "http://testserver:8096"  # another service on the same host


@dataclass
class Env:
    client: TestClient
    store: Store
    clock: FakeClock
    data_dir: Path

    def setup_code(self) -> str:
        return (self.data_dir / SETUP_CODE_FILE).read_text().strip()

    def do_setup(self) -> None:
        r = self.client.post("/api/v1/auth/setup", json={"code": self.setup_code(), "password": PASSWORD})
        assert r.status_code == 201, r.text

    def read[T](self, fn: Callable[[UnitOfWork], Awaitable[T]]) -> T:
        """Run `fn` in a unit of work on the app's event loop (works for every store)."""

        async def run() -> T:
            async with self.store.unit_of_work() as uow:
                return await fn(uow)

        portal = self.client.portal
        assert portal is not None
        return portal.call(run)

    def audit_actions(self) -> list[str]:
        async def actions(uow: UnitOfWork) -> list[str]:
            return [e.action for e in reversed(await uow.audit.list_recent(limit=10_000))]

        return self.read(actions)

    def session(self, key: str) -> Session | None:
        return self.read(lambda uow: uow.sessions.get(key))

    def admin(self) -> User | None:
        return self.read(lambda uow: uow.users.get_by_username("admin"))

    def token(self, token_id: str) -> ApiToken | None:
        return self.read(lambda uow: uow.tokens.get(token_id))


@pytest.fixture
def make_store() -> Callable[[], Store]:
    """Makes the store under test; tests/integration/test_api_postgres.py swaps in PostgreSQL."""
    return InMemoryStore


def settings_for(data_dir: Path, **kw: Any) -> Settings:
    # Nothing listens on port 9: probes fail at once, without DNS or a network.
    return Settings(fast_url="http://127.0.0.1:9", data_dir=data_dir, **kw)


@pytest.fixture
def env(tmp_path: Path, make_store: Callable[[], Store]) -> Iterator[Env]:
    store = make_store()
    clock = FakeClock()
    app = create_app(settings_for(tmp_path), store=store, clock=clock, password_hasher=FAST_HASHER)
    with TestClient(app) as client:
        yield Env(client, store, clock, tmp_path)


def assert_problem(response: object, status: int, code: str) -> None:
    from httpx import Response  # noqa: PLC0415  # only needed for the isinstance check

    assert isinstance(response, Response)
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    assert response.json()["code"] == code


# -- health ----------------------------------------------------------------------------


def test_healthz_is_public(env: Env) -> None:
    r = env.client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_readyz_checks_the_database(env: Env) -> None:
    ready = {"status": "ready", "checks": {"database": "ok", "maintenance": "ok"}}
    assert env.client.get("/readyz").json() == ready


def test_readyz_is_503_while_the_database_is_down(tmp_path: Path) -> None:
    store = InMemoryStore()
    with TestClient(create_app(settings_for(tmp_path), store=store, password_hasher=FAST_HASHER)) as client:
        store.healthy = False
        r = client.get("/readyz")
    assert r.status_code == 503
    assert r.json() == {"status": "not_ready", "checks": {"database": "down", "maintenance": "ok"}}


# -- the gate --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/v1/system/status"),
        ("GET", "/metrics"),
        ("GET", "/api/v1/auth/me"),
        ("POST", "/api/v1/auth/logout"),
        ("GET", "/api/v1/tokens"),
        ("POST", "/api/v1/tokens"),
        ("DELETE", "/api/v1/tokens/x"),
        ("GET", "/api/v1/no-such-route"),
        ("GET", "/docs"),
        ("GET", "/openapi.json"),
    ],
)
def test_unauthenticated_request_gets_401_problem(env: Env, method: str, path: str) -> None:
    r = env.client.request(method, path)
    assert_problem(r, 401, "auth.required")
    assert r.headers["www-authenticate"] == "Bearer"


def test_bad_credentials_are_rejected(env: Env) -> None:
    env.do_setup()
    env.client.cookies.clear()
    assert_problem(
        env.client.get("/api/v1/auth/me", headers={"Authorization": "Bearer osp_nope"}), 401, "auth.required"
    )
    assert_problem(
        env.client.get("/api/v1/auth/me", headers={"Authorization": "Bearer nope"}), 401, "auth.required"
    )
    assert_problem(
        env.client.get("/api/v1/auth/me", headers={"Authorization": "Basic eDp5"}), 401, "auth.required"
    )
    env.client.cookies.set(SESSION_COOKIE, "forged")
    assert_problem(env.client.get("/api/v1/auth/me"), 401, "auth.required")


def test_websocket_needs_auth(env: Env) -> None:
    # Accepted, then closed with 4401, so a browser can tell why.
    with env.client.websocket_connect("/ws/ping") as ws:
        ws.send_text("ping")  # a regression answers "pong" instead of hanging the test
        with pytest.raises(WebSocketDisconnect) as info:
            ws.receive_text()
    assert info.value.code == 4401
    env.do_setup()
    with env.client.websocket_connect("/ws/ping") as ws:
        ws.send_text("ping")
        assert ws.receive_text() == "pong"


def test_auth_failure_inside_the_gate_is_a_problem_not_a_500(env: Env) -> None:
    """A session ended between its read and the touch (logout elsewhere) is just signed out."""
    env.do_setup()
    store = env.store
    original = store.unit_of_work

    class VanishingSessions:
        def __init__(self, inner: SessionRepository) -> None:
            self._inner = inner

        def __getattr__(self, name: str) -> Any:  # delegate the rest of the port
            return getattr(self._inner, name)

        async def update(self, session: Session) -> None:
            raise NotFound("session")

    def unit_of_work() -> Any:  # either store's unit of work
        uow: Any = original()
        uow.sessions = VanishingSessions(uow.sessions)
        return uow

    store.unit_of_work = unit_of_work  # type: ignore[method-assign]  # test seam on the store instance
    env.clock.advance(6 * 60)  # the next request touches the session
    r = env.client.get("/api/v1/auth/me")
    assert r.status_code in (200, 401), r.text
    if r.status_code == 401:
        assert_problem(r, 401, "auth.required")


def test_database_down_inside_the_gate_is_503(tmp_path: Path) -> None:
    store = InMemoryStore()
    app = create_app(settings_for(tmp_path), store=store, password_hasher=FAST_HASHER)
    with TestClient(app) as client:
        code = (tmp_path / SETUP_CODE_FILE).read_text().strip()
        assert client.post("/api/v1/auth/setup", json={"code": code, "password": PASSWORD}).status_code == 201
        store.healthy = False
        assert_problem(client.get("/api/v1/auth/me"), 503, "database.unavailable")


# -- cookies and cross-origin requests (finding 3) -------------------------------------


def test_cookie_post_from_another_port_on_the_host_is_403_and_the_session_survives(env: Env) -> None:
    env.do_setup()
    r = env.client.post("/api/v1/auth/logout", headers={"Origin": OTHER_PORT})
    assert_problem(r, 403, "auth.forbidden")
    assert env.client.get("/api/v1/auth/me").status_code == 200


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "http://["},
        {"Origin": "http://testserver", "Host": "["},
        {"Origin": "http://testserver:x"},
        {"Origin": "http://[", "Host": "["},
    ],
)
def test_cookie_post_with_a_malformed_origin_or_host_is_403(env: Env, headers: dict[str, str]) -> None:
    env.do_setup()
    assert_problem(env.client.post("/api/v1/auth/logout", headers=headers), 403, "auth.forbidden")
    assert env.client.get("/api/v1/auth/me").status_code == 200


@pytest.mark.parametrize("site", ["same-site", "cross-site"])
def test_cookie_post_marked_by_the_browser_as_not_same_origin_is_403(env: Env, site: str) -> None:
    env.do_setup()
    r = env.client.post("/api/v1/tokens", json={"name": "x"}, headers={"Sec-Fetch-Site": site})
    assert_problem(r, 403, "auth.forbidden")
    assert env.client.get("/api/v1/tokens").json() == []


def test_cookie_requests_from_the_app_itself_pass(env: Env) -> None:
    env.do_setup()
    for headers in ({"Origin": "http://testserver"}, {"Sec-Fetch-Site": "same-origin"}, {}):
        r = env.client.post("/api/v1/tokens", json={"name": "ok"}, headers=headers)
        assert r.status_code == 201, (headers, r.text)
    # Reads are not checked: they change nothing and the response is not readable cross-origin.
    assert env.client.get("/api/v1/tokens", headers={"Origin": OTHER_PORT}).status_code == 200


def test_bearer_requests_are_exempt_from_the_origin_check(env: Env) -> None:
    env.do_setup()
    secret = env.client.post("/api/v1/tokens", json={"name": "ci"}).json()["token"]
    env.client.cookies.clear()
    headers = {"Authorization": f"Bearer {secret}", "Origin": OTHER_PORT, "Sec-Fetch-Site": "cross-site"}
    r = env.client.post("/api/v1/streams", json={"name": "cam", "kind": "push"}, headers=headers)
    assert r.status_code == 201, r.text


def test_a_token_under_another_scheme_is_refused(env: Env) -> None:
    """A4: only `Authorization: Bearer` carries a token."""
    env.do_setup()
    secret = env.client.post("/api/v1/tokens", json={"name": "ci"}).json()["token"]
    env.client.cookies.clear()
    assert env.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {secret}"}).status_code == 200
    for scheme in ("Basic", "Token", "Digest"):
        r = env.client.get("/api/v1/auth/me", headers={"Authorization": f"{scheme} {secret}"})
        assert_problem(r, 401, "auth.required")


def test_api_tokens_cannot_manage_tokens(env: Env) -> None:
    """M4: token management needs a browser session. A token (even a short-lived one)
    cannot mint a permanent token, rename, read or delete tokens."""
    env.do_setup()
    short = env.client.post("/api/v1/tokens", json={"name": "short", "expires_in_days": 1}).json()
    other = env.client.post("/api/v1/tokens", json={"name": "other"}).json()
    env.client.cookies.clear()
    bearer = {"Authorization": f"Bearer {short['token']}"}
    for method, path, body in (
        ("POST", "/api/v1/tokens", {"name": "forever"}),
        ("GET", "/api/v1/tokens", None),
        ("GET", f"/api/v1/tokens/{other['id']}", None),
        ("PATCH", f"/api/v1/tokens/{other['id']}", {"name": "mine now"}),
        ("DELETE", f"/api/v1/tokens/{other['id']}", None),
        ("DELETE", f"/api/v1/tokens/{short['id']}", None),
    ):
        r = env.client.request(method, path, json=body, headers=bearer)
        assert_problem(r, 403, "auth.forbidden")
    stored = env.token(other["id"])
    assert stored is not None
    assert stored.name == "other"
    assert env.token(short["id"]) is not None
    # everything else stays open to the token
    assert env.client.get("/api/v1/streams", headers=bearer).status_code == 200
    assert env.client.get("/api/v1/auth/me", headers=bearer).json()["via"] == "token"


def test_websocket_with_cookie_from_another_origin_is_closed_4403(env: Env) -> None:
    env.do_setup()
    with env.client.websocket_connect("/ws/ping", headers={"Origin": OTHER_PORT}) as ws:
        ws.send_text("ping")
        with pytest.raises(WebSocketDisconnect) as info:
            ws.receive_text()
    assert info.value.code == 4403


def test_trusted_origins_setting(tmp_path: Path) -> None:
    settings = settings_for(tmp_path, trusted_origins="https://openspan03.example, ")
    with TestClient(create_app(settings, store=InMemoryStore(), password_hasher=FAST_HASHER)) as client:
        code = (tmp_path / SETUP_CODE_FILE).read_text().strip()
        client.post("/api/v1/auth/setup", json={"code": code, "password": PASSWORD})
        ok = client.post(
            "/api/v1/tokens", json={"name": "x"}, headers={"Origin": "https://openspan03.example"}
        )
        assert ok.status_code == 201
        bad = client.post("/api/v1/tokens", json={"name": "x"}, headers={"Origin": "not a url"})
        assert_problem(bad, 403, "auth.forbidden")


def test_secure_cookie_uses_the_host_prefix(tmp_path: Path) -> None:
    settings = settings_for(tmp_path, cookie_secure=True)
    app = create_app(settings, store=InMemoryStore(), password_hasher=FAST_HASHER)
    with TestClient(app, base_url="https://testserver") as client:
        code = (tmp_path / SETUP_CODE_FILE).read_text().strip()
        r = client.post("/api/v1/auth/setup", json={"code": code, "password": PASSWORD})
        cookie = r.headers["set-cookie"]
        assert cookie.startswith(f"{SECURE_SESSION_COOKIE}=")
        assert "Secure" in cookie
        assert "Path=/" in cookie
        assert "Domain" not in cookie
        assert client.get("/api/v1/auth/me").status_code == 200
        r = client.post("/api/v1/auth/logout")
        assert r.status_code == 204
        assert r.headers["set-cookie"].startswith(f"{SECURE_SESSION_COOKIE}=")


def test_login_rotates_the_session_id(env: Env) -> None:
    env.do_setup()
    before = env.client.cookies[SESSION_COOKIE]
    assert env.client.post("/api/v1/auth/login", json={"password": PASSWORD}).status_code == 200
    after = env.client.cookies[SESSION_COOKIE]
    assert after != before
    assert env.session(sha256(before)) is None  # the old session id is dead on the server
    assert env.session(sha256(after)) is not None


# -- first run -------------------------------------------------------------------------


def test_first_run_writes_setup_code_0600(env: Env) -> None:
    path = env.data_dir / SETUP_CODE_FILE
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert len(env.setup_code()) >= 20


def test_setup_sets_password_and_signs_in(env: Env) -> None:
    r = env.client.post("/api/v1/auth/setup", json={"code": env.setup_code(), "password": PASSWORD})
    assert r.status_code == 201
    assert r.json() == {"id": r.json()["id"], "username": "admin", "via": "session", "scope": "write"}
    cookie = r.headers["set-cookie"]
    assert f"{SESSION_COOKIE}=" in cookie
    assert "HttpOnly" in cookie
    assert "SameSite=strict" in cookie
    assert not (env.data_dir / SETUP_CODE_FILE).exists()
    assert env.client.get("/api/v1/auth/me").json()["username"] == "admin"
    stored = env.admin()
    assert stored is not None
    assert stored.password_hash.startswith("$argon2id$")
    # The cookie value is never stored, only its hash.
    value = env.client.cookies[SESSION_COOKIE]
    assert env.session(value) is None
    assert env.session(sha256(value)) is not None
    assert "auth.setup" in env.audit_actions()


def test_auth_status_is_public_and_tracks_setup(env: Env) -> None:
    r = env.client.get("/api/v1/auth/status")
    assert r.status_code == 200
    assert r.json() == {"setup_required": True}
    env.do_setup()
    env.client.cookies.clear()
    r = env.client.get("/api/v1/auth/status")
    assert r.status_code == 200
    assert r.json() == {"setup_required": False}


def test_setup_only_once(env: Env) -> None:
    code = env.setup_code()
    env.do_setup()
    r = env.client.post("/api/v1/auth/setup", json={"code": code, "password": PASSWORD})
    assert_problem(r, 409, "resource.conflict")


def test_setup_rejects_wrong_code_and_short_password(env: Env) -> None:
    r = env.client.post("/api/v1/auth/setup", json={"code": "wrong", "password": PASSWORD})
    assert_problem(r, 401, "auth.invalid_credentials")
    r = env.client.post("/api/v1/auth/setup", json={"code": env.setup_code(), "password": "short"})
    assert_problem(r, 422, "request.invalid")
    assert "auth.setup_failed" in env.audit_actions()


def test_setup_code_attempts_are_rate_limited(env: Env) -> None:
    for _ in range(5):
        env.client.post("/api/v1/auth/setup", json={"code": "wrong", "password": PASSWORD})
    r = env.client.post("/api/v1/auth/setup", json={"code": env.setup_code(), "password": PASSWORD})
    assert_problem(r, 429, "auth.rate_limited")
    assert int(r.headers["retry-after"]) > 0


def test_setup_code_survives_restart_and_is_removed_once_set_up(
    tmp_path: Path, make_store: Callable[[], Store]
) -> None:
    settings = settings_for(tmp_path)
    store = make_store()
    with TestClient(create_app(settings, store=store, password_hasher=FAST_HASHER)):
        first = (tmp_path / SETUP_CODE_FILE).read_text()
    with TestClient(create_app(settings, store=store, password_hasher=FAST_HASHER)) as client:
        assert (tmp_path / SETUP_CODE_FILE).read_text() == first
        client.post("/api/v1/auth/setup", json={"code": first, "password": PASSWORD})
    (tmp_path / SETUP_CODE_FILE).write_text("stale\n")
    with TestClient(create_app(settings, store=store, password_hasher=FAST_HASHER)):
        assert not (tmp_path / SETUP_CODE_FILE).exists()


def test_startup_survives_a_dead_database(tmp_path: Path) -> None:
    store = InMemoryStore()
    store.healthy = False  # every unit of work fails, as with PostgreSQL down
    app = create_app(settings_for(tmp_path), store=store, password_hasher=FAST_HASHER)
    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200
        r = client.get("/readyz")
        assert r.status_code == 503
        assert r.json()["checks"] == {"database": "down", "maintenance": "down"}
        # Whether an admin exists is unknown, so no setup code is written yet.
        assert not (tmp_path / SETUP_CODE_FILE).exists()
        r = client.get("/api/v1/auth/status")
        assert_problem(r, 503, "database.unavailable")
        assert r.headers["Retry-After"] == "5"  # a client knows when to try again (F6)
        r = client.post("/api/v1/auth/login", json={"password": PASSWORD})
        assert_problem(r, 503, "database.unavailable")
        # The database comes back: the next maintenance run writes the code.
        store.healthy = True
        assert client.portal is not None
        assert client.portal.call(app.state.maintenance.run_once)
        assert (tmp_path / SETUP_CODE_FILE).exists()
        assert client.get("/readyz").status_code == 200


def test_setup_code_is_written_even_when_partitions_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(store: Store, now: object) -> None:
        raise RuntimeError("partition DDL failed")

    monkeypatch.setattr(app_module, "ensure_partitions", broken)
    with TestClient(
        create_app(settings_for(tmp_path), store=InMemoryStore(), password_hasher=FAST_HASHER)
    ) as c:
        assert (tmp_path / SETUP_CODE_FILE).exists()
        r = c.get("/readyz")
        assert r.status_code == 503
        assert r.json()["checks"] == {"database": "ok", "maintenance": "down"}


# -- request size (finding 9) ----------------------------------------------------------


def test_request_body_over_the_cap_is_413(env: Env) -> None:
    big = b'{"code": "' + b"x" * (1024 * 1024 + 1) + b'", "password": "correct horse battery"}'
    r = env.client.post("/api/v1/auth/setup", content=big, headers={"Content-Type": "application/json"})
    assert_problem(r, 413, "upload.too_large")

    def chunks() -> Iterator[bytes]:  # no Content-Length: the cap applies while reading
        yield b'{"code": "'
        for _ in range(17):
            yield b"x" * 65536
        yield b'", "password": "correct horse battery"}'

    r = env.client.post("/api/v1/auth/setup", content=chunks(), headers={"Content-Type": "application/json"})
    assert_problem(r, 413, "upload.too_large")


@pytest.mark.parametrize("length", [b"12x", b"-1", b"+5", b" 5", b"1e3", b"0x10", b""])
async def test_body_limit_refuses_a_content_length_that_is_not_a_number(length: bytes) -> None:
    """B3: a Content-Length that is not plain digits is refused before the app sees it."""
    reached: list[Scope] = []

    async def inner(scope: Scope, receive: Receive, send: Send) -> None:
        reached.append(scope)

    sent: list[Message] = []

    async def receive() -> Message:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: Message) -> None:
        sent.append(message)

    limit = app_module.BodyLimit(inner, max_bytes=100)
    scope: Scope = {
        "type": "http", "method": "POST", "path": "/api/v1/streams",
        "headers": [(b"content-length", length)],
    }  # fmt: skip
    await limit(scope, receive, send)
    assert reached == []
    assert sent[0]["status"] == 413
    await limit({**scope, "headers": [(b"content-length", b"5")]}, receive, send)
    assert len(reached) == 1


def test_auth_service_owns_its_fallback_pool_and_runs_file_io_there(tmp_path: Path) -> None:
    """L13: without an app pool AuthService makes its own and close() shuts it down; the
    setup-code file is read and written in the auth pool, not asyncio's default one."""
    threads: list[str] = []

    async def run() -> None:
        service = AuthService(InMemoryStore(), FakeClock(), tmp_path, hasher=FAST_HASHER)
        original = service._write_setup_code

        def recording() -> bool:
            threads.append(threading.current_thread().name)
            return original()

        service._write_setup_code = recording  # type: ignore[method-assign]
        assert await service.ensure_setup_code() is True
        pool = service._executor
        service.close()
        assert pool._shutdown

    asyncio.run(run())
    assert threads
    assert threads[0].startswith("openspan03-auth"), threads


# -- login, logout, sessions -----------------------------------------------------------


def test_login_and_logout(env: Env) -> None:
    env.do_setup()
    env.client.cookies.clear()
    r = env.client.post("/api/v1/auth/login", json={"password": PASSWORD})
    assert r.status_code == 200
    assert r.json()["via"] == "session"
    assert env.client.get("/api/v1/auth/me").status_code == 200
    old = env.client.cookies[SESSION_COOKIE]
    r = env.client.post("/api/v1/auth/logout")
    assert r.status_code == 204
    assert env.session(sha256(old)) is None  # ended on the server, not only in the browser
    env.client.cookies.set(SESSION_COOKIE, old)  # a stolen cookie is dead after logout
    assert_problem(env.client.get("/api/v1/auth/me"), 401, "auth.required")
    assert env.audit_actions()[-2:] == ["auth.login", "auth.logout"]


def test_login_wrong_password_and_unknown_user(env: Env) -> None:
    env.do_setup()
    r = env.client.post("/api/v1/auth/login", json={"password": "wrong password!"})
    assert_problem(r, 401, "auth.invalid_credentials")
    r = env.client.post("/api/v1/auth/login", json={"username": "ghost", "password": PASSWORD})
    assert_problem(r, 401, "auth.invalid_credentials")
    assert env.audit_actions().count("auth.login_failed") == 2


def test_sixth_bad_login_within_a_minute_is_429(env: Env) -> None:
    env.do_setup()
    for _ in range(5):
        assert env.client.post("/api/v1/auth/login", json={"password": "wrong password!"}).status_code == 401
        env.clock.advance(5)
    r = env.client.post("/api/v1/auth/login", json={"password": PASSWORD})  # even the right one
    assert_problem(r, 429, "auth.rate_limited")
    assert int(r.headers["retry-after"]) > 0
    assert "auth.rate_limited" in env.audit_actions()
    env.clock.advance(61)
    assert env.client.post("/api/v1/auth/login", json={"password": PASSWORD}).status_code == 200


def test_lockouts_back_off(env: Env) -> None:
    env.do_setup()

    def five_bad() -> None:
        for _ in range(5):
            env.client.post("/api/v1/auth/login", json={"password": "wrong password!"})

    five_bad()
    env.clock.advance(61)
    five_bad()  # second lockout: two minutes
    env.clock.advance(61)
    r = env.client.post("/api/v1/auth/login", json={"password": PASSWORD})
    assert_problem(r, 429, "auth.rate_limited")
    assert 55 <= int(r.headers["retry-after"]) <= 60
    env.clock.advance(60)
    assert env.client.post("/api/v1/auth/login", json={"password": PASSWORD}).status_code == 200


def test_failures_outside_the_window_do_not_count(env: Env) -> None:
    env.do_setup()
    for _ in range(4):
        env.client.post("/api/v1/auth/login", json={"password": "wrong password!"})
    env.clock.advance(61)
    for _ in range(4):
        assert env.client.post("/api/v1/auth/login", json={"password": "wrong password!"}).status_code == 401
    assert env.client.post("/api/v1/auth/login", json={"password": PASSWORD}).status_code == 200


def test_session_expires(env: Env) -> None:
    env.do_setup()
    value = env.client.cookies[SESSION_COOKIE]
    env.clock.advance(6 * 60)  # touches last_seen
    assert env.client.get("/api/v1/auth/me").status_code == 200
    env.clock.advance(8 * 24 * 3600)
    assert_problem(env.client.get("/api/v1/auth/me"), 401, "auth.required")
    assert env.session(sha256(value)) is None


def test_password_rehashed_when_parameters_change(tmp_path: Path, make_store: Callable[[], Store]) -> None:
    settings = settings_for(tmp_path)
    store = make_store()
    with TestClient(create_app(settings, store=store, password_hasher=FAST_HASHER)) as client:
        code = (tmp_path / SETUP_CODE_FILE).read_text().strip()
        client.post("/api/v1/auth/setup", json={"code": code, "password": PASSWORD})
    stronger = PasswordHasher(time_cost=2, memory_cost=16, parallelism=1)
    with TestClient(create_app(settings, store=store, password_hasher=stronger)) as client:
        assert client.post("/api/v1/auth/login", json={"password": PASSWORD}).status_code == 200
        user = Env(client, store, FakeClock(), tmp_path).admin()
    assert user is not None
    assert "t=2" in user.password_hash


NEW_PASSWORD = "another horse battery"


def _between(
    env: Env, monkeypatch: pytest.MonkeyPatch, step: str, other: Callable[[AuthService], Awaitable[object]]
) -> AuthService:
    """Run `other` once, right after the first `step` ("_verify" or "_hash") of the next sign-in or
    password change; every stored hash needs a rehash, so a sign-in passes both steps."""
    auth: AuthService = env.client.app.state.auth  # type: ignore[attr-defined]  # the FastAPI app
    monkeypatch.setattr(auth, "_hasher", PasswordHasher(time_cost=2, memory_cost=16, parallelism=1))
    original = getattr(auth, step)
    done = False

    async def wrapped(*args: str) -> object:
        nonlocal done
        result = await original(*args)
        if not done:
            done = True
            await other(auth)
        return result

    monkeypatch.setattr(auth, step, wrapped)
    return auth


def _change_password(env: Env) -> Callable[[AuthService], Awaitable[None]]:
    cookie = env.client.cookies[SESSION_COOKIE]

    async def change(auth: AuthService) -> None:
        admin = await auth.authenticate_session(cookie)
        assert admin is not None
        await auth.change_password(admin, PASSWORD, NEW_PASSWORD, None)

    return change


@pytest.mark.parametrize("step", ["_verify", "_hash"])
def test_a_login_with_the_old_password_loses_to_a_password_change(
    env: Env, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    env.do_setup()
    _between(env, monkeypatch, step, _change_password(env))
    other = TestClient(env.client.app)
    other.portal = env.client.portal  # the app's own loop
    assert_problem(
        other.post("/api/v1/auth/login", json={"password": PASSWORD}), 401, "auth.invalid_credentials"
    )
    assert SESSION_COOKIE not in other.cookies
    assert env.audit_actions()[-2:] == ["auth.password_changed", "auth.login_failed"]
    # the rehash of the old password did not undo the change
    assert other.post("/api/v1/auth/login", json={"password": NEW_PASSWORD}).status_code == 200
    assert env.client.get("/api/v1/auth/me").status_code == 200  # the session that changed it stays


def test_a_login_survives_another_login_that_rehashes_the_same_password(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.do_setup()
    _between(env, monkeypatch, "_hash", lambda auth: auth.login("admin", PASSWORD, "203.0.113.9"))
    assert env.client.post("/api/v1/auth/login", json={"password": PASSWORD}).status_code == 200
    assert env.audit_actions()[-2:] == ["auth.login", "auth.login"]


def test_a_password_change_survives_a_login_that_rehashes_the_same_password(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.do_setup()
    _between(env, monkeypatch, "_verify", lambda auth: auth.login("admin", PASSWORD, "203.0.113.9"))
    body = {"current_password": PASSWORD, "new_password": NEW_PASSWORD}
    assert env.client.post("/api/v1/auth/password", json=body).status_code == 204
    assert env.client.post("/api/v1/auth/login", json={"password": NEW_PASSWORD}).status_code == 200


def test_of_two_password_changes_at_once_the_second_is_refused(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.do_setup()
    _between(env, monkeypatch, "_verify", _change_password(env))
    body = {"current_password": PASSWORD, "new_password": "a third horse battery"}
    assert_problem(env.client.post("/api/v1/auth/password", json=body), 401, "auth.invalid_credentials")
    assert env.client.post("/api/v1/auth/login", json={"password": NEW_PASSWORD}).status_code == 200


# -- tokens ----------------------------------------------------------------------------


def test_token_lifecycle(env: Env) -> None:
    env.do_setup()
    r = env.client.post("/api/v1/tokens", json={"name": "grafana", "expires_in_days": 30})
    assert r.status_code == 201
    created = r.json()
    secret = created["token"]
    assert secret.startswith("osp_")
    assert secret.startswith(created["prefix"])
    # stored hashed, never in clear
    stored = env.token(created["id"])
    assert stored is not None
    assert stored.token_hash == sha256(secret)
    assert secret not in repr(stored)

    listed = env.client.get("/api/v1/tokens").json()
    assert [t["id"] for t in listed] == [created["id"]]
    assert "token" not in listed[0]

    bearer = {"Authorization": f"Bearer {secret}"}
    cookies = dict(env.client.cookies)
    env.client.cookies.clear()
    me = env.client.get("/api/v1/auth/me", headers=bearer)
    assert me.json()["via"] == "token"
    used = env.token(created["id"])
    assert used is not None
    assert used.last_used_at is not None
    assert env.client.get("/metrics", headers=bearer).text.count("openspan03_") > 0
    # logout with a token is fine and keeps the token
    assert env.client.post("/api/v1/auth/logout", headers=bearer).status_code == 204
    assert env.client.get("/api/v1/auth/me", headers=bearer).status_code == 200
    # tokens are managed from a session (test_api_tokens_cannot_manage_tokens)
    env.client.cookies.update(cookies)
    r = env.client.patch("/api/v1/tokens/" + created["id"], json={"name": "prometheus"})
    assert r.json()["name"] == "prometheus"
    assert env.client.get("/api/v1/tokens/" + created["id"]).json()["name"] == "prometheus"
    assert env.client.delete("/api/v1/tokens/" + created["id"]).status_code == 204
    env.client.cookies.clear()
    assert_problem(env.client.get("/api/v1/auth/me", headers=bearer), 401, "auth.required")
    actions = env.audit_actions()
    for action in ("token.create", "token.update", "token.delete"):
        assert action in actions


def test_unknown_token_id_is_404(env: Env) -> None:
    env.do_setup()
    assert_problem(env.client.get("/api/v1/tokens/nope"), 404, "resource.not_found")
    assert_problem(env.client.patch("/api/v1/tokens/nope", json={"name": "x"}), 404, "resource.not_found")
    assert_problem(env.client.delete("/api/v1/tokens/nope"), 404, "resource.not_found")


def test_token_expires(env: Env) -> None:
    env.do_setup()
    secret = env.client.post("/api/v1/tokens", json={"name": "short", "expires_in_days": 1}).json()["token"]
    env.client.cookies.clear()
    bearer = {"Authorization": f"Bearer {secret}"}
    assert env.client.get("/api/v1/auth/me", headers=bearer).status_code == 200
    env.clock.advance(24 * 3600 + 1)
    assert_problem(env.client.get("/api/v1/auth/me", headers=bearer), 401, "auth.required")


def test_token_request_validated(env: Env) -> None:
    env.do_setup()
    assert_problem(env.client.post("/api/v1/tokens", json={"name": ""}), 422, "request.invalid")
    assert_problem(
        env.client.post("/api/v1/tokens", json={"name": "x", "expires_in_days": 0}), 422, "request.invalid"
    )


# -- system ----------------------------------------------------------------------------


def llama_transport(model: str = "qwen3.5-2b", slots: int = 2) -> httpx.MockTransport:
    """A llama-server that is up: /health, /props and /v1/models."""

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/props":
            return httpx.Response(
                200, json={"total_slots": slots, "default_generation_settings": {"n_ctx": 8192}}
            )
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": model}]})
        return httpx.Response(404)

    return httpx.MockTransport(handle)


def test_system_status_shows_the_probed_endpoints(tmp_path: Path) -> None:
    settings = settings_for(tmp_path, deep_url="http://127.0.0.1:9")
    registry = EndpointRegistry.from_settings(
        settings, clock=FakeClock(), transports={"fast": llama_transport()}
    )
    app = create_app(settings, store=InMemoryStore(), password_hasher=FAST_HASHER, registry=registry)
    with TestClient(app) as client:
        env = Env(client, app.state.store, FakeClock(), tmp_path)
        env.do_setup()
        portal = client.portal
        assert portal is not None
        portal.call(registry.probe_all)
        body = client.get("/api/v1/system/status").json()
    assert body["version"]
    rows = {e["name"]: e for e in body["endpoints"]}
    assert rows["fast"] == {
        "name": "fast",
        "configured": True,
        "state": "ready",
        "breaker": "closed",
        "model": "qwen3.5-2b",
        "slots": 2,
        "detail": None,
    }
    assert rows["deep"]["state"] == "down"
    assert rows["deep"]["breaker"] == "open"
    assert "cannot reach" in rows["deep"]["detail"]
    assert rows["perception"] == {
        "name": "perception",
        "configured": False,
        "state": "unknown",
        "breaker": None,
        "model": None,
        "slots": None,
        "detail": None,
    }


def test_lifespan_owns_the_engine_and_stops_it(tmp_path: Path) -> None:
    app = create_app(settings_for(tmp_path), store=InMemoryStore(), password_hasher=FAST_HASHER)
    with TestClient(app):
        assert app.state.streams.statuses() == []
        executors = app.state.executors
        assert {
            t.name.rsplit("_", 1)[0] for t in threading.enumerate() if t.name.startswith("openspan03-")
        } <= {
            "openspan03-image",
            "openspan03-io",
            "openspan03-upload",
            "openspan03-auth",
            "openspan03-dns",  # the process-wide lookup pool of the URL policy: idle threads outlive an app
        }
        assert (tmp_path / "frames").is_dir()  # the frame ring lives in the data dir
    assert executors.closed
    assert [
        t.name
        for t in threading.enumerate()
        if t.name.startswith(("openspan03-image", "openspan03-io", "openspan03-upload"))
    ] == []


def test_metrics_with_session(env: Env) -> None:
    env.do_setup()
    r = env.client.get("/metrics")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    assert "openspan03_effective_hz" in r.text


@pytest.fixture
def restore_logging() -> Iterator[None]:
    """The production factory path installs its own log handlers; put pytest's back."""
    names = ("", "uvicorn", "uvicorn.error", "uvicorn.access")
    saved = [(n, list(logging.getLogger(n).handlers), logging.getLogger(n).propagate) for n in names]
    level = logging.getLogger().level
    yield
    for name, handlers, propagate in saved:
        logger = logging.getLogger(name)
        logger.handlers[:] = handlers
        logger.propagate = propagate
    logging.getLogger().setLevel(level)


@pytest.mark.usefixtures("restore_logging")
def test_create_app_from_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without arguments the factory reads OPENSPAN03_* and builds the PostgreSQL store (no connection
    yet)."""
    monkeypatch.setenv("OPENSPAN03_FAST_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("OPENSPAN03_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENSPAN03_DATABASE_URL", "postgresql://nobody@127.0.0.1:1/none")
    app = create_app()
    key = tmp_path / "data" / "secret.key"
    assert not key.exists()  # the factory does no file I/O on the event loop
    assert type(app.state.store).__name__ == "SqlStore"
    with TestClient(app):  # startup reads or creates the key, in a worker thread
        assert stat.S_IMODE(os.stat(key).st_mode) == 0o600
    pool = app.state.auth._executor
    assert pool._shutdown  # the app's hashing pool is shut down with the app
