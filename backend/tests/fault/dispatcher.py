"""A second webhook dispatcher against the stack's database (the runner stands in for a second
app process): the app's own `WebhookDispatcher` with the real HTTP sender, reading the same
outbox. Two dispatchers must never both deliver one item (FOR UPDATE SKIP LOCKED claims)."""

from __future__ import annotations

import asyncio
import threading

from openspan03.adapters.notify.webhooks import HttpWebhookSender
from openspan03.adapters.persistence.crypto import SecretBox
from openspan03.adapters.persistence.db import make_engine
from openspan03.adapters.persistence.repositories import SqlStore
from openspan03.adapters.sources.url_policy import UrlPolicy
from openspan03.clock import SystemClock
from openspan03.services.alerts import DispatcherConfig, WebhookDispatcher
from tests.fault.support import Docker, tmp_dir


class SecondDispatcher:
    def __init__(self, docker: Docker) -> None:
        _, key = docker.exec("api", ["cat", "/data/secret.key"])
        self._key = key.strip().encode()
        self._password = (tmp_dir() / "secrets" / "db_password").read_text(encoding="utf-8").strip()
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run, name="fault-second-dispatcher", daemon=True)
        self._ready = threading.Event()
        self.dispatcher: WebhookDispatcher | None = None
        self._store: SqlStore | None = None

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_until_complete(self._start())
        self._ready.set()
        self._loop.run_forever()

    async def _start(self) -> None:
        engine = make_engine("postgresql+asyncpg://openspan03@db:5432/openspan03", password=self._password)
        self._store = SqlStore(engine, SecretBox(self._key))
        self.dispatcher = WebhookDispatcher(
            self._store, HttpWebhookSender(UrlPolicy.for_webhooks()), SystemClock(), DispatcherConfig()
        )
        self.dispatcher.start()

    def start(self) -> None:
        self._thread.start()
        assert self._ready.wait(60)

    def stats(self) -> tuple[int, int, int]:
        d = self.dispatcher
        assert d is not None
        return d.stats.delivered, d.stats.retried, d.stats.dead

    def stop(self) -> None:
        async def close() -> None:
            if self.dispatcher is not None:
                await self.dispatcher.stop()
            if self._store is not None:
                await self._store.close()

        asyncio.run_coroutine_threadsafe(close(), self._loop).result(30)
        self._loop.call_soon_threadsafe(self._loop.stop)
