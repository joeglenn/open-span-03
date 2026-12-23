"""Inference endpoints (plan 2.8, 2.11; tasks 2.8, 2.9).

`EndpointClient` owns one httpx client per endpoint: bearer key, a total per-request
timeout, retries with jittered backoff for failures where the request certainly did
no work (connection refused, 502/503/504), the endpoint's circuit breaker, and the
mapping of every transport or HTTP failure to InferenceUnavailable, InferenceTimeout
or InferenceProtocolError.

`EndpointRegistry` holds the configured endpoints (fast required; deep, perception,
embed and the optional high-detail fast server `fast_hd`), probes them (`/health`, then
`/props` and `/v1/models` on llama-server; `/health` on perception) and tracks a health
state per endpoint:
`ready`, `warming` (loading, waking or answering too slowly) or `down`. `status()`
is what /api/v1/system/status shows. `fast_hd` is listed apart (`high_detail_status()`):
it is never in `status()`, so a missing or sleeping high-detail server cannot make the
header pill show a problem.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import random
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Final, Literal

import httpx

from openspan03.adapters.inference.breaker import CircuitBreaker
from openspan03.adapters.inference.perception_report import PerceptionReport, parse_health
from openspan03.clock import Clock, SystemClock
from openspan03.domain.model_names import safe_model_name
from openspan03.errors import (
    InferenceError,
    InferenceProtocolError,
    InferenceRefused,
    InferenceTimeout,
    InferenceUnavailable,
)
from openspan03.metrics import BreakerState, EndpointState, Metrics

if TYPE_CHECKING:
    from openspan03.config import Settings

_log = logging.getLogger(__name__)

# Answers that say "nothing was done, try again": the server is loading, waking,
# busy, or a proxy in front of it could not reach it.
RETRYABLE_STATUS = frozenset({502, 503, 504})
# 4xx answers that are not a refusal of the request itself: too early, too many (wait and ask again).
NOT_A_REFUSAL = frozenset({408, 425, 429})
# llama-server closes a connection that has been idle for 5 s (it says so in every answer:
# `Keep-Alive: timeout=5, max=100`). The pool lets go of its own idle connections sooner, so that
# it does not send the next request into a connection that is being closed just then.
KEEPALIVE_EXPIRY_S: Final = 2.0
# A request that fails this soon after it was sent, with a reset or a disconnect, hit a connection
# the server had already closed (nothing was computed); later than that the server was working.
STALE_WINDOW_S: Final = 1.0
# A health probe that fails or is slow counts for nothing when a real request was answered within
# this many seconds (about two probe intervals).
ANSWERING_WINDOW_S: Final = 10.0


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    attempts: int = 3  # total tries, first one included
    base_s: float = 0.05
    max_s: float = 1.0

    def __post_init__(self) -> None:
        if self.attempts < 1:
            raise ValueError("attempts must be >= 1")
        if self.base_s < 0 or self.max_s < self.base_s:
            raise ValueError("need 0 <= base_s <= max_s")

    def delay(self, retry: int, rng: random.Random) -> float:
        """Full-jitter backoff before retry number `retry` (0-based)."""
        ceiling = min(self.max_s, self.base_s * (2.0**retry))
        return ceiling * (0.5 + rng.random() / 2)


NO_RETRY = RetryPolicy(attempts=1)


class _Retryable(Exception):
    def __init__(self, error: Exception) -> None:
        super().__init__(str(error))
        self.error = error


def _closed_connection(exc: Exception, elapsed_s: float) -> bool:
    """Did the request meet a connection the server had already closed, before any answer?

    httpcore says `Server disconnected without sending a response` for it; a reset or a broken
    pipe on a reused connection arrives at once too. A reset after a long wait is the server
    dying mid-answer: that is not repeated here."""
    if isinstance(exc, httpx.RemoteProtocolError):
        return "without sending a response" in str(exc)
    if isinstance(exc, httpx.WriteError):
        return True
    return isinstance(exc, httpx.ReadError) and elapsed_s < STALE_WINDOW_S


def _error_message(response: httpx.Response) -> str:
    """The server's own error text, short; llama.cpp and perception both send JSON errors."""
    try:
        body = response.json()
    except ValueError:
        return response.text[:200]
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        err = body["error"]
        return str(err.get("message") or err.get("code") or "")[:200]
    return str(body)[:200]


