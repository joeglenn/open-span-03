"""Alerts across a restart of the app or of the run: an incident that was going on is picked up from
the stored state changes. No alert is lost and none is sent twice (docs/alerts.md, "After a restart")."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.storage.fake import InMemoryFrameStore
from openspan03.clock import FakeClock, SystemClock
from openspan03.domain.asks import Alert
from openspan03.domain.models import Event, EventKind, RunMode, StreamKind
from openspan03.domain.retention import RunTrim
from openspan03.errors import DatabaseUnavailable
from openspan03.ports.sources import Frame
from openspan03.services.alerts import AlertService
from openspan03.services.executors import Executors
from openspan03.services.inference_scheduler import InferenceScheduler
from openspan03.services.stream_manager import StreamManager
from openspan03.services.stream_runtime import (
    ASKS_CHANGED,
    EVENTS_TOPIC,
    STATUS_TOPIC,
    Lifecycle,
    RunEvent,
    StreamRuntime,
    StreamStatus,
)
from tests.runtime_support import (
    FAST_CONFIG,
    RED,
    ListSource,
    TruthBackend,
    make_deps,
    new_run,
    runtime_asks,
    scene_frames,
    seed,
    stream_and_asks,
)
from tests.unit.test_alerts import SPEC, T0, change, outbox, seeded
from tests.unit.test_alerts_database_away import Gate, stored_alerts


def status(
    state: Lifecycle, head_ms: int = -1, reason: str | None = None, mode: RunMode = RunMode.LIVE
) -> StreamStatus:
    return StreamStatus("s1", "r1", mode, state, reason, {"last_t_media_ms": head_ms}, 0, 0, 0, None)


class Waits:
    """The alert service's sleep: notes the min-duration waits, and ends them when told."""

    def __init__(self) -> None:
        self.asked: list[float] = []
        self.over = asyncio.Event()

    async def __call__(self, seconds: float) -> None:
        self.asked.append(round(seconds, 3))
        await self.over.wait()


class App:
    """One process: a bus and an alert service on a store that outlives it."""

    def __init__(self, store: InMemoryStore, **kw: Any) -> None:
        self.store = store
        self.bus = InMemoryEventBus()
        self.waits = Waits()
        kw = {"sleep": self.waits} | kw
        self.alerts = AlertService(bus=self.bus, store=store, clock=FakeClock(T0), **kw)

    async def resume(self, head_ms: int) -> None:
        """The run goes on in this process; `head_ms`: how far it had got."""
        await self.alerts.start()
        self.bus.publish(STATUS_TOPIC, status(Lifecycle.STARTING, head_ms))
        await self.idle()

    async def says(self, *messages: RunEvent, keep: bool = True) -> None:
        """What the runtime does with a change: it is stored, and published."""
        for m in messages:
            if keep:
                await store_events(self.store, [m.event])
            self.bus.publish(EVENTS_TOPIC, m)
        await self.idle()

    async def idle(self) -> None:
        for _ in range(100):
            await asyncio.sleep(0)

    async def die(self) -> None:
        for task in [*self.alerts._tasks, *self.alerts._timers.values()]:
            task.cancel()
        await self.idle()


async def store_events(store: InMemoryStore, events: Sequence[Event]) -> None:
    async with store.unit_of_work() as uow:
        for e in events:
            await uow.events.put(e)
        await uow.commit()


async def ruled(min_s: float = 0, cooldown_s: float = 60) -> InMemoryStore:
    store = InMemoryStore()
    alert = Alert(on="yes", min_duration_s=min_s, cooldown_s=cooldown_s)
    await seeded(store, spec=SPEC.model_copy(update={"alert": alert}))
    return store


async def starts(store: InMemoryStore) -> list[int]:
    alerts = [a.start_ms for a in await stored_alerts(store)]
    assert len(await outbox(store)) == len(alerts)  # one webhook request per alert, never more
    return alerts


