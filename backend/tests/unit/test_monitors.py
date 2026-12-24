"""Monitors (task 5.4): schedules (pure), the monitor service on a FakeClock, and the
routes: an enabled monitor comes back by itself after an app restart.

Sources here are drawn frames (exact logic of starting, stopping and resuming); the
monitor on a real RTSP feed is tests/integration/test_live_api_real.py.
"""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.storage.fake import InMemoryFrameStore
from openspan03.api.app import EngineOverrides, create_app
from openspan03.api.schemas import StreamStatusOut
from openspan03.clock import FakeClock, SystemClock
from openspan03.config import Settings
from openspan03.domain.ask_rules import analyse
from openspan03.domain.models import Ask, Run, RunMode, Stream, StreamKind, new_id
from openspan03.errors import FastProviderMissing
from openspan03.ports.sources import Frame
from openspan03.services.executors import Executors
from openspan03.services.inference_scheduler import InferenceScheduler
from openspan03.services.monitors import (
    OUTSIDE_SCHEDULE,
    MonitorConfig,
    MonitorSchedule,
    MonitorService,
    TimeWindow,
    in_schedule,
    next_change,
)
from openspan03.services.stream_manager import StreamManager
from openspan03.services.stream_runtime import Lifecycle, SourceFactory, StreamStatus
from tests.runtime_support import FAST_CONFIG, T0, TruthBackend, draw, jpeg_of
from tests.unit.api_support import PASSWORD, RED_Q, Api, assert_problem

BERLIN = "Europe/Berlin"


def at(text: str) -> datetime:
    return datetime.fromisoformat(text)


# --- schedules ------------------------------------------------------------------------------


def test_always_is_always_inside() -> None:
    s = MonitorSchedule()
    assert in_schedule(s, T0)
    assert next_change(s, T0) is None


def test_daily_window_in_a_time_zone() -> None:
    s = MonitorSchedule(mode="windows", timezone=BERLIN, windows=[TimeWindow(start="08:00", end="18:00")])
    # 2026-01-05 is a Monday; Berlin is UTC+1 in January
    assert not in_schedule(s, at("2026-01-05T06:59:59+00:00"))
    assert in_schedule(s, at("2026-01-05T07:00:00+00:00"))
    assert in_schedule(s, at("2026-01-05T16:59:59+00:00"))
    assert not in_schedule(s, at("2026-01-05T17:00:00+00:00"))
    assert next_change(s, at("2026-01-05T06:00:00+00:00")) == at("2026-01-05T07:00:00+00:00")
    assert next_change(s, at("2026-01-05T12:00:00+00:00")) == at("2026-01-05T17:00:00+00:00")
    # summer time: UTC+2
    assert in_schedule(s, at("2026-07-06T06:00:00+00:00"))
    assert not in_schedule(s, at("2026-07-06T16:00:00+00:00"))


def test_a_window_that_starts_in_the_hour_the_clocks_skip_opens_when_that_hour_is_over() -> None:
    # Berlin, 2026-03-29: 02:00 CET is followed by 03:00 CEST (01:00 UTC)
    s = MonitorSchedule(mode="windows", timezone=BERLIN, windows=[TimeWindow(start="02:30", end="03:15")])
    assert not in_schedule(s, at("2026-03-29T00:59:00+00:00"))
    assert in_schedule(s, at("2026-03-29T01:00:00+00:00"))
    assert in_schedule(s, at("2026-03-29T01:14:00+00:00"))
    assert not in_schedule(s, at("2026-03-29T01:15:00+00:00"))
    assert next_change(s, at("2026-03-29T00:00:00+00:00")) == at("2026-03-29T01:00:00+00:00")
    long = MonitorSchedule(mode="windows", timezone=BERLIN, windows=[TimeWindow(start="02:30", end="06:00")])
    assert in_schedule(long, at("2026-03-29T01:00:00+00:00"))  # not half an hour late


