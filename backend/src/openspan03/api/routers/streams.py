"""Streams: /api/v1/streams CRUD, media, start, stop and status (task 2.14).

Watching follows the asks (the Watch view has no start button): a `file` stream gets a
run when it is created, waiting (`idle`) until it has an enabled ask; adding, enabling,
editing the spec of or deleting an ask applies from the next beat. On a running stream
that is a stop that flushes, then a resume of the same run with the new ask list (new
asks start where the run is; nothing is recomputed); a run waiting for asks or one that
stopped is resumed from where it was. POST /streams/{id}/start begins a new run.
"""

from __future__ import annotations

import asyncio
import logging
import os
import stat
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Body, Query, Request, Response, status

from openspan03.adapters.sources.url_policy import UrlPolicy, UrlRejected
from openspan03.api.deps import (
    AppClock,
    AppSettings,
    AppStore,
    CurrentPrincipal,
    FrameLimiter,
    Frames,
    Links,
    Pools,
    StreamPolicy,
    Streams,
    Thumbs,
    Uploads,
    decode_cursor,
    encode_cursor,
    problem_responses,
)
from openspan03.api.media import MediaFileResponse
from openspan03.api.schemas import (
    AnswerOut,
    LinkProblemOut,
    ResolveCheckIn,
    ResolveCheckOut,
    StartIn,
    StreamCreateIn,
    StreamOut,
    StreamStatusOut,
    StreamUpdateIn,
    UploadOut,
)
from openspan03.clock import Clock
from openspan03.config import Settings
from openspan03.domain.frame_side import FRAME_SIDE_STEPS, is_step
from openspan03.domain.models import Ask, Run, RunMode, Stream, StreamKind, Upload, new_id
from openspan03.domain.retention import hold_update
from openspan03.errors import (
    Conflict,
    FrameSizeInvalid,
    NotFound,
    RateLimited,
    SourceError,
    StreamLimit,
    ValidationFailed,
)
from openspan03.ports.links import LinkProblem
from openspan03.ports.repositories import Store, UnitOfWork
from openspan03.services.answers import build_answers, load_answers
from openspan03.services.links import LinkService, static_kind
from openspan03.services.stream_manager import StreamManager
from openspan03.services.thumbnails import MAX_PX_LIMIT, SIZE_LADDER, shrink
from openspan03.services.uploads import UploadService, content_type_of

_log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["streams"], responses=problem_responses(401, 403))

URI_SCHEMES: dict[StreamKind, frozenset[str]] = {
    StreamKind.RTSP: frozenset({"rtsp", "rtsps"}),
    StreamKind.HTTP: frozenset({"http", "https"}),
}
# Cameras and browser push through services.source_factory; demo waits for its clips.
WATCHABLE = frozenset({StreamKind.FILE, StreamKind.RTSP, StreamKind.HTTP, StreamKind.PUSH})
LIVE_KINDS = frozenset({StreamKind.RTSP, StreamKind.HTTP, StreamKind.PUSH})


class StreamRunning(Conflict):
    """The stream has a run in progress; stop it first."""

    code = "stream.running"
    title = "The stream is running"


class StreamNotRunning(Conflict):
    code = "stream.not_running"
    title = "The stream is not running"


class StreamKindUnsupported(ValidationFailed):
    """Streams of this kind are stored but cannot be watched yet."""

    code = "stream.kind_unsupported"
    title = "This kind of stream cannot be watched yet"


class LinkCheckRateLimited(RateLimited):
    code = "link.rate_limited"
    title = "Too many link checks"


class StreamNoFrame(NotFound):
    """The stream is not running, or has not analysed a frame yet."""

    code = "stream.no_frame"
    title = "No current frame"


class FrameRateLimited(RateLimited):
    code = "frame.rate_limited"
    title = "Too many frame requests"


class StreamNoAsks(ValidationFailed):
    code = "stream.no_asks"
    title = "The stream has no enabled asks"


# --- helpers shared by the routers -----------------------------------------------------------


async def load_stream(uow: UnitOfWork, stream_id: str, *, for_update: bool = False) -> Stream:
    stream = await uow.streams.get(stream_id, for_update=for_update)
    if stream is None:
        raise NotFound(f"stream {stream_id}")
    return stream


