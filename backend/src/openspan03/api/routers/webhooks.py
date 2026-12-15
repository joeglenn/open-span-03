"""Webhooks (task 5.5): CRUD, the test button, the delivery log, dead letters and requeue.

The secret is made here (or rotated), shown once in the response that made it, stored
encrypted (Fernet, like stream URLs) and never returned again. The URL passes the webhook
URL policy when saved (syntax, http/https, and the address block on a host written as an
address) and again before every request (after a DNS lookup). Deliveries are the
`webhook_outbox` rows; `failed` is the dead letter, requeue puts it back to `pending`.
"""

from __future__ import annotations

import secrets
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Query, status

from openspan03.adapters.sources.url_policy import UrlPolicy, UrlRejected, display_url
from openspan03.api.deps import (
    AppClock,
    AppSettings,
    AppStore,
    Dispatcher,
    WebhookPolicy,
    decode_cursor,
    encode_cursor,
    problem_responses,
)
from openspan03.api.schemas import (
    DeliveryOut,
    DeliveryPage,
    DeliveryResultOut,
    RequeueOut,
    WebhookCreateIn,
    WebhookOut,
    WebhookSecretOut,
    WebhookUpdateIn,
)
from openspan03.domain.models import OutboxItem, OutboxStatus, Webhook, new_id
from openspan03.errors import NotFound, ValidationFailed, WebhookLimit
from openspan03.ports.repositories import UnitOfWork
from openspan03.services.alerts import WebhookDispatcher

router = APIRouter(prefix="/api/v1", tags=["webhooks"], responses=problem_responses(401, 403))

SECRET_PREFIX = "whsec_"  # noqa: S105  # a prefix, not a secret
MAX_PAGE = 200


def new_secret() -> str:
    return SECRET_PREFIX + secrets.token_urlsafe(32)


def check_url(policy: UrlPolicy, url: str) -> None:
    try:
        policy.check_literal(url)
    except UrlRejected as exc:
        raise ValidationFailed(f"the webhook URL is not allowed: {exc}") from None


def webhook_out(hook: Webhook, dispatcher: WebhookDispatcher) -> WebhookOut:
    state = dispatcher.breaker_states().get(hook.id)
    return WebhookOut(
        id=hook.id,
        name=hook.name,
        url=display_url(hook.url),
        events=list(hook.events),
        enabled=hook.enabled,
        created_at=hook.created_at,
        breaker=state.name.lower() if state is not None else "closed",
    )


def with_secret(hook: Webhook, dispatcher: WebhookDispatcher) -> WebhookSecretOut:
    return WebhookSecretOut(**webhook_out(hook, dispatcher).model_dump(), secret=hook.secret)


def delivery_out(item: OutboxItem) -> DeliveryOut:
    payload = dict(item.payload)
    alert_id = payload.get("alert_id")
    return DeliveryOut(
        id=item.id,
        webhook_id=item.webhook_id,
        status=item.status.value,
        attempts=item.attempts,
        next_attempt_at=item.next_attempt_at,
        last_error=item.last_error,
        created_at=item.created_at,
        delivered_at=item.delivered_at,
        event=str(payload.get("type", "alert")),
        alert_id=str(alert_id) if alert_id is not None else None,
        payload=payload,
    )


async def load_webhook(uow: UnitOfWork, webhook_id: str) -> Webhook:
    hook = await uow.webhooks.get(webhook_id)
    if hook is None:
        raise NotFound(f"webhook {webhook_id}")
    return hook


@router.get("/webhooks", response_model=list[WebhookOut])
async def list_webhooks(store: AppStore, dispatcher: Dispatcher) -> list[WebhookOut]:
    """Every webhook, by name."""
    async with store.unit_of_work() as uow:
        hooks = await uow.webhooks.list_all()
    return [webhook_out(h, dispatcher) for h in hooks]


@router.post(
    "/webhooks",
    status_code=status.HTTP_201_CREATED,
    response_model=WebhookSecretOut,
    responses=problem_responses(409, 422),
)
async def create_webhook(  # noqa: PLR0917  # FastAPI dependencies
    body: WebhookCreateIn,
    store: AppStore,
    clock: AppClock,
    policy: WebhookPolicy,
    dispatcher: Dispatcher,
    settings: AppSettings,
) -> WebhookSecretOut:
    """Add a webhook. The response carries its signing secret: the only time it is shown."""
    check_url(policy, body.url)
    hook = Webhook(
        id=new_id(),
        name=body.name,
        url=body.url,
        secret=new_secret(),
        events=list(body.events),
        enabled=body.enabled,
        created_at=clock.now(),
    )
    async with store.unit_of_work() as uow:
        if len(await uow.webhooks.list_all()) >= settings.max_webhooks:
            raise WebhookLimit(
                f"this install holds {settings.max_webhooks} webhooks (OPENSPAN03_MAX_WEBHOOKS)"
            )
        await uow.webhooks.add(hook)
        await uow.commit()
    return with_secret(hook, dispatcher)


@router.get("/webhooks/{webhook_id}", response_model=WebhookOut, responses=problem_responses(404))
async def get_webhook(webhook_id: str, store: AppStore, dispatcher: Dispatcher) -> WebhookOut:
    async with store.unit_of_work() as uow:
        return webhook_out(await load_webhook(uow, webhook_id), dispatcher)


