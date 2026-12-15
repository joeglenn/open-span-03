"""Notification port: delivering a signed webhook request (task 5.5)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class DeliveryResult:
    """What one delivery attempt gave. `error` never contains the target's secrets."""

    ok: bool  # the receiver answered 2xx
    status: int | None = None  # HTTP status, None when no answer came
    error: str | None = None
    latency_ms: float = 0.0
    permanent: bool = False  # retrying cannot help (4xx other than 408/429, URL blocked)
    retry_after_s: float | None = None  # the receiver asked for this pause (429/503)


@runtime_checkable
class WebhookSender(Protocol):
    async def send(
        self, url: str, body: bytes, headers: Mapping[str, str], *, timeout_s: float
    ) -> DeliveryResult:
        """POST `body` to `url`. Never raises for network or HTTP errors: they are results."""
        ...
