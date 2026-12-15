# ruff: noqa: E501
"""Model providers (Settings > Models): one address, key and model name per role.

Reading is open to every signed-in client (a token of either scope sees the addresses,
never a key). Saving, resetting and testing are a browser session's only: a saved address
receives every frame and a test contacts an address the caller names, so a leaked API token
must not have them. A read token gets 403 `token.read_only` (AuthGate), a write token 403
`auth.forbidden`.
"""

from __future__ import annotations

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from openspan03.adapters.inference.endpoints import ProviderConfig
from openspan03.adapters.inference.provider_check import ADVICE, apply_embed_pin, check_provider
from openspan03.api.deps import AppSettings, problem_responses, session_only
from openspan03.api.provider_schemas import (
    CheckOut,
    EmbedderChangeOut,
    ProviderIn,
    ProviderOut,
    ProviderRole,
    ProvidersOut,
    ProviderTestIn,
    ProviderTestOut,
)
from openspan03.errors import InferenceError, ValidationFailed
from openspan03.services.providers import (
    UNSET,
    ProviderService,
    ProviderView,
    check_key,
    check_model_name,
    normalise_url,
)

router = APIRouter(prefix="/api/v1", tags=["providers"])
# Only a browser session may change or test a provider (see the module docstring).
_SESSION_ONLY = [Depends(session_only("save, reset or test model providers"))]


def get_providers(request: Request) -> ProviderService:
    service: ProviderService = request.app.state.providers
    return service


Providers = Annotated[ProviderService, Depends(get_providers)]


def _out(view: ProviderView) -> ProviderOut:
    return ProviderOut(
        role=view.role,
        required=view.required,
        source=view.source,
        configured=view.configured,
        url=view.url,
        has_key=view.has_key,
        model=view.model,
        reported_model=view.reported_model,
        state=view.state,
        detail=view.detail,
        environment_url=view.environment_url,
        address_warning=view.address_warning,
    )


@router.get("/providers", response_model=ProvidersOut)
async def list_providers(providers: Providers) -> ProvidersOut:
    """Every role with where its value comes from (`source`) and the state of its server."""
    return ProvidersOut(providers=[_out(v) for v in await providers.views()])


@router.put(
    "/providers/{role}",
    response_model=ProviderOut,
    responses=problem_responses(403, 422),
    dependencies=_SESSION_ONLY,
)
async def save_provider(
    role: ProviderRole, body: ProviderIn, providers: Providers, request: Request, settings: AppSettings
) -> ProviderOut:
    """Save and apply at once, without a restart. The saved entry wins over the environment
    for this role, key and model name included. An embedding server whose vectors are not the
    size `OPENSPAN03_EMBED_DIM` pins is refused (422), when it answers and says its size."""
    fields = body.model_fields_set
    if role == "embed" and body.url is not None and settings.embed_dim is not None:
        config = await _form_config(role, body, providers)
        async with _TESTS:
            result = await check_provider(
                role,
                config,
                readout_route=settings.readout_route,
                transport=request.app.state.registry.test_transport(role),
            )
        apply_embed_pin(result, settings.embed_dim)
        if result.code == "embed_size_pinned":
            raise ValidationFailed(
                next(c.text for c in result.checks if c.id == "size") + " " + (result.advice or "")
            )
    view = await providers.save(
        role,
        url=body.url,
        key=body.key if "key" in fields else UNSET,
        model=body.model,
    )
    return _out(view)


@router.delete(
    "/providers/{role}",
    response_model=ProviderOut,
    responses=problem_responses(403),
    dependencies=_SESSION_ONLY,
)
async def reset_provider(role: ProviderRole, providers: Providers) -> ProviderOut:
    """Forget the saved entry: the role goes back to what the environment names."""
    return _out(await providers.reset(role))


_TESTS = asyncio.Semaphore(2)  # at most two test calls at once: each one contacts a server


