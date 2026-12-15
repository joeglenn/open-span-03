"""The batched reads behind /answers and the stream list issue a fixed number of SQL
statements: no query per ask and none per stream (PostgreSQL)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine

from openspan03.adapters.persistence.repositories import SqlStore
from openspan03.domain.ask_rules import analyse
from openspan03.domain.models import Ask, Decision, Event, EventKind, Stream, StreamKind, new_id
from openspan03.services.answers import load_answers
from tests.runtime_support import T0, new_run

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


async def seed(
    store: SqlStore, n_streams: int, n_asks: int
) -> tuple[list[Stream], dict[str, list[Ask]], list[str]]:
    streams, asks_by_stream, run_ids = [], {}, []
    async with store.unit_of_work() as uow:
        for s in range(n_streams):
            stream = Stream(
                id=new_id(),
                name=f"s{s}-{new_id()[-6:]}",
                kind=StreamKind.RTSP,
                uri="rtsp://c.example/x",
                created_at=T0,
            )
            await uow.streams.add(stream)
            asks = [
                Ask(
                    id=new_id(),
                    stream_id=stream.id,
                    question=f"Is there a thing {i}?",
                    spec=analyse("Is there a red square?").spec,
                    position=i,
                    created_at=T0,
                )
                for i in range(n_asks)
            ]
            for a in asks:
                await uow.asks.add(a)
            run = new_run(stream)
            await uow.runs.add(run)
            await uow.decisions.add_many(
                [
                    Decision(
                        run_id=run.id,
                        ask_id=a.id,
                        t_media_ms=t,
                        wall_time=NOW - timedelta(seconds=10 - t // 1000),
                        answer="yes",
                        confidence=0.9,
                        probs={"yes": 0.9, "no": 0.1},
                        state="on",
                        latency_ms=1.0,
                    )
                    for a in asks
                    for t in (0, 1000, 2000)
                ]
            )
            await uow.events.add(
                Event(
                    id=new_id(),
                    run_id=run.id,
                    ask_id=asks[0].id,
                    kind=EventKind.STATE_CHANGE,
                    from_state="off",
                    to_state="on",
                    start_ms=1000,
                )
            )
            streams.append(stream)
            asks_by_stream[stream.id] = asks
            run_ids.append(run.id)
        await uow.commit()
    return streams, asks_by_stream, run_ids


async def count_statements(
    engine: AsyncEngine, store: SqlStore, ids: list[str], asks: dict[str, list[Ask]]
) -> tuple[int, int]:
    seen: list[str] = []

    def record(conn: object, cursor: object, statement: str, *rest: object) -> None:
        seen.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", record)
    try:
        async with store.unit_of_work() as uow:
            runs = await uow.runs.latest_for_streams(list(asks))
            by_stream = await uow.asks.list_for_streams(list(asks))
            await uow.uploads.get_for_streams(list(asks))
            out = await load_answers(
                uow,
                {runs[sid].id: by_stream[sid] for sid in asks},
                list(runs.values()),
                active_run_ids=frozenset(),
                now=NOW,
            )
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", record)
    return len([s for s in seen if s.lstrip().upper().startswith("SELECT")]), sum(
        len(v) for v in out.values()
    )


async def test_the_number_of_queries_does_not_grow_with_asks_or_streams(
    engine: AsyncEngine, sql_store: SqlStore
) -> None:
    streams, asks, _ = await seed(sql_store, 2, 2)
    small, answered_small = await count_statements(engine, sql_store, [], {s.id: asks[s.id] for s in streams})
    streams2, asks2, _ = await seed(sql_store, 6, 12)
    big, answered_big = await count_statements(engine, sql_store, [], {s.id: asks2[s.id] for s in streams2})
    assert (answered_small, answered_big) == (4, 72)
    assert small == big  # the same statements for 4 asks as for 72
    assert big <= 8
