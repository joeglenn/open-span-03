"""Dead-letter requeue on PostgreSQL: only `failed` rows go back, a `delivered` row never does.

Exact logic over database rows (synthetic payloads).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from openspan03.adapters.persistence.repositories import SqlStore
from openspan03.domain.models import OutboxItem, OutboxStatus, Webhook
from openspan03.errors import Conflict


async def test_requeue_moves_only_failed_rows(sql_store: SqlStore) -> None:
    past = datetime.now(UTC) - timedelta(minutes=5)
    now = datetime.now(UTC)
    states = {"done": OutboxStatus.DELIVERED, "dead": OutboxStatus.FAILED, "wait": OutboxStatus.PENDING}
    async with sql_store.unit_of_work() as uow:
        await uow.webhooks.add(
            Webhook(id="w1", name="ops", url="https://hooks.example/x", secret="s", created_at=past)
        )
        for name, status in states.items():
            await uow.outbox.enqueue(
                OutboxItem(
                    id=name,
                    webhook_id="w1",
                    payload={"alert_id": name},
                    status=status,
                    attempts=3,
                    next_attempt_at=past,
                    created_at=past,
                    delivered_at=past if status is OutboxStatus.DELIVERED else None,
                )
            )
        await uow.commit()
    async with sql_store.unit_of_work() as uow:
        with pytest.raises(Conflict):
            await uow.outbox.requeue("done", now)
        with pytest.raises(Conflict):
            await uow.outbox.requeue("wait", now)
        assert await uow.outbox.requeue_failed("w1", now) == 1
        await uow.commit()
    async with sql_store.unit_of_work() as uow:
        rows = {r.id: r for r in await uow.outbox.list_deliveries(webhook_id="w1", limit=10)}
    assert rows["done"].status is OutboxStatus.DELIVERED
    assert rows["done"].attempts == 3
    assert rows["done"].delivered_at == past
    assert (rows["dead"].status, rows["dead"].attempts) == (OutboxStatus.PENDING, 0)
    assert (rows["wait"].status, rows["wait"].attempts) == (OutboxStatus.PENDING, 3)
