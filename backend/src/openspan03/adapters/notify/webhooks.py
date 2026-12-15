"""Webhook delivery over HTTP with an HMAC-SHA256 signature (task 5.5).

Every request is a JSON POST with these headers:

| Header                  | Value                                                    |
|-------------------------|----------------------------------------------------------|
| `Content-Type`          | `application/json`                                       |
| `User-Agent`            | `Open-Span-03-Webhooks/1`                                   |
| `X-OpenSpan03-Event`      | `alert` or `test`                                        |
| `X-OpenSpan03-Delivery`   | the outbox item id: the same on every retry (dedupe key) |
| `X-OpenSpan03-Signature`  | `t=<unix seconds>,v1=<hex HMAC-SHA256>`                  |

The signature is HMAC-SHA256 with the webhook's secret over `<t>.` followed by the raw
body bytes. A receiver recomputes it, compares in constant time, and rejects a `t` more
than `REPLAY_WINDOW_S` (5 minutes) away from its clock; inside the window it drops
delivery ids it has already seen (delivery is at least once). Each attempt is signed
anew, so a retry carries a fresh `t`.

The sender checks the URL policy (scheme allow-list, address block with a DNS lookup)
before each request, never follows redirects (a redirect could lead to a blocked
address), and reports network and HTTP errors as results instead of raising.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import ssl
import time
from collections.abc import Mapping

import httpx

from openspan03.adapters.sources.pinned import pinned_client
from openspan03.adapters.sources.url_policy import UrlPolicy, UrlRejected, display_url, scrub
from openspan03.ports.notify import DeliveryResult

SIGNATURE_HEADER = "X-OpenSpan03-Signature"
DELIVERY_HEADER = "X-OpenSpan03-Delivery"
EVENT_HEADER = "X-OpenSpan03-Event"
USER_AGENT = "Open-Span-03-Webhooks/1"
REPLAY_WINDOW_S = 300
MAX_RETRY_AFTER_S = 3600.0


def signature(secret: str, timestamp: int, body: bytes) -> str:
    mac = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256)
    return mac.hexdigest()


def sign(secret: str, body: bytes, *, timestamp: int | None = None) -> str:
    """The X-OpenSpan03-Signature header value for `body`."""
    t = int(time.time()) if timestamp is None else timestamp
    return f"t={t},v1={signature(secret, t, body)}"


def verify(
    secret: str, header: str, body: bytes, *, now: float | None = None, window_s: int = REPLAY_WINDOW_S
) -> bool:
    """Receiver side: True when `header` signs `body` with `secret` and is inside the window."""
    parts = dict(p.split("=", 1) for p in header.split(",") if "=" in p)
    try:
        t = int(parts["t"])
    except KeyError, ValueError:
        return False
    current = time.time() if now is None else now
    if abs(current - t) > window_s:
        return False
    expected = signature(secret, t, body)
    return any(hmac.compare_digest(expected, v) for k, v in parts.items() if k == "v1")


def signed_headers(
    secret: str, body: bytes, *, delivery_id: str, event: str, timestamp: int
) -> dict[str, str]:
    return {
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
        EVENT_HEADER: event,
        DELIVERY_HEADER: delivery_id,
        SIGNATURE_HEADER: sign(secret, body, timestamp=timestamp),
    }


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after")
    if value is None:
        return None
    try:
        return min(MAX_RETRY_AFTER_S, max(0.0, float(value)))
    except ValueError:
        return None


class HttpWebhookSender:
    """WebhookSender over httpx (async). Owns its client unless one is given."""

    def __init__(
        self,
        policy: UrlPolicy | None = None,
        *,
        client: httpx.AsyncClient | None = None,
        max_response_bytes: int = 64 * 1024,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        self.policy = policy or UrlPolicy.for_webhooks()
        self._own = client is None
        self._client = client or pinned_client(self.policy, ssl_context)
        self._max_response = max_response_bytes

    async def aclose(self) -> None:
        if self._own:
            await self._client.aclose()

    async def send(
        self, url: str, body: bytes, headers: Mapping[str, str], *, timeout_s: float
    ) -> DeliveryResult:
        started = time.perf_counter()

        def took() -> float:
            return (time.perf_counter() - started) * 1000

        try:
            await self.policy.check(url)
        except UrlRejected as exc:
            return DeliveryResult(
                False, error=f"URL not allowed: {exc}", permanent=exc.reason not in ("dns", "dns_timeout")
            )
        try:
            # httpx's timeout is per phase and per read: one byte every few seconds never trips
            # it. The whole attempt gets its own deadline.
            async with (
                asyncio.timeout(timeout_s),
                self._client.stream(
                    "POST",
                    url,
                    content=body,
                    headers=dict(headers),
                    timeout=timeout_s,
                    follow_redirects=False,
                ) as response,
            ):
                read = 0
                with contextlib.suppress(httpx.StreamConsumed):  # a test transport's body is read
                    async for chunk in response.aiter_raw():  # drain a little, never keep it
                        read += len(chunk)  # raw: a compressed bomb is not inflated
                        if read >= self._max_response:
                            break
        except TimeoutError, httpx.TimeoutException:
            return DeliveryResult(False, error=f"timed out after {timeout_s:g} s", latency_ms=took())
        except httpx.HTTPError as exc:
            what = scrub(f"{type(exc).__name__}: {exc}", url).replace(url, display_url(url))
            return DeliveryResult(False, error=what[:300], latency_ms=took())
        status = response.status_code
        if 200 <= status < 300:
            return DeliveryResult(True, status=status, latency_ms=took())
        permanent = 400 <= status < 500 and status not in (408, 425, 429)
        if 300 <= status < 400:
            permanent = True  # redirects are not followed: fix the URL instead
        return DeliveryResult(
            False,
            status=status,
            error=f"HTTP {status}",
            latency_ms=took(),
            permanent=permanent,
            retry_after_s=_retry_after(response) if status in (429, 503) else None,
        )