async def latest_run(uow: UnitOfWork, stream_id: str) -> Run | None:
    runs = await uow.runs.list_for_stream(stream_id)  # newest first
    return runs[0] if runs else None


def active_run_of(streams: StreamManager, stream_id: str) -> Run | None:
    """The run the engine is running for this stream (its row may not be written yet)."""
    runtime = streams.runtime(stream_id)
    return runtime.run if runtime is not None and not runtime.done else None


def is_running(streams: StreamManager, stream_id: str) -> bool:
    runtime = streams.runtime(stream_id)
    return runtime is not None and not runtime.done


def status_for(
    streams: StreamManager, stream_id: str, stream: Stream | None, run: Run | None
) -> StreamStatusOut:
    """The stream's status from what is loaded: the engine's when it has a run, else the stored one."""
    runtime = streams.runtime(stream_id)
    if runtime is not None and (run is None or run.id == runtime.run_id or not runtime.done):
        return StreamStatusOut.of(runtime.status())
    return StreamStatusOut.of_stored(
        stream_id,
        run,
        stream.kind if stream else None,
        image_detail=stream.detail if stream else "standard",
        image_detail_in_effect=streams.detail_in_effect(stream.detail) if stream else "standard",
    )


async def status_of(store: Store, streams: StreamManager, stream_id: str) -> StreamStatusOut:
    async with store.unit_of_work() as uow:
        run = await latest_run(uow, stream_id)
        stream = await uow.streams.get(stream_id)
        status = status_for(streams, stream_id, stream, run)
        trim = (await uow.runs.trims([status.run_id])).get(status.run_id) if status.run_id else None
    if trim is None:
        return status
    return status.model_copy(update={"kept_from_ms": trim.trimmed_to_ms, "kept_from": trim.trimmed_to_at})


def check_frame_side(value: int | None) -> None:
    """`frame_max_side` is null (the install default) or one of the steps."""
    if value is not None and not is_step(value):
        steps = ", ".join(map(str, FRAME_SIDE_STEPS))
        raise FrameSizeInvalid(
            f"frame_max_side must be one of {steps} (or null for the default), not {value}"
        )


def check_uri(kind: StreamKind, uri: str | None, policy: UrlPolicy) -> None:
    """Scheme allow-list per kind, then the app's camera URL policy on the host as written
    (adapters/sources/url_policy.py: link-local, metadata, multicast, unspecified and, unless
    OPENSPAN03_ALLOW_LOOPBACK_SOURCES, loopback addresses in any spelling are refused). Names
    are not resolved here: the same policy refuses a name that resolves to such an address
    when the source connects."""
    if kind not in URI_SCHEMES:
        if uri is not None:
            raise ValidationFailed(f"streams of kind '{kind.value}' take no uri")
        return
    if not uri:
        raise ValidationFailed(f"streams of kind '{kind.value}' need a uri")
    if any(ch.isspace() or ord(ch) < 32 for ch in uri):
        raise ValidationFailed("the uri must not contain spaces or control characters")
    parts = urlsplit(uri)
    allowed = URI_SCHEMES[kind]
    if parts.scheme.lower() not in allowed:
        raise ValidationFailed(f"a {kind.value} uri must start with {' or '.join(sorted(allowed))}://")
    try:
        host = parts.hostname
        _ = parts.port
    except ValueError:
        raise ValidationFailed("the uri has an invalid port") from None
    if not (host or "").rstrip("."):
        raise ValidationFailed("the uri needs a host")
    try:
        policy.check_literal(uri)
    except UrlRejected as exc:
        raise ValidationFailed(f"the uri is not allowed: {exc}") from None


def _stat_file(path: Path) -> os.stat_result | None:
    try:
        found = path.stat()
    except FileNotFoundError:
        return None
    return found if stat.S_ISREG(found.st_mode) else None


def upload_out(upload: Upload) -> UploadOut:
    return UploadOut.of(upload, content_type_of(upload))


