"""Demo clips, served under /templates (task 7.2; the name is from before 1.1.0 and kept so nothing
breaks). Five scenarios from demos/manifest.json, each a set of hand-checked asks and a public
demo clip fetched on demand (docs/demos.md). Not the camera templates: see
api/routers/camera_templates.py.

- GET  /templates                 every template with its clip, licence and `clip_available`
- GET  /templates/{id}            one template
- POST /templates/{id}/fetch      download the clip in the background (202, idempotent)
- GET  /templates/{id}/fetch      progress of that download
- POST /templates/{id}/run        watch the clip with the template's asks (batch or live)

The service is created on first use from the app's settings and pools.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Annotated

from fastapi import APIRouter, Body, Depends, Request, status

from openspan03.api.deps import AppSettings, AppStore, Streams, Uploads, problem_responses
from openspan03.api.routers.streams import watch_lock
from openspan03.api.schemas import (
    StreamStatusOut,
    TemplateAskDetailOut,
    TemplateClipOut,
    TemplateClipSourceOut,
    TemplateDetailOut,
    TemplateExpectOut,
    TemplateFetchOut,
    TemplateRunIn,
    TemplateRunOut,
)
from openspan03.config import Settings
from openspan03.errors import StreamLimit
from openspan03.services.executors import Executors
from openspan03.services.templates import (
    FetchStatus,
    Manifest,
    Template,
    TemplateService,
    find_manifest,
    load_manifest,
)

_log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["demo-clips"], responses=problem_responses(401, 403))


async def get_templates(request: Request) -> TemplateService:
    """The app's template service, made on first use (manifest read off the event loop)."""
    state = request.app.state
    service: TemplateService | None = getattr(state, "templates", None)
    if service is not None:
        return service
    settings: Settings = state.settings
    executors: Executors = state.executors
    manifest: Manifest | None = None
    path = await executors.run_io(find_manifest, settings.demos_manifest_file)
    if path is None:
        _log.warning("templates: no demos/manifest.json found; the gallery is empty")
    else:
        try:
            manifest = await executors.run_io(load_manifest, path)
        except ValueError as exc:
            _log.error("templates: invalid manifest, the gallery is empty: %s", exc)
    service = getattr(state, "templates", None)  # another request may have made it meanwhile
    if service is None:
        service = TemplateService(
            manifest, clips_dir=settings.demo_clips_path(), executors=executors, clock=state.clock
        )
        state.templates = service
    return service


Templates = Annotated[TemplateService, Depends(get_templates)]


def fetch_out(s: FetchStatus) -> TemplateFetchOut:
    return TemplateFetchOut(
        template_id=s.template_id,
        state=s.state,
        bytes_done=s.bytes_done,
        bytes_total=s.bytes_total,
        error=s.error,
    )


async def template_out(service: TemplateService, t: Template) -> TemplateDetailOut:
    clip = t.clip
    return TemplateDetailOut(
        id=t.id,
        name=t.name,
        description=t.description,
        category=t.category,
        cadence_preset=t.cadence_preset,
        asks=[
            TemplateAskDetailOut(
                question=a.question,
                spec=a.spec,
                expect=TemplateExpectOut.model_validate(a.expect.model_dump()),
            )
            for a in t.asks
        ],
        clip=None
        if clip is None
        else TemplateClipOut(
            file=clip.file,
            origin=clip.origin,
            codec=clip.video.codec,
            width=clip.video.width,
            height=clip.video.height,
            duration_s=clip.video.duration_s,
            download_bytes=clip.download_bytes(),
            generate=clip.generate,
            sources=[TemplateClipSourceOut.model_validate(s.model_dump()) for s in clip.sources],
        ),
        clip_available=await service.clip_available(t),
        fetch=fetch_out(await service.fetch_status(t.id)),
    )


@router.get("/templates", response_model=list[TemplateDetailOut])
async def list_templates(service: Templates) -> list[TemplateDetailOut]:
    """The template gallery: five scenarios, their asks (question, spec, expected accuracy
    from the benchmark), the demo clip with its licence, and whether it is on this server."""
    return [await template_out(service, t) for t in service.templates()]


@router.get("/templates/{template_id}", response_model=TemplateDetailOut, responses=problem_responses(404))
async def get_template(template_id: str, service: Templates) -> TemplateDetailOut:
    return await template_out(service, service.get(template_id))


@router.post(
    "/templates/{template_id}/fetch",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=TemplateFetchOut,
    responses=problem_responses(404, 409),
)
async def fetch_clip(template_id: str, service: Templates) -> TemplateFetchOut:
    """Download the template's demo clip in the background from the URLs in the manifest
    (nothing in the request names a URL), check every part's size and sha256, and build
    the clip. Idempotent: a fetch in progress or a clip already here is reported as is.
    Poll GET /templates/{id}/fetch. A recorded clip (the screen demo) gives
    `template.clip_not_downloadable` with the command that records it."""
    return fetch_out(await service.fetch(template_id))


@router.get(
    "/templates/{template_id}/fetch", response_model=TemplateFetchOut, responses=problem_responses(404)
)
async def fetch_progress(template_id: str, service: Templates) -> TemplateFetchOut:
    return fetch_out(await service.fetch_status(template_id))


@router.post(
    "/templates/{template_id}/run",
    response_model=TemplateRunOut,
    responses=problem_responses(404, 409, 422, 502),
)
async def run_template(
    *,
    template_id: str,
    request: Request,
    service: Templates,
    store: AppStore,
    streams: Streams,
    uploads: Uploads,
    settings: AppSettings,
    body: TemplateRunIn | None = Body(default=None),  # noqa: B008  # FastAPI's way to make a body optional
) -> TemplateRunOut:
    """Watch the template's clip with its asks. The first run makes a `file` stream named
    "<template name> (demo)" with the template's asks; later runs reuse that stream and
    its asks as they are now (edited or not) and start a new run, unless `new_stream` is
    true. A stream that is still running is returned as it is (`already_running`). No
    clip on the server: `template.clip_missing`, naming the fetch to run first."""
    options = body or TemplateRunIn()
    if options.new_stream:  # each one copies a clip into the data dir and adds a stream
        async with store.unit_of_work() as uow:
            if len(await uow.streams.list_all()) >= settings.max_streams:
                raise StreamLimit(
                    f"this install holds {settings.max_streams} streams (OPENSPAN03_MAX_STREAMS)"
                )

    def lock_for(stream_id: str) -> asyncio.Lock:
        return watch_lock(request, stream_id)

    result = await service.run(
        template_id,
        mode=options.mode,
        new_stream=options.new_stream,
        store=store,
        streams=streams,
        uploads=uploads,
        lock_for=lock_for,
    )
    return TemplateRunOut(
        template_id=result.template_id,
        stream_id=result.stream_id,
        run_id=result.run_id,
        mode=result.mode,
        reused_stream=result.reused_stream,
        already_running=result.already_running,
        status=StreamStatusOut.of(result.status) if result.status is not None else None,
    )
