"""`GET /webhooks` and `GET /webhooks/{id}` after the webhook was used (fault-injection finding F14,
`./x fault-test 8`): the breaker state of a webhook that has a breaker must serialise as
`closed`, `half_open` or `open`."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.api.routers.webhooks import webhook_out
from openspan03.clock import SystemClock
from openspan03.domain.models import Webhook
from openspan03.services.alerts import WebhookDispatcher


class NullSender:
    async def send(self, url: str, body: bytes, headers: object, *, timeout_s: float) -> None:
        raise AssertionError("not used")


def hook() -> Webhook:
    return Webhook(
        id="w1", name="ops", url="https://hooks.example/x", secret="s", created_at=datetime.now(UTC)
    )


@pytest.mark.parametrize(("failures", "expected"), [(0, "closed"), (5, "open")])
def test_a_webhook_with_a_breaker_is_listed(failures: int, expected: str) -> None:
    dispatcher = WebhookDispatcher(InMemoryStore(), NullSender(), SystemClock())  # type: ignore[arg-type]
    breaker = dispatcher.breaker("w1")
    for _ in range(failures):
        breaker.record_failure()
    assert webhook_out(hook(), dispatcher).breaker == expected
