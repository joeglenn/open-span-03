"""Runs and their timeline: decisions (columnar, downsampled when zoomed out), events,
localizations and the frame nearest a time (task 2.14).

Ranges are media time. `/decisions` and `/events` include both ends ([from_ms, to_ms],
so a client that reads up to `head_ms` and then resumes the socket after it misses no
beat); `/decisions/rows` and `/localizations` page with half-open ranges.
"""

from __future__ import annotations

import base64
import math
import zlib
from collections.abc import Sequence
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Response

from openspan03.api.deps import (
    AppClock,
    AppStore,
    Frames,
    Pools,
    Streams,
    decode_cursor,
    encode_cursor,
    problem_responses,
)
from openspan03.api.routers.streams import load_stream
from openspan03.api.schemas import (
    DecisionOut,
    DecisionPage,
    DecisionRowPage,
    DecisionSeries,
    EventOut,
    LocalizationOut,
    LocalizationPage,
    RunOut,
)
from openspan03.domain.models import Decision, DecisionBucket, Localization, Run
from openspan03.domain.scheduling import BEAT_MS
from openspan03.errors import NotFound, ValidationFailed
from openspan03.ports.repositories import UnitOfWork
from openspan03.ports.storage import frame_key
from openspan03.services.stream_manager import StreamManager

router = APIRouter(prefix="/api/v1", tags=["runs"], responses=problem_responses(401, 403))

MAX_ROWS = 5000
MAX_EXACT_POINTS = 20_000  # per ask: more beats than this in a range are always downsampled
MAX_EVENTS = 10_000
FRAME_AT_CACHE = "private, max-age=60"  # the nearest kept frame can change while a run goes on

Cursor = Annotated[str | None, Query(max_length=500, description="`next_cursor` of the previous page.")]
MAX_MEDIA_MS = 2**53  # media times beyond this are refused (422), not passed to the database
FromMs = Annotated[
    int, Query(ge=0, le=MAX_MEDIA_MS, description="Start of the range, media time (inclusive).")
]
ToMs = Annotated[
    int | None, Query(ge=0, le=MAX_MEDIA_MS, description="End of the range; default: the end of the run.")
]
AskFilter = Annotated[str | None, Query(max_length=64, description="Only this ask.")]


def is_active(streams: StreamManager, run: Run) -> bool:
    runtime = streams.runtime(run.stream_id)
    return runtime is not None and runtime.run_id == run.id and not runtime.done


def live_run(streams: StreamManager, run_id: str) -> Run | None:
    """The run the engine has in memory (its row is written in the background, so a run
    that just started may not be in the database yet)."""
    for status in streams.statuses():
        if status.run_id == run_id:
            runtime = streams.runtime(status.stream_id)
            if runtime is not None and runtime.run_id == run_id and not runtime.done:
                return runtime.run
    return None


async def load_run(uow: UnitOfWork, run_id: str, streams: StreamManager | None = None) -> Run:
    run = await uow.runs.get(run_id)
    if run is None and streams is not None:
        run = live_run(streams, run_id)
    if run is None:
        raise NotFound(f"run {run_id}")
    return run


def _half_open(from_ms: int, to_ms: int | None) -> None:
    if to_ms is not None and to_ms <= from_ms:
        raise ValidationFailed("to_ms must be after from_ms")


@router.get("/streams/{stream_id}/runs", response_model=list[RunOut], responses=problem_responses(404))
async def list_runs(stream_id: str, store: AppStore, streams: Streams) -> list[RunOut]:
    """The stream's runs, newest first."""
    async with store.unit_of_work() as uow:
        stream = await load_stream(uow, stream_id)
        runs = await uow.runs.list_for_stream(stream_id)
        trims = await uow.runs.trims([r.id for r in runs])
    runtime = streams.runtime(stream_id)
    if runtime is not None and not runtime.done and all(r.id != runtime.run_id for r in runs):
        runs.insert(0, runtime.run)  # just started: its row is not written yet
    return [
        RunOut.of(r, active=is_active(streams, r), source_kind=stream.kind, trim=trims.get(r.id))
        for r in runs
    ]


@router.get("/runs/{run_id}", response_model=RunOut, responses=problem_responses(404))
async def get_run(run_id: str, store: AppStore, streams: Streams) -> RunOut:
    async with store.unit_of_work() as uow:
        run = await load_run(uow, run_id, streams)
        stream = await uow.streams.get(run.stream_id)
        trim = (await uow.runs.trims([run.id])).get(run.id)
    runtime = streams.runtime(run.stream_id)
    if runtime is not None and runtime.run_id == run.id and not runtime.done:
        run = run.model_copy(update={"stats": runtime.stats.as_dict()})  # fresher than the stored row
    return RunOut.of(
        run, active=is_active(streams, run), source_kind=stream.kind if stream else None, trim=trim
    )