def test_a_window_in_the_hour_the_clocks_repeat_opens_once() -> None:
    # Berlin, 2026-10-25: 03:00 CEST is followed by 02:00 CET (01:00 UTC), 02:30 comes twice
    s = MonitorSchedule(mode="windows", timezone=BERLIN, windows=[TimeWindow(start="02:30", end="03:15")])
    start = at("2026-10-25T00:00:00+00:00")
    inside = [m for m in range(180) if in_schedule(s, start + timedelta(minutes=m))]
    assert inside == list(range(30, 135))  # from the first 02:30 to 03:15, without a gap


def test_overnight_window_on_given_days() -> None:
    s = MonitorSchedule.model_validate(
        {"mode": "windows", "windows": [{"days": ["fri"], "start": "22:00", "end": "06:00"}]}
    )
    fri = datetime(2026, 1, 9, tzinfo=UTC)  # a Friday
    assert not in_schedule(s, fri + timedelta(hours=21))
    assert in_schedule(s, fri + timedelta(hours=23))
    assert in_schedule(s, fri + timedelta(days=1, hours=5))  # Saturday morning, still Friday's window
    assert not in_schedule(s, fri + timedelta(days=1, hours=23))  # no Saturday window
    assert next_change(s, fri + timedelta(days=1, hours=7)) == fri + timedelta(days=7, hours=22)


def test_schedule_validation() -> None:
    with pytest.raises(ValueError, match="time zone"):
        MonitorSchedule(timezone="Mars/Olympus")
    with pytest.raises(ValueError, match="pattern"):
        TimeWindow(start="25:00", end="06:00")
    with pytest.raises(ValueError, match="Input should be"):
        TimeWindow.model_validate({"days": ["someday"], "start": "01:00", "end": "02:00"})


def test_stored_config_round_trip_and_bad_data() -> None:
    config = MonitorConfig(
        enabled=True,
        schedule=MonitorSchedule(mode="windows", windows=[TimeWindow(start="01:00", end="02:00")]),
    )
    stream = Stream(
        id="s", name="cam", kind=StreamKind.RTSP, uri="rtsp://cam/x", schedule=config.stored(), created_at=T0
    )
    assert MonitorConfig.of(stream) == config
    broken = stream.model_copy(update={"schedule": {"enabled": True, "timezone": "Nowhere/Land"}})
    assert MonitorConfig.of(broken) == MonitorConfig(enabled=True)  # falls back to always
    assert MonitorConfig.of(stream.model_copy(update={"schedule": None})).enabled is False


# --- the service ------------------------------------------------------------------------------


class EndlessSource:
    """A live camera that never ends: drawn frames at 5 fps until closed."""

    supervises_stalls = True

    def __init__(self, start_ms: int) -> None:
        self.start_ms = start_ms
        self.closed = asyncio.Event()

    @property
    def live(self) -> bool:
        return True

    async def frames(self) -> AsyncIterator[Frame]:
        t = self.start_ms
        seq = 0
        jpeg = jpeg_of(draw(1000))
        while not self.closed.is_set():
            yield Frame(seq, t, T0, 320, 240, jpeg)
            seq += 1
            t += 200
            await asyncio.sleep(0.02)

    async def close(self) -> None:
        self.closed.set()

    def set_status_listener(self, listener: Any) -> None:
        pass

    @property
    def status(self) -> Any:
        return None


def endless(stream: Stream) -> SourceFactory:
    return EndlessSource


async def camera(
    store: InMemoryStore, schedule: MonitorSchedule | None = None, *, enabled: bool = True
) -> Stream:
    config = MonitorConfig(enabled=enabled, schedule=schedule or MonitorSchedule())
    stream = Stream(
        id=new_id(), name=f"cam {new_id()[-6:]}", kind=StreamKind.RTSP, uri="rtsp://cam.example/x",
        schedule=config.stored(), created_at=T0,
    )  # fmt: skip
    ask = Ask(id=new_id(), stream_id=stream.id, question=RED_Q, spec=analyse(RED_Q).spec, created_at=T0)
    async with store.unit_of_work() as uow:
        await uow.streams.add(stream)
        await uow.asks.add(ask)
        await uow.commit()
    return stream