async def test_a_state_that_was_on_before_the_restart_still_alerts_when_its_time_is_up() -> None:
    store = await ruled(min_s=600)
    first = App(store)
    await first.resume(-1)
    await first.says(change("on", 1000, "off"))
    assert first.waits.asked == [600]
    await first.die()  # minute 5
    second = App(store)
    await second.resume(301_000)
    assert second.waits.asked == [300]  # what was left of the ten minutes
    assert await starts(store) == []
    second.waits.over.set()
    await second.idle()
    assert await starts(store) == [1000]
    await second.die()
    third = App(store)  # and again: it has alerted
    await third.resume(900_000)
    third.waits.over.set()
    await third.idle()
    assert await starts(store) == [1000]
    await third.alerts.stop()


async def test_an_alert_that_fell_due_while_the_app_was_away_is_sent_once() -> None:
    store = await ruled(min_s=10)
    await store_events(store, [change("on", 1000, "off").event])
    app = App(store, sleep=asyncio.sleep)
    await app.resume(50_000)
    assert await starts(store) == [1000]
    await app.says(change("off", 60_000, "on"))
    assert await starts(store) == [1000]
    await app.alerts.stop()


async def test_a_state_that_flickers_after_the_restart_does_not_alert_again() -> None:
    store = await ruled()
    first = App(store)
    await first.resume(-1)
    await first.says(change("on", 1000, "off"))
    assert await starts(store) == [1000]
    await first.die()
    second = App(store)
    await second.resume(5000)
    await second.says(change("off", 6000, "on"), change("on", 7000, "off"))
    assert await starts(store) == [1000]  # the same incident
    await second.says(change("off", 8000, "on"), change("on", 90_000, "off"))
    assert await starts(store) == [1000, 90_000]  # a new one alerts
    await second.alerts.stop()


async def test_the_cooldown_goes_on_over_a_restart_while_the_state_is_off() -> None:
    store = await ruled()
    first = App(store)
    await first.resume(-1)
    await first.says(change("on", 1000, "off"), change("off", 6000, "on"))
    await first.die()
    second = App(store)
    await second.resume(8000)
    await second.says(change("on", 9000, "off"))
    assert await starts(store) == [1000]
    await second.alerts.stop()


async def test_an_incident_that_flapped_before_the_restart_keeps_its_start() -> None:
    store = await ruled(min_s=600)
    first = App(store)
    await first.resume(-1)
    await first.says(change("on", 1000, "off"), change("off", 2000, "on"), change("on", 3000, "off"))
    await first.die()
    second = App(store)
    await second.resume(4000)
    second.waits.over.set()
    await second.idle()
    await second.says(change("off", 700_000, "on"), change("on", 701_000, "off"))
    assert await starts(store) == [1000]
    await second.alerts.stop()


async def test_old_incidents_without_an_alert_are_not_raised_by_a_restart() -> None:
    store = await ruled(min_s=1)
    old = [change("on", 0), change("off", 50_000), change("on", 200_000), change("off", 250_000)]
    await store_events(store, [m.event for m in old])
    app = App(store, sleep=asyncio.sleep)
    await app.resume(400_000)
    assert await starts(store) == []
    await app.alerts.stop()


async def test_a_change_stored_while_the_incident_is_read_back_alerts_once() -> None:
    store = await ruled()
    app = App(store, sleep=asyncio.sleep)
    await store_events(store, [change("on", 5000, "off").event])  # already stored, not yet published
    await app.resume(4000)
    await app.says(change("on", 5000, "off"), change("off", 6000, "on"), change("on", 7000, "off"))
    assert await starts(store) == [5000]
    await app.alerts.stop()


async def test_without_a_status_the_first_change_reads_the_incident_back() -> None:
    store = await ruled()
    first = App(store)
    await first.alerts.handle(change("on", 1000, "off"))
    await store_events(store, [change("on", 1000, "off").event, change("off", 6000, "on").event])
    second = App(store)
    assert await second.alerts.handle(change("on", 7000, "off")) is None
    assert await starts(store) == [1000]


