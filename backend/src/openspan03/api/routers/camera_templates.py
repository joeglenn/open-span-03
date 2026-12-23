"""Camera templates: sets of asks for a kind of camera view, with no video (docs/templates.md).

- GET    /camera-templates              the four built-in ones, then the user's own by name
- POST   /camera-templates              make one (write)
- GET    /camera-templates/{id}         one
- PATCH  /camera-templates/{id}         rename, change the description or the asks (write)
- DELETE /camera-templates/{id}         delete one of the user's own (write)
- POST   /camera-templates/{id}/apply   use one: a new stream from a pasted link, or add its
                                        asks to a stream that exists; one transaction

Built-in templates answer 403 `camera_template.builtin` to PATCH and DELETE. The demo clips
keep their routes under /templates (api/routers/templates.py). Template writes are audited
(`camera_template.create`, `.update`, `.delete`).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from fastapi import APIRouter, Request, status

from openspan03.api.camera_template_schemas import (
    CameraTemplateApplyIn,
    CameraTemplateApplyOut,
    CameraTemplateAskIn,
    CameraTemplateCreateIn,
    CameraTemplateOut,
    CameraTemplateUpdateIn,
)
from openspan03.api.deps import (
    AppClock,
    AppSettings,
    AppStore,
    CanLocate,
    ClientIp,
    Compiler,
    CurrentPrincipal,
    Links,
    StreamPolicy,
    Streams,
    problem_responses,
)
from openspan03.api.routers.asks import ask_out
from openspan03.api.routers.streams import (
    add_stream,
    check_uri,
    follow_asks,
    load_stream,
    new_stream,
    stream_lock,
    stream_out,
    watch_lock,
)
from openspan03.api.schemas import StreamCreateIn
from openspan03.clock import Clock
from openspan03.domain.ask_rules import preview_line
from openspan03.domain.camera_templates import CameraTemplate, TemplateAsk, name_key
from openspan03.domain.models import Ask, AuditEntry, StreamKind, new_id
from openspan03.errors import (
    AskLimit,
    CameraTemplateBuiltin,
    CameraTemplateLimit,
    Conflict,
    NotFound,
    ValidationFailed,
)
from openspan03.ports.repositories import UnitOfWork
from openspan03.services.auth import Principal
from openspan03.services.camera_templates import (
    BUILTIN_TEMPLATES,
    builtin,
    builtin_name_keys,
    same_wording,
    spec_with_alert,
)

router = APIRouter(prefix="/api/v1", tags=["camera-templates"], responses=problem_responses(401, 403))

NEW_STREAM_LOCK = "new-stream-from-template"


def _out(template: CameraTemplate, can_locate: bool) -> CameraTemplateOut:
    return CameraTemplateOut.of(
        template, [preview_line(a.spec, can_locate=can_locate) for a in template.asks]
    )


async def _find(uow: UnitOfWork, template_id: str) -> CameraTemplate:
    found = builtin(template_id) or await uow.camera_templates.get(template_id)
    if found is None:
        raise NotFound(f"camera template {template_id}")
    return found


def _template_limit(cap: int) -> CameraTemplateLimit:
    return CameraTemplateLimit(
        f"this install holds {cap} templates of its own (OPENSPAN03_MAX_CAMERA_TEMPLATES)"
    )


def _check_name(name: str) -> None:
    if name_key(name) in builtin_name_keys():
        raise Conflict(f"{name!r} is the name of a built-in template; copy it under another name")


async def _audit(
    uow: UnitOfWork,
    clock: Clock,
    principal: Principal,
    ip: str | None,
    *,
    action: str,
    detail: dict[str, Any],
) -> None:
    entry = AuditEntry(
        id=new_id(), at=clock.now(), action=action, actor_user_id=principal.user_id, ip=ip, detail=detail
    )
    await uow.audit.add(entry)


async def _template_asks(items: Sequence[CameraTemplateAskIn], compiler: Compiler) -> list[TemplateAsk]:
    asks: list[TemplateAsk] = []
    for item in items:
        spec = item.spec if item.spec is not None else (await compiler.compile(item.question)).spec
        try:
            asks.append(TemplateAsk(question=item.question, spec=spec))
        except ValueError as exc:
            raise ValidationFailed(str(exc)) from None
    return asks


@router.get("/camera-templates", response_model=list[CameraTemplateOut])
async def list_camera_templates(store: AppStore, can_locate: CanLocate) -> list[CameraTemplateOut]:
    """The built-in templates (`builtin: true`), then the user's own by name. At most
    OPENSPAN03_MAX_CAMERA_TEMPLATES own ones exist, so the list is one page."""
    async with store.unit_of_work() as uow:
        own = await uow.camera_templates.list_all()
    return [_out(t, can_locate) for t in [*BUILTIN_TEMPLATES, *own]]


@router.post(
    "/camera-templates",
    status_code=status.HTTP_201_CREATED,
    response_model=CameraTemplateOut,
    responses=problem_responses(409, 422),
)
async def create_camera_template(
    *,
    body: CameraTemplateCreateIn,
    store: AppStore,
    compiler: Compiler,
    clock: AppClock,
    settings: AppSettings,
    principal: CurrentPrincipal,
    ip: ClientIp,
    can_locate: CanLocate,
) -> CameraTemplateOut:
    """Make a template of your own. Names are unique per install, ignoring case and spacing
    (409), and may not be a built-in name. A question without a `spec` is compiled now.
    Over OPENSPAN03_MAX_CAMERA_TEMPLATES: 409 `limit.camera_templates`."""
    # The cheap refusals come before any question is compiled (a compile can reach the deep model).
    _check_name(body.name)
    async with store.unit_of_work() as uow:
        if await uow.camera_templates.count() >= settings.max_camera_templates:
            raise _template_limit(settings.max_camera_templates)
    asks = await _template_asks(body.asks, compiler)
    now = clock.now()
    try:
        template = CameraTemplate(
            id=new_id(),
            name=body.name,
            description=body.description.strip(),
            asks=asks,
            created_at=now,
            updated_at=now,
        )
    except ValueError as exc:
        raise ValidationFailed(str(exc)) from None
    _check_name(template.name)
    async with store.unit_of_work() as uow:
        if await uow.camera_templates.count() >= settings.max_camera_templates:
            raise _template_limit(settings.max_camera_templates)
        try:
            await uow.camera_templates.add(template)
        except Conflict:
            raise Conflict(f"a template named {template.name!r} exists") from None
        await _audit(
            uow,
            clock,
            principal,
            ip,
            action="camera_template.create",
            detail={"template_id": template.id, "name": template.name},
        )
        await uow.commit()
    return _out(template, can_locate)


@router.get(
    "/camera-templates/{template_id}", response_model=CameraTemplateOut, responses=problem_responses(404)
)
async def get_camera_template(template_id: str, store: AppStore, can_locate: CanLocate) -> CameraTemplateOut:
    async with store.unit_of_work() as uow:
        return _out(await _find(uow, template_id), can_locate)


@router.patch(
    "/camera-templates/{template_id}",
    response_model=CameraTemplateOut,
    responses=problem_responses(404, 409, 422),
)
async def update_camera_template(
    *,
    template_id: str,
    body: CameraTemplateUpdateIn,
    store: AppStore,
    compiler: Compiler,
    clock: AppClock,
    principal: CurrentPrincipal,
    ip: ClientIp,
    can_locate: CanLocate,
) -> CameraTemplateOut:
    """Change one of the user's own templates. A built-in one: 403 `camera_template.builtin`.
    Streams made from a template earlier are not touched."""
    if builtin(template_id) is not None:
        raise CameraTemplateBuiltin("built-in templates cannot be changed; copy it to a template of your own")
    changes = body.model_dump(exclude_unset=True)
    if any(changes.get(k, "") is None for k in ("name", "description", "asks")):
        raise ValidationFailed("name, description and asks cannot be null")
    if body.name is not None:
        _check_name(body.name)
    async with store.unit_of_work() as uow:
        await _find(uow, template_id)  # 404 before any question is compiled
    new_asks = await _template_asks(body.asks, compiler) if body.asks is not None else None
    async with store.unit_of_work() as uow:
        current = await _find(uow, template_id)
        update: dict[str, Any] = {"updated_at": clock.now()}
        if body.name is not None:
            update["name"] = body.name
        if body.description is not None:
            update["description"] = body.description.strip()
        if new_asks is not None:
            update["asks"] = new_asks
        try:
            updated = CameraTemplate.model_validate({**dict(current), **update})
        except ValueError as exc:
            raise ValidationFailed(str(exc)) from None
        if body.name is not None:
            _check_name(updated.name)
        try:
            await uow.camera_templates.update(updated)
        except Conflict:
            raise Conflict(f"a template named {updated.name!r} exists") from None
        await _audit(
            uow,
            clock,
            principal,
            ip,
            action="camera_template.update",
            detail={"template_id": updated.id, "name": updated.name},
        )
        await uow.commit()
    return _out(updated, can_locate)


@router.delete(
    "/camera-templates/{template_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problem_responses(404),
)
async def delete_camera_template(
    template_id: str, store: AppStore, clock: AppClock, principal: CurrentPrincipal, ip: ClientIp
) -> None:
    """Delete one of the user's own templates. Streams made from it keep their asks."""
    if builtin(template_id) is not None:
        raise CameraTemplateBuiltin("built-in templates cannot be deleted")
    async with store.unit_of_work() as uow:
        # A stored row this release cannot read is not found by `get`, but it can still be deleted.
        current = await uow.camera_templates.get(template_id)
        await uow.camera_templates.delete(template_id)  # NotFound when there is no such row
        await _audit(
            uow,
            clock,
            principal,
            ip,
            action="camera_template.delete",
            detail={"template_id": template_id, "name": current.name if current else None},
        )
        await uow.commit()