def _series_of_rows(rows: Sequence[Decision], order: dict[str, int]) -> list[DecisionSeries]:
    by_ask: dict[str, list[Decision]] = {}
    for d in rows:
        by_ask.setdefault(d.ask_id, []).append(d)
    return [
        DecisionSeries(
            ask_id=ask_id,
            t_ms=[d.t_media_ms for d in ds],
            answer=[d.answer for d in ds],
            confidence=[d.confidence for d in ds],
            carried=[d.carried for d in ds],
            abstained=[d.answer is None for d in ds],
            state=[d.state for d in ds],
            count=[1] * len(ds),
        )
        for ask_id, ds in sorted(by_ask.items(), key=lambda kv: (order.get(kv[0], len(order)), kv[0]))
    ]


def _series_of_buckets(buckets: Sequence[DecisionBucket], order: dict[str, int]) -> list[DecisionSeries]:
    by_ask: dict[str, list[DecisionBucket]] = {}
    for b in buckets:
        by_ask.setdefault(b.ask_id, []).append(b)
    return [
        DecisionSeries(
            ask_id=ask_id,
            t_ms=[b.start_ms for b in bs],
            answer=[b.answer for b in bs],
            confidence=[b.confidence for b in bs],
            carried=[b.carried for b in bs],
            abstained=[b.abstained for b in bs],
            state=[b.state for b in bs],
            count=[b.count for b in bs],
        )
        for ask_id, bs in sorted(by_ask.items(), key=lambda kv: (order.get(kv[0], len(order)), kv[0]))
    ]


@router.get("/runs/{run_id}/decisions", response_model=DecisionPage, responses=problem_responses(404, 422))
async def run_decisions(
    *,
    run_id: str,
    store: AppStore,
    streams: Streams,
    pools: Pools,
    ask_id: AskFilter = None,
    from_ms: FromMs = 0,
    to_ms: ToMs = None,
    max_points: Annotated[
        int | None, Query(ge=1, le=MAX_EXACT_POINTS, description="Most points per ask the client can draw.")
    ] = None,
) -> DecisionPage:
    """Decisions in [from_ms, to_ms] as one columnar series per ask (in ask order). When
    the range holds more beats (5 a second) than `max_points` (default and cap 20000)
    they are summarised in buckets of whole beats, `step_ms` long: per bucket the
    majority answer and state, mean confidence, any carried, any abstained, count.
    `step_ms` 0 means every stored beat. An empty range (to_ms < from_ms) is empty."""
    limit = max_points or MAX_EXACT_POINTS
    async with store.unit_of_work() as uow:
        run = await load_run(uow, run_id, streams)
        order = {a.id: i for i, a in enumerate(await uow.asks.list_for_stream(run.stream_id))}
        if to_ms is None:
            span = await uow.decisions.span(run_id)
            to_ms = span[1] if span else from_ms
        if to_ms < from_ms:
            return DecisionPage(run_id=run_id, from_ms=from_ms, to_ms=to_ms, step_ms=0, series=[])
        end = to_ms + 1
        step = math.ceil((end - from_ms) / limit)
        if step > BEAT_MS:
            step = math.ceil(step / BEAT_MS) * BEAT_MS
            buckets = await uow.decisions.buckets(
                run_id, bucket_ms=step, ask_id=ask_id, start_ms=from_ms, end_ms=end
            )
            series = await pools.run_io(_series_of_buckets, buckets, order)
            return DecisionPage(run_id=run_id, from_ms=from_ms, to_ms=to_ms, step_ms=step, series=series)
        rows = await uow.decisions.in_range(run_id, ask_id=ask_id, start_ms=from_ms, end_ms=end)
    series = await pools.run_io(_series_of_rows, rows, order)  # big lists: off the event loop
    return DecisionPage(run_id=run_id, from_ms=from_ms, to_ms=to_ms, step_ms=0, series=series)


@router.get(
    "/runs/{run_id}/decisions/rows", response_model=DecisionRowPage, responses=problem_responses(404, 422)
)
async def run_decision_rows(
    *,
    run_id: str,
    store: AppStore,
    streams: Streams,
    ask_id: AskFilter = None,
    from_ms: FromMs = 0,
    to_ms: Annotated[
        int | None, Query(ge=1, le=MAX_MEDIA_MS, description="End of the range (exclusive).")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_ROWS)] = 1000,
    cursor: Cursor = None,
    order: Annotated[
        Literal["asc", "desc"],
        Query(
            description="`asc` (default): oldest first. `desc`: newest first, so `limit=1` is the "
            "latest row. Pass the same `order` with a `cursor`."
        ),
    ] = "asc",
    clock: AppClock,
) -> DecisionRowPage:
    """Exact decision rows in [from_ms, to_ms) with probabilities and latency, ordered by
    time then ask (`order=desc`: newest first), keyset-paged with `cursor` (exports and
    debugging). Each row has `age_ms` against the page's `server_time`."""
    _half_open(from_ms, to_ms)
    after = decode_cursor(cursor, int, str) if cursor else None
    async with store.unit_of_work() as uow:
        await load_run(uow, run_id, streams)
        rows = await uow.decisions.page(
            run_id,
            ask_id=ask_id,
            start_ms=from_ms,
            end_ms=to_ms,
            after=(after[0], after[1]) if after else None,
            limit=limit + 1,
            descending=order == "desc",
        )
    page = rows[:limit]
    more = len(rows) > limit
    now = clock.now()
    return DecisionRowPage(
        run_id=run_id,
        server_time=now,
        items=[DecisionOut.of(d, now) for d in page],
        next_cursor=encode_cursor(page[-1].t_media_ms, page[-1].ask_id) if more else None,
    )


