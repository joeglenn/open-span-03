"""Password change: POST /api/v1/auth/password (browser session only)."""

from __future__ import annotations

import asyncio
import logging
import threading
from pathlib import Path
from typing import Any, Literal

import httpx
import pytest
from argon2 import PasswordHasher

from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.services.auth import SETUP_CODE_FILE
from tests.unit.test_auth_limits import client, make_app

PASSWORD = "correct horse battery"
NEW = "a brand new passphrase"
URL = "/api/v1/auth/password"
LOGIN = "/api/v1/auth/login"
SETUP = "/api/v1/auth/setup"


async def sign_in(app: Any, tmp_path: Path, c: httpx.AsyncClient) -> None:
    code = (tmp_path / SETUP_CODE_FILE).read_text().strip()
    r = await c.post(SETUP, json={"code": code, "password": PASSWORD})
    assert r.status_code == 201, r.text


async def test_change_succeeds_and_new_password_works(tmp_path: Path) -> None:
    store = InMemoryStore()
    app = make_app(tmp_path, store)
    async with app.router.lifespan_context(app), client(app) as c:
        await sign_in(app, tmp_path, c)
        r = await c.post(URL, json={"current_password": PASSWORD, "new_password": NEW})
        assert r.status_code == 204, r.text
        assert (await c.get("/api/v1/auth/me")).status_code == 200  # this session stays
        async with client(app) as other:
            assert (await other.post(LOGIN, json={"password": PASSWORD})).status_code == 401
            assert (await other.post(LOGIN, json={"password": NEW})).status_code == 200


async def test_wrong_current_password_is_refused_and_nothing_changes(tmp_path: Path) -> None:
    app = make_app(tmp_path, InMemoryStore())
    async with app.router.lifespan_context(app), client(app) as c:
        await sign_in(app, tmp_path, c)
        r = await c.post(URL, json={"current_password": "not the password", "new_password": NEW})
        assert r.status_code == 401
        assert r.json()["code"] == "auth.invalid_credentials"
        async with client(app) as other:
            assert (await other.post(LOGIN, json={"password": PASSWORD})).status_code == 200


async def test_new_password_follows_the_setup_rules(tmp_path: Path) -> None:
    app = make_app(tmp_path, InMemoryStore())
    async with app.router.lifespan_context(app), client(app) as c:
        await sign_in(app, tmp_path, c)
        short = await c.post(URL, json={"current_password": PASSWORD, "new_password": "short"})
        assert short.status_code == 422
        long = await c.post(URL, json={"current_password": PASSWORD, "new_password": "x" * 1025})
        assert long.status_code == 422
        # nothing changed
        async with client(app) as other:
            assert (await other.post(LOGIN, json={"password": PASSWORD})).status_code == 200


async def test_api_token_cannot_change_the_password(tmp_path: Path) -> None:
    app = make_app(tmp_path, InMemoryStore())
    async with app.router.lifespan_context(app), client(app) as c:
        await sign_in(app, tmp_path, c)
        token = (await c.post("/api/v1/tokens", json={"name": "ci"})).json()["token"]
        t = c
        r = await t.post(
            URL,
            json={"current_password": PASSWORD, "new_password": NEW},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r.status_code == 403
        assert r.json()["code"] == "auth.forbidden"
        async with client(app, ip="203.0.113.9") as fresh:
            assert (await fresh.post(LOGIN, json={"password": PASSWORD})).status_code == 200


async def test_anonymous_gets_401(tmp_path: Path) -> None:
    app = make_app(tmp_path, InMemoryStore())
    async with app.router.lifespan_context(app), client(app) as c:
        r = await c.post(URL, json={"current_password": PASSWORD, "new_password": NEW})
        assert r.status_code == 401
        assert r.json()["code"] == "auth.required"


async def test_other_sessions_end_and_tokens_stay_valid(tmp_path: Path) -> None:
    store = InMemoryStore()
    app = make_app(tmp_path, store)
    async with app.router.lifespan_context(app), client(app) as first:
        await sign_in(app, tmp_path, first)
        token = (await first.post("/api/v1/tokens", json={"name": "ci"})).json()["token"]
        async with client(app, ip="203.0.113.50") as second, client(app, ip="203.0.113.51") as third:
            assert (await second.post(LOGIN, json={"password": PASSWORD})).status_code == 200
            assert (await third.post(LOGIN, json={"password": PASSWORD})).status_code == 200
            assert len(store.tables["sessions"]) == 3
            r = await second.post(URL, json={"current_password": PASSWORD, "new_password": NEW})
            assert r.status_code == 204
            assert (await second.get("/api/v1/auth/me")).status_code == 200
            assert (await first.get("/api/v1/auth/me")).status_code == 401
            assert (await third.get("/api/v1/auth/me")).status_code == 401
            assert len(store.tables["sessions"]) == 1
        async with client(app) as t:
            me = await t.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
            assert me.status_code == 200
            assert me.json()["via"] == "token"


async def test_failures_are_rate_limited_like_login(tmp_path: Path) -> None:
    app = make_app(tmp_path, InMemoryStore())
    async with app.router.lifespan_context(app), client(app) as c:
        await sign_in(app, tmp_path, c)
        body = {"current_password": "wrong wrong wrong", "new_password": NEW}
        codes = [(await c.post(URL, json=body)).status_code for _ in range(5)]
        assert codes == [401] * 5
        locked = await c.post(URL, json={"current_password": PASSWORD, "new_password": NEW})
        assert locked.status_code == 429
        assert "Retry-After" in locked.headers


async def test_audit_row_and_log_line_carry_no_secrets(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    store = InMemoryStore()
    app = make_app(tmp_path, store)
    caplog.set_level(logging.INFO)
    async with app.router.lifespan_context(app), client(app) as c:
        await sign_in(app, tmp_path, c)
        await c.post(URL, json={"current_password": "wrong wrong wrong", "new_password": NEW})
        await c.post(URL, json={"current_password": PASSWORD, "new_password": NEW})
    rows = [e for e in store.tables["audit"].values() if e.action.startswith("auth.password")]
    assert [e.action for e in rows] == ["auth.password_change_failed", "auth.password_changed"]
    dump = repr(rows) + caplog.text
    for secret in (PASSWORD, NEW, "wrong wrong wrong"):
        assert secret not in dump
    assert any("password changed" in r.getMessage() for r in caplog.records)


class _Recording(PasswordHasher):
    def __init__(self) -> None:
        super().__init__(time_cost=1, memory_cost=8, parallelism=1)
        self.threads: set[str] = set()

    def hash(self, password: str | bytes, *, salt: bytes | None = None) -> str:
        self.threads.add(threading.current_thread().name)
        return super().hash(password, salt=salt)

    def verify(self, hash: str | bytes, password: str | bytes) -> Literal[True]:
        self.threads.add(threading.current_thread().name)
        return super().verify(hash, password)


async def test_hashing_for_a_change_runs_in_the_auth_pool(tmp_path: Path) -> None:
    hasher = _Recording()
    app = make_app(tmp_path, InMemoryStore(), hasher=hasher)
    async with app.router.lifespan_context(app), client(app) as c:
        await sign_in(app, tmp_path, c)
        hasher.threads.clear()
        r = await c.post(URL, json={"current_password": PASSWORD, "new_password": NEW})
        assert r.status_code == 204
    assert hasher.threads
    assert all(n.startswith("openspan03-auth") for n in hasher.threads), hasher.threads
    assert threading.current_thread().name not in hasher.threads
    await asyncio.sleep(0)