@router.patch(
    "/webhooks/{webhook_id}",
    response_model=WebhookOut | WebhookSecretOut,
    responses=problem_responses(404, 422),
)
async def update_webhook(
    webhook_id: str, body: WebhookUpdateIn, store: AppStore, policy: WebhookPolicy, dispatcher: Dispatcher
) -> WebhookOut | WebhookSecretOut:
    """Edit a webhook. With `rotate_secret` the new secret is in the response (once)."""
    changes: dict[str, Any] = body.model_dump(exclude_unset=True, exclude={"rotate_secret"})
    if any(changes.get(k, "") is None for k in ("name", "url", "events", "enabled")):
        raise ValidationFailed("name, url, events and enabled cannot be null")
    if "url" in changes:
        check_url(policy, changes["url"])
    if body.rotate_secret:
        changes["secret"] = new_secret()
    async with store.unit_of_work() as uow:
        hook = (await load_webhook(uow, webhook_id)).model_copy(update=changes)
        await uow.webhooks.update(hook)
        await uow.commit()
    dispatcher.wake()
    return with_secret(hook, dispatcher) if body.rotate_secret else webhook_out(hook, dispatcher)


@router.delete(
    "/webhooks/{webhook_id}", status_code=status.HTTP_204_NO_CONTENT, responses=problem_responses(404)
)
async def delete_webhook(webhook_id: str, store: AppStore) -> None:
    """Delete a webhook and its delivery log."""
    async with store.unit_of_work() as uow:
        await uow.webhooks.delete(webhook_id)
        await uow.commit()


@router.post(
    "/webhooks/{webhook_id}/test", response_model=DeliveryResultOut, responses=problem_responses(404)
)
async def test_webhook(webhook_id: str, store: AppStore, dispatcher: Dispatcher) -> DeliveryResultOut:
    """Send one signed `test` request now (not stored, not retried) and say how it went."""
    async with store.unit_of_work() as uow:
        hook = await load_webhook(uow, webhook_id)
    result = await dispatcher.send_test(hook)
    return DeliveryResultOut(
        ok=result.ok,
        status=result.status,
        error=result.error,
        latency_ms=round(result.latency_ms, 1),
        permanent=result.permanent,
    )


async def _page(
    uow: UnitOfWork, *, webhook_id: str | None, state: OutboxStatus | None, cursor: str | None, limit: int
) -> DeliveryPage:
    before: tuple[datetime, str] | None = None
    if cursor is not None:
        at, item_id = decode_cursor(cursor, str, str)
        try:
            before = (datetime.fromisoformat(at), item_id)
        except ValueError:
            raise ValidationFailed("invalid cursor") from None
    items = await uow.outbox.list_deliveries(
        webhook_id=webhook_id, status=state, before=before, limit=limit + 1
    )
    more = len(items) > limit
    items = items[:limit]
    next_cursor = encode_cursor(items[-1].created_at.isoformat(), items[-1].id) if more and items else None
    return DeliveryPage(items=[delivery_out(i) for i in items], next_cursor=next_cursor)


Limit = Annotated[int, Query(ge=1, le=MAX_PAGE)]


@router.get(
    "/webhooks/{webhook_id}/deliveries", response_model=DeliveryPage, responses=problem_responses(404, 422)
)
async def list_deliveries(
    webhook_id: str,
    store: AppStore,
    status_: Annotated[OutboxStatus | None, Query(alias="status")] = None,
    cursor: str | None = None,
    limit: Limit = 50,
) -> DeliveryPage:
    """The webhook's delivery log, newest first, keyset paged."""
    async with store.unit_of_work() as uow:
        await load_webhook(uow, webhook_id)
        return await _page(uow, webhook_id=webhook_id, state=status_, cursor=cursor, limit=limit)


@router.get("/dead-letters", response_model=DeliveryPage, responses=problem_responses(422))
async def list_dead_letters(
    store: AppStore, webhook_id: str | None = None, cursor: str | None = None, limit: Limit = 50
) -> DeliveryPage:
    """Deliveries that failed for good (status `failed`), newest first, every webhook."""
    async with store.unit_of_work() as uow:
        return await _page(uow, webhook_id=webhook_id, state=OutboxStatus.FAILED, cursor=cursor, limit=limit)


@router.post(
    "/dead-letters/{delivery_id}/requeue", response_model=DeliveryOut, responses=problem_responses(404, 409)
)
async def requeue_dead_letter(
    delivery_id: str, store: AppStore, clock: AppClock, dispatcher: Dispatcher
) -> DeliveryOut:
    """Send a failed delivery again: back to pending, attempts from 0, due now."""
    async with store.unit_of_work() as uow:
        item = await uow.outbox.requeue(delivery_id, clock.now())
        await uow.commit()
    dispatcher.wake()
    return delivery_out(item)


@router.post(
    "/webhooks/{webhook_id}/requeue-failed", response_model=RequeueOut, responses=problem_responses(404)
)
async def requeue_failed(
    webhook_id: str, store: AppStore, clock: AppClock, dispatcher: Dispatcher
) -> RequeueOut:
    """Every dead letter of this webhook back to pending (after fixing its URL, say)."""
    async with store.unit_of_work() as uow:
        await load_webhook(uow, webhook_id)
        n = await uow.outbox.requeue_failed(webhook_id, clock.now())
        await uow.commit()
    dispatcher.wake()
    return RequeueOut(requeued=n)
