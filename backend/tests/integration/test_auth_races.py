"""Races that only a real database shows: two first-run setups at once (finding 6), a sign-in
against a password change."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from argon2 import PasswordHasher

from openspan03.adapters.persistence.repositories import SqlStore
from openspan03.clock import FakeClock
from openspan03.errors import Conflict, InvalidCredentials
from openspan03.services.auth import AuthService, Principal

FAST = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)


async def test_two_concurrent_setups_create_one_admin(sql_store: SqlStore, tmp_path: Path) -> None:
    auth = AuthService(sql_store, FakeClock(), tmp_path, hasher=FAST)
    assert await auth.ensure_setup_code()
    code = auth.setup_code_path.read_text().strip()
    results = await asyncio.gather(
        auth.setup(code, "admin", "correct horse battery", "203.0.113.1"),
        auth.setup(code, "second", "correct horse battery", "203.0.113.2"),
        return_exceptions=True,
    )
    assert sum(not isinstance(r, BaseException) for r in results) == 1, results
    assert [type(r) for r in results if isinstance(r, BaseException)] == [Conflict]
    async with sql_store.unit_of_work() as uow:
        assert await uow.users.count() == 1


OLD, NEW = "correct horse battery", "another horse battery"


async def admin_of(auth: AuthService) -> tuple[Principal, str]:
    await auth.ensure_setup_code()
    return await auth.setup(auth.setup_code_path.read_text().strip(), "admin", OLD, "203.0.113.1")


async def test_a_password_change_waits_for_a_login_about_to_commit_and_ends_its_session(
    sql_store: SqlStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    auth = AuthService(sql_store, FakeClock(), tmp_path, hasher=FAST)
    admin, _ = await admin_of(auth)
    inside, go_on = asyncio.Event(), asyncio.Event()
    original = auth._new_session

    async def held(*args: Any) -> tuple[Principal, str]:
        result = await original(*args)
        inside.set()
        await go_on.wait()
        return result

    monkeypatch.setattr(auth, "_new_session", held)
    async with asyncio.timeout(20):
        login = asyncio.create_task(auth.login("admin", OLD, "203.0.113.9"))
        await inside.wait()
        change = asyncio.create_task(auth.change_password(admin, OLD, NEW, "203.0.113.1"))
        await asyncio.wait({change}, timeout=0.5)
        go_on.set()
        _, cookie = await login
        await change
    assert await auth.authenticate_session(cookie) is None
    assert await auth.still_valid(admin)


async def test_logins_logouts_and_tokens_during_password_changes_neither_deadlock_nor_leave_a_session(
    sql_store: SqlStore, tmp_path: Path
) -> None:
    old, new = OLD, NEW
    auth = AuthService(sql_store, FakeClock(), tmp_path, hasher=FAST)
    admin, _ = await admin_of(auth)
    for round_ in range(15):
        ready = [await auth.login("admin", old, f"203.0.113.{i}") for i in range(10, 14)]
        async with asyncio.timeout(20):
            results = await asyncio.gather(
                *(auth.login("admin", old, f"203.0.113.{i}") for i in range(20, 23)),
                auth.login("admin", old, "203.0.113.23", previous_cookie=ready[0][1]),
                auth.logout(ready[0][0], None),
                auth.logout(ready[1][0], None),
                auth.authenticate_session(ready[2][1]),
                auth.create_token(admin, f"t{round_}", None, None),
                auth.change_password(admin, old, new, "203.0.113.1"),
                return_exceptions=True,
            )
        failed = [r for r in results if isinstance(r, BaseException)]
        assert all(isinstance(r, InvalidCredentials) for r in failed), failed
        assert not isinstance(results[-1], BaseException)
        cookies = [r[1] for r in results[:4] if isinstance(r, tuple)] + [cookie for _, cookie in ready]
        assert [c for c in cookies if await auth.authenticate_session(c)] == []
        assert await auth.still_valid(admin)
        old, new = new, old