class Rig:
    def __init__(self, clock: FakeClock) -> None:
        self.store = InMemoryStore()
        self.bus = InMemoryEventBus()
        self.pools = Executors.create(image_threads=2, io_threads=1)
        self.scheduler = InferenceScheduler(SystemClock(), concurrency={"fast": 1})
        self.manager = StreamManager(
            scheduler=self.scheduler, backend=TruthBackend(), bus=self.bus, frame_store=InMemoryFrameStore(),
            executors=self.pools, clock=SystemClock(), store=self.store, config=FAST_CONFIG,
        )  # fmt: skip
        self.monitors = MonitorService(
            store=self.store, streams=self.manager, bus=self.bus, clock=clock, locks={},
            source_factory=endless, backoff_base_s=10, rng=_Half(),
        )  # fmt: skip

    async def close(self) -> None:
        await self.manager.shutdown()
        await self.scheduler.aclose()
        self.pools.shutdown()


class _Half(random.Random):
    def random(self) -> float:
        return 1.0  # no jitter: delay * (0.5 + 0.5)


def run_of(rig: Rig, stream_id: str) -> str:
    runtime = rig.manager.runtime(stream_id)
    assert runtime is not None
    return runtime.run_id


def running(rig: Rig, stream_id: str) -> bool:
    runtime = rig.manager.runtime(stream_id)
    return runtime is not None and not runtime.done


async def test_window_stops_and_restarts_at_the_boundary() -> None:
    clock = FakeClock(at("2026-01-05T07:59:00+01:00"))  # Monday, a minute before the window
    rig = Rig(clock)
    try:
        schedule = MonitorSchedule(
            mode="windows", timezone=BERLIN, windows=[TimeWindow(start="08:00", end="09:00")]
        )
        stream = await camera(rig.store, schedule)
        await rig.monitors.reconcile()
        assert not running(rig, stream.id)
        async with rig.store.unit_of_work() as uow:
            health = rig.monitors.health(stream, None, await uow.asks.list_for_stream(stream.id))
        assert health.state == "scheduled"
        assert health.next_change == at("2026-01-05T08:00:00+01:00")
        clock.advance(60)  # 08:00: the window opens
        await rig.monitors.reconcile()
        assert running(rig, stream.id)
        await asyncio.sleep(0.2)  # the run gets going
        first_run = run_of(rig, stream.id)
        clock.advance(3600)  # 09:00: it closes
        await rig.monitors.reconcile()
        runtime = rig.manager.runtime(stream.id)
        assert runtime is not None
        assert runtime.done
        assert runtime.reason == OUTSIDE_SCHEDULE
        clock.advance(23 * 3600)  # Tuesday 08:00: a new run starts
        await rig.monitors.reconcile()
        assert running(rig, stream.id)
        assert run_of(rig, stream.id) != first_run
        assert rig.monitors.health(stream, None, []).restarts == 2
    finally:
        await rig.close()


async def test_user_stop_holds_and_failures_back_off() -> None:
    clock = FakeClock(T0)
    rig = Rig(clock)
    try:
        stream = await camera(rig.store)
        await rig.monitors.reconcile()
        assert running(rig, stream.id)
        await asyncio.sleep(0.2)
        await rig.manager.stop(stream.id)  # the stop route's default reason
        await rig.monitors.reconcile()
        assert not running(rig, stream.id)
        assert rig.monitors.health(stream, None, []).state == "stopped"
        rig.monitors.changed(stream.id)  # switched off and on again (PATCH)
        await rig.monitors.reconcile()
        assert running(rig, stream.id)
        await asyncio.sleep(0.2)
        # the run fails by itself: the monitor waits 10 s, then 20 s, ...
        await rig.manager.stop(stream.id, reason="source failed")
        await rig.monitors.reconcile()
        assert not running(rig, stream.id)
        health = rig.monitors.health(
            stream,
            None,
            [Ask(id="a", stream_id=stream.id, question="q", spec=analyse(RED_Q).spec, created_at=T0)],
        )
        assert health.state == "waiting"
        assert health.retry_in_s == 10.0
        clock.advance(9)
        await rig.monitors.reconcile()
        assert not running(rig, stream.id)
        clock.advance(2)
        await rig.monitors.reconcile()
        assert running(rig, stream.id)
    finally:
        await rig.close()