def link_fields(stream: Stream, links: LinkService | None) -> dict[str, object]:
    """link_kind, link_title and link_resolved_at: from the last connect if there was one,
    else from the stored link's text alone (never the link itself)."""
    if stream.kind not in (StreamKind.RTSP, StreamKind.HTTP):
        return {}
    info = links.info(stream.id) if links is not None else None
    if info is not None:
        return {"link_kind": info.kind, "link_title": info.title, "link_resolved_at": info.resolved_at}
    return {"link_kind": static_kind(stream.uri)}


def _frame_fields(stream: Stream, streams: StreamManager | None) -> dict[str, Any]:
    out: dict[str, Any] = {"frame_max_side": stream.frame_max_side}
    if streams is not None:
        side, notes = streams.frame_side_view(stream)
        out |= {"frame_side_in_effect": side, "frame_side_notes": list(notes)}
    return out


def stream_out(
    stream: Stream,
    upload: Upload | None,
    links: LinkService | None = None,
    streams: StreamManager | None = None,
) -> StreamOut:
    in_effect = streams.detail_in_effect(stream.detail) if streams is not None else "standard"
    return StreamOut(
        **link_fields(stream, links),
        id=stream.id,
        name=stream.name,
        kind=stream.kind,
        has_uri=bool(stream.uri),
        cadence_preset=stream.cadence_preset,
        retention_days=stream.retention_days,
        retention_hold_until=stream.retention_hold_until,
        retention_held_days=stream.retention_held_days if stream.retention_hold_until else None,
        schedule=stream.schedule,
        created_at=stream.created_at,
        upload=upload_out(upload) if upload is not None else None,
        detail=stream.detail,
        detail_in_effect="high" if in_effect == "high" else "standard",
        **_frame_fields(stream, streams),
    )


def forget_watch_lock(request: Request, stream_id: str, lock: asyncio.Lock) -> None:
    """The stream was deleted: its lock leaves the table (the monitors share it). A request that
    already holds or awaits this lock object finds the stream gone and answers 404. Routes load
    the stream (404) before they take its lock, so a later request for the deleted stream, or one
    for an id that never existed, adds no entry; only one that read the stream just before the
    delete can leave a lock behind, one per such race."""
    locks: dict[str, asyncio.Lock] | None = getattr(request.app.state, "watch_locks", None)
    if locks is not None and locks.get(stream_id) is lock:
        del locks[stream_id]


def watch_lock(request: Request, stream_id: str) -> asyncio.Lock:
    """Serialises the engine changes of one stream (start, stop, ask changes). For a
    stream that should exist use stream_lock, so an unknown id adds no entry."""
    locks: dict[str, asyncio.Lock] | None = getattr(request.app.state, "watch_locks", None)
    if locks is None:
        locks = {}
        request.app.state.watch_locks = locks
    return locks.setdefault(stream_id, asyncio.Lock())


async def stream_lock(request: Request, store: Store, stream_id: str) -> asyncio.Lock:
    """watch_lock of a stream that exists (404 otherwise), so an unknown id adds no entry."""
    async with store.unit_of_work() as uow:
        await load_stream(uow, stream_id)
    return watch_lock(request, stream_id)


def unlimited_store(request: Request) -> Store:
    """The engine's store, without time limits: deleting weeks of readings is one long statement (the
    cascade), which on the API's store would be cancelled and rolled back at every try."""
    store: Store = request.app.state.work_store
    return store


async def follow_asks(store: Store, streams: StreamManager, stream_id: str) -> None:
    """Make the engine match the stream's asks (module docstring). Hold watch_lock."""
    async with store.unit_of_work() as uow:
        stream = await uow.streams.get(stream_id)
        asks = await uow.asks.list_for_stream(stream_id)
        run = await latest_run(uow, stream_id)
    if stream is None or stream.kind not in WATCHABLE or run is None:
        return
    await streams.apply_asks(stream, asks, run.id)


# --- routes ------------------------------------------------------------------------------------


def _cursor_time(text: str) -> datetime:
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        raise ValidationFailed("invalid cursor") from None
    if stamp.tzinfo is None:
        raise ValidationFailed("invalid cursor")
    return stamp


FRAME_RATE_PER_S = 5.0  # GET /streams/{id}/frame: sustained requests a second per credential
FRAME_BURST = 10


MIN_MAX_PX = 32

LIST_STATES = ("idle", "starting", "running", "paused", "degraded", "stopped", "failed")
LIST_INCLUDES = ("status", "asks")


