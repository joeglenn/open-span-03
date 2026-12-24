from __future__ import annotations

import asyncio
import json
import random
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta

import pytest

from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.adapters.notify.webhooks import (
    DELIVERY_HEADER,
    EVENT_HEADER,
    SIGNATURE_HEADER,
    sign,
    signature,
    verify,
)
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.clock import FakeClock
from openspan03.domain.asks import Alert, AskOption, AskSpec
from openspan03.domain.models import (
    Ask,
    Event,
    EventKind,
    OutboxItem,
    OutboxStatus,
    Run,
    RunMode,
    Stream,
    StreamKind,
    Webhook,
)
from openspan03.metrics import BreakerState
from openspan03.ports.notify import DeliveryResult
from openspan03.services.alerts import (
    ALERTS_TOPIC,
    AlertService,
    DispatcherConfig,
    IncidentTracker,
    WebhookDispatcher,
    _AskInfo,
)
from openspan03.services.stream_runtime import EVENTS_TOPIC, RunEvent, events_topic

T0 = datetime(2026, 1, 1, tzinfo=UTC)
SECRET = "whsec-test-0123456789"


# ---- incident rules -------------------------------------------------------------------------


def test_fires_once_per_incident_while_flapping() -> None:
    t = IncidentTracker(Alert(on="yes", min_duration_s=0, cooldown_s=60))
    assert t.observe("yes", 1000) == ("fire", 0)
    assert t.fired
    for i in range(10):  # flapping: off and on again within the cooldown
        assert t.observe("no", 2000 + i * 4000)[0] in ("cancel", "none")
        assert t.observe("yes", 4000 + i * 4000) == ("none", 0)
    assert t.observe("no", 50_000)[0] in ("cancel", "none")
    # Away for a full cooldown: the next "yes" is a new incident.
    assert t.observe("yes", 50_000 + 60_000) == ("fire", 0)
    assert t.incident_start_ms == 110_000


def test_min_duration_waits_and_cancels() -> None:
    t = IncidentTracker(Alert(on="yes", min_duration_s=5, cooldown_s=30))
    assert t.observe("yes", 0) == ("wait", 5000)
    assert t.observe("no", 2000) == ("cancel", 0)
    assert not t.due()  # the timer ran out while off: nothing
    # Back within the cooldown: the same incident, 4 s of it left to wait for.
    assert t.observe("yes", 3000) == ("wait", 2000)
    # A later change shows (in media time) that it lasted: fire.
    assert t.observe("no", 6000) == ("fire", 0)


def test_other_states_and_repeats() -> None:
    t = IncidentTracker(Alert(on="2", cooldown_s=10))
    assert t.observe("0", 0) == ("none", 0)
    assert t.observe("2", 100) == ("fire", 0)
    assert t.observe("2", 200) == ("none", 0)
    assert t.observe("1", 300) == ("cancel", 0)
    assert t.observe("0", 400) == ("none", 0)


# ---- fixtures ---------------------------------------------------------------------------------

SPEC = AskSpec(
    kind="bool",
    probe="Is the gate open?",
    options=[AskOption(label="A", key="yes"), AskOption(label="B", key="no")],
    alert=Alert(on="yes", min_duration_s=0, cooldown_s=60),
)


async def seeded(store: InMemoryStore, *, spec: AskSpec = SPEC, hooks: int = 1) -> None:
    async with store.unit_of_work() as uow:
        await uow.streams.add(
            Stream(id="s1", name="Gate", kind=StreamKind.RTSP, uri="rtsp://c/x", created_at=T0)
        )
        await uow.asks.add(
            Ask(id="a1", stream_id="s1", question="Is the gate open?", spec=spec, created_at=T0)
        )
        await uow.runs.add(Run(id="r1", stream_id="s1", mode=RunMode.LIVE, started_at=T0))
        for i in range(hooks):
            await uow.webhooks.add(
                Webhook(
                    id=f"w{i}",
                    name=f"hook{i}",
                    url=f"https://hooks.example/{i}",
                    secret=SECRET,
                    created_at=T0,
                )
            )
        await uow.commit()


def change(to: str, t_ms: int, frm: str | None = None, confirmed: bool | None = None) -> RunEvent:
    event = Event(
        id=f"e-{t_ms}",
        run_id="r1",
        ask_id="a1",
        kind=EventKind.STATE_CHANGE,
        from_state=frm,
        to_state=to,
        start_ms=t_ms,
        frame_id=f"f-{t_ms}",
        confirmed=confirmed,
    )
    return RunEvent(stream_id="s1", event=event)


