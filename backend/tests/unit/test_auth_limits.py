"""Login limits under concurrency, Argon2 off the event loop, bounded audit growth (plan 2.12)."""

from __future__ import annotations

import asyncio
import itertools
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import httpx
import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI

from openspan03.adapters.persistence.fake import InMemoryStore, InMemoryUnitOfWork
from openspan03.api.app import create_app
from openspan03.clock import FakeClock
from openspan03.config import Settings
from openspan03.domain.models import User
from openspan03.errors import InvalidCredentials, RateLimited
from openspan03.ports.repositories import UserRepository
from openspan03.services.auth import AuthService, LoginLimiter, account_limiter

FAST = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)
LOGIN = "/api/v1/auth/login"
WRONG = {"password": "wrong password!"}


class _YieldingUsers:
    """Users repository that yields to the event loop on reads, as a real database does."""

    def __init__(self, inner: UserRepository) -> None:
        self._inner = inner

    async def add(self, user: User) -> None:
        await self._inner.add(user)

    async def get(self, user_id: str, *, for_update: bool = False) -> User | None:
        await asyncio.sleep(0)
        return await self._inner.get(user_id, for_update=for_update)

    async def get_by_username(self, username: str) -> User | None:
        await asyncio.sleep(0)
        return await self._inner.get_by_username(username)

    async def count(self) -> int:
        await asyncio.sleep(0)
        return await self._inner.count()

    async def update(self, user: User) -> None:
        await self._inner.update(user)


class YieldingStore(InMemoryStore):
    def unit_of_work(self) -> InMemoryUnitOfWork:
        uow = super().unit_of_work()
        uow.users = _YieldingUsers(uow.users)
        return uow


def make_app(tmp_path: Path, store: InMemoryStore, hasher: PasswordHasher | None = FAST) -> FastAPI:
    settings = Settings(fast_url="http://fast.example:8101", data_dir=tmp_path)
    return create_app(settings, store=store, clock=FakeClock(), password_hasher=hasher)


@asynccontextmanager
async def client(app: FastAPI, ip: str = "203.0.113.7") -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, client=(ip, 40000))
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c


def audit_actions(store: InMemoryStore) -> list[str]:
    return [e.action for e in store.tables["audit"].values()]


# -- finding 1: a parallel burst must not get around the limit ---------------------------


async def test_parallel_burst_from_one_address_is_held_to_five_attempts(tmp_path: Path) -> None:
    app = make_app(tmp_path, YieldingStore())
    async with client(app) as c:
        responses = await asyncio.gather(*(c.post(LOGIN, json=WRONG) for _ in range(30)))
    codes = [r.status_code for r in responses]
    assert codes.count(401) <= 5, codes
    assert codes.count(429) == 30 - codes.count(401), codes


async def test_parallel_setup_attempts_are_held_to_five(tmp_path: Path) -> None:
    app = make_app(tmp_path, YieldingStore())
    body = {"code": "wrong", "password": "correct horse battery"}
    async with client(app) as c:
        responses = await asyncio.gather(*(c.post("/api/v1/auth/setup", json=body) for _ in range(20)))
    codes = [r.status_code for r in responses]
    assert codes.count(401) <= 5, codes
    assert codes.count(429) == 20 - codes.count(401), codes


# -- finding 8: per-account limit and bounded limiter memory -----------------------------


def service(tmp_path: Path, clock: FakeClock, store: InMemoryStore | None = None) -> AuthService:
    return AuthService(store or InMemoryStore(), clock, tmp_path, hasher=FAST)


async def test_guesses_spread_over_addresses_are_limited_per_account(tmp_path: Path) -> None:
    clock = FakeClock()
    auth = service(tmp_path, clock)
    for i in range(10):  # one guess per address: no address limit is reached
        with pytest.raises(InvalidCredentials):
            await auth.login("admin", "wrong password!", f"203.0.113.{i}")
        clock.advance(1)
    with pytest.raises(RateLimited):
        await auth.login("admin", "wrong password!", "203.0.113.99")
    # Other accounts are not affected by the lockout of `admin`.
    with pytest.raises(InvalidCredentials):
        await auth.login("someone", "wrong password!", "203.0.113.99")


