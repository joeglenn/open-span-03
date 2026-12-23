"""The events feed's page size is bounded by the route (the repository takes the limit)."""

from __future__ import annotations

from typing import Any

from openspan03.domain.ask_rules import analyse
from openspan03.domain.models import Ask, Event, EventKind, Run, RunMode, Stream, StreamKind
from tests.runtime_support import T0
from tests.unit.api_support import Api, api_fixture, assert_problem, make_store_fixture  # noqa: F401


def test_limit_is_enforced(api: Api) -> None:
    c = api.client
    assert c.get("/api/v1/events", params={"limit": 200}).status_code == 200
    assert_problem(c.get("/api/v1/events", params={"limit": 201}), 422, "request.invalid")
    assert_problem(c.get("/api/v1/events", params={"limit": 0}), 422, "request.invalid")
    assert_problem(c.get("/api/v1/events", params={"cursor": "not-a-cursor"}), 422, "request.invalid")


def test_each_item_names_its_question(api: Api) -> None:
    streams = [Stream(id=f"s{i}", name=f"cam {i}", kind=StreamKind.PUSH, created_at=T0) for i in range(2)]
    asks = [
        Ask(id=f"a{i}", stream_id=f"s{i}", question=f"Is door {i} open?", created_at=T0) for i in range(2)
    ]

    async def seed(uow: Any) -> None:
        for i in range(2):
            await uow.streams.add(streams[i])
            await uow.asks.add(asks[i].model_copy(update={"spec": analyse(asks[i].question).spec}))
            await uow.runs.add(Run(id=f"r{i}", stream_id=f"s{i}", mode=RunMode.LIVE, started_at=T0))
            await uow.events.add(
                Event(id=f"e{i}", run_id=f"r{i}", ask_id=f"a{i}", kind=EventKind.ALERT, start_ms=0)
            )
        await uow.events.add(Event(id="e9", run_id="r0", ask_id=None, kind=EventKind.ALERT, start_ms=1))

    api.write(seed)
    items = api.client.get("/api/v1/events").json()["items"]
    assert {e["id"]: e["question"] for e in items} == {
        "e0": "Is door 0 open?",
        "e1": "Is door 1 open?",
        "e9": None,
    }