def _words(values: list[str] | None, allowed: tuple[str, ...], what: str) -> list[str]:
    """Repeated or comma-separated query values, checked against `allowed`."""
    words = [w.strip() for v in values or [] for w in v.split(",") if w.strip()]
    bad = [w for w in words if w not in allowed]
    if bad:
        raise ValidationFailed(f"unknown {what} {bad[0]!r}; use {', '.join(allowed)}")
    return words


@router.get(
    "/streams",
    response_model=list[StreamOut],
    responses={
        200: {
            "headers": {
                "X-Next-Cursor": {
                    "description": "With `limit`: the `cursor` of the next page; absent on the last page.",
                    "schema": {"type": "string"},
                }
            }
        },
        **problem_responses(422),
    },
)
async def list_streams(
    *,
    response: Response,
    store: AppStore,
    links: Links,
    streams: Streams,
    clock: AppClock,
    limit: Annotated[
        int | None,
        Query(
            ge=1, le=200, description="Page size. Without `limit` and `cursor`: the whole list, as before."
        ),
    ] = None,
    cursor: Annotated[
        str | None, Query(max_length=500, description="`X-Next-Cursor` of the previous page.")
    ] = None,
    state: Annotated[
        list[str] | None,
        Query(
            description="Only streams in these states (repeat or comma-separate): " + ", ".join(LIST_STATES)
        ),
    ] = None,
    kind: Annotated[list[StreamKind] | None, Query(description="Only streams of these kinds.")] = None,
    include: Annotated[
        list[str] | None,
        Query(
            description="Embed more per stream (comma-separated): `status` (run state) and `asks` (each ask "
            "with its current answer)."
        ),
    ] = None,
) -> list[StreamOut]:
    """Streams, newest first (the body is always a JSON array). With `limit` (and `cursor`) the list is
    paged by keyset and the next page's cursor is in the `X-Next-Cursor` header; the body stays an
    array so existing clients keep working. `state` and `kind` filter, `include=status,asks` embeds the
    run state and the asks with their current answer: a fixed number of queries per page, however
    many streams and asks it holds."""
    states = set(_words(state, LIST_STATES, "state"))
    includes = set(_words(include, LIST_INCLUDES, "include"))
    after = decode_cursor(cursor, str, str) if cursor else None
    async with store.unit_of_work() as uow:
        rows = await uow.streams.list_all()
        rows.sort(key=lambda s: (s.created_at, s.id), reverse=True)
        if kind:
            rows = [s for s in rows if s.kind in kind]
        if after is not None:
            rows = [s for s in rows if (s.created_at, s.id) < (_cursor_time(after[0]), after[1])]
        runs = (
            await uow.runs.latest_for_streams([s.id for s in rows])
            if (states or "status" in includes or "asks" in includes)
            else {}
        )
        statuses = (
            {s.id: status_for(streams, s.id, s, runs.get(s.id)) for s in rows}
            if (states or "status" in includes)
            else {}
        )
        if states:
            rows = [s for s in rows if statuses[s.id].state in states]
        more = limit is not None and len(rows) > limit
        if limit is not None:
            rows = rows[:limit]
        ids = [s.id for s in rows]
        uploads = await uow.uploads.get_for_streams([s.id for s in rows if s.kind is StreamKind.FILE])
        answers: dict[str, list[AnswerOut]] = {}
        if "asks" in includes:
            asks = await uow.asks.list_for_streams(ids)
            visible = {sid: [a for a in lst if a.archived_at is None] for sid, lst in asks.items()}
            page_runs = [runs[sid] for sid in ids if sid in runs]
            active = frozenset(
                r.id
                for r in page_runs
                if (live := active_run_of(streams, r.stream_id)) is not None and live.id == r.id
            )
            found = await load_answers(
                uow,
                {r.id: visible[r.stream_id] for r in page_runs},
                page_runs,
                active_run_ids=active,
                now=clock.now(),
            )
            for sid in ids:
                run = runs.get(sid)
                answers[sid] = [
                    AnswerOut.of(a)
                    for a in (
                        found[run.id]
                        if run is not None
                        else build_answers(visible[sid], {}, {}, run_active=False, now=clock.now())
                    )
                ]
    now = clock.now()
    out = []
    for s in rows:
        item = stream_out(s, uploads.get(s.id), links, streams)
        if "status" in includes:
            item = item.model_copy(update={"status": statuses[s.id].model_copy(update={"server_time": now})})
        if "asks" in includes:
            item = item.model_copy(update={"asks": answers[s.id]})
        out.append(item)
    if more and rows:
        last = rows[-1]
        response.headers["X-Next-Cursor"] = encode_cursor(last.created_at.isoformat(), last.id)
    return out