async def test_a_crash_between_the_alert_and_its_state_change_does_not_alert_twice() -> None:
    """The alert is written at once, the state change up to half a second later with its batch: after
    a kill in between the run sees the change again, dated a little later."""
    store = await ruled()
    first = App(store)
    await first.resume(-1)
    await first.says(change("on", 1000, "off"), keep=False)
    assert await starts(store) == [1000]
    await first.die()
    second = App(store)
    await second.resume(800)
    await second.says(change("on", 1200, "off"))
    assert await starts(store) == [1000]
    await second.says(change("off", 2000, "on"), change("on", 90_000, "off"))
    assert await starts(store) == [1000, 90_000]
    await second.alerts.stop()


async def test_a_restart_with_the_database_away_reads_the_incident_when_it_is_back() -> None:
    store = await ruled(min_s=600)
    await store_events(store, [change("on", 1000, "off").event])
    gate = Gate(store)
    app = App(store, retry_s=0.01, retry_max_s=0.01)
    gate.down = True
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        if seconds > 1:
            waits.append(seconds)
            await asyncio.Event().wait()
        await asyncio.sleep(seconds)

    app.alerts._sleep = sleep
    await app.resume(301_000)
    app.bus.publish(EVENTS_TOPIC, change("off", 302_000, "on"))
    app.bus.publish(EVENTS_TOPIC, change("on", 303_000, "off"))
    await asyncio.sleep(0.05)
    assert app.alerts.held_for("s1") == (2, 0)  # the changes; reading back is not one
    gate.down = False
    await asyncio.sleep(0.1)
    assert waits[-1] == pytest.approx(298)  # ten minutes from 1000, not from 303 000
    await app.alerts.stop()


async def test_a_stop_ends_the_wait_and_a_restart_for_changed_asks_does_not() -> None:
    store = await ruled(min_s=600)
    app = App(store)
    await app.resume(-1)
    await app.says(change("on", 1000, "off"))
    app.bus.publish(STATUS_TOPIC, status(Lifecycle.STOPPED, 5000, ASKS_CHANGED))
    app.bus.publish(STATUS_TOPIC, status(Lifecycle.STARTING, 5000))
    await app.idle()
    assert len(app.alerts._timers) == 1
    assert app.waits.asked == [600]  # the same wait, not a new one
    app.bus.publish(STATUS_TOPIC, status(Lifecycle.STOPPED, 9000, "stopped by user"))
    await app.idle()
    assert not app.alerts._timers
    assert not app.alerts._trackers
    await app.alerts.stop()


async def test_a_stop_while_the_database_is_away_ends_the_wait() -> None:
    store = await ruled(min_s=600)
    gate = Gate(store)
    app = App(store)
    await app.resume(-1)
    await app.says(change("on", 1000, "off"))
    gate.down = True
    app.alerts._info.clear()  # the next change needs the database: it is held
    await app.says(change("on", 2000, "on"), keep=False)
    app.bus.publish(STATUS_TOPIC, status(Lifecycle.STOPPED, 9000, "stopped by user"))
    await app.idle()
    assert not app.alerts._timers
    app.waits.over.set()
    gate.down = False
    await app.idle()
    assert await starts(store) == []
    await app.alerts.stop()


@pytest.mark.parametrize("case", ["new run", "resumed run", "same run again"])
async def test_changes_stored_before_the_incident_is_read_back_are_not_skipped(case: str) -> None:
    """The database blips as the run starts: its first changes are stored before the read-back, which
    must not start with the last of them. Those before it were never judged."""
    store = await ruled()
    gate = Gate(store)
    app = App(store, retry_s=0.01, retry_max_s=0.01, sleep=asyncio.sleep)
    head = -1
    if case != "new run":
        head = 500
        await store_events(store, [change("off", 0).event])
    if case == "same run again":
        await app.resume(400)
    gate.down = True
    if case == "same run again":
        app.bus.publish(STATUS_TOPIC, status(Lifecycle.STOPPED, head, "no enabled asks"))
    await app.resume(head)
    news = [change("on", 1000, "off"), change("off", 5000, "on"), change("on", 200_000, "off")]
    for m in news:
        app.bus.publish(EVENTS_TOPIC, m)
    await asyncio.sleep(0.03)
    gate.down = False
    await store_events(store, [m.event for m in news])
    await asyncio.sleep(0.1)
    assert await starts(store) == [1000, 200_000]
    await app.alerts.stop()


