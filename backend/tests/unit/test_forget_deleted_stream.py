"""What a deleted stream and an ended run leave behind in memory: nothing.

`StreamManager._runtimes`, the per-stream watch locks, the scheduler's drop counts and the Prometheus
series keyed by a stream or run id used to live until the app restarted. A long-lived install
creates a stream or a run now and then, so each of them must go when its stream is deleted or its
run ends, without ever dropping what a running stream still needs.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.clock import FakeClock
from openspan03.domain.models import RunMode
from openspan03.errors import NotFound
from openspan03.metrics import Metrics, render
from openspan03.services.executors import Executors
from openspan03.services.persistence_writer import PersistenceWriter, WriterConfig
from openspan03.services.stream_runtime import Lifecycle
from tests.runtime_support import RED, T0, ListSource, scene_frames, seed, stream_and_asks
from tests.unit.api_support import (  # noqa: F401  # fixtures
    RED_Q,
    Api,
    api_fixture,
    assert_problem,
    clip_fixture,
    make_store_fixture,
)
from tests.unit.test_monitors import Rig, camera
from tests.unit.test_persistence_writer import rows, seeded
from tests.unit.test_stream_manager import manager_for


@pytest.fixture
def executors() -> Iterator[Executors]:
    pools = Executors.create(image_threads=2, io_threads=2)
    yield pools
    pools.shutdown()


def series(metrics: Metrics) -> str:
    return render(metrics.registry).decode()


def short_source() -> Any:
    return lambda s: ListSource(scene_frames(), live=True, interval_s=0.01)


# --- the manager forgets a deleted stream -------------------------------------------------------


async def test_a_deleted_streams_runtime_and_series_are_dropped(executors: Executors) -> None:
    metrics = Metrics()
    store = InMemoryStore()
    manager = manager_for(executors, store, metrics=metrics)
    ids = []
    for _ in range(25):  # a stream made and deleted now and then, over months
        stream, asks = stream_and_asks((RED,))
        await seed(store, stream, asks)
        await manager.start(stream, asks, mode=RunMode.LIVE, source_factory=short_source())
        runtime = manager.runtime(stream.id)
        assert runtime is not None
        await runtime.stop("stopped by user")
        metrics.effective_hz.labels(stream=stream.id).set(1.0)
        metrics.dropped_beats.labels(stream=stream.id).inc()
        metrics.source_reconnects.labels(stream=stream.id).inc()
        manager._scheduler.dropped[stream.id] = 3
        ids.append(stream.id)
    assert len(manager._runtimes) == 25  # kept after the stop: the stream is still there
    assert all(i in series(metrics) for i in ids)
    for stream_id in ids:
        assert manager.forget(stream_id) is True
    assert manager._runtimes == {}
    assert manager.statuses() == []
    assert manager._scheduler.dropped == {}
    text = series(metrics)
    assert not any(i in text for i in ids)  # no series of a deleted stream is left


async def test_a_running_streams_runtime_is_never_forgotten(executors: Executors) -> None:
    store = InMemoryStore()
    manager = manager_for(executors, store, metrics=Metrics())
    stream, asks = stream_and_asks((RED,))
    await seed(store, stream, asks)
    await manager.start(stream, asks, mode=RunMode.LIVE, source_factory=short_source())
    assert manager.forget(stream.id) is False
    assert manager.runtime(stream.id) is not None
    stopping = asyncio.create_task(manager.stop(stream.id))
    # A run that is stopping is not done: still kept, nothing half removed.
    assert manager.forget(stream.id) is False
    final = await stopping
    assert final.state is Lifecycle.STOPPED
    assert manager.forget(stream.id) is True
    assert manager.runtime(stream.id) is None
    assert manager.status(stream.id) is None
    with pytest.raises(NotFound):
        await manager.stop(stream.id)  # a late stop of a deleted stream: a clean 404, not a KeyError
    assert manager.forget(stream.id) is True  # twice is fine
    assert manager.forget("never-existed") is True


async def test_a_new_run_replaces_the_old_runtime_instead_of_adding_one(executors: Executors) -> None:
    store = InMemoryStore()
    manager = manager_for(executors, store)
    stream, asks = stream_and_asks((RED,))
    await seed(store, stream, asks)
    for _ in range(5):
        await manager.start(stream, asks, mode=RunMode.LIVE, source_factory=short_source())
        await manager.stop(stream.id)
    assert len(manager._runtimes) == 1


# --- a run's queue series goes with the run -----------------------------------------------------


async def test_the_persistence_queue_series_of_an_ended_run_is_dropped() -> None:
    metrics = Metrics()
    runs = []
    for _ in range(10):  # ten runs of one install
        store, run, ask_id = await seeded()
        writer = PersistenceWriter(
            store, run, live=False, config=WriterConfig(flush_interval_s=10), metrics=metrics
        )
        writer.start()
        await writer.add_decisions(rows(run, ask_id, range(0, 600, 200)))
        assert f'queue="persist:{run.id}"' in series(metrics)  # shown while the run goes
        await writer.close()
        await writer.add_decisions(rows(run, ask_id, range(1000, 1200, 200)))  # a late write
        runs.append(run.id)
    text = series(metrics)
    assert not any(f"persist:{r}" in text for r in runs)


async def test_an_aborted_run_drops_its_queue_series_too() -> None:
    metrics = Metrics()
    store, run, ask_id = await seeded()
    writer = PersistenceWriter(
        store, run, live=False, config=WriterConfig(flush_interval_s=10), metrics=metrics
    )
    writer.start()
    await writer.add_decisions(rows(run, ask_id, range(0, 600, 200)))
    await writer.abort()
    assert f"persist:{run.id}" not in series(metrics)


def test_forgetting_a_series_that_was_never_written_is_quiet() -> None:
    metrics = Metrics()
    metrics.forget_stream("nobody")
    metrics.forget_queue("persist:nothing")
    metrics.effective_hz.labels(stream="a").set(1)
    metrics.forget_stream("a")
    metrics.forget_stream("a")
    assert 'stream="a"' not in series(metrics)


# --- the routes: delete, and a start that arrives while it deletes -------------------------------


def test_delete_drops_the_lock_the_runtime_and_the_series(api: Api, clip: Path) -> None:
    sid, _run, _ = api.run_clip(clip, (RED_Q,))
    app: Any = api.client.app
    assert sid in app.state.watch_locks
    assert app.state.streams.runtime(sid) is not None  # the finished run is still shown
    app.state.metrics.effective_hz.labels(stream=sid).set(1.0)
    assert api.client.delete(f"/api/v1/streams/{sid}").status_code == 204
    assert sid not in app.state.watch_locks
    assert app.state.streams.runtime(sid) is None
    assert sid not in series(app.state.metrics)
    assert_problem(api.client.post(f"/api/v1/streams/{sid}/stop"), 404, "resource.not_found")
    assert_problem(api.client.post(f"/api/v1/streams/{sid}/start"), 404, "resource.not_found")
    assert app.state.streams.runtime(sid) is None  # nothing came back


def test_delete_leaves_a_running_stream_alone(api: Api, clip: Path) -> None:
    api.backend.delay_s = 0.2
    sid = api.file_stream(clip)["id"]
    api.seed_asks(sid, (RED_Q,))
    assert api.client.post(f"/api/v1/streams/{sid}/start", json={"mode": "live"}).status_code == 200
    app: Any = api.client.app
    assert_problem(api.client.delete(f"/api/v1/streams/{sid}"), 409, "stream.running")
    assert app.state.streams.runtime(sid) is not None
    assert sid in app.state.watch_locks  # a refused delete keeps the lock
    api.client.post(f"/api/v1/streams/{sid}/stop")


def test_a_start_that_waits_while_the_stream_is_deleted_is_a_404_and_starts_nothing(
    api: Api, clip: Path
) -> None:
    sid = api.file_stream(clip)["id"]
    api.seed_asks(sid, (RED_Q,))
    app: Any = api.client.app
    portal = api.client.portal
    assert portal is not None

    async def hold() -> asyncio.Lock:
        lock: asyncio.Lock = app.state.watch_locks.setdefault(sid, asyncio.Lock())
        await lock.acquire()
        return lock

    lock: asyncio.Lock = portal.call(hold)
    with ThreadPoolExecutor(2) as pool:
        deleting = pool.submit(api.client.delete, f"/api/v1/streams/{sid}")
        time.sleep(0.3)  # the delete queues for the lock first
        starting = pool.submit(api.client.post, f"/api/v1/streams/{sid}/start", json={"mode": "live"})
        time.sleep(0.3)  # the start has read the stream and queues behind it
        assert not deleting.done()
        assert not starting.done()
        portal.call(_release, lock)
        assert deleting.result(timeout=10).status_code == 204
        assert_problem(starting.result(timeout=10), 404, "resource.not_found")
    assert app.state.streams.runtime(sid) is None
    assert sid not in app.state.watch_locks
    assert api.client.get("/api/v1/streams").json() == []


def test_requests_for_a_stream_that_does_not_exist_leave_no_lock(api: Api) -> None:
    app: Any = api.client.app
    calls = [
        ("PATCH", "/api/v1/streams/nope1/asks/a", {"enabled": False}),
        ("DELETE", "/api/v1/streams/nope2/asks/a", None),
        ("DELETE", "/api/v1/streams/nope3", None),
        ("POST", "/api/v1/camera-templates/t/apply", {"stream_id": "nope4"}),
    ]
    for method, url, body in calls:
        assert_problem(api.client.request(method, url, json=body), 404, "resource.not_found")
    assert not {"nope1", "nope2", "nope3", "nope4"} & set(getattr(app.state, "watch_locks", {}))


async def _release(lock: asyncio.Lock) -> None:
    lock.release()


# --- the services that keep a per-stream entry of their own --------------------------------------


async def test_forget_calls_the_hooks_of_the_services_with_a_per_stream_entry(executors: Executors) -> None:
    manager = manager_for(executors, InMemoryStore())
    seen: list[str] = []
    manager.on_forget.append(seen.append)
    assert manager.forget("s1") is True
    assert seen == ["s1"]
    stream, asks = stream_and_asks((RED,))
    store = InMemoryStore()
    await seed(store, stream, asks)
    running = manager_for(executors, store)
    running.on_forget.append(seen.append)
    await running.start(stream, asks, mode=RunMode.LIVE, source_factory=short_source())
    assert running.forget(stream.id) is False  # a run that goes on keeps everything, hooks included
    assert seen == ["s1"]
    await running.stop(stream.id)


def test_delete_drops_the_alert_count_and_the_memory_status_lock(api: Api, clip: Path) -> None:
    sid, _run, _ = api.run_clip(clip, (RED_Q,))
    app: Any = api.client.app
    app.state.alerts.lost_by_stream[sid] = 2
    app.state.memory._status_locks[sid] = asyncio.Lock()
    other = "another-stream"
    app.state.alerts.lost_by_stream[other] = 1
    assert api.client.delete(f"/api/v1/streams/{sid}").status_code == 204
    assert sid not in app.state.alerts.lost_by_stream
    assert sid not in app.state.memory._status_locks
    assert app.state.alerts.lost_by_stream[other] == 1  # only the deleted stream's entry goes


async def test_the_monitor_finds_its_stream_deleted_and_leaves_nothing_behind() -> None:
    """The monitor read the stream, then it was deleted before the monitor took the lock: no run is
    started, and neither its lock nor its state is kept."""
    rig = Rig(FakeClock(T0))
    try:
        stream = await camera(rig.store)
        async with rig.store.unit_of_work() as uow:
            await uow.streams.delete(stream.id)
            await uow.commit()
        await rig.monitors._launch(stream, rig.monitors._state(stream.id))
        assert rig.manager.runtime(stream.id) is None
        assert stream.id not in rig.monitors.locks
        assert stream.id not in rig.monitors._states
        await rig.monitors.reconcile()  # a pass afterwards has nothing to do and leaves nothing
        assert rig.monitors.locks == {}
        assert rig.monitors._states == {}
    finally:
        await rig.close()