async def test_the_backoff_stays_at_its_maximum_after_a_thousand_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FakeClock(T0)
    rig = Rig(clock)
    rig.monitors.backoff_base_s = 5.0  # a float, as in the app
    try:
        stream = await camera(rig.store)
        await rig.monitors.reconcile()
        await asyncio.sleep(0.2)
        state = rig.monitors._states[stream.id]
        state.failures = 1100
        await rig.manager.stop(stream.id, reason="source failed")  # a run that ended by itself
        await rig.monitors.reconcile()
        assert state.retry_at == clock.monotonic() + 300
        starts = 0

        async def refused(*_: Any, **__: Any) -> StreamStatus:
            nonlocal starts
            starts += 1
            raise FastProviderMissing("no fast model")

        monkeypatch.setattr(rig.manager, "start", refused)
        clock.advance(300)
        for _ in range(12):  # a minute of ticks: one attempt, then the wait
            await rig.monitors.reconcile()
            clock.advance(5)
        assert starts == 1
    finally:
        await rig.close()


async def test_switching_on_a_camera_that_was_started_and_stopped_by_hand_starts_it() -> None:
    rig = Rig(FakeClock(T0))
    try:
        stream = await camera(rig.store, enabled=False)
        async with rig.store.unit_of_work() as uow:
            asks = await uow.asks.list_for_stream(stream.id)
        await rig.manager.start(stream, asks, mode=RunMode.LIVE, source_factory=EndlessSource)
        await asyncio.sleep(0.2)
        await rig.manager.stop(stream.id)
        on = stream.model_copy(update={"schedule": MonitorConfig(enabled=True).stored()})
        async with rig.store.unit_of_work() as uow:
            await uow.streams.update(on)
            await uow.commit()
        rig.monitors.changed(stream.id)  # PATCH enabled=true
        await rig.monitors.reconcile([stream.id])
        assert running(rig, stream.id)
        await asyncio.sleep(0.2)
        await rig.manager.stop(stream.id)  # and a stop after that holds
        await rig.monitors.reconcile()
        assert not running(rig, stream.id)
    finally:
        await rig.close()


async def test_a_user_stop_holds_after_the_run_was_resumed() -> None:
    """Disabling the only ask ends the run and enabling it resumes the same run: the stop of the
    resumed run is a new one, though its run id was seen before."""
    clock = FakeClock(T0)
    rig = Rig(clock)
    try:
        rig.manager._sources = lambda *_: EndlessSource  # what a resume opens
        stream = await camera(rig.store)
        await rig.monitors.reconcile()
        await asyncio.sleep(0.2)
        first = run_of(rig, stream.id)
        async with rig.store.unit_of_work() as uow:
            asks = await uow.asks.list_for_stream(stream.id)
        for enabled in (False, True):
            changed = [a.model_copy(update={"enabled": enabled}) for a in asks]
            async with rig.store.unit_of_work() as uow:
                await uow.asks.update(changed[0])
                await uow.commit()
            await rig.manager.apply_asks(stream, changed, first)
            await rig.monitors.reconcile()  # the 5 s tick
        await asyncio.sleep(0.2)
        assert run_of(rig, stream.id) == first
        clock.advance(600)  # no backoff is left
        await rig.manager.stop(stream.id)
        await rig.monitors.reconcile()
        assert not running(rig, stream.id)
        assert rig.monitors.health(stream, None, asks).state == "stopped"
    finally:
        await rig.close()


async def test_a_camera_whose_question_is_being_deleted_does_not_hold_up_the_others() -> None:
    rig = Rig(FakeClock(T0))
    try:
        busy, other = await camera(rig.store), await camera(rig.store)
        async with rig.monitors.locks.setdefault(
            busy.id, asyncio.Lock()
        ):  # what the delete route holds, for as long as the delete takes
            await asyncio.wait_for(rig.monitors.reconcile(), 2)
            assert running(rig, other.id)
            assert not running(rig, busy.id)
        await rig.monitors.reconcile()  # the next tick
        assert running(rig, busy.id)
    finally:
        await rig.close()


