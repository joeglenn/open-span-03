"""Asks: /api/v1/streams/{id}/asks CRUD and POST /api/v1/asks/compile (task 2.14).

Changing the asks of a running stream applies from the next beat (see
openspan03.api.routers.streams: stop, then resume the same run with the new list).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from pathlib import Path

from fastapi import APIRouter, Request, status

from openspan03.adapters.sources.ffmpeg import FfmpegFileSource, FfmpegOptions
from openspan03.api.deps import (
    AppClock,
    AppSettings,
    AppStore,
    CanLocate,
    Compiler,
    Frames,
    Streams,
    problem_responses,
)
from openspan03.api.routers.streams import (
    follow_asks,
    load_stream,
    stream_lock,
    unlimited_store,
    watch_lock,
)
from openspan03.api.schemas import AskCreateIn, AskOut, AskUpdateIn, CompileIn, CompileOut
from openspan03.domain.ask_rules import analyse, preview_line
from openspan03.domain.asks import Alert, AskSpec
from openspan03.domain.models import Ask, StreamKind, new_id
from openspan03.errors import AskLimit, NotFound, ValidationFailed
from openspan03.ports.repositories import UnitOfWork
from openspan03.ports.storage import frame_key

_log = logging.getLogger(__name__)

SAMPLE_FRAME_TIMEOUT_S = 10.0

router = APIRouter(prefix="/api/v1", tags=["asks"], responses=problem_responses(401, 403))


def ask_out(ask: Ask, *, can_locate: bool = True) -> AskOut:
    return AskOut.of(ask, preview_line(ask.spec, can_locate=can_locate) if ask.spec is not None else None)


async def _load_ask(uow: UnitOfWork, stream_id: str, ask_id: str) -> Ask:
    ask = await uow.asks.get(ask_id)
    if ask is None or ask.stream_id != stream_id:
        raise NotFound(f"ask {ask_id}")
    return ask


def _with_alert(spec: AskSpec, alert: Alert | None) -> AskSpec:
    """The spec with this alert rule, validated again (`alert.on` must be an option key)."""
    data = spec.model_dump(mode="json")
    data["alert"] = None if alert is None else alert.model_dump(mode="json")
    try:
        return AskSpec.model_validate(data)
    except ValueError as exc:
        raise ValidationFailed("alert.on must be one of the option keys of the ask") from exc


_SAMPLES = asyncio.Semaphore(2)  # at most two sample frames decoded at once: each one is an ffmpeg


async def _first_frame(path: Path) -> bytes | None:
    async with _SAMPLES:
        source = FfmpegFileSource(path, options=FfmpegOptions())
        try:
            async with asyncio.timeout(SAMPLE_FRAME_TIMEOUT_S):
                async for frame in source.frames():
                    return frame.jpeg
        finally:
            with contextlib.suppress(Exception):
                await source.close()
    return None


@router.get("/streams/{stream_id}/asks", response_model=list[AskOut], responses=problem_responses(404))
async def list_asks(
    stream_id: str, store: AppStore, can_locate: CanLocate, include_archived: bool = False
) -> list[AskOut]:
    """The stream's asks in order (position, then id). Archived asks are left out unless
    `include_archived=true`."""
    async with store.unit_of_work() as uow:
        await load_stream(uow, stream_id)
        asks = await uow.asks.list_for_stream(stream_id)
    return [ask_out(a, can_locate=can_locate) for a in asks if include_archived or a.archived_at is None]


@router.post(
    "/streams/{stream_id}/asks",
    status_code=status.HTTP_201_CREATED,
    response_model=AskOut,
    responses=problem_responses(404, 409, 422),
)
async def create_ask(
    *,
    stream_id: str,
    body: AskCreateIn,
    request: Request,
    store: AppStore,
    streams: Streams,
    compiler: Compiler,
    clock: AppClock,
    settings: AppSettings,
    can_locate: CanLocate,
) -> AskOut:
    """Add an ask. Without `spec` the question is compiled now (the heuristic spec when
    the deep model is not there). On a watched stream it applies from the next beat; a
    file stream waiting for its first ask starts."""
    async with store.unit_of_work() as uow:
        await load_stream(uow, stream_id)
        if len(await uow.asks.list_for_stream(stream_id)) >= settings.max_asks_per_stream:
            raise AskLimit(
                f"a stream holds {settings.max_asks_per_stream} asks (OPENSPAN03_MAX_ASKS_PER_STREAM)"
            )
    spec = body.spec if body.spec is not None else (await compiler.compile(body.question)).spec
    if body.alert is not None:
        spec = _with_alert(spec, body.alert)
    async with watch_lock(request, stream_id):
        async with store.unit_of_work() as uow:
            existing = await uow.asks.list_for_stream(stream_id)
            if len(existing) >= settings.max_asks_per_stream:
                raise AskLimit(
                    f"a stream holds {settings.max_asks_per_stream} asks (OPENSPAN03_MAX_ASKS_PER_STREAM)"
                )
            position = body.position
            if position is None:
                position = max((a.position for a in existing), default=-1) + 1
            ask = Ask(
                id=new_id(),
                stream_id=stream_id,
                question=body.question,
                spec=spec,
                enabled=body.enabled,
                position=position,
                created_at=clock.now(),
            )
            await uow.asks.add(ask)
            await uow.commit()
        if ask.enabled:
            await follow_asks(store, streams, stream_id)
    return ask_out(ask, can_locate=can_locate)


@router.get("/streams/{stream_id}/asks/{ask_id}", response_model=AskOut, responses=problem_responses(404))
async def get_ask(stream_id: str, ask_id: str, store: AppStore, can_locate: CanLocate) -> AskOut:
    async with store.unit_of_work() as uow:
        return ask_out(await _load_ask(uow, stream_id, ask_id), can_locate=can_locate)


@router.patch(
    "/streams/{stream_id}/asks/{ask_id}", response_model=AskOut, responses=problem_responses(404, 422)
)
async def update_ask(
    *,
    stream_id: str,
    ask_id: str,
    body: AskUpdateIn,
    request: Request,
    store: AppStore,
    streams: Streams,
    clock: AppClock,
    can_locate: CanLocate,
) -> AskOut:
    """Edit an ask (`question`, `spec`, `alert`, `enabled`, `position`, `archived`). An edited spec is
    validated and clamped by the domain model (for example cadence_hz to 0.2-5). A changed spec or
    `enabled` applies from the next beat."""
    changes = body.model_dump(exclude_unset=True)
    for key in ("question", "spec", "enabled", "position", "archived"):
        if key in changes and changes[key] is None:
            raise ValidationFailed(f"{key} cannot be null")
    async with await stream_lock(request, store, stream_id):
        async with store.unit_of_work() as uow:
            ask = await _load_ask(uow, stream_id, ask_id)
            update: dict[str, object] = {
                k: v for k, v in changes.items() if k not in ("spec", "alert", "archived")
            }
            if body.spec is not None:
                # Round trip through the domain model: every rule and clamp applies again.
                update["spec"] = AskSpec.model_validate(body.spec.model_dump(mode="json"))
            if "alert" in body.model_fields_set:
                base = update.get("spec", ask.spec)
                if not isinstance(base, AskSpec):
                    raise ValidationFailed("the ask has no compiled spec to put an alert rule on")
                update["spec"] = _with_alert(base, body.alert)
            if body.archived is True:
                if body.enabled:
                    raise ValidationFailed("an archived ask cannot be enabled")
                update["enabled"] = False
                update["archived_at"] = ask.archived_at or clock.now()
            elif body.archived is False:
                update["archived_at"] = None
            elif ask.archived_at is not None and update.get("enabled"):
                raise ValidationFailed("an archived ask cannot be enabled; set archived to false first")
            updated = ask.model_copy(update=update)
            Ask.model_validate(updated.model_dump())
            await uow.asks.update(updated)
            asks = await uow.asks.list_for_stream(stream_id)
            await uow.commit()
        if (updated.spec, updated.enabled) != (ask.spec, ask.enabled):
            await follow_asks(store, streams, stream_id)
        elif updated.question != ask.question:
            streams.tell_asks(stream_id, asks)  # the alerts carry the wording
    return ask_out(updated, can_locate=can_locate)


@router.delete(
    "/streams/{stream_id}/asks/{ask_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problem_responses(404),
)
async def delete_ask(
    stream_id: str, ask_id: str, request: Request, store: AppStore, streams: Streams
) -> None:
    """Hard delete: the ask and **all its stored readings, events and alerts** are erased and
    cannot be brought back; applies from the next beat. To remove an ask from the lists but
    keep its history, archive it instead (`PATCH` with `archived: true`)."""
    async with await stream_lock(request, store, stream_id):
        asks: list[Ask] = []
        try:
            async with unlimited_store(request).unit_of_work() as uow:
                ask = await _load_ask(uow, stream_id, ask_id)
                asks = await uow.asks.list_for_stream(stream_id)
                # First: an alert of this ask would wait for the delete, and all others behind it.
                streams.tell_asks(stream_id, [a for a in asks if a.id != ask_id])
                await uow.asks.delete(ask_id)
                await uow.commit()
        except BaseException:
            if asks:
                streams.tell_asks(stream_id, asks)
            raise
        if ask.enabled:
            await follow_asks(store, streams, stream_id)


@router.post("/asks/compile", response_model=CompileOut, responses=problem_responses(404, 422))
async def compile_ask(
    *,
    body: CompileIn,
    store: AppStore,
    streams: Streams,
    compiler: Compiler,
    frames: Frames,
    can_locate: CanLocate,
) -> CompileOut:
    """Preview what a question compiles to: spec, one-line preview, where it came from
    (`heuristic` or `deep`) and warnings. Never fails for a valid question: without the
    deep model the heuristic spec comes back with a warning. With `stream_id`, choice
    questions look at a recent frame of that stream to propose options."""
    sample: bytes | None = None
    warnings: list[str] = []
    if body.stream_id is not None:
        async with store.unit_of_work() as uow:
            stream = await load_stream(uow, body.stream_id)
        if analyse(body.question).spec.kind == "choice":
            sample = await _sample_frame(stream.id, stream.kind, stream.uri, streams, frames)
            if sample is None:
                warnings.append("no frame of the stream was available to look at")
    result = await compiler.compile(body.question, sample)
    return CompileOut(
        spec=result.spec,
        preview=preview_line(result.spec, can_locate=can_locate),
        source=result.source,
        warnings=[*result.warnings, *warnings],
    )


async def _sample_frame(
    stream_id: str, kind: StreamKind, uri: str | None, streams: Streams, frames: Frames
) -> bytes | None:
    """The newest frame of a running stream, else the first frame of an uploaded file."""
    runtime = streams.runtime(stream_id)
    if runtime is not None and not runtime.done and runtime.stats.last_t_media_ms >= 0:
        with contextlib.suppress(NotFound):
            return await frames.get(frame_key(runtime.run_id, runtime.stats.last_t_media_ms))
    if kind is StreamKind.FILE and uri:
        try:
            return await _first_frame(Path(uri))
        except Exception as exc:  # a sample frame is optional: compile without one
            _log.info("compile: no sample frame from stream %s: %s", stream_id, type(exc).__name__)
    return None
