"""Acknowledging an event while its run's writer stores its end time (PostgreSQL)."""

from __future__ import annotations

import asyncio

from openspan03.adapters.persistence.repositories import SqlStore
from openspan03.api.routers.events import acknowledge_event
from openspan03.domain.models import Event, EventKind
from tests.contract.suites.memory import seed_stream


async def test_acknowledging_keeps_what_the_writer_stored_meanwhile(sql_store: SqlStore) -> None:
    _, run_id = await seed_stream(sql_store)
    change = EventKind.STATE_CHANGE
    pending = Event(id="e", run_id=run_id, ask_id=None, kind=change, to_state="on", start_ms=0)
    async with sql_store.unit_of_work() as writer:
        await writer.events.put(pending)
        await writer.commit()
        await writer.events.put(pending.model_copy(update={"end_ms": 800, "confirmed": True}))
        ack = asyncio.create_task(acknowledge_event("e", sql_store))
        await asyncio.sleep(0.3)  # it waits for the writer's row lock now
        assert not ack.done()
        await writer.commit()
        answer = await ack
    async with sql_store.unit_of_work() as uow:
        stored = await uow.events.get("e")
    assert stored == pending.model_copy(update={"end_ms": 800, "confirmed": True, "acknowledged": True})
    assert (answer.end_ms, answer.confirmed, answer.acknowledged) == (800, True, True)
