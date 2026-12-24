"""F7: alerts and state changes decided while the database is unreachable are held in memory,
bounded, and written in order, once, when it returns (docs/alerts.md, "When the database is away")."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.clock import FakeClock
from openspan03.domain.asks import Alert
from openspan03.domain.models import Ask, EventKind, Run, RunMode, Stream, StreamKind, Webhook
from openspan03.services.alerts import ALERTS_TOPIC, AlertService, _AskInfo
from openspan03.services.stream_runtime import RunEvent
from tests.unit.test_alerts import SECRET, SPEC, T0, change, outbox, seeded


class Gate:
    """Switch the store's database on and off."""

    def __init__(self, store: InMemoryStore) -> None:
        self.down = False
        real: Callable[[], Any] = store.unit_of_work

        def maybe() -> Any:
            if self.down:
                raise ConnectionError("the database is stopped")
            return real()

        store.unit_of_work = maybe  # type: ignore[method-assign]


def service_for(store: InMemoryStore, bus: InMemoryEventBus, **kw: Any) -> AlertService:
    return AlertService(bus=bus, store=store, clock=FakeClock(T0), retry_s=0.01, retry_max_s=0.02, **kw)


async def stored_alerts(store: InMemoryStore) -> list[Any]:
    async with store.unit_of_work() as uow:
        return [e for e in await uow.events.list_for_run("r1") if e.kind is EventKind.ALERT]


async def settle(service: AlertService) -> None:
    task = service._drain_task
    if task is not None:
        await asyncio.wait_for(task, 5)


async def test_an_alert_decided_while_the_database_is_stopped_is_written_when_it_returns() -> None:
    store, bus = InMemoryStore(), InMemoryEventBus()
    await seeded(store, hooks=2)
    gate = Gate(store)
    sub = bus.subscribe(ALERTS_TOPIC)
    service = service_for(store, bus)
    service._info[("r1", "a1")] = _AskInfo(
        SPEC.alert, "Is the gate open?", "Gate", bool_ask=False
    )  # rule known
    gate.down = True
    assert await service.handle(change("yes", 4000, "no")) is None  # decided, but cannot be written
    assert service.held_for("s1") == (1, 0)
    assert sub._queue.__len__() == 0  # nothing is announced before it is stored
    await asyncio.sleep(0.05)  # the drain keeps trying
    gate.down = False
    await settle(service)
    alerts = await stored_alerts(store)
    assert [(a.start_ms, a.to_state, a.frame_id) for a in alerts] == [
        (4000, "yes", "f-4000")
    ]  # the true start
    items = await outbox(store)
    assert len(items) == 2
    assert all(i.payload["delayed"] is True for i in items)
    assert items[0].payload["t_media_ms"] == 4000
    assert (await asyncio.wait_for(sub.get(), 1)).event == alerts[0]
    assert service.held_for("s1") == (0, 0)
    assert service.delayed == 1
    assert service.fired == 1


async def test_the_incident_does_not_alert_again_and_later_incidents_do() -> None:
    store, bus = InMemoryStore(), InMemoryEventBus()
    await seeded(store)
    gate = Gate(store)
    service = service_for(store, bus)
    service._info[("r1", "a1")] = _AskInfo(SPEC.alert, "q", "Gate")
    gate.down = True
    await service.handle(change("yes", 1000, "no"))
    gate.down = False
    await settle(service)
    # the database is back mid-incident: the same incident flaps within the cooldown -> still one alert
    assert await service.handle(change("no", 2000, "yes")) is None
    assert await service.handle(change("yes", 3000, "no")) is None
    assert len(await stored_alerts(store)) == 1
    # a new incident after the cooldown alerts at once, not marked delayed
    assert await service.handle(change("no", 10_000, "yes")) is None
    assert await service.handle(change("yes", 80_000, "no")) is not None
    items = await outbox(store)
    assert [i.payload.get("delayed") for i in items] == [True, None]