async def outbox(store: InMemoryStore) -> list[OutboxItem]:
    async with store.unit_of_work() as uow:
        return await uow.outbox.due(T0 + timedelta(days=365), limit=1000)


# ---- alert service --------------------------------------------------------------------------


async def test_flapping_state_gives_one_alert_and_one_webhook_item() -> None:
    store, bus, clock = InMemoryStore(), InMemoryEventBus(), FakeClock(T0)
    await seeded(store, hooks=2)
    alerts = bus.subscribe(ALERTS_TOPIC)
    run_events = bus.subscribe(events_topic("r1"))
    service = AlertService(bus=bus, store=store, clock=clock)
    fired = []
    for i in range(20):
        a = await service.handle(change("yes", i * 2000, "no"))
        b = await service.handle(change("no", i * 2000 + 1000, "yes"))
        fired += [x for x in (a, b) if x is not None]
    assert len(fired) == 1
    assert service.fired == 1
    alert = fired[0]
    assert alert.kind is EventKind.ALERT
    assert (alert.start_ms, alert.to_state, alert.frame_id) == (0, "yes", "f-0")
    items = await outbox(store)
    assert len(items) == 2  # one per webhook
    assert {i.webhook_id for i in items} == {"w0", "w1"}
    payload = items[0].payload
    assert payload["type"] == "alert"
    assert payload["ask"] == {"id": "a1", "question": "Is the gate open?"}
    assert payload["stream"] == {"id": "s1", "name": "Gate"}
    async with store.unit_of_work() as uow:
        stored = await uow.events.get(alert.id)
    assert stored == alert
    assert (await alerts.get()).event == alert
    assert (await run_events.get()).event == alert


async def test_bool_asks_alert_on_the_runtime_states_on_and_off() -> None:
    """Runs publish a bool ask's state as `on`/`off`; the rule names the option key `yes`.
    (Found by the end-to-end test on a real run: before, no bool ask ever alerted.)"""
    store, bus, clock = InMemoryStore(), InMemoryEventBus(), FakeClock(T0)
    await seeded(store)
    service = AlertService(bus=bus, store=store, clock=clock)
    assert await service.handle(change("off", 0, "unknown")) is None
    alert = await service.handle(change("on", 1000, "off"))
    assert alert is not None
    assert (alert.start_ms, alert.to_state) == (1000, "yes")
    assert await service.handle(change("off", 2000, "on")) is None
    assert await service.handle(change("on", 3000, "off")) is None  # the same incident
    assert (await outbox(store))[0].payload["state"] == "yes"


async def test_replayed_run_does_not_alert_twice() -> None:
    store, bus, clock = InMemoryStore(), InMemoryEventBus(), FakeClock(T0)
    await seeded(store)
    first = AlertService(bus=bus, store=store, clock=clock)
    assert await first.handle(change("yes", 5000)) is not None
    second = AlertService(bus=bus, store=store, clock=clock)  # e.g. after a restart and resume
    assert await second.handle(change("yes", 5000)) is None
    assert len(await outbox(store)) == 1


async def test_min_duration_timer_fires_for_live_streams() -> None:
    store, bus, clock = InMemoryStore(), InMemoryEventBus(), FakeClock(T0)
    await seeded(
        store, spec=SPEC.model_copy(update={"alert": Alert(on="yes", min_duration_s=0.05, cooldown_s=60)})
    )
    service = AlertService(bus=bus, store=store, clock=clock)
    assert await service.handle(change("yes", 0)) is None
    await asyncio.sleep(0.15)
    assert service.fired == 1
    # A short blip does not alert.
    store2 = InMemoryStore()
    await seeded(
        store2, spec=SPEC.model_copy(update={"alert": Alert(on="yes", min_duration_s=0.2, cooldown_s=0)})
    )
    service2 = AlertService(bus=bus, store=store2, clock=clock)
    await service2.handle(change("yes", 0))
    await service2.handle(change("no", 50))
    await asyncio.sleep(0.3)
    assert service2.fired == 0
    await service2.stop()


async def test_ignored_events() -> None:
    store, bus, clock = InMemoryStore(), InMemoryEventBus(), FakeClock(T0)
    await seeded(store, spec=SPEC.model_copy(update={"alert": None}))
    service = AlertService(bus=bus, store=store, clock=clock)
    assert await service.handle(change("yes", 0)) is None  # no alert rule
    assert await service.handle(change("yes", 0, confirmed=False)) is None  # rejected change
    other = RunEvent("s1", Event(id="c", run_id="r1", ask_id=None, kind=EventKind.ALERT, start_ms=0))
    assert await service.handle(other) is None
    none_store = AlertService(bus=bus, store=None, clock=clock)
    assert await none_store.handle(change("yes", 0)) is None


