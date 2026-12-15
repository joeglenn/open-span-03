"""What an outbox row's `delivered` means (docs/alerts.md, 'The outbox').

Exact logic over scripted senders and `httpx.MockTransport`, so synthetic payloads are fine here:
- a row becomes `delivered` only after the sender saw a 2xx for THAT delivery;
- a crash between the receiver's answer and the stored result retries the row after the lease,
  with the same delivery id (at least once, never lost);
- an open circuit breaker postpones rows and drops none;
- a dead-letter requeue cannot put a delivered row back.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from openspan03.adapters.notify.webhooks import DELIVERY_HEADER, HttpWebhookSender
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.sources.url_policy import UrlPolicy
from openspan03.clock import FakeClock
from openspan03.domain.models import OutboxItem, OutboxStatus, Webhook
from openspan03.errors import Conflict
from openspan03.ports.notify import DeliveryResult
from openspan03.services.alerts import DispatcherConfig, WebhookDispatcher

T0 = datetime(2026, 1, 1, tzinfo=UTC)
LOCAL = UrlPolicy(schemes=frozenset({"http", "https"}), block_internal=False)
CFG = DispatcherConfig(max_attempts=3, breaker_failures=2, breaker_reset_s=30, lease_s=60, concurrency=1)


@dataclass
class Sender:
    results: list[DeliveryResult] = field(default_factory=list)
    calls: list[str] = field(default_factory=list)  # delivery ids, in order

    async def send(
        self, url: str, body: bytes, headers: Mapping[str, str], *, timeout_s: float
    ) -> DeliveryResult:
        self.calls.append(headers[DELIVERY_HEADER])
        return self.results.pop(0) if self.results else DeliveryResult(True, status=200)


async def seed(store: InMemoryStore, n: int = 1) -> list[str]:
    ids = [f"o{i}" for i in range(n)]
    async with store.unit_of_work() as uow:
        await uow.webhooks.add(
            Webhook(id="w0", name="hook", url="https://hooks.example/0", secret="whsec-test", created_at=T0)
        )
        for i, item_id in enumerate(ids):
            at = T0 + timedelta(milliseconds=i)
            await uow.outbox.enqueue(
                OutboxItem(
                    id=item_id,
                    webhook_id="w0",
                    payload={"type": "alert", "alert_id": f"a{i}"},
                    next_attempt_at=at,
                    created_at=at,
                )
            )
        await uow.commit()
    return ids


async def row(store: InMemoryStore, item_id: str) -> OutboxItem:
    async with store.unit_of_work() as uow:
        item = await uow.outbox.get(item_id)
    assert item is not None
    return item


# --- delivered only on a 2xx ------------------------------------------------------------------


def transport_answering(status: int) -> httpx.MockTransport:
    return httpx.MockTransport(lambda request: httpx.Response(status, content=b"x" * 100))


@pytest.mark.parametrize(
    ("status", "ok"),
    [(200, True), (201, True), (204, True), (299, True)]
    + [(s, False) for s in (100, 301, 302, 307, 400, 401, 404, 408, 410, 429, 500, 502, 503)],
)
async def test_the_sender_says_ok_only_for_a_2xx(status: int, ok: bool) -> None:
    sender = HttpWebhookSender(LOCAL, client=httpx.AsyncClient(transport=transport_answering(status)))
    result = await sender.send("http://203.0.113.5/hook", b"{}", {}, timeout_s=1)
    assert result.ok is ok
    assert result.status == status or not ok


async def test_the_sender_never_says_ok_when_the_request_fails() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    def cut_off(request: httpx.Request) -> httpx.Response:
        class Stream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b"half"
                raise httpx.ReadError("reset")

        return httpx.Response(200, stream=Stream())

    for handler in (refuse, cut_off):
        sender = HttpWebhookSender(LOCAL, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        result = await sender.send("http://203.0.113.5/hook", b"{}", {}, timeout_s=1)
        assert not result.ok  # a reset while the answer is read is a failed attempt: it is retried


@pytest.mark.parametrize(
    "result",
    [
        DeliveryResult(False, status=500, error="HTTP 500"),
        DeliveryResult(False, status=429, error="HTTP 429", retry_after_s=5),
        DeliveryResult(False, status=410, error="HTTP 410", permanent=True),
        DeliveryResult(False, error="timed out after 10 s"),
        DeliveryResult(False, error="URL not allowed: blocked", permanent=True),
    ],
)
async def test_a_row_is_never_delivered_after_a_result_that_is_not_ok(result: DeliveryResult) -> None:
    store, clock = InMemoryStore(), FakeClock(T0)
    [item_id] = await seed(store)
    await WebhookDispatcher(store, Sender([result]), clock, CFG).run_once()
    item = await row(store, item_id)
    assert item.status is not OutboxStatus.DELIVERED
    assert item.delivered_at is None


async def test_a_sender_that_raises_does_not_deliver_the_row() -> None:
    class Broken:
        async def send(self, *args: object, **kwargs: object) -> DeliveryResult:
            raise RuntimeError("bug")

    store, clock = InMemoryStore(), FakeClock(T0)
    [item_id] = await seed(store)
    await WebhookDispatcher(store, Broken(), clock, CFG).run_once()
    item = await row(store, item_id)
    assert (item.status, item.delivered_at) == (OutboxStatus.PENDING, None)


async def test_every_attempt_is_logged_with_the_delivery_id_and_the_result(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store, clock = InMemoryStore(), FakeClock(T0)
    [item_id] = await seed(store)
    sender = Sender([DeliveryResult(False, status=503, error="HTTP 503"), DeliveryResult(True, status=200)])
    d = WebhookDispatcher(store, sender, clock, CFG)
    with caplog.at_level(logging.DEBUG, logger="openspan03.services.alerts"):
        await d.run_once()
        clock.advance(3600)
        await d.run_once()
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("webhook delivery")]
    assert len(lines) == 2
    assert all(item_id in line and "alert a0" in line for line in lines)
    assert "attempt 1" in lines[0]
    assert "failed (HTTP 503)" in lines[0]
    assert "attempt 2" in lines[1]
    assert "ok status 200" in lines[1]


# --- at least once ------------------------------------------------------------------------------


async def test_a_crash_between_the_answer_and_the_stored_result_retries_after_the_lease() -> None:
    store, clock = InMemoryStore(), FakeClock(T0)
    [item_id] = await seed(store)
    sender = Sender()
    d = WebhookDispatcher(store, sender, clock, CFG)
    real = store.unit_of_work
    calls = 0

    def dies_on_the_second_unit_of_work():
        nonlocal calls
        calls += 1
        if calls == 2:  # the first one is the claim, the second would store the result
            raise ConnectionResetError("the process died here")
        return real()

    store.unit_of_work = dies_on_the_second_unit_of_work  # type: ignore[method-assign]
    with pytest.raises(ConnectionResetError):
        await d.run_once()
    store.unit_of_work = real  # type: ignore[method-assign]
    assert sender.calls == [item_id]  # the receiver did get it
    item = await row(store, item_id)
    assert item.status is OutboxStatus.PENDING  # and the row does not claim otherwise
    assert await d.run_once() == 0  # leased: nothing happens before the lease runs out
    clock.advance(CFG.lease_s + 1)
    assert await d.run_once() == 1
    assert sender.calls == [item_id, item_id]  # same delivery id: the receiver can drop the repeat
    assert (await row(store, item_id)).status is OutboxStatus.DELIVERED


# --- the breaker ----------------------------------------------------------------------------------


async def test_an_open_breaker_postpones_rows_and_loses_none() -> None:
    store, clock = InMemoryStore(), FakeClock(T0)
    ids = await seed(store, 6)
    clock.advance(1)
    cfg = DispatcherConfig(
        max_attempts=8, breaker_failures=2, breaker_reset_s=30, lease_s=60, concurrency=1, backoff_base_s=10
    )
    sender = Sender([DeliveryResult(False, error="refused")] * 2)
    d = WebhookDispatcher(store, sender, clock, cfg)
    await d.run_once()
    assert len(sender.calls) == 2
    assert d.stats.deferred == 4
    rows = [await row(store, i) for i in ids]
    assert {r.status for r in rows} == {OutboxStatus.PENDING}  # nothing dropped, nothing marked
    assert [r.attempts for r in rows if r.last_error == "circuit open"] == [0] * 4
    for _ in range(40):  # the receiver is back: everything arrives
        clock.advance(40)
        await d.run_once()
    rows = [await row(store, i) for i in ids]
    assert {r.status for r in rows} == {OutboxStatus.DELIVERED}
    assert sorted(set(sender.calls)) == sorted(ids)


# --- dead letters -----------------------------------------------------------------------------------


async def test_a_requeue_cannot_put_a_delivered_row_back() -> None:
    store, clock = InMemoryStore(), FakeClock(T0)
    done, dead = await seed(store, 2)
    sender = Sender([DeliveryResult(True, status=200), DeliveryResult(False, status=410, permanent=True)])
    d = WebhookDispatcher(store, sender, clock, CFG)
    clock.advance(1)
    await d.run_once()
    assert (await row(store, done)).status is OutboxStatus.DELIVERED
    assert (await row(store, dead)).status is OutboxStatus.FAILED
    async with store.unit_of_work() as uow:
        with pytest.raises(Conflict):
            await uow.outbox.requeue(done, clock.now())
        assert await uow.outbox.requeue_failed("w0", clock.now()) == 1  # only the dead letter
        await uow.commit()
    assert (await row(store, done)).status is OutboxStatus.DELIVERED
    await d.run_once()
    assert sender.calls == [done, dead, dead]  # the delivered row was sent once, the dead letter again
