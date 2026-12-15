"""Races that only a real database shows: two first-run setups at once (finding 6)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from argon2 import PasswordHasher

from openspan03.adapters.persistence.repositories import SqlStore
from openspan03.clock import FakeClock
from openspan03.errors import Conflict
from openspan03.services.auth import AuthService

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