@pytest.mark.parametrize("head_ms", [-1, 500])
async def test_a_change_stored_after_the_last_stats_before_a_crash_is_read_back(head_ms: int) -> None:
    """The stats of a run are written once a second, also after its first changes: they are no limit
    to what was stored. The resumed run knows the state and does not say it again."""
    store = await ruled(min_s=600)
    await store_events(store, [change("on", 1000, "off").event])
    app = App(store)
    await app.resume(head_ms)
    app.waits.over.set()
    await app.idle()
    assert await starts(store) == [1000]
    await app.alerts.stop()


async def test_a_state_that_flaps_for_weeks_is_read_back_in_part_and_does_not_alert_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = await ruled()
    app = App(store)
    await app.resume(-1)
    await app.says(change("on", 0, "off"))
    await app.die()
    flaps = [change("off" if i % 2 else "on", i * 10_000).event for i in range(1, 12_001)]
    await store_events(store, flaps)
    rows = 0
    events = type(store.unit_of_work().events)
    newest = events.newest_changes

    async def counted(self: Any, *args: Any, **kw: Any) -> Any:
        nonlocal rows
        found = await newest(self, *args, **kw)
        rows += len(found)
        return found

    monkeypatch.setattr(events, "newest_changes", counted)
    second = App(store, sleep=asyncio.sleep)
    await second.resume(120_000_000)
    await second.says(change("off", 120_001_000), change("on", 120_002_000))
    assert await starts(store) == [0]
    assert 0 < rows <= 5500  # one page, then all it reads at most
    await second.alerts.stop()


@pytest.mark.parametrize("since_ms", [1000, 5_000_000])
async def test_history_removed_by_retention(since_ms: int) -> None:
    """The alert of a state that is on for days can be gone while the state change is kept: it is not
    sent again. A state that came on after what was removed is judged as usual."""
    store = await ruled(min_s=600)
    await store_events(store, [change("on", since_ms, "off").event])
    async with store.unit_of_work() as uow:
        uow._tx.put("run_trims", "r1", RunTrim("r1", 2_000_000, T0 + timedelta(seconds=2000)))
        await uow.commit()
    app = App(store, sleep=asyncio.sleep)
    await app.resume(9_000_000)
    assert await starts(store) == ([] if since_ms == 1000 else [since_ms])
    await app.alerts.stop()


# --- an ask is edited while its state is on ----------------------------------------------------


async def edit(app: App, *, rule: Alert | None = None, **update: Any) -> None:
    """PATCH of the ask on a running stream: stored, then StreamManager.on_asks."""
    async with app.store.unit_of_work() as uow:
        ask = await uow.asks.get("a1")
        assert ask is not None
        assert ask.spec is not None
        if rule is not None:
            update["spec"] = ask.spec.model_copy(update={"alert": rule})
        ask = ask.model_copy(update=update)
        await uow.asks.update(ask)
        await uow.commit()
    app.alerts.follow_asks("r1", [ask])
    await app.idle()


async def test_an_edited_rule_keeps_the_opening_that_is_going_on() -> None:
    store = await ruled(min_s=600)
    app = App(store)
    await app.resume(-1)
    await app.says(change("on", 1000, "off"))
    app.alerts._clock.advance(300)  # type: ignore[attr-defined]
    await edit(app, rule=Alert(on="yes", min_duration_s=600, cooldown_s=120))
    await edit(app, rule=Alert(on="yes", min_duration_s=400, cooldown_s=120))
    assert app.waits.asked == [600, 300, 100]  # it has been on for five minutes
    app.waits.over.set()
    await app.idle()
    await edit(app, rule=Alert(on="yes", min_duration_s=5, cooldown_s=10))
    await app.says(change("off", 700_000, "on"), change("on", 701_000, "off"))
    assert await starts(store) == [1000]  # it alerted once; a later edit does not raise it again
    await app.alerts.stop()


