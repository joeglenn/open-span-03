"""The Events feed (task 5.5): events of every stream, newest first, and acknowledging them.

`at` is the run's start plus the event's media time: the wall clock for live runs (whose
media time is wall-clock time since the run started), the position in the video for
files. Alerts are events of kind `alert`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query

from openspan03.api.deps import AppStore, decode_cursor, encode_cursor, problem_responses
from openspan03.api.schemas import EventFeedItemOut, EventFeedPage, EventOut
from openspan03.domain.models import Event, EventKind
from openspan03.errors import NotFound, ValidationFailed

router = APIRouter(prefix="/api/v1", tags=["events"], responses=problem_responses(401, 403))

MAX_PAGE = 200


def _cursor(cursor: str | None) -> tuple[datetime, str] | None:
    if cursor is None:
        return None
    at, event_id = decode_cursor(cursor, str, str)
    try:
        return datetime.fromisoformat(at), event_id
    except ValueError:
        raise ValidationFailed("invalid cursor") from None


@router.get("/events", response_model=EventFeedPage, responses=problem_responses(422))
async def event_feed(  # one query parameter per filter
    *,
    store: AppStore,
    stream_id: Annotated[list[str], Query(max_length=50)] = [],  # noqa: B006  # FastAPI reads the default
    kind: Annotated[list[EventKind], Query(max_length=len(EventKind))] = [],  # noqa: B006
    ask_id: str | None = None,
    acknowledged: bool | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 50,
) -> EventFeedPage:
    """Events across streams, newest first (by `at`, then id), keyset paged. Filters:
    `stream_id` and `kind` (repeat for several), `ask_id`, `acknowledged`, `since <= at < until`."""
    for value in (since, until):
        if value is not None and value.tzinfo is None:
            raise ValidationFailed("since and until need a time zone")
    async with store.unit_of_work() as uow:
        rows = await uow.events.feed(
            stream_ids=stream_id,
            kinds=[k.value for k in kind],
            ask_id=ask_id,
            acknowledged=acknowledged,
            since=since,
            until=until,
            before=_cursor(cursor),
            limit=limit + 1,
        )
        more = len(rows) > limit
        rows = rows[:limit]
        names = {s.id: s.name for s in await uow.streams.list_all()} if rows else {}
        questions: dict[str, str | None] = {}
        for event, _, _ in rows:
            if event.ask_id is not None and event.ask_id not in questions:
                ask = await uow.asks.get(event.ask_id)
                questions[event.ask_id] = ask.question if ask is not None else None
    items = [
        EventFeedItemOut(
            **EventOut.of(event).model_dump(),
            stream_id=sid,
            stream_name=names.get(sid),
            question=questions.get(event.ask_id) if event.ask_id else None,
            at=at,
        )
        for event, sid, at in rows
    ]
    last = rows[-1] if rows else None
    next_cursor = encode_cursor(last[2].isoformat(), last[0].id) if more and last else None
    return EventFeedPage(items=items, next_cursor=next_cursor)


@router.post("/events/{event_id}/ack", response_model=EventOut, responses=problem_responses(404))
async def acknowledge_event(event_id: str, store: AppStore) -> EventOut:
    """Mark an event (an alert, say) as seen. Acknowledging twice is fine."""
    async with store.unit_of_work() as uow:
        event: Event | None = await uow.events.get(event_id)
        if event is None:
            raise NotFound(f"event {event_id}")
        if not event.acknowledged:
            event = event.model_copy(update={"acknowledged": True})
            await uow.events.update(event)
            await uow.commit()
    return EventOut.of(event)