async def test_disabled_monitors_and_streams_without_asks_are_left_alone() -> None:
    rig = Rig(FakeClock(T0))
    try:
        off = await camera(rig.store, enabled=False)
        bare = await camera(rig.store)
        async with rig.store.unit_of_work() as uow:
            for a in await uow.asks.list_for_stream(bare.id):
                await uow.asks.delete(a.id)
            await uow.commit()
        await rig.monitors.reconcile()
        assert not running(rig, off.id)
        assert not running(rig, bare.id)
        assert rig.monitors.health(off, None, []).state == "off"
        assert rig.monitors.health(bare, None, []).reason == "no_asks"
    finally:
        await rig.close()


def test_source_outages_are_counted_per_run() -> None:
    rig = Rig(FakeClock())
    monitors = rig.monitors

    def status(run: str, state: Lifecycle, reason: str | None) -> StreamStatus:
        return StreamStatus("s", run, RunMode.LIVE, state, reason, {}, 0.0, 0.0, 0.0, None)

    for s in (
        status("r1", Lifecycle.RUNNING, None),
        status("r1", Lifecycle.DEGRADED, "source unreachable: refused"),
        status("r1", Lifecycle.DEGRADED, "source unreachable: refused; deep endpoint down"),
        status("r1", Lifecycle.RUNNING, None),
        status("r1", Lifecycle.DEGRADED, "source stalled: no frame"),
        status("r1", Lifecycle.DEGRADED, "deep endpoint down"),  # not the source
    ):
        monitors.observe(s)
    assert monitors._states["s"].outages == 2
    monitors.observe(status("r2", Lifecycle.RUNNING, None))
    assert monitors._states["s"].outages == 0
    rig.pools.shutdown()


# --- runs the restart leaves open ------------------------------------------------------------


async def open_run(
    store: InMemoryStore, stream: Stream, mode: RunMode = RunMode.LIVE, *, at: datetime = T0
) -> str:
    run = Run(id=new_id(), stream_id=stream.id, mode=mode, started_at=at, stats={"frames": 40})
    async with store.unit_of_work() as uow:
        await uow.runs.add(run)
        await uow.commit()
    return run.id


async def ended(store: InMemoryStore, run_id: str) -> Run:
    async with store.unit_of_work() as uow:
        run = await uow.runs.get(run_id)
    assert run is not None
    return run


async def test_a_run_that_will_not_be_resumed_is_ended_when_the_app_starts() -> None:
    """A graceful shutdown leaves a live run open so that a monitored camera resumes it (one
    history across a deploy). A stream that was started by hand, without its monitor, is not
    resumed: its run row must not stay open for ever (status 'interrupted', stop answering 409)."""
    rig = Rig(FakeClock(T0))
    try:
        watched = await camera(rig.store)  # monitor on: its run is resumed
        by_hand = await camera(rig.store, enabled=False)  # monitor off: started with POST .../start
        resumed_run = await open_run(rig.store, watched, at=T0 + timedelta(minutes=1))  # the newest
        hand_run = await open_run(rig.store, by_hand)
        batch_run = await open_run(rig.store, watched, RunMode.BATCH)  # a batch run is never resumed
        stale_run = await open_run(rig.store, watched, at=T0 - timedelta(hours=1))  # not the latest
        await rig.monitors.close_orphaned_runs()
        assert (await ended(rig.store, resumed_run)).ended_at is None
        for rid in (hand_run, batch_run, stale_run):
            run = await ended(rig.store, rid)
            assert run.ended_at is not None, rid
            assert run.stats["ended_by_restart"] == 1
            assert run.stats["frames"] == 40  # what the run had is kept
    finally:
        await rig.close()


async def test_a_monitor_that_is_on_still_resumes_its_run_after_the_cleanup() -> None:
    rig = Rig(FakeClock(T0))
    try:
        watched = await camera(rig.store)
        run_id = await open_run(rig.store, watched)
        await rig.monitors.start()
        await asyncio.sleep(0.3)
        assert run_of(rig, watched.id) == run_id
        await rig.monitors.stop()
    finally:
        await rig.close()