@router.post(
    "/streams",
    status_code=status.HTTP_201_CREATED,
    response_model=StreamOut,
    responses=problem_responses(404, 409, 422),
)
async def create_stream(
    *,
    body: StreamCreateIn,
    store: AppStore,
    uploads: Uploads,
    clock: AppClock,
    policy: StreamPolicy,
    links: Links,
    streams: Streams,
    settings: AppSettings,
) -> StreamOut:
    """Add a stream. `file`: from an upload (`upload_id`); the stream gets a run that
    starts with its first enabled ask. Cameras (`rtsp`, `http`) need a `uri`."""
    check_frame_side(body.frame_max_side)
    if body.kind is StreamKind.FILE:
        if body.upload_id is None or body.uri is not None:
            raise ValidationFailed("a file stream needs an upload_id (POST /uploads) and no uri")
        return await _create_file_stream(body, store, uploads, clock, streams, settings)
    if body.upload_id is not None:
        raise ValidationFailed("only file streams take an upload_id")
    check_uri(body.kind, body.uri, policy)
    stream = new_stream(body, clock, uri=body.uri)
    async with store.unit_of_work() as uow:
        await add_stream(uow, stream, settings)
        await uow.commit()
    return stream_out(stream, None, links, streams)


def new_stream(body: StreamCreateIn, clock: Clock, *, uri: str | None) -> Stream:
    return Stream(
        id=new_id(),
        name=body.name,
        kind=body.kind,
        uri=uri,
        cadence_preset=body.cadence_preset,
        retention_days=body.retention_days,
        detail=body.detail,
        frame_max_side=body.frame_max_side,
        created_at=clock.now(),
    )


async def add_stream(uow: UnitOfWork, stream: Stream, settings: Settings) -> None:
    if len(await uow.streams.list_all()) >= settings.max_streams:
        raise StreamLimit(f"this install holds {settings.max_streams} streams (OPENSPAN03_MAX_STREAMS)")
    try:
        await uow.streams.add(stream)
    except Conflict:
        raise Conflict(f"a stream named {stream.name!r} exists") from None


async def _create_file_stream(  # noqa: PLR0917  # one call site
    body: StreamCreateIn,
    store: Store,
    uploads: UploadService,
    clock: Clock,
    streams: StreamManager,
    settings: Settings,
) -> StreamOut:
    upload_id = body.upload_id or ""
    async with store.unit_of_work() as uow:
        upload = await uow.uploads.get(upload_id)
        if upload is None:
            raise NotFound(f"upload {upload_id}")
        stream = new_stream(body, clock, uri=str(uploads.path_of(upload)))
        await add_stream(uow, stream, settings)
        await uow.uploads.attach(upload.id, stream.id)
        pending = Run(id=new_id(), stream_id=stream.id, mode=RunMode.BATCH, started_at=clock.now())
        await uow.runs.add(pending)
        await uow.commit()
    return stream_out(stream, upload.model_copy(update={"stream_id": stream.id}), streams=streams)


async def _with_upload(store: Store, stream_id: str) -> tuple[Stream, Upload | None]:
    async with store.unit_of_work() as uow:
        stream = await load_stream(uow, stream_id)
        return stream, await uow.uploads.get_for_stream(stream_id)


