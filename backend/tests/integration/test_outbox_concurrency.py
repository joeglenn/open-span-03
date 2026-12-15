"""The webhook outbox with several dispatchers on PostgreSQL (task 5.5): no double delivery.

Two dispatchers, each with its own engine and connection pool (as two app processes
would have), drain one outbox at once. The claim is one `UPDATE ... WHERE id IN (SELECT
... FOR UPDATE SKIP LOCKED) RETURNING`: an item another transaction is claiming is
skipped. Payloads are synthetic: this is exact logic over database rows.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

from sqlalchemy.pool import NullPool

from openspan03.adapters.persistence.crypto import SecretBox
from openspan03.adapters.persistence.db import make_engine
from openspan03.adapters.persistence.repositories import SqlStore
from openspan03.clock import SystemClock
from openspan03.domain.models import OutboxItem, OutboxStatus, Webhook
from openspan03.ports.notify import DeliveryResult
from openspan03.services.alerts import DispatcherConfig, WebhookDispatcher
from tests.integration.conftest import KEY, database_url

ITEMS = 300


class CountingSender:
    """Counts each delivery id it is asked to send; a few ms per request widens any race."""

    def __init__(self, seen: Counter[str]) -> None:
        self.seen = seen

    async def send(
        self, url: str, body: bytes, headers: Mapping[str, str], *, timeout_s: float
    ) -> DeliveryResult:
        self.seen[headers["X-OpenSpan03-Delivery"]] += 1
        await asyncio.sleep(0.003)
        return DeliveryResult(True, status=200)


async def test_two_dispatchers_never_deliver_an_item_twice(sql_store: SqlStore) -> None:
    now = datetime.now(UTC) - timedelta(seconds=1)
    async with sql_store.unit_of_work() as uow:
        await uow.webhooks.add(
            Webhook(id="w1", name="ops", url="https://hooks.example/x", secret="s", created_at=now)
        )
        for i in range(ITEMS):
            await uow.outbox.enqueue(
                OutboxItem(id=f"o{i:04d}", webhook_id="w1", payload={"type": "alert", "n": i},
                           next_attempt_at=now, created_at=now)
            )  # fmt: skip
        await uow.commit()
    seen: Counter[str] = Counter()
    config = DispatcherConfig(batch=10, concurrency=4, lease_s=60)
    stores = [SqlStore(make_engine(database_url(), poolclass=NullPool), SecretBox(KEY)) for _ in range(2)]
    dispatchers = [WebhookDispatcher(s, CountingSender(seen), SystemClock(), config) for s in stores]
    claimed = [0, 0]

    async def drain(i: int) -> None:
        while (n := await dispatchers[i].run_once()) > 0:
            claimed[i] += n

    try:
        await asyncio.gather(drain(0), drain(1))
    finally:
        for s in stores:
            await s.close()
    duplicates = {k: v for k, v in seen.items() if v > 1}
    print(f"claimed {claimed}, delivered {len(seen)}, duplicates {len(duplicates)}")
    assert duplicates == {}
    assert len(seen) == ITEMS
    assert sum(claimed) == ITEMS
    assert min(claimed) > 0
    async with sql_store.unit_of_work() as uow:
        rows = await uow.outbox.list_deliveries(webhook_id="w1", limit=ITEMS + 1)
    assert {r.status for r in rows} == {OutboxStatus.DELIVERED}


async def test_claim_skips_rows_another_transaction_holds(sql_store: SqlStore) -> None:
    now = datetime.now(UTC) - timedelta(seconds=1)
    async with sql_store.unit_of_work() as uow:
        await uow.webhooks.add(
            Webhook(id="w1", name="ops", url="https://hooks.example/x", secret="s", created_at=now)
        )
        for i in range(4):
            await uow.outbox.enqueue(
                OutboxItem(id=f"o{i}", webhook_id="w1", payload={}, next_attempt_at=now, created_at=now)
            )
        await uow.commit()
    lease = now + timedelta(minutes=1)
    async with sql_store.unit_of_work() as first, sql_store.unit_of_work() as second:
        a = await first.outbox.claim(now + timedelta(seconds=1), lease_until=lease, limit=2)
        b = await second.outbox.claim(now + timedelta(seconds=1), lease_until=lease, limit=10)  # not blocked
        assert {i.id for i in a}.isdisjoint({i.id for i in b})
        assert len(a) + len(b) == 4
        await first.commit()
        await second.commit()
    async with sql_store.unit_of_work() as uow:
        assert await uow.outbox.claim(now + timedelta(seconds=1), lease_until=lease, limit=10) == []