async def test_changes_made_while_the_rule_cannot_be_read_are_held_and_applied_in_order() -> None:
    store, bus = InMemoryStore(), InMemoryEventBus()
    await seeded(
        store, spec=SPEC.model_copy(update={"alert": Alert(on="yes", min_duration_s=0, cooldown_s=60)})
    )
    gate = Gate(store)
    service = service_for(store, bus)  # nothing cached: the first change needs the database
    gate.down = True
    for message in (change("yes", 1000, "no"), change("no", 2000, "yes"), change("yes", 3000, "no")):
        assert await service.handle(message) is None
    assert service.held_for("s1") == (3, 0)
    gate.down = False
    await settle(service)
    alerts = await stored_alerts(store)
    assert [a.start_ms for a in alerts] == [1000]  # one incident (grouped), dated at its start
    assert len(await outbox(store)) == 1
    assert service.held_for("s1") == (0, 0)
    tracker = service._trackers[("r1", "a1")]
    assert tracker.in_on
    assert tracker.fired
    assert tracker.incident_start_ms == 1000  # consistent afterwards


async def test_nothing_overtakes_what_is_held_and_nothing_is_written_twice() -> None:
    store, bus = InMemoryStore(), InMemoryEventBus()
    await seeded(store)
    gate = Gate(store)
    service = service_for(store, bus)
    gate.down = True
    await service.handle(change("yes", 1000, "no"))
    gate.down = False
    # the database is back but the hold has not drained yet: a new change joins the queue behind it
    assert await service.handle(change("no", 2000, "yes")) is None
    await settle(service)
    await service._drain_once()  # a second drain finds nothing to write
    assert len(await stored_alerts(store)) == 1
    assert len(await outbox(store)) == 1


async def test_the_hold_is_bounded_and_what_is_lost_is_counted() -> None:
    store, bus = InMemoryStore(), InMemoryEventBus()
    spec = SPEC.model_copy(update={"alert": Alert(on="yes", min_duration_s=0, cooldown_s=0)})
    await seeded(store, spec=spec)
    gate = Gate(store)
    service = service_for(store, bus, held_alerts_cap=2)
    service._info[("r1", "a1")] = _AskInfo(spec.alert, "q", "Gate")
    gate.down = True
    for i in range(4):  # four incidents (cooldown 0)
        await service.handle(change("yes", i * 10_000, "no"))
        await service.handle(change("no", i * 10_000 + 5000, "yes"))
    assert service.held_for("s1") == (2, 2)
    assert service.lost_alerts == 2
    gate.down = False
    await settle(service)
    assert [a.start_ms for a in await stored_alerts(store)] == [0, 10_000]  # the oldest are kept, in order


async def test_events_beyond_the_event_cap_are_dropped_and_counted() -> None:
    store, bus = InMemoryStore(), InMemoryEventBus()
    await seeded(store)
    gate = Gate(store)
    service = service_for(store, bus, held_events_cap=2)
    gate.down = True
    for i in range(5):
        await service.handle(change("yes" if i % 2 == 0 else "no", i * 1000))
    assert service.lost_events == 3
    assert service.held_for("s1")[1] == 3


async def test_a_stop_with_the_database_back_writes_what_is_held() -> None:
    store, bus = InMemoryStore(), InMemoryEventBus()
    await seeded(store)
    gate = Gate(store)
    service = service_for(store, bus)
    service._info[("r1", "a1")] = _AskInfo(SPEC.alert, "q", "Gate")
    gate.down = True
    await service.handle(change("yes", 1000, "no"))
    gate.down = False
    await service.stop()
    assert len(await stored_alerts(store)) == 1


async def _seeded_without_run(store: InMemoryStore) -> None:
    async with store.unit_of_work() as uow:
        await uow.streams.add(
            Stream(id="s1", name="Gate", kind=StreamKind.RTSP, uri="rtsp://c/x", created_at=T0)
        )
        await uow.asks.add(
            Ask(id="a1", stream_id="s1", question="Is the gate open?", spec=SPEC, created_at=T0)
        )
        await uow.webhooks.add(
            Webhook(id="w0", name="hook0", url="https://hooks.example/0", secret=SECRET, created_at=T0)
        )
        await uow.commit()