@router.post(
    "/streams/resolve-check",
    response_model=ResolveCheckOut,
    responses=problem_responses(422, 429),
)
async def resolve_check(body: ResolveCheckIn, links: Links, policy: StreamPolicy) -> ResolveCheckOut:
    """What a pasted link is, without storing anything: kind (`direct` or `resolved`), the
    page's title, whether it is live, the picture size and, when it cannot be watched, the
    coded `problem` (a 200 with `ok: false`; the same codes as a stream's `reason_code`).
    The link goes through the same URL policy as a stream's. At most `resolver_preview_per_minute`
    checks a minute per install (429 `link.rate_limited`, with Retry-After), and a page lookup
    never queues behind the others (`resolver_busy`). The video address is not returned."""
    scheme = urlsplit(body.uri).scheme.lower()
    check_uri(StreamKind.RTSP if scheme in ("rtsp", "rtsps") else StreamKind.HTTP, body.uri, policy)
    wait = links.preview_allowed()
    if wait is not None:
        raise LinkCheckRateLimited.after(wait)
    try:
        found = await links.resolve(body.uri, wait=False)
    except LinkProblem as exc:
        return ResolveCheckOut(
            ok=False,
            link_kind=None,
            title=None,
            live=None,
            width=None,
            height=None,
            extractor=None,
            resolved_at=None,
            problem=LinkProblemOut(
                code=exc.code, detail=exc.detail, raw=exc.raw, retry_after_s=exc.retry_after_s
            ),
        )
    return ResolveCheckOut(
        ok=True,
        link_kind=found.kind,
        title=found.title,
        live=found.live,
        width=found.width,
        height=found.height,
        extractor=found.extractor,
        resolved_at=found.resolved_at,
        problem=None,
    )


@router.get("/streams/{stream_id}", response_model=StreamOut, responses=problem_responses(404))
async def get_stream(stream_id: str, store: AppStore, links: Links, streams: Streams) -> StreamOut:
    stream, upload = await _with_upload(store, stream_id)
    return stream_out(stream, upload, links, streams)


@router.patch("/streams/{stream_id}", response_model=StreamOut, responses=problem_responses(404, 409, 422))
async def update_stream(
    *,
    stream_id: str,
    body: StreamUpdateIn,
    store: AppStore,
    policy: StreamPolicy,
    links: Links,
    streams: Streams,
    settings: AppSettings,
    clock: AppClock,
) -> StreamOut:
    """Rename or edit a stream. A running stream keeps its source until the next start;
    `detail` is the exception: it applies to a running stream from its next beats, without
    a restart and without resetting anything else. `frame_max_side` (the picture size) is read
    when the source is built, so it applies from the stream's next start; the running stream's
    own size is `frame_side_in_effect` of its status."""
    async with store.unit_of_work() as uow:
        stream = await load_stream(uow, stream_id, for_update=True)
        changes = body.model_dump(exclude_unset=True)
        if any(changes.get(key, "") is None for key in ("name", "cadence_preset", "detail")):
            raise ValidationFailed("name, cadence_preset and detail cannot be null")
        check_frame_side(changes.get("frame_max_side"))
        if "retention_days" in changes:  # a shortened setting waits (cooling-off): domain.retention
            changes |= hold_update(
                stream, changes["retention_days"], clock.now(), settings.retention_hold_hours
            )
        if "uri" in changes:
            if stream.kind is StreamKind.FILE:
                raise ValidationFailed("the video of a file stream cannot change")
            check_uri(stream.kind, changes["uri"], policy)
        updated = stream.model_copy(update=changes)
        try:
            await uow.streams.update(updated)
        except Conflict:
            raise Conflict(f"a stream named {updated.name!r} exists") from None
        upload = await uow.uploads.get_for_stream(stream_id)
        await uow.commit()
    if "uri" in changes:
        links.forget(stream_id)  # what was known belonged to the old link
    if "detail" in changes:
        streams.set_detail(stream_id, updated.detail)
    return stream_out(updated, upload, links, streams)


