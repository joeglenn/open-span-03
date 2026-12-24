"""Authentication (plan 2.12): first-run setup code, admin password, sessions, API tokens.

- First run: a one-time setup code is written to `<data dir>/setup-code` (mode 0600).
  POST /auth/setup with that code sets the admin password; the file is then deleted.
- Passwords are hashed with Argon2id. Sessions and API tokens are random secrets of
  which only the SHA-256 is stored; a token is shown once, when it is created.
- Logins and setup attempts are rate limited per client address: every attempt is
  counted before the password is checked, so a parallel burst gets at most five tries;
  the fifth failure within a minute locks the address out for a minute, each further
  lockout doubles that, up to 15 minutes. A success clears the record.
- Logins are also limited per account (softer: ten failures in five minutes, lockouts
  of one to five minutes), so guesses spread over many addresses are slowed down too.
- Argon2 runs in a bounded thread pool owned by the app (two threads), so a burst of
  logins neither blocks the event loop nor takes every CPU. The setup-code file is read
  and written in worker threads too.
- Two kinds of principal (the scope model): a browser session can do everything; an
  API token can do everything except manage credentials (create, list, read, rename or
  delete tokens, change the password), so a leaked or short-lived token cannot mint a
  permanent one or revoke others. The routes enforce it (`deps.SessionPrincipal`).
- Whenever a session or token ends (logout, a new sign-in replacing it, expiry found on
  use, token deletion) its id is announced through `ended`; open WebSockets listen for
  it and also re-check their credential with `still_valid` periodically.
- Security-relevant actions write an audit_log row. Repeated failures are bounded by the
  limits above, and a lockout is audited once, when it starts, not on every refused try.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
import secrets
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, Literal

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from openspan03.clock import Clock, backoff_s
from openspan03.domain.models import ApiToken, AuditEntry, Session, User, new_id
from openspan03.errors import Conflict, InvalidCredentials, NotFound, RateLimited, ValidationFailed
from openspan03.ports.repositories import Store, UnitOfWork

SETUP_CODE_FILE = "setup-code"
TOKEN_PREFIX = "osp_"  # noqa: S105  # not a secret: marks Open-Span-03 tokens
MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 1024
SESSION_TTL = timedelta(days=7)
SESSION_TOUCH_EVERY = timedelta(minutes=5)
TOKEN_TOUCH_EVERY = timedelta(minutes=1)
CREDENTIAL_ENDED_TOPIC = "auth.credential_ended"  # event bus: the id of a session or token that ended

_log = logging.getLogger(__name__)


def _unlink(path: Path) -> None:
    path.unlink(missing_ok=True)


def sha256(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Principal:
    user_id: str
    username: str
    via: Literal["session", "token"]
    credential_id: str  # session id (hash) or token id
    scope: Literal["read", "write"] = "write"  # a read token may not change anything


@dataclass(slots=True)
class _Record:
    failures: deque[float] = field(default_factory=deque)
    strikes: int = 0
    locked_until: float = 0.0
    in_flight: int = 0


class LoginLimiter:
    """Attempts per key in a sliding window, with doubling lockouts.

    `reserve()` counts an attempt before the password is checked; every reservation is
    settled with `failure()`, `success()` or `release()`. Attempts in flight count
    against the limit, so concurrent requests cannot all pass the check at once.
    """

    def __init__(
        self,
        clock: Clock,
        *,
        max_failures: int = 5,
        window_s: float = 60.0,
        lockout_s: float = 60.0,
        max_lockout_s: float = 900.0,
        prune_every_s: float = 60.0,
    ) -> None:
        self._clock = clock
        self._max_failures = max_failures
        self._window_s = window_s
        self._lockout_s = lockout_s
        self._max_lockout_s = max_lockout_s
        self._prune_every_s = prune_every_s
        self._next_prune = 0.0
        self._records: dict[str, _Record] = {}

    def __len__(self) -> int:
        """Keys currently tracked."""
        return len(self._records)

    def reserve(self, key: str) -> None:
        """Count an attempt for `key`; raise RateLimited while it is locked out or full."""
        now = self._clock.monotonic()
        if now >= self._next_prune:
            self.prune()
        record = self._records.setdefault(key, _Record())
        remaining = record.locked_until - now
        if remaining > 0:
            raise RateLimited.after(remaining)
        self._expire(record, now)
        if len(record.failures) + record.in_flight >= self._max_failures:
            # The attempts in flight may still fail and lock the key out: refuse for now.
            raise RateLimited.after(1)
        record.in_flight += 1

    def failure(self, key: str) -> bool:
        """Settle a reserved attempt as failed; True when this failure starts a lockout."""
        now = self._clock.monotonic()
        record = self._records.setdefault(key, _Record())
        record.in_flight = max(0, record.in_flight - 1)
        record.failures.append(now)
        self._expire(record, now)
        if len(record.failures) < self._max_failures:
            return False
        record.strikes += 1
        lockout = backoff_s(self._lockout_s, self._max_lockout_s, record.strikes - 1)
        record.locked_until = now + lockout
        record.failures.clear()
        return True

    def success(self, key: str) -> None:
        self._records.pop(key, None)

    def release(self, key: str) -> None:
        """Settle a reserved attempt that neither failed nor succeeded (an error)."""
        record = self._records.get(key)
        if record is not None:
            record.in_flight = max(0, record.in_flight - 1)

    def prune(self) -> None:
        """Forget keys whose failures and lockout are both more than a window old."""
        now = self._clock.monotonic()
        self._next_prune = now + self._prune_every_s
        stale = [
            key
            for key, r in self._records.items()
            if r.in_flight == 0
            and max(r.failures[-1] if r.failures else 0.0, r.locked_until) + self._window_s <= now
        ]
        for key in stale:
            del self._records[key]

    def _expire(self, record: _Record, now: float) -> None:
        while record.failures and record.failures[0] <= now - self._window_s:
            record.failures.popleft()


def account_limiter(clock: Clock) -> LoginLimiter:
    """The softer per-account limit: ten failures in five minutes, lockouts of 1 to 5 minutes."""
    return LoginLimiter(clock, max_failures=10, window_s=300.0, lockout_s=60.0, max_lockout_s=300.0)


class AuthService:
    def __init__(
        self,
        store: Store,
        clock: Clock,
        data_dir: Path,
        *,
        hasher: PasswordHasher | None = None,
        limiter: LoginLimiter | None = None,
        accounts: LoginLimiter | None = None,
        executor: ThreadPoolExecutor | None = None,
        hash_threads: int = 2,
        ended: Callable[[str], object] | None = None,
    ) -> None:
        """`executor` (with `hash_threads` workers) runs password hashing and the setup-code
        file I/O. The app passes its own pool and shuts it down on exit; without one the
        service makes its own, and close() shuts that down. `ended(credential_id)` is called
        when a session or token stops being valid."""
        self._store = store
        self._clock = clock
        self._data_dir = data_dir
        self._hasher = hasher or PasswordHasher()  # argon2-cffi defaults: Argon2id, RFC 9106 low-memory
        self._limiter = limiter or LoginLimiter(clock)
        self._accounts = accounts or account_limiter(clock)
        # Argon2 is CPU and memory heavy: it runs in a bounded pool, and the semaphore keeps
        # the pool's queue empty (waiting requests wait as coroutines, not queued jobs).
        self._owns_executor = executor is None
        self._executor = executor or ThreadPoolExecutor(hash_threads, thread_name_prefix="openspan03-auth")
        self._ended = ended
        self._hash_slots = asyncio.Semaphore(hash_threads)
        self._dummy_hash: str | None = None  # made on first use, in the pool

    def close(self) -> None:
        """Shut down the pool the service made itself (an app-owned pool is left alone)."""
        if self._owns_executor:
            self._executor.shutdown(wait=True, cancel_futures=True)

    def _announce_end(self, credential_id: str) -> None:
        if self._ended is not None:
            try:
                self._ended(credential_id)
            except Exception:  # a listener must not break a logout
                _log.exception("announcing the end of a credential failed")

    async def _file_io[T](self, fn: Callable[..., T], *args: object) -> T:
        """Small file work (the setup code) in the app's auth pool, not asyncio's default one."""
        return await asyncio.get_running_loop().run_in_executor(self._executor, fn, *args)

    def prune_limits(self) -> None:
        """Forget rate-limit records that have expired (also done as attempts come in)."""
        self._limiter.prune()
        self._accounts.prune()

    @property
    def setup_code_path(self) -> Path:
        return self._data_dir / SETUP_CODE_FILE

    # -- first run ---------------------------------------------------------------------

    async def ensure_setup_code(self) -> bool:
        """Write a setup code if no user exists yet (keeping an existing one); True if one is pending."""
        async with self._store.unit_of_work() as uow:
            has_users = await uow.users.count() > 0
        path = self.setup_code_path
        if has_users:
            await self._file_io(_unlink, path)
            return False
        if await self._file_io(self._write_setup_code):
            _log.warning("first run: the setup code is in %s", path)
        return True

    def _write_setup_code(self) -> bool:
        """Create the setup-code file (0600) unless it exists; True when it was created."""
        self._data_dir.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(self.setup_code_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return False
        with os.fdopen(fd, "w", encoding="ascii") as fh:
            fh.write(secrets.token_urlsafe(18) + "\n")
        return True

    async def setup_required(self) -> bool:
        """True until the admin has been created."""
        async with self._store.unit_of_work() as uow:
            return await uow.users.count() == 0

    async def setup(
        self, code: str, username: str, password: str, ip: str | None, previous_cookie: str | None = None
    ) -> tuple[Principal, str]:
        """Create the admin with the one-time setup code; returns the new session's cookie value.

        Only one user can ever exist: two setups racing each other both pass the count
        check, but the database lets only one insert through (the other gets Conflict).
        """
        key = f"setup:{ip}"
        self._check_password(password)
        self._limiter.reserve(key)
        settled = False
        try:
            async with self._store.unit_of_work() as uow:
                if await uow.users.count() > 0:
                    raise Conflict("setup is already done")
            if not await self._file_io(self._setup_code_matches, code):
                settled = True
                started = self._limiter.failure(key)
                async with self._store.unit_of_work() as uow:
                    await self._audit(uow, "auth.setup_failed", None, ip)
                    if started:
                        await self._audit(uow, "auth.rate_limited", None, ip, {"scope": "setup"})
                    await uow.commit()
                raise InvalidCredentials("wrong setup code")
            password_hash = await self._hash(password)
            async with self._store.unit_of_work() as uow:
                user = User(
                    id=new_id(), username=username, password_hash=password_hash, created_at=self._clock.now()
                )
                try:
                    await uow.users.add(user)
                except Conflict:
                    raise Conflict("setup is already done") from None
                await self._audit(uow, "auth.setup", user.id, ip, {"username": username})
                principal, cookie = await self._new_session(uow, user, ip, previous_cookie)
                await uow.commit()
        finally:
            if not settled:
                self._limiter.release(key)
        self._limiter.success(key)
        await self._file_io(_unlink, self.setup_code_path)
        return principal, cookie

    def _setup_code_matches(self, code: str) -> bool:
        try:
            expected = self.setup_code_path.read_text(encoding="ascii").strip()
        except FileNotFoundError:
            return False
        return bool(expected) and hmac.compare_digest(expected.encode(), code.strip().encode())

    @staticmethod
    def _check_password(password: str) -> None:
        if not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
            raise ValidationFailed(
                f"the password must have {MIN_PASSWORD_LENGTH} to {MAX_PASSWORD_LENGTH} characters"
            )

    # -- login and sessions ------------------------------------------------------------

    async def login(
        self, username: str, password: str, ip: str | None, previous_cookie: str | None = None
    ) -> tuple[Principal, str]:
        """Sign in; `previous_cookie` (a session the browser still sends) is ended."""
        ip_key, account_key = f"login:{ip}", f"account:{username.lower()}"
        self._limiter.reserve(ip_key)
        try:
            self._accounts.reserve(account_key)
        except RateLimited:
            self._limiter.release(ip_key)
            raise
        settled = False
        try:
            async with self._store.unit_of_work() as uow:
                user = await uow.users.get_by_username(username)
            while True:  # again when the stored hash changed while this one was checked
                # Verify against a dummy hash for unknown users so timing does not reveal them.
                stored_hash = user.password_hash if user is not None else await self._dummy()
                verified = await self._verify(stored_hash, password)
                if user is None or not verified:
                    settled = True
                    started = [
                        scope
                        for scope, limiter, key in (
                            ("address", self._limiter, ip_key),
                            ("account", self._accounts, account_key),
                        )
                        if limiter.failure(key)
                    ]
                    async with self._store.unit_of_work() as uow:
                        await self._audit(uow, "auth.login_failed", None, ip, {"username": username})
                        for scope in started:  # once per lockout, not once per refused attempt
                            await self._audit(
                                uow, "auth.rate_limited", None, ip, {"username": username, "scope": scope}
                            )
                        await uow.commit()
                    raise InvalidCredentials("wrong username or password")
                new_hash = (
                    await self._hash(password)
                    if self._hasher.check_needs_rehash(user.password_hash)
                    else None
                )
                async with self._store.unit_of_work() as uow:
                    current = await uow.users.get(user.id, for_update=True)
                    if current is None or current.password_hash != user.password_hash:
                        user = current
                        continue
                    if new_hash is not None:
                        user = user.model_copy(update={"password_hash": new_hash})
                        await uow.users.update(user)
                    await self._audit(uow, "auth.login", user.id, ip)
                    principal, cookie = await self._new_session(uow, user, ip, previous_cookie)
                    await uow.commit()
                break
        finally:
            if not settled:
                self._limiter.release(ip_key)
                self._accounts.release(account_key)
        self._limiter.success(ip_key)
        self._accounts.success(account_key)
        return principal, cookie

    async def change_password(self, principal: Principal, current: str, new: str, ip: str | None) -> None:
        """Replace the admin's password (browser session only; the route enforces that).

        The new password follows the setup rules. Wrong current passwords count against the
        same limits as sign-in. On success every other session of the user is ended; API
        tokens stay valid (docs/threat-model.md). Hashing runs in the auth pool.
        """
        self._check_password(new)
        ip_key, account_key = f"password:{ip}", f"password-account:{principal.user_id}"
        self._limiter.reserve(ip_key)
        try:
            self._accounts.reserve(account_key)
        except RateLimited:
            self._limiter.release(ip_key)
            raise
        settled = False
        try:
            async with self._store.unit_of_work() as uow:
                user = await uow.users.get(principal.user_id)
            while True:  # as in login
                if user is None:  # pragma: no cover  # sessions cascade with their user
                    raise InvalidCredentials("wrong password")
                if not await self._verify(user.password_hash, current):
                    settled = True
                    started = [
                        scope
                        for scope, limiter, key in (
                            ("address", self._limiter, ip_key),
                            ("account", self._accounts, account_key),
                        )
                        if limiter.failure(key)
                    ]
                    async with self._store.unit_of_work() as uow:
                        await self._audit(uow, "auth.password_change_failed", user.id, ip)
                        for scope in started:
                            await self._audit(uow, "auth.rate_limited", user.id, ip, {"scope": scope})
                        await uow.commit()
                    raise InvalidCredentials("the current password is wrong")
                new_hash = await self._hash(new)
                async with self._store.unit_of_work() as uow:
                    stored = await uow.users.get(user.id, for_update=True)
                    if stored is None or stored.password_hash != user.password_hash:
                        user = stored
                        continue
                    await uow.users.update(user.model_copy(update={"password_hash": new_hash}))
                    ended = await uow.sessions.delete_for_user_except(user.id, principal.credential_id)
                    await self._audit(
                        uow, "auth.password_changed", user.id, ip, {"sessions_ended": len(ended)}
                    )
                    await uow.commit()
                break
        finally:
            if not settled:
                self._limiter.release(ip_key)
                self._accounts.release(account_key)
        self._limiter.success(ip_key)
        self._accounts.success(account_key)
        for session_id in ended:
            self._announce_end(session_id)
        _log.info("password changed for user %s; %d other session(s) ended", user.id, len(ended))

    async def _in_pool[T](self, fn: Callable[..., T], *args: object) -> T:
        async with self._hash_slots:
            return await asyncio.get_running_loop().run_in_executor(self._executor, fn, *args)

    async def _dummy(self) -> str:
        """Hash compared against for unknown users; made on first use, in the pool."""
        if self._dummy_hash is None:
            self._dummy_hash = await self._hash(secrets.token_urlsafe(16))
        return self._dummy_hash

    async def _verify(self, password_hash: str, password: str) -> bool:
        return await self._in_pool(self._verify_sync, password_hash, password)

    def _verify_sync(self, password_hash: str, password: str) -> bool:
        try:
            return self._hasher.verify(password_hash, password)
        except VerificationError, InvalidHashError:
            return False

    async def _hash(self, password: str) -> str:
        return await self._in_pool(self._hasher.hash, password)

    async def _new_session(
        self, uow: UnitOfWork, user: User, ip: str | None, previous_cookie: str | None
    ) -> tuple[Principal, str]:
        """A fresh session id on every sign-in; the session the browser had before is ended."""
        if previous_cookie:
            await uow.sessions.delete(sha256(previous_cookie))
            self._announce_end(sha256(previous_cookie))
        cookie = secrets.token_urlsafe(32)
        now = self._clock.now()
        session = Session(
            id=sha256(cookie),
            user_id=user.id,
            created_at=now,
            expires_at=now + SESSION_TTL,
            last_seen_at=now,
            ip=ip,
        )
        await uow.sessions.add(session)
        return Principal(user.id, user.username, "session", session.id), cookie

    async def logout(self, principal: Principal, ip: str | None) -> None:
        async with self._store.unit_of_work() as uow:
            if principal.via == "session":
                await uow.sessions.delete(principal.credential_id)
            await self._audit(uow, "auth.logout", principal.user_id, ip)
            await uow.commit()
        if principal.via == "session":
            self._announce_end(principal.credential_id)

    async def authenticate_session(self, cookie: str) -> Principal | None:
        now = self._clock.now()
        async with self._store.unit_of_work() as uow:
            session = await uow.sessions.get(sha256(cookie))
            if session is None:
                return None
            if session.expires_at <= now:
                await uow.sessions.delete(session.id)
                await uow.commit()
                self._announce_end(session.id)
                return None
            user = await uow.users.get(session.user_id)
            if user is None:  # pragma: no cover  # sessions cascade with their user
                return None
            if now - session.last_seen_at >= SESSION_TOUCH_EVERY:
                try:
                    await uow.sessions.update(session.model_copy(update={"last_seen_at": now}))
                except NotFound:  # ended (logout, expiry cleanup) since we read it
                    return None
                await uow.commit()
        return Principal(user.id, user.username, "session", session.id)

    async def authenticate_bearer(self, token: str) -> Principal | None:
        if not token.startswith(TOKEN_PREFIX):
            return None
        now = self._clock.now()
        async with self._store.unit_of_work() as uow:
            record = await uow.tokens.get_by_hash(sha256(token))
            if record is None or (record.expires_at is not None and record.expires_at <= now):
                return None
            user = await uow.users.get(record.user_id)
            if user is None:  # pragma: no cover  # tokens cascade with their user
                return None
            if record.last_used_at is None or now - record.last_used_at >= TOKEN_TOUCH_EVERY:
                await uow.tokens.update(record.model_copy(update={"last_used_at": now}))
                await uow.commit()
        return Principal(user.id, user.username, "token", record.id, record.scope)

    async def still_valid(self, principal: Principal) -> bool:
        """Whether the session or token behind `principal` still exists and has not expired
        (long-lived connections re-check this; nothing is touched or written)."""
        now = self._clock.now()
        async with self._store.unit_of_work() as uow:
            if principal.via == "session":
                session = await uow.sessions.get(principal.credential_id)
                return session is not None and session.expires_at > now
            record = await uow.tokens.get(principal.credential_id)
            return record is not None and (record.expires_at is None or record.expires_at > now)

    # -- API tokens --------------------------------------------------------------------

    async def create_token(
        self,
        principal: Principal,
        name: str,
        expires_in_days: int | None,
        ip: str | None,
        scope: Literal["read", "write"] = "write",
    ) -> tuple[ApiToken, str]:
        """Returns the record and the token itself, which is never shown again."""
        secret = TOKEN_PREFIX + secrets.token_urlsafe(32)
        now = self._clock.now()
        record = ApiToken(
            id=new_id(),
            user_id=principal.user_id,
            name=name,
            token_hash=sha256(secret),
            prefix=secret[: len(TOKEN_PREFIX) + 6],
            created_at=now,
            expires_at=None if expires_in_days is None else now + timedelta(days=expires_in_days),
            scope=scope,
        )
        async with self._store.unit_of_work() as uow:
            await uow.tokens.add(record)
            await self._audit(
                uow,
                "token.create",
                principal.user_id,
                ip,
                {"token_id": record.id, "name": name, "scope": scope},
            )
            await uow.commit()
        return record, secret

    async def list_tokens(self, principal: Principal) -> list[ApiToken]:
        async with self._store.unit_of_work() as uow:
            return await uow.tokens.list_for_user(principal.user_id)

    async def get_token(self, principal: Principal, token_id: str) -> ApiToken:
        async with self._store.unit_of_work() as uow:
            return await self._own_token(uow, principal, token_id)

    async def rename_token(self, principal: Principal, token_id: str, name: str, ip: str | None) -> ApiToken:
        async with self._store.unit_of_work() as uow:
            record = (await self._own_token(uow, principal, token_id)).model_copy(update={"name": name})
            await uow.tokens.update(record)
            await self._audit(
                uow, "token.update", principal.user_id, ip, {"token_id": token_id, "name": name}
            )
            await uow.commit()
        return record

    async def delete_token(self, principal: Principal, token_id: str, ip: str | None) -> None:
        async with self._store.unit_of_work() as uow:
            await self._own_token(uow, principal, token_id)
            await uow.tokens.delete(token_id)
            await self._audit(uow, "token.delete", principal.user_id, ip, {"token_id": token_id})
            await uow.commit()
        self._announce_end(token_id)

    @staticmethod
    async def _own_token(uow: UnitOfWork, principal: Principal, token_id: str) -> ApiToken:
        record = await uow.tokens.get(token_id)
        if record is None or record.user_id != principal.user_id:
            raise NotFound(f"token {token_id}")
        return record

    # -- audit -------------------------------------------------------------------------

    async def _audit(
        self,
        uow: UnitOfWork,
        action: str,
        user_id: str | None,
        ip: str | None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        entry = AuditEntry(
            id=new_id(),
            at=self._clock.now(),
            action=action,
            actor_user_id=user_id,
            ip=ip,
            detail=detail or {},
        )
        await uow.audit.add(entry)
