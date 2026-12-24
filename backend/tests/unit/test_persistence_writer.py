"""The batching persistence writer and crash safety on the in-memory store (task 2.13).

The same behaviour against PostgreSQL, with a real outage, is in
tests/integration/test_runtime_chaos.py.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from types import TracebackType
from typing import Any

import pytest

from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.domain.models import Decision, Event, EventKind, Run, RunMode
from openspan03.errors import DatabaseUnavailable
from openspan03.ports.repositories import UnitOfWork
from openspan03.services.executors import Executors
from openspan03.services.persistence_writer import PersistenceWriter, WriterConfig
from openspan03.services.stream_manager import StreamManager
from openspan03.services.stream_runtime import Lifecycle, StreamRuntime
from tests.runtime_support import (
    FAST_CONFIG,
    RED,
    T0,
    ListSource,
    TruthBackend,
    make_deps,
    new_run,
    queued,
    read_all,
    runtime_asks,
    scene_frames,
    seed,
    stream_and_asks,
)


class _FlakyUow:
    def __init__(self, store: FlakyStore) -> None:
        self._store = store
        self._inner = store.inner.unit_of_work()

    async def __aenter__(self) -> Any:
        if self._store.down:
            raise DatabaseUnavailable("cannot connect: test")
        await self._inner.__aenter__()
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        await self._inner.__aexit__(exc_type, exc, tb)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def commit(self) -> None:
        if self._store.delay_s:
            await asyncio.sleep(self._store.delay_s)
        if self._store.down:
            raise DatabaseUnavailable("connection lost: test")
        self._store.commits += 1
        await self._inner.commit()


class FlakyStore:
    """InMemoryStore that can be down or slow."""

    def __init__(self) -> None:
        self.inner = InMemoryStore()
        self.down = False
        self.delay_s = 0.0
        self.commits = 0

    def unit_of_work(self) -> UnitOfWork:
        return _FlakyUow(self)

    async def ping(self) -> None:
        if self.down:
            raise DatabaseUnavailable("down")

    async def close(self) -> None:
        pass


@pytest.fixture
def executors() -> Iterator[Executors]:
    pools = Executors.create(image_threads=2, io_threads=2)
    yield pools
    pools.shutdown()


async def seeded() -> tuple[FlakyStore, Run, str]:
    store = FlakyStore()
    stream, asks = stream_and_asks((RED,))
    await seed(store.inner, stream, asks)
    run = new_run(stream)
    return store, run, asks[0].id


def rows(run: Run, ask_id: str, times: range) -> list[Decision]:
    return [
        Decision(
            run_id=run.id,
            ask_id=ask_id,
            t_media_ms=t,
            wall_time=T0 + timedelta(milliseconds=t),
            answer="yes",
            confidence=0.9,
            probs={"yes": 0.9, "no": 0.1},
            state="on",
            latency_ms=1.0,
        )
        for t in times
    ]


async def count(store: FlakyStore, run: Run) -> int:
    return len(await read_all(store.inner, lambda u: u.decisions.in_range(run.id)))


async def test_flushes_every_n_rows_and_every_interval() -> None:
    store, run, ask_id = await seeded()
    writer = PersistenceWriter(
        store, run, live=False, config=WriterConfig(flush_rows=10, flush_interval_s=0.2)
    )
    writer.start()
    await writer.add_decisions(rows(run, ask_id, range(0, 2000, 200)))  # 10 rows: a full batch
    await asyncio.sleep(0.05)
    assert await count(store, run) == 10
    await writer.add_decisions(rows(run, ask_id, range(2000, 2600, 200)))  # 3 rows: wait for the timer
    await asyncio.sleep(0.05)
    assert await count(store, run) == 10
    await asyncio.sleep(0.3)
    assert await count(store, run) == 13
    await writer.close()
    assert writer.stats.written_rows == 13
    assert await read_all(store.inner, lambda u: u.runs.get(run.id)) == run


async def test_close_flushes_and_replays_add_nothing_twice() -> None:
    store, run, ask_id = await seeded()
    writer = PersistenceWriter(store, run, live=False, config=WriterConfig(flush_interval_s=10))
    writer.start()
    await writer.add_decisions(rows(run, ask_id, range(0, 1000, 200)))
    await writer.close()
    assert await count(store, run) == 5
    again = PersistenceWriter(store, run, live=False)
    again.start()
    await again.add_decisions(rows(run, ask_id, range(0, 2000, 200)))  # a replay plus new rows
    await again.close()
    assert await count(store, run) == 10
    assert again.stats.written_rows == 5
    assert again.stats.skipped_rows == 5


async def test_database_down_keeps_rows_retries_and_reports() -> None:
    store, run, ask_id = await seeded()
    health: list[str | None] = []
    writer = PersistenceWriter(
        store,
        run,
        live=True,
        config=WriterConfig(flush_rows=5, flush_interval_s=0.05, retry_base_s=0.01, retry_max_s=0.05),
        on_health=health.append,
    )
    store.down = True
    writer.start()
    await writer.add_decisions(rows(run, ask_id, range(0, 2000, 200)))
    await asyncio.sleep(0.2)
    assert writer.down_reason is not None
    assert "database unavailable" in writer.down_reason
    assert writer.stats.failures >= 2
    assert writer.pending_rows == 10
    store.down = False
    await asyncio.sleep(0.2)
    assert writer.down_reason is None
    assert await count(store, run) == 10
    assert health[0] is not None
    assert health[-1] is None
    assert len(health) == 2  # one report per change, not per retry
    await writer.close()


async def test_rows_of_an_ask_deleted_mid_run_are_dropped_not_retried_forever() -> None:
    store = FlakyStore()
    stream, asks = stream_and_asks((RED, RED))
    await seed(store.inner, stream, asks)
    run = new_run(stream)
    gone, kept = asks[0].id, asks[1].id
    writer = PersistenceWriter(
        store, run, live=True, config=WriterConfig(flush_interval_s=0.02, retry_base_s=0.01, retry_max_s=0.02)
    )
    writer.start()
    async with store.inner.unit_of_work() as uow:  # DELETE /asks/{id} while the beat is in flight
        await uow.asks.delete(gone)
        await uow.commit()
    await writer.add_decisions(rows(run, gone, range(0, 400, 200)) + rows(run, kept, range(0, 400, 200)))
    await writer.add_event(
        Event(id="ev", run_id=run.id, ask_id=gone, kind=EventKind.STATE_CHANGE, to_state="on", start_ms=0)
    )
    await asyncio.sleep(0.2)
    assert await count(store, run) == 2  # the surviving ask's rows are stored
    assert writer.pending_rows == 0
    assert writer.down_reason is None
    await writer.close()
    assert writer.stats.lost_rows == 0


async def test_live_mode_drops_oldest_rows_when_full_and_counts_them() -> None:
    store, run, ask_id = await seeded()
    store.down = True
    writer = PersistenceWriter(
        store,
        run,
        live=True,
        config=WriterConfig(flush_rows=5, max_rows=10, retry_base_s=0.01, retry_max_s=0.02),
    )
    writer.start()
    await writer.add_decisions(rows(run, ask_id, range(0, 4000, 200)))  # 20 rows, room for 10
    assert writer.stats.dropped_rows == 10
    assert writer.pending_rows == 10
    store.down = False
    await writer.close()
    stored = await read_all(store.inner, lambda u: u.decisions.in_range(run.id))
    assert [d.t_media_ms for d in stored] == list(range(2000, 4000, 200))  # the newest survive


async def test_batch_mode_waits_for_room_instead_of_dropping() -> None:
    store, run, ask_id = await seeded()
    store.delay_s = 0.05  # a slow database
    writer = PersistenceWriter(store, run, live=False, config=WriterConfig(flush_rows=5, max_rows=10))
    writer.start()
    started = asyncio.get_running_loop().time()
    for t in range(0, 8000, 1000):
        await writer.add_decisions(rows(run, ask_id, range(t, t + 1000, 200)))
    waited = asyncio.get_running_loop().time() - started
    await writer.close()
    assert writer.stats.dropped_rows == 0
    assert await count(store, run) == 40
    assert waited >= 0.1  # the producer was held back by the slow database


async def test_close_gives_up_after_its_timeout_and_counts_the_loss() -> None:
    store, run, ask_id = await seeded()
    store.down = True
    writer = PersistenceWriter(
        store, run, live=True, config=WriterConfig(close_timeout_s=0.1, retry_base_s=0.01, retry_max_s=0.02)
    )
    writer.start()
    await writer.add_decisions(rows(run, ask_id, range(0, 1000, 200)))
    await writer.close()
    assert writer.stats.lost_rows == 5


def test_config_validation() -> None:
    with pytest.raises(ValueError, match="flush_rows"):
        WriterConfig(flush_rows=0)
    with pytest.raises(ValueError, match="flush_rows"):
        WriterConfig(flush_rows=10, max_rows=5)
    with pytest.raises(ValueError, match="positive"):
        WriterConfig(flush_interval_s=0)


# --- the runtime with the writer -------------------------------------------------------------------


async def test_runtime_degraded_while_the_database_is_down_keeps_publishing(executors: Executors) -> None:
    store, _, _ = await seeded()
    stream, asks = stream_and_asks((RED,))
    await seed(store.inner, stream, asks)
    config = replace(
        FAST_CONFIG,
        writer=WriterConfig(flush_rows=5, flush_interval_s=0.05, retry_base_s=0.01, retry_max_s=0.05),
    )
    deps = make_deps(TruthBackend(), executors=executors, store=store)
    run = new_run(stream, RunMode.LIVE)
    beats = deps.bus.subscribe(f"run.{run.id}.beats", maxsize=1000)
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=run,
        asks=runtime_asks(asks),
        source_factory=lambda s: ListSource(scene_frames(), live=True, interval_s=0.03),
        deps=deps,
        config=config,
    )
    await runtime.start()
    await asyncio.sleep(0.3)
    store.down = True
    for _ in range(100):
        if runtime.state is Lifecycle.DEGRADED:
            break
        await asyncio.sleep(0.01)
    assert runtime.state is Lifecycle.DEGRADED
    assert runtime.reason is not None
    assert "database unavailable" in runtime.reason
    published = queued(beats)
    await asyncio.sleep(0.2)
    assert queued(beats) > published  # live beats keep coming
    store.down = False
    for _ in range(100):
        if runtime.status().state is Lifecycle.RUNNING:
            break
        await asyncio.sleep(0.01)
    assert runtime.status().state is Lifecycle.RUNNING
    status = await asyncio.wait_for(runtime.wait(), 20)
    stored = await read_all(store.inner, lambda u: u.decisions.in_range(run.id))
    assert len(stored) == status.stats["beats"]  # nothing lost: the outage was buffered


async def test_crash_loses_at_most_one_batch_and_resume_adds_no_duplicates(executors: Executors) -> None:
    store = InMemoryStore()
    stream, asks = stream_and_asks((RED,))
    await seed(store, stream, asks)
    flush_rows = 8
    config = replace(FAST_CONFIG, writer=WriterConfig(flush_rows=flush_rows, flush_interval_s=10))
    deps = make_deps(TruthBackend(delay_s=0.01), executors=executors, store=store)
    manager = StreamManager(
        scheduler=deps.scheduler,
        backend=deps.backend,
        bus=deps.bus,
        frame_store=deps.frame_store,
        executors=executors,
        clock=deps.clock,
        store=store,
        config=config,
    )
    frames = scene_frames()
    status = await manager.start(
        stream,
        asks,
        mode=RunMode.BATCH,
        source_factory=lambda s: ListSource(frames, start_ms=s, interval_s=0.005),
    )
    runtime = manager.runtime(stream.id)
    assert runtime is not None
    while runtime.stats.beats < 21:
        await asyncio.sleep(0.005)
    await runtime.kill()  # a crash: no final flush
    processed = runtime.stats.beats
    stored = await read_all(store, lambda u: u.decisions.in_range(status.run_id))
    assert processed - len(stored) <= flush_rows  # at most one batch lost
    assert len(stored) >= processed - flush_rows

    resumed = await manager.resume(
        stream, asks, status.run_id, source_factory=lambda s: ListSource(frames, start_ms=s)
    )
    assert resumed.run_id == status.run_id
    final = await asyncio.wait_for(manager.runtime(stream.id).wait(), 20)  # type: ignore[union-attr]
    assert final.state is Lifecycle.STOPPED
    stored = await read_all(store, lambda u: u.decisions.in_range(status.run_id))
    keys = [(d.ask_id, d.t_media_ms) for d in stored]
    assert len(keys) == len(set(keys))  # no duplicates
    assert sorted(t for _, t in keys) == list(range(0, 8000, 200))  # nothing missing either
    events = await read_all(store, lambda u: u.events.list_for_run(status.run_id))
    assert len({e.id for e in events}) == len(events)
    assert [e.to_state for e in events] == ["on", "off"]


async def test_an_outage_of_more_than_a_thousand_attempts_does_not_end_the_writer() -> None:
    """About an hour of database outage: attempt 1025 raised OverflowError inside the retry, the
    writer task died and nothing of the run was stored any more."""
    store, run, ask_id = await seeded()
    store.down = True

    async def no_wait(_: float) -> None:
        await asyncio.sleep(0)

    writer = PersistenceWriter(
        store, run, live=True, config=WriterConfig(flush_interval_s=0.001), sleep=no_wait
    )
    writer.start()
    await writer.add_decisions(rows(run, ask_id, range(0, 200, 200)))
    async with asyncio.timeout(20):
        while writer.stats.failures < 1100:
            assert writer._task is not None
            assert not writer._task.done()
            await asyncio.sleep(0)
    store.down = False
    await writer.add_decisions(rows(run, ask_id, range(200, 400, 200)))
    await writer.close()
    assert await count(store, run) == 2