async def test_an_alert_held_only_for_the_run_row_is_not_marked_delayed() -> None:
    """The first alert of a new stream can be decided before the persistence writer has stored
    the run (it writes it lazily): the alert waits for that row, but the database was never
    away, so it is neither `delayed` in the payload nor counted as delayed."""
    store, bus = InMemoryStore(), InMemoryEventBus()
    await _seeded_without_run(store)
    service = service_for(store, bus)
    service._info[("r1", "a1")] = _AskInfo(SPEC.alert, "Is the gate open?", "Gate", bool_ask=False)
    assert await service.handle(change("yes", 4000, "no")) is None  # the run is not stored yet
    assert service.held_for("s1") == (1, 0)
    async with store.unit_of_work() as uow:  # the writer stores the run
        await uow.runs.add(Run(id="r1", stream_id="s1", mode=RunMode.LIVE, started_at=T0))
        await uow.commit()
    await settle(service)
    assert len(await stored_alerts(store)) == 1
    items = await outbox(store)
    assert [i.payload.get("delayed") for i in items] == [None]
    assert service.delayed == 0
    assert service.fired == 1
    assert service.failed_writes == 0  # not a failure of the database


async def test_an_alert_whose_run_is_never_stored_does_not_hold_up_the_other_cameras() -> None:
    """The database went away just after a run started and the run ended before it was back: its row
    never comes. After a minute of a database that answers the alert is given up, and counted."""
    store, bus = InMemoryStore(), InMemoryEventBus()
    await seeded(store)
    gate = Gate(store)
    service = service_for(store, bus)
    clock = service._clock
    assert isinstance(clock, FakeClock)
    healthy = change("yes", 1000, "no")
    ghost = RunEvent("s1", healthy.event.model_copy(update={"id": "g", "run_id": "ghost"}))
    await service.handle(ghost)
    await service.handle(healthy)
    await asyncio.sleep(0.05)
    clock.advance(50)
    gate.down = True  # away again: this time does not count
    await asyncio.sleep(0.05)
    clock.advance(500)
    await asyncio.sleep(0.05)
    gate.down = False
    await asyncio.sleep(0.05)
    assert service.held_for("s1") == (2, 0)
    clock.advance(59)
    await asyncio.sleep(0.05)
    assert service.held_for("s1") == (2, 0)
    clock.advance(2)
    await settle(service)
    assert service.held_for("s1") == (0, 1)
    assert service.lost_alerts == 1
    assert [a.start_ms for a in await stored_alerts(store)] == [1000]
    assert len(await outbox(store)) == 1


async def test_the_alert_of_a_run_that_is_stored_late_is_kept() -> None:
    store, bus = InMemoryStore(), InMemoryEventBus()
    await _seeded_without_run(store)
    service = service_for(store, bus)
    clock = service._clock
    assert isinstance(clock, FakeClock)
    await service.handle(change("yes", 4000, "no"))
    await asyncio.sleep(0.05)
    clock.advance(45)
    await asyncio.sleep(0.05)
    async with store.unit_of_work() as uow:
        await uow.runs.add(Run(id="r1", stream_id="s1", mode=RunMode.LIVE, started_at=T0))
        await uow.commit()
    clock.advance(45)
    await settle(service)
    assert len(await stored_alerts(store)) == 1
    assert service.lost_alerts == 0


async def test_a_wait_that_is_over_looks_at_the_held_changes_first() -> None:
    """The gate closed after 2 s, but that change still waits behind another ask's: the timer of the
    ten-second rule must not alert by what it does not know yet. One that stayed open alerts."""
    for closed in (True, False):
        store, bus = InMemoryStore(), InMemoryEventBus()
        alert = Alert(on="yes", min_duration_s=0.05, cooldown_s=60)
        await seeded(store, spec=SPEC.model_copy(update={"alert": alert}))
        gate = Gate(store)
        service = service_for(store, bus)
        await service.handle(change("yes", 1000, "no"))
        gate.down = True
        other = change("yes", 1010, "no").event.model_copy(update={"id": "x", "ask_id": "a2"})
        await service.handle(RunEvent("s1", other))  # its rule cannot be read: held
        if closed:
            await service.handle(change("no", 1020, "yes"))
        await asyncio.sleep(0.15)
        assert len(service._held_alerts) == (0 if closed else 1)
        gate.down = False
        await settle(service)
        await asyncio.sleep(0.05)
        await settle(service)
        assert [a.start_ms for a in await stored_alerts(store)] == ([] if closed else [1000])
        await service.stop()