class EndpointClient:
    """HTTP access to one inference endpoint (fast, deep, perception or embed)."""

    def __init__(
        self,
        name: str,
        base_url: str,
        *,
        key: str | None = None,
        timeout_s: float = 10.0,
        connect_timeout_s: float = 3.0,
        retry: RetryPolicy | None = None,
        clock: Clock | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        rng: random.Random | None = None,
        max_connections: int = 16,
        breaker: CircuitBreaker | None = None,
    ) -> None:
        if timeout_s <= 0:
            raise ValueError("timeout_s must be positive")
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.key = key
        self.timeout_s = timeout_s
        self.retry = retry or RetryPolicy()
        self.breaker = breaker
        self._clock = clock or SystemClock()
        self._rng = rng or random.Random()  # noqa: S311 - jitter, not security
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        self._http = httpx.AsyncClient(
            base_url=self.base_url,
            headers=headers,
            transport=transport,
            timeout=httpx.Timeout(timeout_s, connect=connect_timeout_s),
            limits=httpx.Limits(
                max_connections=max_connections,
                max_keepalive_connections=max_connections,
                keepalive_expiry=KEEPALIVE_EXPIRY_S,
            ),
        )
        # clock.monotonic() of the last real request this client got an answer to; the health
        # probe reads it to tell a busy server from a dead one.
        self.last_answer_at: float | None = None

    async def aclose(self) -> None:
        await self._http.aclose()

    # --- requests --------------------------------------------------------------------------

    async def get_json(
        self, path: str, *, timeout_s: float | None = None, retry: bool = False
    ) -> dict[str, Any]:
        return await self._request("GET", path, None, timeout_s=timeout_s, retry=retry)

    async def post_json(
        self, path: str, body: Mapping[str, Any], *, timeout_s: float | None = None, retry: bool = True
    ) -> dict[str, Any]:
        """POST JSON and return the decoded JSON object.

        `retry=True` is for idempotent requests (every inference call: it changes nothing
        on the server but its caches).
        """
        return await self._request("POST", path, body, timeout_s=timeout_s, retry=retry)

    async def get_raw(self, path: str, *, timeout_s: float) -> httpx.Response:
        """One GET without retries or status mapping (health probes judge the answer)."""
        try:
            async with asyncio.timeout(timeout_s):
                try:
                    return await self._http.get(path, timeout=timeout_s)
                except httpx.HTTPError as exc:
                    if not _closed_connection(exc, 0.0):
                        raise
                    return await self._http.get(path, timeout=timeout_s)  # on a new connection
        except TimeoutError as exc:
            raise InferenceTimeout(f"{self.name}: no answer from {path} within {timeout_s:g} s") from exc
        except httpx.TimeoutException as exc:
            raise InferenceTimeout(f"{self.name}: {path} timed out") from exc
        except httpx.HTTPError as exc:
            raise InferenceUnavailable(
                f"{self.name}: cannot reach the endpoint ({type(exc).__name__})"
            ) from exc

    async def stream_sse(
        self, path: str, body: Mapping[str, Any], *, timeout_s: float | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        """POST with `stream: true` and yield each server-sent JSON event until [DONE].

        `timeout_s` bounds the wait for each chunk, not the whole answer.
        """
        timeout = timeout_s or self.timeout_s
        breaker = self.breaker
        if breaker is not None and not breaker.allow():
            raise InferenceUnavailable(f"{self.name}: circuit open after repeated failures")
        try:
            async for event in self._stream_events(path, body, timeout):
                yield event
        except InferenceUnavailable, InferenceTimeout:
            if breaker is not None:
                breaker.record_failure()
            raise
        if breaker is not None:
            breaker.record_success()

    async def _stream_events(
        self, path: str, body: Mapping[str, Any], timeout: float
    ) -> AsyncIterator[dict[str, Any]]:
        try:
            async with self._http.stream("POST", path, json=dict(body), timeout=timeout) as response:
                if response.status_code >= 400:
                    await response.aread()
                    raise self._status_error(response, path)
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        return
                    try:
                        event = json.loads(data)
                    except ValueError as exc:
                        raise InferenceProtocolError(f"{self.name}: invalid stream event") from exc
                    if not isinstance(event, dict):
                        raise InferenceProtocolError(f"{self.name}: invalid stream event")
                    yield event
        except httpx.TimeoutException as exc:
            raise InferenceTimeout(f"{self.name}: stream from {path} stalled") from exc
        except httpx.HTTPError as exc:
            raise InferenceUnavailable(
                f"{self.name}: cannot reach the endpoint ({type(exc).__name__})"
            ) from exc

    async def _request(
        self, method: str, path: str, body: Mapping[str, Any] | None, *, timeout_s: float | None, retry: bool
    ) -> dict[str, Any]:
        if self.breaker is None:
            return await self._attempts(method, path, body, timeout_s=timeout_s, retry=retry)
        return await self.breaker.call(
            lambda: self._attempts(method, path, body, timeout_s=timeout_s, retry=retry)
        )

    async def _attempts(
        self, method: str, path: str, body: Mapping[str, Any] | None, *, timeout_s: float | None, retry: bool
    ) -> dict[str, Any]:
        policy = self.retry if retry else NO_RETRY
        for attempt in range(policy.attempts):
            try:
                decoded = await self._once(
                    method, path, body, timeout_s or self.timeout_s, may_resend=method == "GET" or retry
                )
                self.last_answer_at = self._clock.monotonic()
                return decoded
            except _Retryable as wrapped:
                if attempt + 1 >= policy.attempts:
                    raise wrapped.error from wrapped.error.__cause__
                await self._clock.sleep(policy.delay(attempt, self._rng))
        raise AssertionError("unreachable")  # pragma: no cover

    async def _send(
        self, method: str, path: str, body: Mapping[str, Any] | None, timeout_s: float, may_resend: bool
    ) -> httpx.Response:
        """One request; when it meets a connection the server had already closed, once more on a new one.

        Allowed for every GET and for a POST the caller marked idempotent (`retry=True`: every
        inference call, which changes nothing on the server but its caches). Nothing was
        computed in that case: the server never saw the request."""
        sent = self._clock.monotonic()
        payload = dict(body) if body is not None else None
        try:
            return await self._http.request(method, path, json=payload, timeout=timeout_s)
        except httpx.HTTPError as exc:
            if not may_resend or not _closed_connection(exc, self._clock.monotonic() - sent):
                raise
            _log.debug(
                "%s: %s %s met a closed connection (%s); sending it again", self.name, method, path, exc
            )
            return await self._http.request(method, path, json=payload, timeout=timeout_s)

    async def _once(
        self,
        method: str,
        path: str,
        body: Mapping[str, Any] | None,
        timeout_s: float,
        may_resend: bool = False,
    ) -> dict[str, Any]:
        try:
            # httpx's timeouts are per phase; asyncio.timeout bounds the whole request.
            async with asyncio.timeout(timeout_s):
                response = await self._send(method, path, body, timeout_s, may_resend)
        except TimeoutError as exc:
            raise InferenceTimeout(f"{self.name}: no answer from {path} within {timeout_s:g} s") from exc
        except httpx.ConnectTimeout as exc:
            raise _Retryable(self._unavailable("connect timed out", exc)) from exc
        except httpx.TimeoutException as exc:
            raise InferenceTimeout(f"{self.name}: {path} timed out") from exc
        except httpx.ConnectError as exc:
            raise _Retryable(self._unavailable("connection refused or unreachable", exc)) from exc
        except httpx.HTTPError as exc:
            # Sent but broken mid-way (reset, protocol error): the server may have
            # started the work, so this is not retried.
            raise self._unavailable(type(exc).__name__, exc) from exc
        if response.status_code >= 400:
            error = self._status_error(response, path)
            if response.status_code in RETRYABLE_STATUS:
                raise _Retryable(error)
            raise error
        try:
            decoded = response.json()
        except ValueError as exc:
            raise InferenceProtocolError(f"{self.name}: {path} did not answer JSON") from exc
        if not isinstance(decoded, dict):
            raise InferenceProtocolError(f"{self.name}: {path} did not answer a JSON object")
        return decoded

    def _unavailable(self, what: str, exc: Exception) -> InferenceUnavailable:
        error = InferenceUnavailable(f"{self.name}: cannot reach the endpoint ({what})")
        error.__cause__ = exc
        return error

    def _status_error(
        self, response: httpx.Response, path: str
    ) -> InferenceUnavailable | InferenceProtocolError:
        status = response.status_code
        detail = _error_message(response)
        if status in (401, 403):
            return InferenceUnavailable(f"{self.name}: the endpoint rejected the key (HTTP {status})")
        if status >= 500:
            return InferenceUnavailable(f"{self.name}: HTTP {status} from {path}: {detail}")
        if status in NOT_A_REFUSAL:
            return InferenceProtocolError(f"{self.name}: HTTP {status} from {path}: {detail}")
        return InferenceRefused(f"{self.name}: HTTP {status} from {path}: {detail}")


# --- registry and health ------------------------------------------------------------------------

EndpointName = Literal["fast", "deep", "perception", "embed", "fast_hd"]
EndpointKind = Literal["llama", "perception"]
# The endpoints of /api/v1/system/status; the optional `fast_hd` has its own view.
ENDPOINT_NAMES: tuple[EndpointName, ...] = ("fast", "deep", "perception", "embed")
HIGH_DETAIL: Final = "fast_hd"
StatusState = Literal["unknown", "ready", "warming", "down"]

# What the status says of a perception service whose models are not in memory (it loads them
# on the first request that needs them); the System page panel uses the same words.
NOT_LOADED: Final = "Not loaded (loads when a stream needs it)"

# Per endpoint: total timeout of one request. The deep model writes up to a few hundred
# tokens at ~33 tokens/s (Phase 0), a cold wake costs ~2 s.
DEFAULT_TIMEOUTS_S: dict[EndpointName, float] = {
    "fast": 5.0,
    "deep": 120.0,
    "perception": 5.0,
    "embed": 10.0,
    "fast_hd": 5.0,
}


@dataclass(frozen=True, slots=True)
class Capabilities:
    """What the last successful probe learned about the server."""

    model: str | None = None
    slots: int | None = None  # parallel slots (llama-server -np)
    ctx: int | None = None
    vision: bool | None = None
    sleeping: bool = False  # llama-server --sleep-idle-seconds / perception idle-unloaded
    embed_dim: int | None = None  # perception
    llama_cpp: bool = False  # /props answered like llama-server: its sampler fields are available
    image_tokens: int | None = None  # fixed image-token count, when the server says so


@dataclass(slots=True)
class Endpoint:
    name: EndpointName
    kind: EndpointKind
    required: bool
    client: EndpointClient
    breaker: CircuitBreaker
    state: EndpointState | None = None  # None until the first probe
    capabilities: Capabilities = field(default_factory=Capabilities)
    detail: str | None = None  # why it is warming or down, or a note (sleeping)
    checked_at: float | None = None  # clock.monotonic() of the last probe
    # The model name the admin set for this provider (sent as `model`, shown as the model).
    # It replaces whatever the server reports.
    model_override: str | None = None
    # Perception only: what its /health said at the last probe that was answered, and when.
    report: PerceptionReport | None = None
    report_at: float | None = None

    def __post_init__(self) -> None:
        if self.client.breaker is None:
            self.client.breaker = self.breaker


@dataclass(frozen=True, slots=True)
class EndpointStatusView:
    """One row of /api/v1/system/status."""

    name: EndpointName
    configured: bool
    state: StatusState
    breaker: Literal["closed", "half_open", "open"] | None = None
    detail: str | None = None
    capabilities: Capabilities | None = None

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "configured": self.configured,
            "state": self.state,
            "breaker": self.breaker,
            "detail": self.detail,
        }
        if self.capabilities is not None:
            out["model"] = self.capabilities.model
            out["slots"] = self.capabilities.slots
        return out