@router.delete(
    "/streams/{stream_id}", status_code=status.HTTP_204_NO_CONTENT, responses=problem_responses(404, 409)
)
async def delete_stream(
    *,
    stream_id: str,
    request: Request,
    store: AppStore,
    streams: Streams,
    uploads: Uploads,
    frames: Frames,
    links: Links,
) -> None:
    """Delete the stream with its asks, runs, decisions, events, frames and uploaded file."""
    lock = await stream_lock(request, store, stream_id)
    async with lock:  # no ask change or start may resume it meanwhile
        if is_running(streams, stream_id):
            raise StreamRunning("stop the stream before deleting it")
        async with unlimited_store(request).unit_of_work() as uow:
            await load_stream(uow, stream_id)
            upload = await uow.uploads.get_for_stream(stream_id)
            runs = await uow.runs.list_for_stream(stream_id)
            await uow.streams.delete(stream_id)
            await uow.commit()
        streams.forget(stream_id)  # its finished runtime, drop count and metric series
        if (monitors := getattr(request.app.state, "monitors", None)) is not None:
            monitors.forget(stream_id)
    forget_watch_lock(request, stream_id, lock)
    links.forget(stream_id)
    for run in runs:
        await frames.delete_run(run.id)
    if upload is not None:
        await uploads.delete_file(upload)


@router.get(
    "/streams/{stream_id}/media",
    response_class=MediaFileResponse,
    responses={
        200: {"content": {"video/*": {}}, "description": "The video (Range requests give 206)."},
        206: {"description": "Partial content"},
        **problem_responses(400, 404, 416),
    },
)
async def stream_media(stream_id: str, store: AppStore, uploads: Uploads, pools: Pools) -> MediaFileResponse:
    """The uploaded video of a `file` stream, with HTTP Range support (seeking). The path
    comes from the stored upload, never from the request; the file is read off the
    event loop."""
    async with store.unit_of_work() as uow:
        await load_stream(uow, stream_id)
        upload = await uow.uploads.get_for_stream(stream_id)
    if upload is None:
        raise NotFound(f"stream {stream_id} has no uploaded video")
    path = uploads.path_of(upload)
    found = await pools.run_io(_stat_file, path)
    if found is None:
        raise NotFound(f"the video of stream {stream_id} is gone")
    return MediaFileResponse(
        path,
        stat_result=found,
        media_type=content_type_of(upload),
        headers={"Cache-Control": "private, max-age=3600"},
        content_disposition_type="inline",
    )


@router.get(
    "/streams/{stream_id}/frame",
    response_class=Response,
    responses={
        200: {
            "content": {"image/jpeg": {}},
            "headers": {
                "X-Frame-T-Ms": {"description": "Media time of the frame.", "schema": {"type": "integer"}},
                "X-Frame-Age-Ms": {
                    "description": "How old the frame was when it was served.",
                    "schema": {"type": "integer"},
                },
                "X-Frame-Run-Id": {
                    "description": "The run the frame belongs to.",
                    "schema": {"type": "string"},
                },
            },
        },
        **problem_responses(404, 422, 429),
    },
)
async def stream_frame(
    *,
    stream_id: str,
    store: AppStore,
    streams: Streams,
    pools: Pools,
    thumbs: Thumbs,
    limiter: FrameLimiter,
    clock: AppClock,
    principal: CurrentPrincipal,
    max_px: Annotated[
        int | None,
        Query(
            ge=MIN_MAX_PX,
            le=MAX_PX_LIMIT,
            description="Longest side in pixels at most; the size is the largest of "
            + ", ".join(map(str, SIZE_LADDER))
            + " not above it. Omitted: the frame as analysed, unchanged.",
        ),
    ] = None,
) -> Response:
    """The newest frame the engine analysed for a running stream, as JPEG: no preview socket
    and no kept event frame needed. It is the frame the pipeline already holds (no decode for the
    full size; a `max_px` copy is made once and cached). Answers 404 `stream.no_frame` while the
    stream is not running or has not analysed a frame yet, and 429 `frame.rate_limited` (with
    `Retry-After`) above 5 requests a second per credential (burst 10)."""
    wait = limiter.take(principal.credential_id, clock.monotonic())
    if wait > 0:
        raise FrameRateLimited("too many frame requests", retry_after_s=wait)
    async with store.unit_of_work() as uow:
        await load_stream(uow, stream_id)
    runtime = streams.runtime(stream_id)
    frame = runtime.latest_frame() if runtime is not None and not runtime.done else None
    if runtime is None or frame is None:
        raise StreamNoFrame("the stream is not running, or has not analysed a frame yet")
    t_ms, jpeg, wall = frame
    if max_px is not None:
        key = f"{runtime.run_id}:{t_ms}"
        small = thumbs.get(key, max_px)
        if small is None:
            try:
                small = await pools.run_image(shrink, jpeg, max_px)
            except ValueError:
                raise StreamNoFrame("the frame could not be decoded") from None
            thumbs.put(key, max_px, small)
        jpeg = small
    age = max(0, round((clock.now() - wall).total_seconds() * 1000))
    return Response(
        jpeg,
        media_type="image/jpeg",
        headers={
            "Cache-Control": "no-store",
            "X-Frame-T-Ms": str(t_ms),
            "X-Frame-Age-Ms": str(age),
            "X-Frame-Run-Id": runtime.run_id,
        },
    )