def _kind_of(uri: str) -> StreamKind:
    scheme = uri.split(":", 1)[0].lower()
    return StreamKind.RTSP if scheme in ("rtsp", "rtsps") else StreamKind.HTTP


@router.post(
    "/camera-templates/{template_id}/apply",
    status_code=status.HTTP_201_CREATED,
    response_model=CameraTemplateApplyOut,
    responses=problem_responses(404, 409, 422),
)
async def apply_camera_template(  # one request, one transaction
    *,
    template_id: str,
    body: CameraTemplateApplyIn,
    request: Request,
    store: AppStore,
    streams: Streams,
    clock: AppClock,
    settings: AppSettings,
    policy: StreamPolicy,
    links: Links,
    can_locate: CanLocate,
) -> CameraTemplateApplyOut:
    """Use a template. With `uri` and `name`: a new stream (kind from the link, the same checks
    as POST /streams, **not started**) with the chosen asks. With `stream_id`: the chosen asks
    are added to that stream, skipping any whose wording it already asks. Alert rules the
    template suggests are kept only for the asks listed with `alert: true`.

    All in one transaction: a refused link, a stream or ask limit, or a name in use leaves
    nothing behind (409 `limit.streams`, `limit.asks`, `resource.conflict`)."""
    if body.uri is not None:
        check_uri(_kind_of(body.uri), body.uri, policy)
    lock = (
        watch_lock(request, NEW_STREAM_LOCK)
        if body.stream_id is None
        else await stream_lock(request, store, body.stream_id)
    )
    async with lock:
        async with store.unit_of_work() as uow:
            template = await _find(uow, template_id)
            if body.if_updated_at is not None and body.if_updated_at != template.updated_at:
                raise Conflict("the template was changed after you opened it; open it again")
            if body.asks is None:
                picks = [(i, False) for i in range(len(template.asks))]
            else:
                if any(a.index >= len(template.asks) for a in body.asks):
                    raise ValidationFailed(f"the template has {len(template.asks)} asks")
                picks = sorted((a.index, a.alert) for a in body.asks)
            now = clock.now()
            existing: list[Ask] = []
            if body.uri is not None:
                # The same two functions as POST /streams: same defaults, same limit, same name rule.
                stream = new_stream(
                    StreamCreateIn(name=body.name or "", kind=_kind_of(body.uri), uri=body.uri),
                    clock,
                    uri=body.uri,
                )
                await add_stream(uow, stream, settings)
            else:
                stream = await load_stream(uow, body.stream_id or "")
                existing = await uow.asks.list_for_stream(stream.id)
            asked = [a.question for a in existing if a.archived_at is None]
            first = max((a.position for a in existing), default=-1) + 1
            to_add: list[Ask] = []
            skipped: list[str] = []
            for index, keep_alert in picks:
                item = template.asks[index]
                if any(same_wording(item.question, q) for q in asked):
                    skipped.append(item.question)
                    continue
                asked.append(item.question)
                to_add.append(
                    Ask(
                        id=new_id(),
                        stream_id=stream.id,
                        question=item.question,
                        spec=spec_with_alert(item.spec, keep_alert),
                        enabled=True,
                        position=first + len(to_add),
                        created_at=now,
                    )
                )
            if len(existing) + len(to_add) > settings.max_asks_per_stream:
                raise AskLimit(
                    f"a stream holds {settings.max_asks_per_stream} asks (OPENSPAN03_MAX_ASKS_PER_STREAM); "
                    f"this one has {len(existing)} and the template adds {len(to_add)}"
                )
            for ask in to_add:
                await uow.asks.add(ask)
            await uow.commit()
        if body.uri is None and to_add:
            await follow_asks(store, streams, stream.id)
    return CameraTemplateApplyOut(
        stream=stream_out(stream, None, links, streams),
        created_stream=body.uri is not None,
        added=[ask_out(a, can_locate=can_locate) for a in to_add],
        skipped=skipped,
    )