async def test_a_dead_database_at_start_does_not_stop_the_start_and_the_cleanup_is_retried() -> None:
    rig = Rig(FakeClock(T0))
    try:
        by_hand = await camera(rig.store, enabled=False)
        run_id = await open_run(rig.store, by_hand)
        rig.store.healthy = False
        await rig.monitors.start()  # must not raise
        await rig.monitors.stop()
        rig.store.healthy = True
        assert (await ended(rig.store, run_id)).ended_at is None  # nothing could be done while it was down
        await rig.monitors._close_orphans_once()
        assert (await ended(rig.store, run_id)).ended_at is not None
    finally:
        await rig.close()


async def test_a_run_that_is_running_now_is_not_an_orphan() -> None:
    rig = Rig(FakeClock(T0))
    try:
        stream = await camera(rig.store)
        await rig.monitors.reconcile()  # the monitor starts it
        await asyncio.sleep(0.2)
        run_id = run_of(rig, stream.id)
        async with rig.store.unit_of_work() as uow:  # the user switched the monitor off in the meantime
            await uow.streams.update(
                stream.model_copy(update={"schedule": MonitorConfig(enabled=False).stored()})
            )
            await uow.commit()
        assert await rig.monitors.close_orphaned_runs() == 0
        assert (await ended(rig.store, run_id)).ended_at is None
    finally:
        await rig.close()


def test_the_status_of_a_run_ended_by_a_restart_says_why() -> None:
    run = Run(
        id="r", stream_id="s", mode=RunMode.LIVE, started_at=T0, ended_at=T0 + timedelta(seconds=5),
        stats={"frames": 3, "ended_by_restart": 1},
    )  # fmt: skip
    out = StreamStatusOut.of_stored("s", run)
    assert (out.state, out.reason_code) == ("stopped", "restart_not_watching")
    assert out.detail == "The app restarted and this stream is not set to keep watching, so its run ended."
    plain = StreamStatusOut.of_stored("s", run.model_copy(update={"stats": {"frames": 3}}))
    assert plain.reason_code == "ended"


# --- through the API: restart the app, the monitor comes back -------------------------------


def make_client(data_dir: Path, store: InMemoryStore) -> TestClient:
    app = create_app(
        Settings(fast_url="http://127.0.0.1:9", data_dir=data_dir, monitor_tick_s=0.1),
        store=store,
        clock=SystemClock(),
        engine=EngineOverrides(
            decision_backend=TruthBackend(), runtime_config=FAST_CONFIG, monitor_source_factory=endless
        ),
    )
    return TestClient(app)