@router.get("/streams/{stream_id}/status", response_model=StreamStatusOut, responses=problem_responses(404))
async def stream_status(
    stream_id: str, store: AppStore, streams: Streams, clock: AppClock
) -> StreamStatusOut:
    async with store.unit_of_work() as uow:
        await load_stream(uow, stream_id)
    return (await status_of(store, streams, stream_id)).model_copy(update={"server_time": clock.now()})


@router.post(
    "/streams/{stream_id}/start",
    response_model=StreamStatusOut,
    responses=problem_responses(404, 409, 422, 502),
)
async def start_stream(
    *,
    stream_id: str,
    request: Request,
    store: AppStore,
    streams: Streams,
    pools: Pools,
    clock: AppClock,
    body: StartIn | None = Body(default=None),  # noqa: B008  # FastAPI's way to make a body optional
) -> StreamStatusOut:
    """Start a new run with the stream's enabled asks (a run still waiting for its first
    ask is used instead). `file`, `rtsp`, `http` and `push` streams can be watched; `demo`
    gives `stream.kind_unsupported` for now. Without a `mode`, live sources (cameras,
    push) run `live` and files `batch`; a push stream runs live only."""
    async with store.unit_of_work() as uow:
        stream = await load_stream(uow, stream_id)
        asks: list[Ask] = await uow.asks.list_for_stream(stream_id)
        run = await latest_run(uow, stream_id)
    if stream.kind not in WATCHABLE:
        raise StreamKindUnsupported(f"streams of kind '{stream.kind.value}' cannot be watched yet")
    if body is not None and "mode" in body.model_fields_set:
        mode = body.mode
    else:
        mode = RunMode.LIVE if stream.kind in LIVE_KINDS else RunMode.BATCH
    if stream.kind is StreamKind.PUSH and mode is not RunMode.LIVE:
        raise ValidationFailed("push streams are watched live")
    if not any(a.enabled and a.spec is not None for a in asks):
        raise StreamNoAsks("add an ask (and enable it) before starting the stream")
    if stream.kind is StreamKind.FILE and (
        not stream.uri or not await pools.run_io(Path(stream.uri).is_file)
    ):
        raise SourceError("the uploaded file is missing", reason="not_found")
    async with watch_lock(request, stream_id):
        async with store.unit_of_work() as uow:
            await load_stream(uow, stream_id)  # deleted while this request waited for the lock: 404
        if is_running(streams, stream_id):
            raise StreamRunning("the stream is already running")
        waiting = (
            run is not None and run.mode is mode and run.ended_at is None and not run.stats.get("frames")
        )
        if waiting and run is not None and streams.runtime(stream_id) is None:
            started = await streams.resume(stream, asks, run.id)
        else:
            started = await streams.start(stream, asks, mode=mode)
    return StreamStatusOut.of(started).model_copy(update={"server_time": clock.now()})


@router.post(
    "/streams/{stream_id}/stop", response_model=StreamStatusOut, responses=problem_responses(404, 409)
)
async def stop_stream(
    stream_id: str, request: Request, store: AppStore, streams: Streams, clock: AppClock
) -> StreamStatusOut:
    """Stop the run and flush what it buffered. Stopping a run that already ended returns
    its last status; a stream that has not run since the app started gives
    `stream.not_running`."""
    async with store.unit_of_work() as uow:
        await load_stream(uow, stream_id)
    async with watch_lock(request, stream_id):
        if streams.runtime(stream_id) is None:
            raise StreamNotRunning("the stream has not run since the app started")
        return StreamStatusOut.of(await streams.stop(stream_id)).model_copy(
            update={"server_time": clock.now()}
        )
