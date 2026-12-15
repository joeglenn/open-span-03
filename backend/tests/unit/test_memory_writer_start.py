"""The note writer at the start of a run (Phase 2 review M8): it listens before it loads
its context, retries a note whose run row is not written yet, survives an ask-change
restart of the same run, and one slow stream does not hold up the others."""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import replace
from typing import Any

from openspan03.adapters.persistence.memory_fake import InMemoryMemoryRepository
from openspan03.domain.memory import NoteLevel
from openspan03.domain.models import Event, EventKind, Run, RunMode, new_id
from openspan03.services.memory import MemoryService, NoteWriter
from openspan03.services.stream_runtime import (
    ASKS_CHANGED,
    STATUS_TOPIC,
    Lifecycle,
    RunEvent,
    StreamStatus,
    events_topic,
)
from tests.contract.suites.memory import seed_stream
from tests.unit.test_memory_service import T0, Env, settle


class SlowReads(InMemoryMemoryRepository):
    """Context reads take a while (a busy database); per stream, or for all."""

    def __init__(self, store: Any, delay_s: float, only: set[str] | None = None) -> None:
        super().__init__(store)
        self.delay_s = delay_s
        self.only = only

    async def _wait(self, stream_id: str) -> None:
        if self.only is None or stream_id in self.only:
            await asyncio.sleep(self.delay_s)

    async def recent(self, stream_id: str, **kw: Any) -> Any:
        await self._wait(stream_id)
        return await super().recent(stream_id, **kw)


def status(stream_id: str, run_id: str, state: Lifecycle, reason: str | None = None) -> StreamStatus:
    return StreamStatus(
        stream_id=stream_id,
        run_id=run_id,
        mode=RunMode.LIVE,
        state=state,
        reason=reason,
        stats={},
        demand_hz=1.0,
        effective_hz=1.0,
        answers_hz=1.0,
        capacity_hz=None,
    )


def event_at(run_id: str, t_ms: int) -> Event:
    return Event(
        id=new_id(), run_id=run_id, ask_id="a1", kind=EventKind.STATE_CHANGE,
        from_state="off", to_state="on", start_ms=t_ms,
    )  # fmt: skip


async def first_beat_event(env: Env, stream_id: str, run_id: str) -> None:
    """What a runtime publishes in its first beat: an event and a scene sample."""
    await env.frame(run_id, 0)
    env.bus.publish(events_topic(run_id), RunEvent(stream_id=stream_id, event=event_at(run_id, 0)))
    await env.sample(run_id, 200, 0.0)


async def test_an_event_in_the_first_beat_gets_a_note_while_the_context_loads_slowly() -> None:
    env = Env()
    env.deps.repo = env.repo = SlowReads(env.store, delay_s=0.2)
    s, run_id = await seed_stream(env.store)
    service = MemoryService(env.deps, env.config)
    task = asyncio.create_task(service.run())
    await asyncio.sleep(0)
    env.bus.publish(STATUS_TOPIC, status(s.id, run_id, Lifecycle.STARTING))
    await asyncio.sleep(0.02)  # the first beat comes long before the context has loaded
    await first_beat_event(env, s.id, run_id)
    for _ in range(300):  # the context takes about 0.8 s to load
        if service.writer(s.id) is not None:
            break
        await asyncio.sleep(0.01)
    writer = service.writer(s.id)
    assert writer is not None
    await settle(writer)
    notes = await env.repo.recent(s.id, level=NoteLevel.SCENE, limit=5)
    assert [(n.trigger, n.start_ms) for n in notes] == [("event", 0)], writer.stats
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    await service.aclose()


async def test_a_note_waits_for_the_run_row_with_backoff() -> None:
    env = Env(config=replace(Env().config, run_wait_s=5.0))
    s, _ = await seed_stream(env.store)
    run = Run(id=new_id(), stream_id=s.id, mode=RunMode.LIVE, started_at=T0)  # not written yet
    writer = NoteWriter(stream_id=s.id, run_id=run.id, questions={}, deps=env.deps, config=env.config)
    await writer.start()
    await first_beat_event(env, s.id, run.id)
    await asyncio.sleep(0.4)
    async with env.store.unit_of_work() as uow:  # the persistence writer's first flush
        await uow.runs.add(run)
        await uow.commit()
    await asyncio.wait_for(settle(writer), 10)
    notes = await env.repo.recent(s.id, level=NoteLevel.SCENE, limit=5)
    assert [n.run_id for n in notes] == [run.id]
    assert writer.stats.failed == 0
    assert writer.stats.retried >= 1
    assert len(env.chat.calls) == 1  # the deep model is asked once, not per try
    await writer.stop()