@dataclass(frozen=True, slots=True)
class HighDetailView:
    """The optional high-detail server as /api/v1/system/status shows it.

    Not configured, asleep (the server unloads its model when idle) and not yet probed are
    all fine states: nothing here is a problem unless a configured server is down.
    """

    configured: bool
    state: StatusState = "unknown"
    reachable: bool | None = None  # None: not configured or not probed yet
    sleeping: bool = False
    model: str | None = None
    image_tokens: int | None = None  # only when the server reports it
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class PerceptionView:
    """The perception service as /api/v1/system/status shows it (`perception`)."""

    configured: bool
    state: StatusState = "unknown"
    report: PerceptionReport | None = None  # the last reading; None: none yet or not configured
    age_s: float | None = None  # seconds since `report` was read
    stale: bool = False  # the last probe did not get a reading: `report` is an earlier one


@dataclass(frozen=True, slots=True)
class _Probe:
    state: EndpointState
    detail: str | None = None
    capabilities: Capabilities | None = None
    report: PerceptionReport | None = None


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


async def _probe_llama(client: EndpointClient, timeout_s: float) -> _Probe:
    try:
        response = await client.get_raw("/health", timeout_s=timeout_s)
    except InferenceTimeout:
        return _Probe(EndpointState.WARMING, f"/health slow (over {timeout_s:g} s)")
    except InferenceUnavailable as exc:
        return _Probe(EndpointState.DOWN, str(exc))
    if response.status_code == 503:
        return _Probe(EndpointState.WARMING, f"loading: {_error_message(response)}")
    if response.status_code != 200:
        return _Probe(EndpointState.DOWN, f"/health answered HTTP {response.status_code}")
    return _Probe(EndpointState.READY)