async def test_limiter_forgets_keys_once_window_and_lockout_have_passed() -> None:
    clock = FakeClock()
    limiter = LoginLimiter(clock)
    for i in range(50):
        key = f"login:203.0.113.{i}"
        for _ in range(5):
            limiter.reserve(key)
            limiter.failure(key)
    assert len(limiter) == 50
    clock.advance(60 + 60 + 1)  # lockout, then the window
    limiter.prune()
    assert len(limiter) == 0


async def test_the_limiter_still_locks_out_after_a_thousand_lockouts_in_a_row() -> None:
    clock = FakeClock()
    limiter = account_limiter(clock)
    for _ in range(1100):
        for _ in range(10):
            limiter.reserve("account:admin")
            locked = limiter.failure("account:admin")
        assert locked
        clock.advance(300)  # the longest lockout


# -- finding 7: unauthenticated traffic cannot grow the audit log without bound ----------


async def test_requests_while_locked_out_write_at_most_one_rate_limited_row(tmp_path: Path) -> None:
    store = InMemoryStore()
    app = make_app(tmp_path, store)
    async with client(app) as c:
        for _ in range(5):
            assert (await c.post(LOGIN, json=WRONG)).status_code == 401
        for _ in range(100):
            assert (await c.post(LOGIN, json=WRONG)).status_code == 429
    assert audit_actions(store).count("auth.rate_limited") <= 1
    assert audit_actions(store).count("auth.login_failed") == 5


# -- finding 2: Argon2 must not block the event loop -------------------------------------


@pytest.mark.loop_timing
async def test_healthz_answers_within_100_ms_while_20_logins_hash(tmp_path: Path) -> None:
    app = make_app(tmp_path, InMemoryStore(), hasher=None)  # the production Argon2 parameters
    clients = [client(app, ip=f"203.0.113.{i}") for i in range(20)]
    opened = [await cm.__aenter__() for cm in clients]
    done = asyncio.Event()
    probes: list[tuple[int, float]] = []

    async def probe_healthz() -> None:
        # Ask /healthz every 5 ms while the logins are in flight. Over ASGITransport a request
        # does not wait on I/O, so a blocked event loop shows up as a gap between answers:
        # that gap is how long a real /healthz request arriving then would have waited.
        while not done.is_set():
            r = await opened[0].get("/healthz")
            probes.append((r.status_code, time.perf_counter()))
            await asyncio.sleep(0.005)

    try:
        prober = asyncio.create_task(probe_healthz())
        await asyncio.sleep(0.01)
        logins = [
            c.post(LOGIN, json={"username": f"user{i}", "password": "wrong password!"})
            for i, c in enumerate(opened)
        ]
        results = await asyncio.gather(*logins)
        done.set()
        await prober
    finally:
        for cm in clients:
            await cm.__aexit__(None, None, None)
    assert {r.status_code for r in results} == {401}
    assert len(probes) >= 3
    assert {status for status, _ in probes} == {200}
    times = [at for _, at in probes]
    worst = max(b - a for a, b in itertools.pairwise(times))
    assert worst < 0.1, f"/healthz went unanswered for {worst * 1000:.0f} ms while logins were hashing"


class _RecordingHasher(PasswordHasher):
    def __init__(self) -> None:
        super().__init__(time_cost=1, memory_cost=8, parallelism=1)
        self.threads: set[str] = set()

    def verify(self, hash: str | bytes, password: str | bytes) -> Literal[True]:  # argon2's name
        self.threads.add(threading.current_thread().name)
        return super().verify(hash, password)


async def test_password_hashing_runs_in_the_apps_named_pool(tmp_path: Path) -> None:
    hasher = _RecordingHasher()
    app = make_app(tmp_path, InMemoryStore(), hasher=hasher)
    async with client(app) as c:
        await asyncio.gather(*(c.post(LOGIN, json={"username": f"u{i}", **WRONG}) for i in range(4)))
    assert hasher.threads
    assert all(name.startswith("openspan03-auth") for name in hasher.threads), hasher.threads