async def test_a_note_gives_up_when_the_run_never_appears() -> None:
    env = Env(config=replace(Env().config, run_wait_s=0.5))
    s, _ = await seed_stream(env.store)
    writer = NoteWriter(stream_id=s.id, run_id=new_id(), questions={}, deps=env.deps, config=env.config)
    await writer.start()
    await first_beat_event(env, s.id, writer.run_id)
    await asyncio.wait_for(settle(writer), 10)
    assert writer.stats.failed == 1
    await writer.stop()


async def test_the_writer_survives_a_restart_for_an_ask_change() -> None:
    env = Env()
    s, run_id = await seed_stream(env.store)
    service = MemoryService(env.deps, env.config)
    await service.on_status(status(s.id, run_id, Lifecycle.RUNNING))
    writer = service.writer(s.id)
    assert writer is not None
    await service.on_status(status(s.id, run_id, Lifecycle.STOPPED, ASKS_CHANGED))
    assert service.writer(s.id) is writer  # its queue and context survive the restart
    await service.on_status(status(s.id, run_id, Lifecycle.STARTING))
    assert service.writer(s.id) is writer
    await service.on_status(status(s.id, run_id, Lifecycle.STOPPED, "stopped by user"))
    assert service.writer(s.id) is None
    await service.aclose()


async def test_a_run_that_ends_does_not_lose_the_note_still_being_written() -> None:
    """Seen on a real install: a short file run ends in seconds, the deep model needs a few
    more, and the note of the clip's event was never written (the writer was stopped at the
    run's end with the note in flight)."""
    env = Env()
    env.chat.gate = asyncio.Event()  # the deep model is still busy when the run ends
    s, run_id = await seed_stream(env.store)
    service = MemoryService(env.deps, env.config)
    await service.on_status(status(s.id, run_id, Lifecycle.RUNNING))
    await first_beat_event(env, s.id, run_id)
    for _ in range(50):
        await asyncio.sleep(0)
    await service.on_status(status(s.id, run_id, Lifecycle.STOPPED, "end of media"))
    assert service.writer(s.id) is None  # a new run of the stream may attach its own
    env.chat.gate.set()  # the deep model answers after the run has ended
    for _ in range(100):
        notes = await env.repo.recent(s.id, level=NoteLevel.SCENE, limit=5)
        if notes:
            break
        await asyncio.sleep(0.02)
    assert [(n.trigger, n.start_ms) for n in notes] == [("event", 0)]
    await service.aclose()


async def test_a_note_that_cannot_finish_does_not_hold_the_shutdown() -> None:
    env = Env(config=replace(Env().config, end_drain_s=0.2))
    env.chat.gate = asyncio.Event()  # never released
    s, run_id = await seed_stream(env.store)
    service = MemoryService(env.deps, env.config)
    await service.on_status(status(s.id, run_id, Lifecycle.RUNNING))
    await first_beat_event(env, s.id, run_id)
    for _ in range(50):
        await asyncio.sleep(0)
    await service.on_status(status(s.id, run_id, Lifecycle.STOPPED, "app shutting down"))
    await asyncio.wait_for(service.aclose(), 2)


async def test_a_slow_stream_does_not_hold_up_another_streams_writer() -> None:
    env = Env()
    slow, slow_run = await seed_stream(env.store)
    fast, fast_run = await seed_stream(env.store)
    env.deps.repo = env.repo = SlowReads(env.store, delay_s=2.0, only={slow.id})
    service = MemoryService(env.deps, env.config)
    task = asyncio.create_task(service.run())
    await asyncio.sleep(0)
    env.bus.publish(STATUS_TOPIC, status(slow.id, slow_run, Lifecycle.STARTING))
    env.bus.publish(STATUS_TOPIC, status(fast.id, fast_run, Lifecycle.STARTING))
    await asyncio.sleep(0.3)
    assert service.writer(fast.id) is not None
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    await service.aclose()
