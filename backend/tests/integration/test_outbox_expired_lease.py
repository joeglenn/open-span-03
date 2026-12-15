"""A dispatcher whose lease expired must not overwrite the result of the one that took over
(PostgreSQL). Dispatcher A claims an item and is slow; its lease runs out; dispatcher B claims
the same item and settles it; A then finishes and tries to save its own result."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime

import pytest

from openspan03.adapters.persistence.repositories import SqlStore
from openspan03.clock import FakeClock
from openspan03.domain.models import OutboxItem, OutboxStatus, Webhook
from openspan03.ports.notify import DeliveryResult
from openspan03.services.alerts import DispatcherConfig, WebhookDispatcher

T0 = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
CONFIG = DispatcherConfig(lease_s=60, max_attempts=8, concurrency=1)


class Sender:
    """Answers with `result`; with `hold` set it waits for `release` first."""

    def __init__(self, result: DeliveryResult, *, hold: bool = False) -> None:
        self.result = result
        self.hold = hold
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def send(
        self, url: str, body: bytes, headers: Mapping[str, str], *, timeout_s: float
    ) -> DeliveryResult:
        self.started.set()
        if self.hold:
            await self.release.wait()
        return self.result


async def _item(store: SqlStore) -> None:
    async with store.unit_of_work() as uow:
        await uow.webhooks.add(
            Webhook(id="w1", name="ops", url="https://hooks.example/x", secret="s", created_at=T0)
        )
        await uow.outbox.enqueue(
            OutboxItem(id="o1", webhook_id="w1", payload={"type": "alert"}, next_attempt_at=T0, created_at=T0)
        )
        await uow.commit()


async def _stored(store: SqlStore) -> OutboxItem:
    async with store.unit_of_work() as uow:
        item = await uow.outbox.get("o1")
    assert item is not None
    return item


@pytest.mark.parametrize(
    ("first", "second", "final"),
    [
        pytest.param(
            DeliveryResult(True, status=200),
            DeliveryResult(False, error="timeout"),
            OutboxStatus.DELIVERED,
            id="delivered-then-late-failure",
        ),
        pytest.param(
            DeliveryResult(True, status=200),
            DeliveryResult(False, error="gone", permanent=True),
            OutboxStatus.DELIVERED,
            id="delivered-then-late-permanent-failure",
        ),
        pytest.param(
            DeliveryResult(False, error="gone", permanent=True),
            DeliveryResult(True, status=200),
            OutboxStatus.FAILED,
            id="failed-then-late-success",
        ),
    ],
)
async def test_a_dispatcher_with_an_expired_lease_does_not_overwrite_the_takeover(
    sql_store: SqlStore, first: DeliveryResult, second: DeliveryResult, final: OutboxStatus
) -> None:
    await _item(sql_store)
    clock = FakeClock(T0)
    slow = Sender(second, hold=True)  # A: claimed first, answers last
    taker = Sender(first)  # B: takes over after A's lease ran out
    a = WebhookDispatcher(sql_store, slow, clock, CONFIG)
    b = WebhookDispatcher(sql_store, taker, clock, CONFIG)
    run_a = asyncio.create_task(a.run_once())
    await asyncio.wait_for(slow.started.wait(), 5)
    clock.advance(61)  # A's lease is over
    assert await b.run_once() == 1  # B claims the same item and settles it
    settled = await _stored(sql_store)
    assert settled.status is final
    slow.release.set()  # A finishes with its own, older result
    await asyncio.wait_for(run_a, 5)
    after = await _stored(sql_store)
    assert after.status is final
    assert after.attempts == settled.attempts == 1
    assert after.delivered_at == settled.delivered_at
    assert after.last_error == settled.last_error
    assert (a.stats.delivered, a.stats.dead, a.stats.retried) == (0, 0, 0)  # A's result was not saved


async def test_a_requeue_while_a_dispatcher_holds_the_item_wins(sql_store: SqlStore) -> None:
    """The owner's "retry now" on a failed delivery is not undone by a slow dispatcher's old result."""
    await _item(sql_store)
    clock = FakeClock(T0)
    failing = Sender(DeliveryResult(False, error="gone", permanent=True))
    slow = Sender(DeliveryResult(False, error="timeout"), hold=True)
    a = WebhookDispatcher(sql_store, slow, clock, CONFIG)
    b = WebhookDispatcher(sql_store, failing, clock, CONFIG)
    run_a = asyncio.create_task(a.run_once())
    await asyncio.wait_for(slow.started.wait(), 5)
    clock.advance(61)
    await b.run_once()  # B fails it for good
    async with sql_store.unit_of_work() as uow:
        await uow.outbox.requeue("o1", clock.now())  # the owner retries it
        await uow.commit()
    slow.release.set()
    await asyncio.wait_for(run_a, 5)
    after = await _stored(sql_store)
    assert (after.status, after.attempts) == (OutboxStatus.PENDING, 0)