async def test_service_listens_on_the_bus_and_forgets_finished_runs() -> None:
    store, bus, clock = InMemoryStore(), InMemoryEventBus(), FakeClock(T0)
    await seeded(store)
    service = AlertService(bus=bus, store=store, clock=clock)
    await service.start()
    await service.start()  # idempotent
    alerts = bus.subscribe(ALERTS_TOPIC)
    bus.publish(EVENTS_TOPIC, "not an event")
    bus.publish(EVENTS_TOPIC, change("yes", 0))
    got = await asyncio.wait_for(alerts.get(), 2)
    assert got.event.kind is EventKind.ALERT
    assert service.dropped == 0
    service.forget_run("r1")
    await service.stop()


async def test_storage_failure_holds_the_alert_until_the_database_is_back() -> None:
    store, bus, clock = InMemoryStore(), InMemoryEventBus(), FakeClock(T0)
    await seeded(store)
    service = AlertService(bus=bus, store=store, clock=clock)
    service._info[("r1", "a1")] = _AskInfo(SPEC.alert, "Is the gate open?", "Gate")
    real = store.unit_of_work

    def broken():
        raise RuntimeError("database down")

    store.unit_of_work = broken  # type: ignore[method-assign]
    assert await service.handle(change("yes", 0)) is None
    assert service.failed_writes == 1
    assert service.held_for("s1") == (1, 0)
    store.unit_of_work = real  # type: ignore[method-assign]
    await service._drain_once()
    assert service.fired == 1
    assert service.held_for("s1") == (0, 0)


async def test_an_alert_of_a_deleted_ask_is_dropped_and_does_not_hold_later_ones() -> None:
    store, bus, clock = InMemoryStore(), InMemoryEventBus(), FakeClock(T0)
    await seeded(store)
    async with store.unit_of_work() as uow:
        await uow.asks.add(Ask(id="a2", stream_id="s1", question="Other?", spec=SPEC, created_at=T0))
        await uow.commit()

    async def fast_sleep(_: float) -> None:
        await asyncio.sleep(0)

    service = AlertService(
        bus=bus, store=store, clock=clock, sleep=fast_sleep, retry_s=0.001, retry_max_s=0.001
    )
    await service.handle(change("off", 0, "unknown"))  # caches a1's rule
    async with store.unit_of_work() as uow:
        await uow.asks.delete("a1")  # hard delete while the run goes on
        await uow.commit()
    await service.handle(change("on", 1000, "off"))  # the in-flight beat's change of a1
    other = change("on", 2000, "off")
    other = RunEvent(stream_id="s1", event=other.event.model_copy(update={"ask_id": "a2", "id": "e-a2"}))
    await service.handle(other)
    for _ in range(50):
        await asyncio.sleep(0)
    assert service.held_for("s1")[0] == 0
    assert [item.payload["ask"]["id"] for item in await outbox(store)] == ["a2"]
    await service.stop()


async def test_an_ask_change_on_a_running_stream_reads_its_alert_rule_again() -> None:
    store, bus, clock = InMemoryStore(), InMemoryEventBus(), FakeClock(T0)
    await seeded(store, spec=SPEC.model_copy(update={"alert": None}))
    service = AlertService(bus=bus, store=store, clock=clock)
    assert await service.handle(change("off", 0, "unknown")) is None  # caches "no rule"
    async with store.unit_of_work() as uow:  # PATCH alert: the run goes on (swap)
        ask = await uow.asks.get("a1")
        assert ask is not None
        assert ask.spec is not None
        edited = ask.model_copy(update={"spec": ask.spec.model_copy(update={"alert": Alert(on="yes")})})
        await uow.asks.update(edited)
        await uow.commit()
    service.follow_asks("r1", [edited])  # what StreamManager.apply_asks calls
    assert await service.handle(change("on", 120_000, "off")) is not None
    service.follow_asks("r1", [edited])  # unchanged rule: the incident is kept
    assert await service.handle(change("on", 121_000, "off")) is None
    service.follow_asks("r1", [])  # deleted: nothing of it is kept
    assert not service._info
    assert not service._trackers


# ---- signatures -----------------------------------------------------------------------------