async def _llama_capabilities(client: EndpointClient, timeout_s: float) -> Capabilities:
    props: dict[str, Any] = {}
    models: dict[str, Any] = {}
    try:
        props = await client.get_json("/props", timeout_s=timeout_s)
        models = await client.get_json("/v1/models", timeout_s=timeout_s)
    except InferenceProtocolError:
        pass  # an OpenAI-style server without llama.cpp's /props: capabilities stay unknown
    data = models.get("data")
    model = data[0].get("id") if isinstance(data, list) and data and isinstance(data[0], dict) else None
    settings = props.get("default_generation_settings")
    modalities = props.get("modalities")
    return Capabilities(
        model=model if isinstance(model, str) else None,
        slots=_int(props.get("total_slots")),
        ctx=_int(settings.get("n_ctx")) if isinstance(settings, dict) else None,
        vision=modalities.get("vision") if isinstance(modalities, dict) else None,
        sleeping=props.get("is_sleeping") is True,
        llama_cpp="total_slots" in props,
    )


async def _probe_perception(client: EndpointClient, timeout_s: float) -> _Probe:
    try:
        response = await client.get_raw("/health", timeout_s=timeout_s)
    except InferenceTimeout:
        return _Probe(EndpointState.WARMING, f"/health slow (over {timeout_s:g} s)")
    except InferenceUnavailable as exc:
        return _Probe(EndpointState.DOWN, str(exc))
    try:
        body = response.json()
    except ValueError:
        body = None
    if response.status_code != 200 or not isinstance(body, dict):
        return _Probe(EndpointState.DOWN, f"/health answered HTTP {response.status_code}")
    status = body.get("status")
    if not isinstance(status, str) or status not in _PERCEPTION_STATES:
        return _Probe(EndpointState.DOWN, f"unknown status {status!r}")
    state, detail = _PERCEPTION_STATES[status]
    if status == "failed":
        detail = str(body.get("last_error") or "failed")
    caps = Capabilities(
        model=body.get("model") if isinstance(body.get("model"), str) else None,
        embed_dim=_int(body.get("embed_dim")),
        sleeping=status == "idle-unloaded",
    )
    return _Probe(state, detail, caps, parse_health(body))