async def test_a_rule_added_or_turned_round_while_the_state_is_on_alerts() -> None:
    for before in (None, Alert(on="no")):
        store = await ruled()
        app = App(store, sleep=asyncio.sleep)
        async with store.unit_of_work() as uow:
            await uow.asks.update(
                (await uow.asks.list_for_stream("s1"))[0].model_copy(
                    update={"spec": SPEC.model_copy(update={"alert": before})}
                )
            )
            await uow.commit()
        await app.resume(-1)
        await app.says(change("on", 1000, "off"), keep=False)  # the writer has not stored it yet
        assert await starts(store) == []
        await edit(app, rule=Alert(on="yes"))
        assert await starts(store) == [1000]
        await edit(app, question="Is the gate open now?")
        assert await starts(store) == [1000]
        await app.alerts.stop()


async def test_a_disabled_ask_does_not_alert_and_counts_again_when_it_is_enabled() -> None:
    store = await ruled(min_s=600)
    app = App(store)
    await app.resume(-1)
    await app.says(change("on", 1000, "off"))
    await edit(app, enabled=False)
    assert not app.alerts._timers
    await app.says(change("off", 2000, "on"), change("on", 3000, "off"))  # a beat that was under way
    app.waits.over.set()
    await app.idle()
    assert await starts(store) == []
    await edit(app, enabled=True)
    assert await starts(store) == [1000]
    await app.alerts.stop()


async def test_a_rule_that_applies_before_the_run_is_stored_alerts() -> None:
    store = await ruled()
    async with store.unit_of_work() as uow:
        run = await uow.runs.get("r1")
        assert run is not None
        await uow.runs.delete("r1")
        await uow.commit()
    app = App(store, sleep=asyncio.sleep, retry_s=0.01, retry_max_s=0.01)
    await app.resume(-1)
    await edit(app, enabled=False)
    await app.says(change("on", 1000, "off"), keep=False)
    await edit(app, enabled=True)
    async with store.unit_of_work() as uow:
        await uow.runs.add(run)
        await uow.commit()
    await asyncio.sleep(0.1)
    assert await starts(store) == [1000]
    await app.alerts.stop()


async def test_an_ask_disabled_while_its_rule_is_read_does_not_alert() -> None:
    store = await ruled(min_s=600)
    app = App(store)
    read_back, go = app.alerts._read_back, asyncio.Event()

    async def slow(*args: Any, **kw: Any) -> Any:
        found = await read_back(*args, **kw)
        await go.wait()
        return found

    app.alerts._read_back = slow  # type: ignore[method-assign]
    await app.resume(-1)
    await app.says(change("on", 1000, "off"))
    await edit(app, enabled=False)
    go.set()
    await app.idle()
    app.waits.over.set()
    await app.idle()
    assert await starts(store) == []
    await edit(app, enabled=True)
    assert await starts(store) == [1000]
    await app.alerts.stop()


async def test_an_alert_carries_the_question_as_it_reads_now() -> None:
    store = await ruled(min_s=600)
    app = App(store)
    await app.resume(-1)
    await app.says(change("on", 1000, "off"))
    await edit(app, question="Is the garden gate open?")
    assert app.waits.asked == [600]  # the wait goes on
    app.waits.over.set()
    await app.idle()
    assert [i.payload["ask"]["question"] for i in await outbox(store)] == ["Is the garden gate open?"]
    await app.alerts.stop()