async def _form_config(
    role: ProviderRole, body: ProviderIn | ProviderTestIn, providers: ProviderService
) -> ProviderConfig:
    """The provider the form's values name: address checked (a name is resolved: link-local and
    metadata answers are refused), the saved key kept only for the same address."""
    if body.url is None:
        raise ValidationFailed("give an address")
    url = normalise_url(body.url)
    await providers.check_address(url)
    current = await providers.current_config(role)
    keep = "key" not in body.model_fields_set and current is not None and current.url == url
    key = current.key if keep and current is not None else check_key(body.key)
    return ProviderConfig(url, key, check_model_name(body.model))


def _embedder_note(
    current: tuple[str, int] | None, new_name: str | None, new_dim: int | None
) -> EmbedderChangeOut:
    """What a changed embedding model means for stored memory (docs/memory.md, `Vectors and embedders`)."""
    cur_name, cur_dim = current if current is not None else (None, None)
    if current is not None and (cur_name, cur_dim) == (new_name, new_dim):
        return EmbedderChangeOut(
            changes=False,
            current_model=cur_name,
            current_dim=cur_dim,
            note="This is the embedding model in use now: memory is not affected.",
        )
    if current is None:
        note = (
            "No embedding model is in use now, so memory is searched by text only. After saving, new notes get "
            "vectors and older notes are embedded in the background; nothing is deleted."
        )
    else:
        note = (
            "This is a different embedding model or vector size from the one in use now. Vectors of different "
            "embedders are never compared: older notes keep their old vectors but are found by text search only "
            "until the background pass has embedded them again (it takes at least notes/16 seconds), and "
            "switching back finds the old vectors again. Nothing is deleted."
        )
    return EmbedderChangeOut(changes=True, current_model=cur_name, current_dim=cur_dim, note=note)


@router.post(
    "/providers/{role}/test",
    response_model=ProviderTestOut,
    responses=problem_responses(403, 422),
    dependencies=_SESSION_ONLY,
)
async def test_provider(
    role: ProviderRole, body: ProviderTestIn, providers: Providers, request: Request, settings: AppSettings
) -> ProviderTestOut:
    """Contact the address (the form's values, or what is in force) and report in plain words:
    reachable, key, models listed, kind of server, and what the role needs (a picture and
    first-token probabilities for `fast`, a JSON schema for `deep`, a vector for `embed`, health
    and detectors for `perception`). Every failure has a `code` and one sentence of `advice`.
    Session only: the server contacts an address the caller names (an API token would be a probe of
    the LAN and loopback)."""
    current = await providers.current_config(role)
    if body.url is None:
        if current is None:
            return ProviderTestOut(
                role=role, ok=False, code="not_configured", advice=ADVICE["not_configured"],
                server_kind="unknown", models=[], model_used=None, readout_route=None, embed_dim=None,
                detectors=[], heatmaps=None,
                checks=[CheckOut(id="reach", status="fail", text="There is no address to test.")],
            )  # fmt: skip
        config = current
        await providers.check_address(config.url)
    else:
        config = await _form_config(role, body, providers)
    async with _TESTS:
        result = await check_provider(
            role,
            config,
            readout_route=settings.readout_route,
            transport=request.app.state.registry.test_transport(role),
        )
    apply_embed_pin(result, settings.embed_dim)
    change = None
    if role == "embed" and result.ok and result.embed_dim is not None:
        embedder = getattr(request.app.state, "text_embedder", None)
        try:
            identity = await embedder.identity() if embedder is not None else None
        except InferenceError:  # the one in use cannot be named now (e.g. its size is not the pinned one)
            identity = None
        change = _embedder_note(
            None if identity is None else (identity.name, identity.dim), result.model_used, result.embed_dim
        )
    return ProviderTestOut(
        role=role,
        ok=result.ok,
        code=result.code,
        advice=result.advice,
        server_kind=result.server_kind,
        models=result.models,
        model_used=result.model_used,
        readout_route=result.readout_route,
        embed_dim=result.embed_dim,
        detectors=result.detectors,
        heatmaps=result.heatmaps,
        checks=[CheckOut(id=c.id, status=c.status, text=c.text) for c in result.checks],
        embedder_change=change,
    )