def wait_state(
    client: TestClient, stream_id: str, states: set[str], timeout_s: float = 15.0
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    body: dict[str, Any] = {}
    while time.monotonic() < deadline:
        body = client.get(f"/api/v1/streams/{stream_id}/monitor").json()
        if body["health"]["state"] in states:
            return body
        time.sleep(0.05)
    raise AssertionError(f"monitor not in {states}: {body}")


def test_enabled_monitors_come_back_after_a_crash_and_a_restart(tmp_path: Path) -> None:
    store = InMemoryStore()
    with make_client(tmp_path, store) as c:
        Api(c, store, tmp_path, TruthBackend()).login()
        created = {"name": "gate", "kind": "rtsp", "uri": "rtsp://cam.example/x"}
        sid = c.post("/api/v1/streams", json=created).json()["id"]
        assert c.post(f"/api/v1/streams/{sid}/asks", json={"question": RED_Q}).status_code == 201
        assert c.get(f"/api/v1/streams/{sid}/monitor").json()["health"]["state"] == "off"
        patch = {"enabled": True, "cadence_preset": "eco", "retention_days": 7}
        r = c.patch(f"/api/v1/streams/{sid}/monitor", json=patch)
        assert r.status_code == 200, r.text
        body = wait_state(c, sid, {"running"})
        assert (body["enabled"], body["cadence_preset"], body["retention_days"]) == (True, "eco", 7)
        crashed_run = body["health"]["run_id"]
        assert body["health"]["last_frame_age_s"] is not None
        assert [m["stream_id"] for m in c.get("/api/v1/monitors").json()] == [sid]
        runtime = c.app.state.streams.runtime(sid)  # type: ignore[attr-defined]
        deadline = time.monotonic() + 10  # the writer has stored the run (it writes it lazily)
        while crashed_run not in store.tables["runs"] and time.monotonic() < deadline:
            time.sleep(0.05)
        assert c.portal is not None
        c.portal.call(runtime.kill)  # a crash: nothing flushed, the run never ended
    # a new process on the same database: the monitor resumes the crashed run
    with make_client(tmp_path, store) as c:
        c.post("/api/v1/auth/login", json={"password": PASSWORD})
        body = wait_state(c, sid, {"running"})
        assert body["health"]["run_id"] == crashed_run
    # a clean restart (a deploy) leaves the run open too: the monitor resumes the same run,
    # so a camera's history does not split at every deploy
    with make_client(tmp_path, store) as c:
        c.post("/api/v1/auth/login", json={"password": PASSWORD})
        body = wait_state(c, sid, {"running"})
        assert body["health"]["run_id"] == crashed_run
        # switching it off stops the stream
        body = c.patch(f"/api/v1/streams/{sid}/monitor", json={"enabled": False}).json()
        assert body["health"]["state"] == "off"
        assert c.get(f"/api/v1/streams/{sid}/status").json()["state"] == "stopped"


def test_switching_off_stops_a_stream_started_by_hand(tmp_path: Path) -> None:
    """The Monitors page shows such a stream as on; one switch-off must stop it."""
    store = InMemoryStore()
    with make_client(tmp_path, store) as c:
        Api(c, store, tmp_path, TruthBackend()).login()
        created = {"name": "gate", "kind": "rtsp", "uri": "rtsp://cam.example/x"}
        sid = c.post("/api/v1/streams", json=created).json()["id"]
        assert c.post(f"/api/v1/streams/{sid}/asks", json={"question": RED_Q}).status_code == 201
        assert c.post(f"/api/v1/streams/{sid}/start", json={}).status_code == 200
        assert c.get(f"/api/v1/streams/{sid}/monitor").json()["enabled"] is False
        assert c.get(f"/api/v1/streams/{sid}/status").json()["state"] != "stopped"
        body = c.patch(f"/api/v1/streams/{sid}/monitor", json={"enabled": False}).json()
        assert body["enabled"] is False
        assert c.get(f"/api/v1/streams/{sid}/status").json()["state"] == "stopped"
        # a change that does not name `enabled` leaves a hand-started run alone
        assert c.post(f"/api/v1/streams/{sid}/start", json={}).status_code == 200
        c.patch(f"/api/v1/streams/{sid}/monitor", json={"cadence_preset": "eco"})
        assert c.get(f"/api/v1/streams/{sid}/status").json()["state"] != "stopped"


def test_monitor_routes_validate(tmp_path: Path) -> None:
    store = InMemoryStore()
    with make_client(tmp_path, store) as c:
        Api(c, store, tmp_path, TruthBackend()).login()
        push = c.post("/api/v1/streams", json={"name": "web", "kind": "push"}).json()["id"]
        assert_problem(c.get(f"/api/v1/streams/{push}/monitor"), 422, "stream.kind_unsupported")
        assert_problem(c.get("/api/v1/streams/nope/monitor"), 404, "resource.not_found")
        cam = c.post(
            "/api/v1/streams", json={"name": "cam", "kind": "rtsp", "uri": "rtsp://cam.example/x"}
        ).json()["id"]
        bad = {"schedule": {"mode": "windows", "timezone": "Nowhere/Land", "windows": []}}
        assert_problem(c.patch(f"/api/v1/streams/{cam}/monitor", json=bad), 422, "request.invalid")
        assert_problem(
            c.patch(f"/api/v1/streams/{cam}/monitor", json={"enabled": None}), 422, "request.invalid"
        )
        good = {
            "schedule": {
                "mode": "windows",
                "timezone": BERLIN,
                "windows": [{"start": "08:00", "end": "18:00", "days": ["mon"]}],
            }
        }
        body = c.patch(f"/api/v1/streams/{cam}/monitor", json=good).json()
        assert body["schedule"]["windows"][0]["days"] == ["mon"]
        assert c.get(f"/api/v1/streams/{cam}").json()["schedule"]["timezone"] == BERLIN