@pytest.mark.parametrize("over", [False, True])
async def test_an_ask_that_is_being_deleted_does_not_alert_unless_the_delete_fails(over: bool) -> None:
    """The delete holds the ask's row for as long as it takes: an alert of it would wait for that
    lock, and every camera's alerts behind it."""
    store = await ruled()
    async with store.unit_of_work() as uow:
        asks = await uow.asks.list_for_stream("s1")
    app = App(store, sleep=asyncio.sleep, retry_s=0.01)
    await app.resume(-1)
    await app.says(change("off", 0))
    app.alerts.follow_asks("r1", [])  # the delete starts; its transaction is open, the row is there
    await app.says(change("on", 1000, "off"), change("off", 5000, "on"))
    if not over:
        await app.says(change("on", 6000, "off"))
    assert await starts(store) == []
    app.alerts.follow_asks("r1", asks)  # it failed
    await asyncio.sleep(0.05)
    assert await starts(store) == [1000]
    app.alerts.follow_asks("r1", [])  # and now it works
    await app.says(change("on", 90_000, "off"))
    app.alerts.follow_asks("r1", [])
    await app.says(change("off", 95_000, "on"))
    await asyncio.sleep(0.05)
    assert await starts(store) == [1000]
    app.bus.publish(STATUS_TOPIC, status(Lifecycle.STOPPED, 99_000, "stopped by user"))
    await app.idle()
    assert not app.alerts._parked
    assert not app.alerts._asks
    await app.alerts.stop()


async def test_a_restart_for_changed_asks_that_fails_ends_the_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """The stop said that the same run goes on at once, so its timers were kept; it did not."""
    rule = Alert(on="yes", min_duration_s=2)
    store, bus, clock = InMemoryStore(), InMemoryEventBus(), SystemClock()
    stream, (ask,) = stream_and_asks((RED.model_copy(update={"alert": rule}),), kind=StreamKind.RTSP)
    await seed(store, stream, [ask])
    pools = Executors.create(image_threads=2, io_threads=1)
    alerts = AlertService(bus=bus, store=store, clock=clock)
    await alerts.start()
    scheduler = InferenceScheduler(clock, concurrency={"fast": 1})
    manager = StreamManager(
        scheduler=scheduler, backend=TruthBackend(), bus=bus, frame_store=InMemoryFrameStore(),
        executors=pools, clock=clock, store=store, config=FAST_CONFIG, perception=lambda: None,
    )  # fmt: skip
    manager._sources = lambda *_: (
        lambda start: ListSource(scene_frames(), live=True, interval_s=0.05, start_ms=start)
    )
    manager.on_asks.append(alerts.follow_asks)

    async def fail(*_: Any) -> Any:
        raise DatabaseUnavailable("away")

    try:
        run_id = (await manager.start(stream, [ask], mode=RunMode.LIVE)).run_id
        async with asyncio.timeout(5):
            while not alerts._timers:
                await asyncio.sleep(0.01)
        monkeypatch.setattr(manager, "resume", fail)
        edited = ask.model_copy(update={"spec": RED.model_copy(update={"alert": rule, "target": "a square"})})
        with pytest.raises(DatabaseUnavailable):
            await manager.apply_asks(stream, [edited], run_id)
        await asyncio.sleep(2.2)
        assert not alerts._timers
        assert not alerts._trackers
        async with store.unit_of_work() as uow:
            kinds = [e.kind for e in await uow.events.list_for_run(run_id)]
        assert EventKind.STATE_CHANGE in kinds
        assert EventKind.ALERT not in kinds
    finally:
        await manager.shutdown()
        await alerts.stop()
        await scheduler.aclose()
        pools.shutdown()


# --- the run ends while the state is on ---------------------------------------------------------


@pytest.mark.parametrize(("head_ms", "alerts"), [(5800, [1000]), (2800, [])])
async def test_a_file_that_ends_while_the_state_is_on_alerts_if_it_lasted(
    head_ms: int, alerts: list[int]
) -> None:
    store = await ruled(min_s=2)
    app = App(store)
    await app.alerts.start()
    app.bus.publish(STATUS_TOPIC, status(Lifecycle.STARTING, mode=RunMode.BATCH))
    # The end comes right behind the change, as in a file analysed faster than real time.
    app.bus.publish(EVENTS_TOPIC, change("on", 1000, "off"))
    app.bus.publish(STATUS_TOPIC, status(Lifecycle.STOPPED, head_ms, "end of media", RunMode.BATCH))
    await app.idle()
    assert await starts(store) == alerts
    assert not app.alerts._timers
    assert not app.alerts._trackers
    await app.alerts.stop()


