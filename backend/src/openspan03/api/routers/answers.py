"""GET /api/v1/streams/{id}/answers: the current answer of every ask of the stream, in one call."""

from __future__ import annotations

from fastapi import APIRouter

from openspan03.api.deps import AppClock, AppStore, Streams, problem_responses
from openspan03.api.routers.streams import active_run_of, load_stream, status_for
from openspan03.api.schemas import AnswerOut, AnswersOut
from openspan03.services.answers import build_answers, load_answers

router = APIRouter(prefix="/api/v1", tags=["streams"], responses=problem_responses(401, 403))


@router.get("/streams/{stream_id}/answers", response_model=AnswersOut, responses=problem_responses(404))
async def stream_answers(
    stream_id: str,
    store: AppStore,
    streams: Streams,
    clock: AppClock,
    include_archived: bool = False,
) -> AnswersOut:
    """The current answer of every ask of the stream in one call: `value` (yes/no, a count, an
    option key, null when unknown), the latest reading with its `confidence`, when it was read
    (`read_at`, `age_ms` against `server_time`), since when the state holds, a `status`
    (`current`, `stale`, `run_not_active`, `no_readings`) and `no_clear_reading`. The run is the
    active one, else the newest. Two database queries after the stream, asks and runs are read,
    however many asks there are."""
    now = clock.now()
    async with store.unit_of_work() as uow:
        stream = await load_stream(uow, stream_id)
        asks = [
            a for a in await uow.asks.list_for_stream(stream_id) if include_archived or a.archived_at is None
        ]
        runs = await uow.runs.list_for_stream(stream_id)
        live = active_run_of(streams, stream_id)
        run = live or (runs[0] if runs else None)
        if run is None:
            answers = build_answers(asks, {}, {}, run_active=False, now=now)
        else:
            active = frozenset({run.id}) if live is not None else frozenset()
            found = await load_answers(uow, {run.id: asks}, [run], active_run_ids=active, now=now)
            answers = found[run.id]
    state = status_for(streams, stream_id, stream, run).state
    return AnswersOut(
        stream_id=stream_id,
        run_id=run.id if run else None,
        run_state=state,
        server_time=now,
        answers=[AnswerOut.of(a) for a in answers],
    )