# Perception /health status -> (state, detail). idle-unloaded is ready: the next
# request loads the model again (about 0.4 s, docs/perception.md). The words are the System
# page panel's ("Not loaded").
_PERCEPTION_STATES: dict[object, tuple[EndpointState, str | None]] = {
    "ready": (EndpointState.READY, None),
    "idle-unloaded": (EndpointState.READY, NOT_LOADED),
    "loading": (EndpointState.WARMING, "loading"),
    "failed": (EndpointState.DOWN, None),
}


@dataclass(frozen=True, slots=True)
class ProviderConfig:
    """Where one role's model is: an address, an optional bearer key, an optional model name."""

    url: str
    key: str | None = field(default=None, repr=False)
    model: str | None = None


def build_endpoint(
    name: EndpointName,
    config: ProviderConfig,
    *,
    clock: Clock,
    metrics: Metrics | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout_s: float | None = None,
) -> Endpoint:
    def on_change(state: BreakerState) -> None:
        if metrics is not None:
            metrics.set_breaker_state(name, state)

    breaker = CircuitBreaker(name, clock, on_change=on_change)
    client = EndpointClient(
        name,
        config.url,
        key=config.key,
        timeout_s=timeout_s or DEFAULT_TIMEOUTS_S[name],
        clock=clock,
        transport=transport,
        breaker=breaker,
    )
    kind: EndpointKind = "perception" if name == "perception" else "llama"
    return Endpoint(
        name=name,
        kind=kind,
        required=name == "fast",
        client=client,
        breaker=breaker,
        capabilities=Capabilities(model=config.model),
        model_override=config.model,
    )