def test_signature_round_trip_and_replay_window() -> None:
    body = b'{"type":"alert"}'
    header = sign(SECRET, body, timestamp=1_700_000_000)
    assert header == f"t=1700000000,v1={signature(SECRET, 1_700_000_000, body)}"
    assert verify(SECRET, header, body, now=1_700_000_100)
    assert not verify(SECRET, header, body + b" ", now=1_700_000_100)
    assert not verify("other", header, body, now=1_700_000_100)
    assert not verify(SECRET, header, body, now=1_700_000_301)  # outside 5 minutes
    assert not verify(SECRET, "garbage", body)
    assert not verify(SECRET, "t=x,v1=y", body)
    assert verify(SECRET, sign(SECRET, body), body)


# ---- dispatcher -------------------------------------------------------------------------------


@dataclass
class ScriptedSender:
    results: list[DeliveryResult] = field(default_factory=list)
    calls: list[tuple[str, bytes, dict[str, str]]] = field(default_factory=list)

    async def send(
        self, url: str, body: bytes, headers: Mapping[str, str], *, timeout_s: float
    ) -> DeliveryResult:
        self.calls.append((url, body, dict(headers)))
        return self.results.pop(0) if self.results else DeliveryResult(True, status=200)


async def enqueue(store: InMemoryStore, *, webhook_id: str = "w0", at: datetime = T0) -> str:
    item = OutboxItem(
        id=f"o-{webhook_id}-{at.timestamp()}",
        webhook_id=webhook_id,
        payload={"type": "alert", "n": 1},
        next_attempt_at=at,
        created_at=at,
    )
    async with store.unit_of_work() as uow:
        await uow.outbox.enqueue(item)
        await uow.commit()
    return item.id


async def get(store: InMemoryStore, item_id: str) -> OutboxItem:
    async with store.unit_of_work() as uow:
        item = await uow.outbox.get(item_id)
    assert item is not None
    return item


CFG = DispatcherConfig(
    backoff_base_s=10, backoff_max_s=100, max_attempts=3, breaker_failures=2, breaker_reset_s=30
)


async def test_delivers_signed_requests() -> None:
    store, clock = InMemoryStore(), FakeClock(T0)
    await seeded(store)
    item_id = await enqueue(store)
    sender = ScriptedSender()
    d = WebhookDispatcher(store, sender, clock, CFG)
    assert await d.run_once() == 1
    url, body, headers = sender.calls[0]
    assert url == "https://hooks.example/0"
    assert json.loads(body) == {"type": "alert", "n": 1}
    assert headers[DELIVERY_HEADER] == item_id
    assert headers[EVENT_HEADER] == "alert"
    assert verify(SECRET, headers[SIGNATURE_HEADER], body, now=T0.timestamp())
    item = await get(store, item_id)
    assert (item.status, item.attempts, item.delivered_at) == (OutboxStatus.DELIVERED, 1, T0)
    assert await d.run_once() == 0


async def test_retries_with_backoff_then_dead_letter() -> None:
    store, clock = InMemoryStore(), FakeClock(T0)
    await seeded(store)
    item_id = await enqueue(store)
    sender = ScriptedSender([DeliveryResult(False, status=500, error="HTTP 500")] * 3)
    d = WebhookDispatcher(store, sender, clock, replace_cfg(breaker_failures=10), rng=random.Random(0))  # noqa: S311
    await d.run_once()
    item = await get(store, item_id)
    assert (item.status, item.attempts, item.last_error) == (OutboxStatus.PENDING, 1, "HTTP 500")
    wait = (item.next_attempt_at - T0).total_seconds()
    assert 5 <= wait <= 10  # base 10 s, jitter 0.5-1
    assert await d.run_once() == 0  # not due yet
    clock.advance(wait)
    await d.run_once()
    item = await get(store, item_id)
    wait2 = (item.next_attempt_at - clock.now()).total_seconds()
    assert 10 <= wait2 <= 20
    clock.advance(wait2)
    await d.run_once()
    item = await get(store, item_id)
    assert (item.status, item.attempts) == (OutboxStatus.FAILED, 3)
    assert d.stats.dead == 1
    assert d.stats.retried == 2


def replace_cfg(**kw: object) -> DispatcherConfig:
    return replace(CFG, **kw)  # type: ignore[arg-type]


async def test_permanent_errors_and_retry_after() -> None:
    store, clock = InMemoryStore(), FakeClock(T0)
    await seeded(store)
    gone = await enqueue(store)
    sender = ScriptedSender([DeliveryResult(False, status=410, error="HTTP 410", permanent=True)])
    d = WebhookDispatcher(store, sender, clock, CFG)
    await d.run_once()
    assert (await get(store, gone)).status is OutboxStatus.FAILED
    busy = await enqueue(store, at=T0 + timedelta(seconds=1))
    clock.advance(1)
    sender.results = [DeliveryResult(False, status=429, error="HTTP 429", retry_after_s=90)]
    await d.run_once()
    item = await get(store, busy)
    assert (item.next_attempt_at - clock.now()).total_seconds() == 90


