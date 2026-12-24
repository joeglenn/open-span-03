"""Alerts and webhooks against PostgreSQL and a real local HTTP receiver.

The receiver checks the HMAC signature with the receiver-side `verify()`, answers 500
on request, and records delivery ids. Ask states here are synthetic events: the alert
rules are exact logic over states, so no footage is involved.
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.adapters.notify.webhooks import (
    DELIVERY_HEADER,
    SIGNATURE_HEADER,
    HttpWebhookSender,
    verify,
)
from openspan03.adapters.persistence.repositories import SqlStore
from openspan03.adapters.sources.url_policy import UrlPolicy
from openspan03.clock import SystemClock
from openspan03.domain.asks import Alert, AskOption, AskSpec
from openspan03.domain.models import (
    Ask,
    Event,
    EventKind,
    OutboxStatus,
    Run,
    RunMode,
    Stream,
    StreamKind,
    Webhook,
)
from openspan03.services.alerts import AlertService, DispatcherConfig, WebhookDispatcher
from openspan03.services.stream_runtime import (
    EVENTS_TOPIC,
    STATUS_TOPIC,
    Lifecycle,
    RunEvent,
    StreamStatus,
)

T0 = datetime(2026, 1, 1, tzinfo=UTC)
SECRET = "whsec-integration-secret"


@dataclass
class Receiver:
    url: str = ""
    fail_next: int = 0
    received: list[dict[str, object]] = field(default_factory=list)
    verified: list[bool] = field(default_factory=list)
    statuses: list[int] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)


@pytest.fixture
def receiver() -> Iterator[Receiver]:
    rec = Receiver()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            with rec.lock:
                ok = verify(SECRET, self.headers[SIGNATURE_HEADER], body)
                rec.verified.append(ok)
                status = 500 if rec.fail_next > 0 else (200 if ok else 401)
                rec.fail_next = max(0, rec.fail_next - 1)
                rec.statuses.append(status)
                if status == 200:
                    rec.received.append({"delivery": self.headers[DELIVERY_HEADER], **json.loads(body)})
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, name="test-receiver", daemon=True)
    thread.start()
    rec.url = f"http://127.0.0.1:{server.server_address[1]}/hook"
    yield rec
    server.shutdown()
    server.server_close()


SPEC = AskSpec(
    kind="bool",
    probe="Is a person at the door?",
    options=[AskOption(label="A", key="yes"), AskOption(label="B", key="no")],
    alert=Alert(on="yes", min_duration_s=0, cooldown_s=30),
)


async def seed(store: SqlStore, url: str) -> None:
    async with store.unit_of_work() as uow:
        await uow.streams.add(
            Stream(id="s1", name="Door", kind=StreamKind.RTSP, uri="rtsp://c/x", created_at=T0)
        )
        await uow.asks.add(
            Ask(id="a1", stream_id="s1", question="Is a person at the door?", spec=SPEC, created_at=T0)
        )
        await uow.runs.add(Run(id="r1", stream_id="s1", mode=RunMode.LIVE, started_at=T0))
        await uow.webhooks.add(Webhook(id="w1", name="door", url=url, secret=SECRET, created_at=T0))
        await uow.commit()


def change(to: str, t_ms: int) -> RunEvent:
    return RunEvent(
        "s1",
        Event(
            id=f"e{t_ms}", run_id="r1", ask_id="a1", kind=EventKind.STATE_CHANGE, to_state=to, start_ms=t_ms
        ),
    )


CFG = DispatcherConfig(poll_s=0.1, backoff_base_s=0.2, backoff_max_s=0.5, max_attempts=5, lease_s=1.0)
LOCAL = UrlPolicy(schemes=frozenset({"http", "https"}), block_internal=False)


async def until(predicate, timeout: float = 10) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.05)


async def test_flapping_alert_is_signed_retried_after_500_and_delivered_once(
    sql_store: SqlStore, receiver: Receiver
) -> None:
    await seed(sql_store, receiver.url)
    clock = SystemClock()
    sender = HttpWebhookSender(LOCAL)
    dispatcher = WebhookDispatcher(sql_store, sender, clock, CFG)
    service = AlertService(bus=InMemoryEventBus(), store=sql_store, clock=clock, dispatcher=dispatcher)
    receiver.fail_next = 2  # the receiver is broken for the first two tries
    dispatcher.start()
    try:
        for i in range(10):  # flapping for 20 s of media time
            await service.handle(change("yes", i * 2000))
            await service.handle(change("no", i * 2000 + 1000))
        await until(lambda: len(receiver.received) == 1)
        await asyncio.sleep(0.5)  # nothing else arrives
    finally:
        await dispatcher.stop()
        await sender.aclose()
    assert receiver.statuses == [500, 500, 200]
    assert all(receiver.verified)
    body = receiver.received[0]
    assert body["type"] == "alert"
    assert body["state"] == "yes"
    async with sql_store.unit_of_work() as uow:
        alerts = [e for e in await uow.events.list_for_run("r1") if e.kind is EventKind.ALERT]
        item = await uow.outbox.get(str(body["delivery"]))
    assert len(alerts) == 1
    assert item is not None
    assert (item.status, item.attempts) == (OutboxStatus.DELIVERED, 3)


async def test_outbox_survives_a_restart(sql_store: SqlStore, receiver: Receiver) -> None:
    await seed(sql_store, receiver.url)
    clock = SystemClock()
    # First process: the alert is stored and queued, then the app dies before delivery.
    service = AlertService(bus=InMemoryEventBus(), store=sql_store, clock=clock)
    assert await service.handle(change("yes", 0)) is not None
    async with sql_store.unit_of_work() as uow:
        pending = await uow.outbox.due(datetime.now(UTC) + timedelta(seconds=1))
    assert len(pending) == 1
    # A claimed-but-not-finished item (crash mid-delivery) comes back after its lease.
    async with sql_store.unit_of_work() as uow:
        later = datetime.now(UTC) + timedelta(seconds=1)
        await uow.outbox.update(pending[0].model_copy(update={"next_attempt_at": later}))
        await uow.commit()
    # Second process: a new dispatcher over the same database delivers it.
    sender = HttpWebhookSender(LOCAL)
    dispatcher = WebhookDispatcher(sql_store, sender, clock, CFG)
    dispatcher.start()
    try:
        await until(lambda: len(receiver.received) == 1)
    finally:
        await dispatcher.stop()
        await sender.aclose()
    assert receiver.received[0]["delivery"] == pending[0].id
    assert all(receiver.verified)


async def test_send_test_and_blocked_targets(
    sql_store: SqlStore, engine: AsyncEngine, receiver: Receiver
) -> None:
    await seed(sql_store, receiver.url)
    clock = SystemClock()
    sender = HttpWebhookSender(LOCAL)
    strict = HttpWebhookSender(UrlPolicy.for_webhooks())  # loopback is blocked for webhooks by default
    try:
        async with sql_store.unit_of_work() as uow:
            hook = await uow.webhooks.get("w1")
        assert hook is not None
        assert hook.secret == SECRET  # decrypted on read, encrypted at rest
        ok = await WebhookDispatcher(sql_store, sender, clock, CFG).send_test(hook)
        assert (ok.ok, ok.status) == (True, 200)
        assert receiver.received[-1]["type"] == "test"
        blocked = await WebhookDispatcher(sql_store, strict, clock, CFG).send_test(hook)
        assert not blocked.ok
        assert blocked.permanent
        assert blocked.error is not None
        assert "URL not allowed" in blocked.error
        receiver.fail_next = 1
        failed = await WebhookDispatcher(sql_store, sender, clock, CFG).send_test(hook)
        assert (failed.ok, failed.status, failed.permanent) == (False, 500, False)
        refused = await sender.send("http://127.0.0.1:9/x", b"{}", {}, timeout_s=2)
        assert not refused.ok
        assert refused.status is None
    finally:
        await sender.aclose()
        await strict.aclose()
    async with engine.connect() as conn:
        stored = (await conn.execute(text("SELECT secret_encrypted FROM webhooks"))).scalar_one()
    assert SECRET not in stored


async def test_a_restart_picks_the_incident_up_from_a_long_history(
    sql_store: SqlStore, engine: AsyncEngine
) -> None:
    """200 000 stored changes: quiet pairs (each its own incident), then one that flaps and is on."""
    await seed(sql_store, "https://hooks.example/1")
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO events (id, run_id, ask_id, kind, to_state, start_ms, acknowledged) "
                "SELECT 'h' || i, 'r1', 'a1', 'state_change', CASE WHEN i % 2 = 0 THEN 'yes' ELSE 'no' END, "
                "i * 100000::bigint, false FROM generate_series(0, 199999) AS i"
            )
        )
    start = 200_000 * 100_000
    for i, state in enumerate(("yes", "no", "yes")):
        async with sql_store.unit_of_work() as uow:
            await uow.events.put(change(state, start + i * 1000).event)
            await uow.commit()

    async def restart() -> AlertService:
        bus = InMemoryEventBus()
        service = AlertService(bus=bus, store=sql_store, clock=SystemClock())
        await service.start()
        stats = {"last_t_media_ms": start + 5000}
        bus.publish(
            STATUS_TOPIC,
            StreamStatus("s1", "r1", RunMode.LIVE, Lifecycle.STARTING, None, stats, 0, 0, 0, None),
        )
        await until(lambda: ("r1", "a1") in service._trackers)
        await asyncio.sleep(0.2)
        await service.stop()
        return service

    first, second = await restart(), await restart()
    assert (first.fired, second.fired) == (1, 0)
    assert second._trackers[("r1", "a1")].incident_start_ms == start
    async with sql_store.unit_of_work() as uow:
        alerts = [e for e in await uow.events.list_for_run("r1", start_ms=start) if e.kind is EventKind.ALERT]
    assert [a.start_ms for a in alerts] == [start]


async def test_alerts_go_on_while_an_ask_is_deleted(sql_store: SqlStore) -> None:
    """The delete's transaction holds the ask's row: an alert of it would wait for the commit."""
    await seed(sql_store, "https://hooks.example/1")
    async with sql_store.unit_of_work() as uow:
        going = await uow.asks.get("a1")
        assert going is not None
        staying = going.model_copy(update={"id": "a2", "position": 1})
        await uow.asks.add(staying)
        await uow.commit()
    bus = InMemoryEventBus()
    service = AlertService(bus=bus, store=sql_store, clock=SystemClock())
    await service.start()
    first = change("yes", 1000)
    second = RunEvent("s1", first.event.model_copy(update={"id": "e2", "ask_id": "a2"}))
    try:
        async with sql_store.unit_of_work() as uow:
            service.follow_asks("r1", [staying])  # what the route says before it deletes
            await uow.asks.delete("a1")
            bus.publish(EVENTS_TOPIC, first)
            bus.publish(EVENTS_TOPIC, second)
            await until(lambda: service.fired == 1, timeout=3)
            await uow.commit()
        async with sql_store.unit_of_work() as uow:
            alerts = [e for e in await uow.events.list_for_run("r1") if e.kind is EventKind.ALERT]
        assert [a.ask_id for a in alerts] == ["a2"]
    finally:
        await service.stop()