class EndpointRegistry:
    def __init__(
        self,
        endpoints: list[Endpoint],
        *,
        clock: Clock,
        metrics: Metrics | None = None,
        probe_timeout_s: float = 2.0,
        interval_s: float = 5.0,
        retry_interval_s: float = 1.0,
        transports: Mapping[str, httpx.AsyncBaseTransport] | None = None,
        timeouts_s: Mapping[EndpointName, float] | None = None,
    ) -> None:
        self.endpoints = endpoints
        self._transports = transports or {}
        self._timeouts = {**DEFAULT_TIMEOUTS_S, **(timeouts_s or {})}
        self._by_name: dict[str, Endpoint] = {e.name: e for e in endpoints}
        self._told: set[tuple[str, str | None]] = set()  # model ids already reported to the log
        self._clock = clock
        self._metrics = metrics
        self._probe_timeout_s = probe_timeout_s
        self._interval_s = interval_s
        self._retry_interval_s = retry_interval_s
        if metrics is not None:
            for e in endpoints:
                metrics.set_breaker_state(e.name, e.breaker.state)
                if e.breaker.on_change is None:
                    e.breaker.on_change = functools.partial(metrics.set_breaker_state, e.name)

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        clock: Clock,
        metrics: Metrics | None = None,
        transports: Mapping[str, httpx.AsyncBaseTransport] | None = None,
        timeouts_s: Mapping[EndpointName, float] | None = None,
    ) -> EndpointRegistry:
        """The endpoints the environment names (the preset; saved providers are applied later)."""
        timeouts = {**DEFAULT_TIMEOUTS_S, **(timeouts_s or {})}
        endpoints = [
            build_endpoint(
                name,
                config,
                clock=clock,
                metrics=metrics,
                transport=(transports or {}).get(name),
                timeout_s=timeouts[name],
            )
            for name, config in environment_providers(settings).items()
        ]
        return cls(endpoints, clock=clock, metrics=metrics, transports=transports, timeouts_s=timeouts_s)

    def test_transport(self, name: str) -> httpx.AsyncBaseTransport | None:
        """The transport tests gave this role (None in production): the test call uses it too."""
        return self._transports.get(name)

    async def apply(self, name: EndpointName, config: ProviderConfig | None) -> None:
        """Make `name` use `config` now, without a restart (None: the role has no provider).

        A role whose address, key and model are unchanged keeps its client, breaker and
        state. A changed one gets a new client and breaker; the old client is closed after
        the swap, so a request already in flight on it may fail once. The new provider is
        probed before this returns.
        """
        old = self._by_name.get(name)
        if old is not None and config is not None and _same(old, config):
            return
        new: Endpoint | None = None
        if config is not None:
            new = build_endpoint(
                name,
                config,
                clock=self._clock,
                metrics=self._metrics,
                transport=self._transports.get(name),
                timeout_s=self._timeouts[name],
            )
        if old is not None:
            self.endpoints.remove(old)
            del self._by_name[name]
        if new is not None:
            self.endpoints.append(new)
            self._by_name[name] = new
            if self._metrics is not None:
                self._metrics.set_breaker_state(name, new.breaker.state)
        if old is not None:
            await old.client.aclose()
        if new is not None:
            await self.probe(name)

    def get(self, name: str) -> Endpoint | None:
        return self._by_name.get(name)

    def require(self, name: str) -> Endpoint:
        endpoint = self.get(name)
        if endpoint is None:
            raise InferenceUnavailable(f"{name}: endpoint not configured")
        return endpoint

    def state(self, name: str) -> EndpointState | None:
        endpoint = self.get(name)
        return endpoint.state if endpoint is not None else None

    def _usable_model_name(self, endpoint: str, caps: Capabilities) -> Capabilities:
        """The model id a server reports, as a name the app accepts (domain/model_names.py).

        A llama-server started without `--alias` reports its model file's path; that would
        show a directory of the node's machine in the system status and is no name the
        memory embedder can use. The node should set an alias: say so once per reported id.
        """
        reported = caps.model
        name = safe_model_name(reported)
        if name == reported:
            return caps
        if (endpoint, reported) not in self._told:
            self._told.add((endpoint, reported))
            _log.warning(
                "%s: the server reports its model as %r, which is not a usable name; using %r. "
                "Start it with --alias %s (docs/providers.md)",
                endpoint,
                reported,
                name,
                name or endpoint,
            )
        return replace(caps, model=name)

    async def probe(self, name: str) -> EndpointState:
        """Probe one endpoint now and update its state, capabilities and breaker."""
        endpoint = self._by_name[name]
        timeout = self._probe_timeout_s
        if endpoint.kind == "llama":
            result = await _probe_llama(endpoint.client, timeout)
            if result.state is EndpointState.READY:
                endpoint.breaker.reset()  # recovery closes the breaker
                try:
                    caps = await _llama_capabilities(endpoint.client, timeout)
                except InferenceError as exc:  # key rejected or gone again
                    result = _Probe(EndpointState.DOWN, str(exc))
                else:
                    result = _Probe(EndpointState.READY, "sleeping" if caps.sleeping else None, caps)
        else:
            result = await _probe_perception(endpoint.client, timeout)
        # A perception service that reports a failed model load answers: only a request makes it load
        # again, so its breaker is left to the requests, and it is never called just busy.
        load_failed = result.state is EndpointState.DOWN and result.report is not None
        if result.state is not EndpointState.READY and not load_failed and self._answering(endpoint):
            # The server answered a real request a moment ago, so a health check that is slow
            # or failing is the server being busy (the health check shares its process and
            # the GPU with the work), not the server being down. No verdict: it stays ready
            # and the breaker alone judges the requests.
            result = _Probe(
                EndpointState.READY,
                f"busy: answering requests ({result.detail})",
                result.capabilities,
                result.report,
            )
        if result.state is EndpointState.READY:
            endpoint.breaker.reset()
        elif result.state is EndpointState.DOWN and not load_failed:
            endpoint.breaker.trip()
        if result.capabilities is not None:
            caps = self._usable_model_name(endpoint.name, result.capabilities)
            if endpoint.model_override is not None:
                caps = replace(caps, model=endpoint.model_override)
            endpoint.capabilities = caps
        endpoint.detail = result.detail
        endpoint.checked_at = self._clock.monotonic()
        if result.report is not None:  # a down probe keeps the last reading, with its age
            endpoint.report = result.report
            endpoint.report_at = endpoint.checked_at
        endpoint.state = result.state
        if self._metrics is not None:
            self._metrics.set_endpoint_state(endpoint.name, result.state)
        return result.state

    def _answering(self, endpoint: Endpoint) -> bool:
        """Did a real request to this endpoint get an answer within the last `ANSWERING_WINDOW_S`?"""
        at = endpoint.client.last_answer_at
        return at is not None and self._clock.monotonic() - at <= ANSWERING_WINDOW_S

    async def probe_all(self) -> None:
        # A role the admin removes meanwhile is simply not probed any more.
        await asyncio.gather(*(self._probe_if_present(e.name) for e in list(self.endpoints)))

    async def _probe_if_present(self, name: str) -> None:
        if name in self._by_name:
            await self.probe(name)

    async def run(self, *, rounds: int | None = None) -> None:
        """Probe every endpoint periodically: every `interval_s` when all are ready,
        every `retry_interval_s` while any is warming or down. Runs until cancelled
        (or for `rounds` rounds)."""
        done = 0
        while rounds is None or done < rounds:
            await self.probe_all()
            done += 1
            # The optional high-detail server is probed on the slow interval whatever its state.
            settled = all(
                e.state is EndpointState.READY for e in list(self.endpoints) if e.name != HIGH_DETAIL
            )
            await self._clock.sleep(self._interval_s if settled else self._retry_interval_s)

    def status(self) -> list[EndpointStatusView]:
        """Every endpoint name in a fixed order; unconfigured or unprobed ones are `unknown`."""
        views: list[EndpointStatusView] = []
        for name in ENDPOINT_NAMES:
            endpoint = self._by_name.get(name)
            if endpoint is None:
                views.append(EndpointStatusView(name=name, configured=False, state="unknown"))
                continue
            views.append(
                EndpointStatusView(
                    name=name,
                    configured=True,
                    state=_STATE_NAMES[endpoint.state] if endpoint.state is not None else "unknown",
                    breaker=_BREAKER_NAMES[endpoint.breaker.state],
                    detail=endpoint.detail,
                    capabilities=endpoint.capabilities,
                )
            )
        return views

    def perception_status(self) -> PerceptionView:
        """The last reading of the perception service's /health, from the periodic probe
        (this asks the service for nothing)."""
        endpoint = self._by_name.get("perception")
        if endpoint is None:
            return PerceptionView(configured=False)
        age = None if endpoint.report_at is None else max(0.0, self._clock.monotonic() - endpoint.report_at)
        return PerceptionView(
            configured=True,
            state=_STATE_NAMES[endpoint.state] if endpoint.state is not None else "unknown",
            report=endpoint.report,
            age_s=None if age is None else round(age, 1),
            stale=endpoint.report is not None and endpoint.report_at != endpoint.checked_at,
        )

    def high_detail_status(self) -> HighDetailView:
        endpoint = self._by_name.get(HIGH_DETAIL)
        if endpoint is None:
            return HighDetailView(configured=False)
        state = _STATE_NAMES[endpoint.state] if endpoint.state is not None else "unknown"
        caps = endpoint.capabilities
        return HighDetailView(
            configured=True,
            state=state,
            reachable=None if endpoint.state is None else endpoint.state is not EndpointState.DOWN,
            sleeping=caps.sleeping,
            model=caps.model,
            image_tokens=caps.image_tokens,
            detail=endpoint.detail,
        )

    async def aclose(self) -> None:
        await asyncio.gather(*(e.client.aclose() for e in list(self.endpoints)))


def _same(endpoint: Endpoint, config: ProviderConfig) -> bool:
    client = endpoint.client
    return (
        client.base_url == config.url.rstrip("/")
        and client.key == config.key
        and endpoint.model_override == config.model
    )


def environment_providers(settings: Settings) -> dict[EndpointName, ProviderConfig]:
    """The providers the OPENSPAN03_*_URL settings name, one shared key from the key file."""
    key = settings.inference_key()
    urls: dict[EndpointName, str | None] = {
        "fast": settings.fast_url,
        "deep": settings.deep_url,
        "perception": settings.perception_url,
        "embed": settings.embed_url,
        "fast_hd": settings.fast_hd_url,
    }
    return {name: ProviderConfig(url, key) for name, url in urls.items() if url is not None}


_STATE_NAMES: dict[EndpointState, StatusState] = {
    EndpointState.READY: "ready",
    EndpointState.WARMING: "warming",
    EndpointState.DOWN: "down",
}
_BREAKER_NAMES: dict[BreakerState, Literal["closed", "half_open", "open"]] = {
    BreakerState.CLOSED: "closed",
    BreakerState.HALF_OPEN: "half_open",
    BreakerState.OPEN: "open",
}