async def test_circuit_breaker_defers_without_using_attempts() -> None:
    store, clock = InMemoryStore(), FakeClock(T0)
    await seeded(store)
    ids = [await enqueue(store, at=T0 + timedelta(milliseconds=i)) for i in range(4)]
    clock.advance(1)
    sender = ScriptedSender([DeliveryResult(False, error="refused")] * 10)
    d = WebhookDispatcher(store, sender, clock, replace_cfg(concurrency=1, max_attempts=10))
    await d.run_once()
    assert len(sender.calls) == 2  # two failures open the breaker
    assert d.stats.deferred == 2
    deferred = [await get(store, i) for i in ids[2:]]
    assert all(i.attempts == 0 and i.last_error == "circuit open" for i in deferred)
    assert d.breaker_states()["w0"] is BreakerState.OPEN


async def test_disabled_or_deleted_webhook_and_sender_bugs() -> None:
    store, clock = InMemoryStore(), FakeClock(T0)
    await seeded(store, hooks=2)
    a = await enqueue(store, webhook_id="w0")
    b = await enqueue(store, webhook_id="w1")
    async with store.unit_of_work() as uow:
        hook = await uow.webhooks.get("w0")
        assert hook is not None
        await uow.webhooks.update(hook.model_copy(update={"enabled": False}))
        await uow.commit()

    class Broken:
        async def send(self, *args: object, **kwargs: object) -> DeliveryResult:
            raise RuntimeError("bug")

    d = WebhookDispatcher(store, Broken(), clock, CFG)
    await d.run_once()
    assert (await get(store, a)).last_error == "webhook disabled"
    item = await get(store, b)
    assert (item.status, item.last_error) == (OutboxStatus.PENDING, "RuntimeError")


async def test_send_test_and_loop() -> None:
    store, clock = InMemoryStore(), FakeClock(T0)
    await seeded(store)
    sender = ScriptedSender()
    d = WebhookDispatcher(store, sender, clock, replace_cfg(poll_s=0.05))
    async with store.unit_of_work() as uow:
        hook = await uow.webhooks.get("w0")
    assert hook is not None
    result = await d.send_test(hook)
    assert result.ok
    _, body, headers = sender.calls[0]
    assert json.loads(body)["type"] == "test"
    assert headers[EVENT_HEADER] == "test"
    d.start()
    d.start()
    await enqueue(store)
    d.wake()
    for _ in range(50):
        if len(sender.calls) == 2:
            break
        await asyncio.sleep(0.02)
    await d.stop()
    assert len(sender.calls) == 2


@pytest.mark.parametrize("hooks_filter", [["alert"], [], ["state_change"]])
async def test_webhook_event_filter(hooks_filter: list[str]) -> None:
    store, bus, clock = InMemoryStore(), InMemoryEventBus(), FakeClock(T0)
    await seeded(store)
    async with store.unit_of_work() as uow:
        hook = await uow.webhooks.get("w0")
        assert hook is not None
        await uow.webhooks.update(hook.model_copy(update={"events": hooks_filter}))
        await uow.commit()
    await AlertService(bus=bus, store=store, clock=clock).handle(change("yes", 0))
    assert len(await outbox(store)) == (0 if hooks_filter == ["state_change"] else 1)


async def test_an_alert_that_arrives_during_a_delivery_is_sent_right_after_it() -> None:
    store = InMemoryStore()
    await seeded(store)
    busy, answer = asyncio.Event(), asyncio.Event()

    class SlowSender(ScriptedSender):
        async def send(
            self, url: str, body: bytes, headers: Mapping[str, str], *, timeout_s: float
        ) -> DeliveryResult:
            busy.set()
            await answer.wait()
            return await super().send(url, body, headers, timeout_s=timeout_s)

    sender = SlowSender()
    dispatcher = WebhookDispatcher(store, sender, FakeClock(T0), DispatcherConfig(poll_s=60))
    await enqueue(store)
    dispatcher.start()
    await asyncio.wait_for(busy.wait(), 2)
    await enqueue(store, at=T0 - timedelta(seconds=1))
    dispatcher.wake()
    answer.set()
    async with asyncio.timeout(2):
        while len(sender.calls) < 2:
            await asyncio.sleep(0.01)
    await dispatcher.stop()
