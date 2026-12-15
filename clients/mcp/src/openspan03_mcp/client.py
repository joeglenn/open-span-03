"""A thin async client of the Open-Span-03 HTTP API and WebSockets. No database, no backend imports."""

from __future__ import annotations

import email.utils
import json
import re
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import httpx
import websockets
from websockets.asyncio.client import ClientConnection

from openspan03_mcp.config import Config
from openspan03_mcp.errors import OpenSpan03Error, problem_from, scrub

API = "/api/v1"
# A route path as the tools build it: fixed words and ids, each one path segment. An id that
# carries `/`, `..`, `?`, `#`, `%` or a space would leave its route (`x/../../tokens`).
_SAFE_PATH = re.compile(r"/(?:[A-Za-z0-9_-][A-Za-z0-9_.-]*)(?:/[A-Za-z0-9_-][A-Za-z0-9_.-]*)*")


def check_path(path: str) -> str:
    """The path itself when every segment is plain; else a coded error (nothing is sent)."""
    if _SAFE_PATH.fullmatch(path) is None or any(seg == ".." for seg in path.split("/")):
        raise OpenSpan03Error(
            "That id is not valid: ids are plain letters, digits, - and _.", code="request.invalid"
        )
    return path


USER_AGENT = "openspan03-mcp/0.1"


class ApiClient:
    """One shared `httpx.AsyncClient` (connection pool) plus WebSocket helpers.

    The token goes only into the Authorization header. Every message built from a failure
    passes through `scrub`, which also removes the token itself.
    """

    def __init__(
        self,
        config: Config,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        ws_base_url: str | None = None,
    ) -> None:
        self._config = config
        self._secrets = (config.token.reveal(),)
        self._headers = {"Authorization": f"Bearer {config.token.reveal()}", "User-Agent": USER_AGENT}
        self._http = httpx.AsyncClient(
            base_url=config.base_url,
            headers=self._headers,
            timeout=httpx.Timeout(config.timeout_s, connect=10.0),
            verify=config.ssl_context() if transport is None else True,
            transport=transport,
            follow_redirects=False,
        )
        self._ws_base = (
            (ws_base_url or config.base_url).replace("https://", "wss://", 1).replace("http://", "ws://", 1)
        )
        self._server_offset_s = 0.0  # server clock minus this machine's clock, from `Date` headers

    @property
    def config(self) -> Config:
        return self._config

    async def aclose(self) -> None:
        await self._http.aclose()

    # ------------------------------------------------------------------ time

    def server_now(self) -> datetime:
        """The API server's clock (to the second), from the last `Date` header; else this machine's."""
        return datetime.fromtimestamp(time.time() + self._server_offset_s, tz=UTC)

    def _note_date(self, response: httpx.Response) -> None:
        raw = response.headers.get("date")
        if not raw:
            return
        try:
            parsed = email.utils.parsedate_to_datetime(raw)
        except (TypeError, ValueError):
            return
        # `Date` has whole seconds: add half a second so the offset is not biased low.
        self._server_offset_s = parsed.timestamp() + 0.5 - time.time()

    # ------------------------------------------------------------------ HTTP

    def _fail(self, exc: Exception) -> OpenSpan03Error:
        host = httpx.URL(self._config.base_url).host
        if isinstance(exc, httpx.TimeoutException):
            return OpenSpan03Error(f"Open-Span-03 at {host} did not answer in time.", code="api.timeout")
        return OpenSpan03Error(
            f"Cannot reach Open-Span-03 at {host}: {scrub(str(exc) or type(exc).__name__, self._secrets)}",
            code="api.unreachable",
        )

    async def raw(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json_body: Any = None,
        ok: tuple[int, ...] = (),
    ) -> httpx.Response:
        """One request; a non-2xx answer raises the API's problem (unless its status is in `ok`)."""
        try:
            response = await self._http.request(
                method, API + check_path(path), params=_clean(params), json=json_body
            )
        except httpx.HTTPError as exc:
            raise self._fail(exc) from None
        self._note_date(response)
        if response.is_success or response.status_code in ok:
            return response
        body: Any = None
        if response.headers.get("content-type", "").startswith(
            ("application/problem+json", "application/json")
        ):
            try:
                body = response.json()
            except ValueError:
                body = None
        raise problem_from(response.status_code, body, response.headers.get("retry-after"))

    async def call(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json_body: Any = None,
    ) -> Any:
        """JSON in, JSON out (None for 204)."""
        response = await self.raw(method, path, params=params, json_body=json_body)
        if response.status_code == 204 or not response.content:
            return None
        try:
            return response.json()
        except ValueError:
            raise OpenSpan03Error(
                "The API answered with something that is not JSON.", code="api.bad_answer"
            ) from None

    async def get(self, path: str, **params: Any) -> Any:
        return await self.call("GET", path, params=params)

    # ------------------------------------------------------------------ WebSocket

    def ws_connect(self, path: str, **params: Any) -> Any:
        """`async with api.ws_connect("/ws/runs/ID", since_ms=5) as ws:` (the Authorization header)."""
        query = httpx.QueryParams({k: str(v) for k, v in params.items() if v is not None})
        url = f"{self._ws_base}{check_path(path)}" + (f"?{query}" if params else "")
        return websockets.connect(
            url,
            additional_headers={
                "Authorization": f"Bearer {self._config.token.reveal()}",
                "User-Agent": USER_AGENT,
            },
            ssl=self._config.ssl_context() if url.startswith("wss://") else None,
            max_size=8 * 1024 * 1024,
            open_timeout=10,
            ping_interval=None,  # the server pings; websockets answers those on its own
        )

    def ws_problem(self, exc: Exception) -> OpenSpan03Error:
        """A plain message for a failed or closed WebSocket."""
        text = scrub(str(exc), self._secrets)
        code = getattr(getattr(exc, "rcvd", None), "code", None)
        reasons = {
            4401: ("auth.required", "The API token was refused or has ended."),
            4403: ("auth.forbidden", "The server refused this origin."),
            4404: ("resource.not_found", "No such run (it may have been deleted)."),
            4429: ("ws.too_slow", "The connection fell behind and was closed."),
        }
        if code in reasons:
            return OpenSpan03Error(f"{reasons[code][0]}: {reasons[code][1]}", code=reasons[code][0])
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if status in (401, 403):
            return OpenSpan03Error(
                "auth.required: The API token was refused.", code="auth.required", status=status
            )
        return OpenSpan03Error(f"The live connection failed: {text}", code="ws.failed")


def _clean(params: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Drop None values; booleans as true/false (httpx would send True)."""
    if params is None:
        return None
    out: dict[str, Any] = {}
    for key, value in params.items():
        if value is None:
            continue
        out[key] = ("true" if value else "false") if isinstance(value, bool) else value
    return out


def parse_ws_json(message: str | bytes) -> dict[str, Any] | None:
    """A JSON text message as a dict; binary frames and non-objects give None."""
    if isinstance(message, bytes):
        return None
    try:
        data = json.loads(message)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


__all__ = ["API", "ApiClient", "ClientConnection", "parse_ws_json"]