async def test_a_clip_that_ends_with_the_state_on_alerts() -> None:
    store, bus, clock = InMemoryStore(), InMemoryEventBus(), SystemClock()
    spec = RED.model_copy(update={"alert": Alert(on="yes", min_duration_s=2)})
    stream, asks = stream_and_asks((spec,))
    await seed(store, stream, asks)
    pools = Executors.create(image_threads=2, io_threads=1)
    alerts = AlertService(bus=bus, store=store, clock=clock)
    await alerts.start()
    try:
        run = new_run(stream)
        runtime = StreamRuntime(
            stream_id=stream.id, run=run, asks=runtime_asks(asks),
            source_factory=lambda s: ListSource(scene_frames(5.8), start_ms=s),  # red from 2 s to the end
            deps=make_deps(TruthBackend(), executors=pools, store=store, bus=bus), config=FAST_CONFIG,
        )  # fmt: skip
        await runtime.start()
        await runtime.wait()
        await alerts.stop()
        async with store.unit_of_work() as uow:
            events = await uow.events.list_for_run(run.id)
        assert [e.start_ms for e in events if e.kind is EventKind.ALERT] == [2000]
    finally:
        await alerts.stop()
        pools.shutdown()


# --- the whole engine: a camera run, a deploy in the middle ------------------------------------


@pytest.mark.parametrize("case", ["still on", "flickers"])
async def test_a_deploy_in_the_middle_of_an_incident(case: str) -> None:
    rule = Alert(on="yes", min_duration_s=3 if case == "still on" else 0, cooldown_s=600)
    store = InMemoryStore()
    stream, asks = stream_and_asks((RED.model_copy(update={"alert": rule}),), kind=StreamKind.RTSP)
    await seed(store, stream, asks)
    scene = scene_frames()
    black, red = scene[0], scene[12]

    def picture(t_ms: int) -> Frame:
        off = t_ms < 1000 or (case == "flickers" and 4000 <= t_ms < 7000)
        return replace(black if off else red, seq=t_ms // 200, t_media_ms=t_ms)

    frames = [picture(t) for t in range(0, 24_000, 200)]
    pools = Executors.create(image_threads=2, io_threads=1)

    async def process(run_id: str | None, seconds: float) -> str:
        clock, bus = SystemClock(), InMemoryEventBus()
        alerts = AlertService(bus=bus, store=store, clock=clock)
        await alerts.start()
        scheduler = InferenceScheduler(clock, concurrency={"fast": 1})
        manager = StreamManager(
            scheduler=scheduler, backend=TruthBackend(), bus=bus, frame_store=InMemoryFrameStore(),
            executors=pools, clock=clock, store=store, config=FAST_CONFIG,
        )  # fmt: skip

        def source(start_ms: int) -> ListSource:
            return ListSource(frames, live=True, interval_s=0.05, start_ms=start_ms)

        if run_id is None:
            run_id = (await manager.start(stream, asks, mode=RunMode.LIVE, source_factory=source)).run_id
        else:
            await manager.resume(stream, asks, run_id, source_factory=source)
        await asyncio.sleep(seconds)
        await manager.shutdown()
        await alerts.stop()
        await scheduler.aclose()
        return run_id

    async def found(run_id: str) -> list[int]:
        async with store.unit_of_work() as uow:
            return [e.start_ms for e in await uow.events.list_for_run(run_id) if e.kind is EventKind.ALERT]

    try:
        run_id = await process(None, 0.7)
        assert await found(run_id) == ([] if case == "still on" else [1000])
        await process(run_id, 2.0)
        assert await found(run_id) == [1000]
    finally:
        pools.shutdown()