@router.get("/runs/{run_id}/events", response_model=list[EventOut], responses=problem_responses(404, 422))
async def run_events(
    *,
    run_id: str,
    store: AppStore,
    streams: Streams,
    ask_id: AskFilter = None,
    from_ms: FromMs = 0,
    to_ms: ToMs = None,
) -> list[EventOut]:
    """Events starting in [from_ms, to_ms], by start time (at most 10000; rejected
    escalations, `confirmed: false`, included)."""
    async with store.unit_of_work() as uow:
        await load_run(uow, run_id, streams)
        if to_ms is not None and to_ms < from_ms:
            return []
        rows = await uow.events.page(
            run_id,
            ask_id=ask_id,
            start_ms=from_ms,
            end_ms=None if to_ms is None else to_ms + 1,
            limit=MAX_EVENTS,
        )
    return [EventOut.of(e) for e in rows]


def _encode_grids(rows: list[Localization]) -> list[LocalizationOut]:
    return [
        LocalizationOut(
            id=x.id,
            ask_id=x.ask_id,
            t_ms=x.t_media_ms,
            w=x.w,
            h=x.h,
            grid=base64.b64encode(zlib.compress(x.grid)).decode("ascii"),
            boxes=[tuple(b) for b in x.boxes],
            tracks=x.tracks,
            count=x.count,
        )
        for x in rows
    ]


@router.get(
    "/runs/{run_id}/localizations", response_model=LocalizationPage, responses=problem_responses(404, 422)
)
async def run_localizations(
    *,
    run_id: str,
    store: AppStore,
    streams: Streams,
    pools: Pools,
    ask_id: AskFilter = None,
    from_ms: FromMs = 0,
    to_ms: ToMs = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    cursor: Cursor = None,
) -> LocalizationPage:
    """Heatmap grids, boxes, tracked instances and counts in [from_ms, to_ms)."""
    _half_open(from_ms, to_ms)
    after = decode_cursor(cursor, int, str, str) if cursor else None
    async with store.unit_of_work() as uow:
        await load_run(uow, run_id, streams)
        rows = await uow.localizations.list_for_run(run_id, ask_id=ask_id, start_ms=from_ms, end_ms=to_ms)
    if after is not None:
        rows = [x for x in rows if (x.t_media_ms, x.ask_id, x.id) > after]
    page = rows[:limit]
    items = await pools.run_image(_encode_grids, page)  # zlib and base64 off the event loop
    last = page[-1] if page else None
    return LocalizationPage(
        items=items,
        next_cursor=encode_cursor(last.t_media_ms, last.ask_id, last.id)
        if last and len(rows) > limit
        else None,
    )


@router.get(
    "/runs/{run_id}/frame",
    response_class=Response,
    responses={200: {"content": {"image/jpeg": {}}}, **problem_responses(404, 422)},
)
async def frame_at(
    run_id: str,
    store: AppStore,
    streams: Streams,
    frames: Frames,
    t_ms: Annotated[int, Query(ge=0, le=MAX_MEDIA_MS, description="Media time to show.")],
) -> Response:
    """The frame at a media time, for hover thumbnails: the frame of that beat while it is
    still in the run's recent-frame ring, else the nearest kept frame. The headers
    `X-Frame-T-Ms` (and `X-Frame-Id` for kept frames) say which one."""
    beat_t = round(t_ms / BEAT_MS) * BEAT_MS
    async with store.unit_of_work() as uow:
        await load_run(uow, run_id, streams)
        try:
            data = await frames.get(frame_key(run_id, beat_t))
        except NotFound:
            kept = await uow.frames.nearest(run_id, t_ms)
        else:
            return Response(
                data,
                media_type="image/jpeg",
                headers={"Cache-Control": FRAME_AT_CACHE, "X-Frame-T-Ms": str(beat_t)},
            )
    if kept is None:
        raise NotFound(f"no frame of run {run_id}")
    data = await frames.get(kept.path)
    return Response(
        data,
        media_type="image/jpeg",
        headers={
            "Cache-Control": FRAME_AT_CACHE,
            "X-Frame-T-Ms": str(kept.t_media_ms),
            "X-Frame-Id": kept.id,
        },
    )
