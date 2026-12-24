"""Request dependencies and the authentication gate for every route and WebSocket."""

from __future__ import annotations

import base64
import binascii
import json
import logging
from collections.abc import Callable
from typing import Annotated, Any
from urllib.parse import urlsplit

from fastapi import Depends, Request
from starlette.types import ASGIApp, Receive, Scope, Send

from openspan03.adapters.sources.url_policy import UrlPolicy
from openspan03.api.problem import (
    PROBLEM_MEDIA_TYPE,
    Problem,
    as_database_unavailable,
    error_headers,
    problem_for,
    problem_response,
)
from openspan03.clock import Clock
from openspan03.config import Settings
from openspan03.errors import AuthRequired, OpenSpan03Error, PermissionDenied, TokenReadOnly, ValidationFailed
from openspan03.ports.repositories import Store
from openspan03.ports.storage import FrameStore
from openspan03.services.alerts import WebhookDispatcher
from openspan03.services.ask_compiler import AskCompiler
from openspan03.services.auth import AuthService, Principal
from openspan03.services.executors import Executors
from openspan03.services.links import LinkService
from openspan03.services.monitors import MonitorService
from openspan03.services.stream_manager import StreamManager
from openspan03.services.thumbnails import RequestLimiter, ThumbnailCache
from openspan03.services.uploads import UploadService

SESSION_COOKIE = "openspan03_session"
# With cookie_secure the cookie gets the __Host- prefix: browsers then accept it only with
# Secure, Path=/ and no Domain, so no other host or plain-HTTP page can set or shadow it.
SECURE_SESSION_COOKIE = "__Host-" + SESSION_COOKIE
WS_CLOSE_UNAUTHORIZED = 4401
WS_CLOSE_FORBIDDEN = 4403
WS_CLOSE_TOO_MANY = 4430  # too many open WebSockets (ws_max_per_credential, ws_max_total)
# Reachable without credentials. Everything else, WebSockets included, needs a session or token.
PUBLIC_PATHS = frozenset(
    {"/healthz", "/readyz", "/api/v1/auth/status", "/api/v1/auth/setup", "/api/v1/auth/login"}
)
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# A read-scoped API token may call these although they are not GET: each one changes nothing that
# is stored and sends nothing to a host of the caller's choosing. asks/compile shows what a question
# would compile to; memory/ask answers a question from the notes (the answer is not kept); both
# only cost the deep model's time, which the scheduler caps (429). `streams/resolve-check` is NOT
# here: it makes the server fetch an address the caller names (a read token could probe the LAN).
# Everything else that is not a GET is refused with 403 `token.read_only`, so a route added later
# is write-only until someone lists it here (tests/unit/test_token_scope.py walks the schema).
READ_TOKEN_SAFE_POSTS = frozenset({"/api/v1/asks/compile", "/api/v1/memory/ask"})
# WebSockets that let the client send data into the app (a read token may only listen).
WS_WRITE_PREFIXES = ("/ws/push/",)
_DEFAULT_PORTS = {"http": 80, "https": 443, "ws": 80, "wss": 443}

_log = logging.getLogger(__name__)


def session_cookie_name(settings: Settings) -> str:
    return SECURE_SESSION_COOKIE if settings.cookie_secure else SESSION_COOKIE


def _header(scope: Scope, name: bytes) -> str | None:
    for key, value in scope.get("headers", []):
        if key.lower() == name:
            return str(value.decode("latin-1"))
    return None


def _cookie(scope: Scope, name: str) -> str | None:
    raw = _header(scope, b"cookie")
    if not raw:
        return None
    for part in raw.split(";"):
        key, _, value = part.strip().partition("=")
        if key == name and value:
            return value
    return None


def request_cookie(scope: Scope, settings: Settings) -> str | None:
    """The session cookie the request carries, if any."""
    return _cookie(scope, session_cookie_name(settings))


def _origin_key(origin: str) -> tuple[str, int] | None:
    """('host', port) of an origin such as http://example.org:8600, or None if malformed."""
    try:
        parts = urlsplit(origin.strip())
        if not parts.scheme or not parts.hostname:
            return None
        port = parts.port or _DEFAULT_PORTS.get(parts.scheme.lower())
    except ValueError:
        return None
    if port is None:
        return None
    return parts.hostname.lower(), port


def _host_key(host: str, scheme: str) -> tuple[str, int] | None:
    return _origin_key(f"{scheme}://{host}")


def same_origin(scope: Scope, settings: Settings) -> bool:
    """Whether a cookie-authenticated request comes from the app's own pages.

    Browsers mark each request with Sec-Fetch-Site; it is trusted when present (a page
    cannot forge it). Otherwise the Origin header must name the host the request was
    sent to (or one of OPENSPAN03_TRUSTED_ORIGINS). Requests with neither header do not
    come from a browser page and are let through.
    """
    fetch_site = _header(scope, b"sec-fetch-site")
    if fetch_site is not None:
        return fetch_site.strip().lower() in {"same-origin", "none"}
    origin = _header(scope, b"origin")
    if origin is None:
        return True
    key = _origin_key(origin)
    if key is None:
        return False
    if key in {_origin_key(o) for o in settings.trusted_origin_list()}:
        return True
    host = _header(scope, b"host")
    scheme = "https" if origin.strip().lower().startswith("https:") else "http"
    return host is not None and _host_key(host, scheme) == key


async def authenticate(auth: AuthService, scope: Scope, settings: Settings) -> Principal | None:
    """Bearer token first (API clients), then the session cookie (the web app)."""
    authorization = _header(scope, b"authorization")
    if authorization:
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() == "bearer" and token.strip():
            return await auth.authenticate_bearer(token.strip())
        return None
    cookie = request_cookie(scope, settings)
    if cookie:
        return await auth.authenticate_session(cookie)
    return None


def _is_cookie_request(scope: Scope, settings: Settings) -> bool:
    return _header(scope, b"authorization") is None and request_cookie(scope, settings) is not None


def _writes(scope: Scope) -> bool:
    """Whether the request may change something (what a read-scoped token is refused)."""
    path: str = scope["path"]
    if scope["type"] == "websocket":
        return path.startswith(WS_WRITE_PREFIXES)
    method: str = scope["method"]
    return method not in SAFE_METHODS and path not in READ_TOKEN_SAFE_POSTS


class TooManySockets(OpenSpan03Error):
    """More open WebSockets than the settings allow (an HTTP request never raises this)."""

    status = 429
    code = "limit.ws_connections"
    title = "Too many open WebSockets"
    expose = True


class OpenSockets:
    """Counts the open WebSockets per credential (session or token id) and in all."""

    def __init__(self) -> None:
        self._by_credential: dict[str, int] = {}
        self._total = 0

    def admit(self, credential_id: str, settings: Settings) -> bool:
        if self._total >= settings.ws_max_total:
            return False
        if self._by_credential.get(credential_id, 0) >= settings.ws_max_per_credential:
            return False
        self._by_credential[credential_id] = self._by_credential.get(credential_id, 0) + 1
        self._total += 1
        return True

    def release(self, credential_id: str) -> None:
        left = self._by_credential.get(credential_id, 0) - 1
        if left > 0:
            self._by_credential[credential_id] = left
        else:
            self._by_credential.pop(credential_id, None)
        self._total = max(0, self._total - 1)


def _open_sockets(app: Any) -> OpenSockets:  # noqa: ANN401  # the ASGI app object
    sockets: OpenSockets | None = getattr(app.state, "open_sockets", None)
    if sockets is None:
        sockets = app.state.open_sockets = OpenSockets()
    return sockets


class AuthGate:
    """Pure ASGI middleware: rejects unauthenticated requests before routing.

    HTTP gets a 401 `auth.required` problem. A WebSocket is accepted and closed at once
    with code 4401, so browsers see why (a refusal before the accept would reach them only
    as an HTTP 403 without a reason). The principal is stored in `request.state.principal`.

    Requests authenticated by the session cookie that change state (any method but GET,
    HEAD and OPTIONS) and every WebSocket opened with the cookie must come from the app's
    own origin; otherwise HTTP gets a 403 `auth.forbidden` problem and a WebSocket is
    closed with 4403. Requests with a bearer token are exempt: browsers never add one by
    themselves.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        settings: Settings = scope["app"].state.settings
        checks_origin = scope["type"] == "websocket" or scope["method"] not in SAFE_METHODS
        if checks_origin and _is_cookie_request(scope, settings) and not same_origin(scope, settings):
            await self._refuse(scope, receive, send, PermissionDenied("cross-origin request refused"))
            return
        if scope["type"] == "http" and scope["path"] in PUBLIC_PATHS:
            await self.app(scope, receive, send)
            return
        principal, failure = await self._identify(scope, settings)
        if failure is not None:
            await self._refuse(scope, receive, send, failure)
            return
        if principal is None:
            await self._refuse(scope, receive, send, AuthRequired("sign in or send an API token"))
            return
        if principal.via == "token" and principal.scope == "read" and _writes(scope):
            await self._refuse(scope, receive, send, TokenReadOnly("this API token is read-only"))
            return
        scope.setdefault("state", {})["principal"] = principal
        if scope["type"] == "websocket":
            await self._counted(scope, receive, send, principal, settings)
        else:
            await self.app(scope, receive, send)

    async def _counted(
        self, scope: Scope, receive: Receive, send: Send, principal: Principal, settings: Settings
    ) -> None:
        """Serve a WebSocket while it counts against the per-credential and install-wide caps."""
        sockets = _open_sockets(scope["app"])
        if not sockets.admit(principal.credential_id, settings):
            await self._refuse(scope, receive, send, TooManySockets("too many open WebSockets"))
            return
        try:
            await self.app(scope, receive, send)
        finally:
            sockets.release(principal.credential_id)

    @staticmethod
    async def _identify(scope: Scope, settings: Settings) -> tuple[Principal | None, OpenSpan03Error | None]:
        auth: AuthService = scope["app"].state.auth
        try:
            return await authenticate(auth, scope, settings), None
        except OpenSpan03Error as exc:
            return None, exc
        except Exception as exc:
            # A database that died inside the lookup: the coded 503, not a bare 500.
            unavailable = as_database_unavailable(exc)
            if unavailable is None:
                raise
            unavailable.__cause__ = exc
            return None, unavailable

    @staticmethod
    async def _refuse(scope: Scope, receive: Receive, send: Send, error: OpenSpan03Error) -> None:
        if error.status >= 500:
            _log.warning("authentication failed: %s", error.code, exc_info=error)
        if scope["type"] == "websocket":
            code = WS_CLOSE_UNAUTHORIZED if isinstance(error, AuthRequired) else WS_CLOSE_FORBIDDEN
            if isinstance(error, TooManySockets):
                code = WS_CLOSE_TOO_MANY
            if error.status >= 500:
                code = 1011  # internal error
            await receive()  # websocket.connect
            await send({"type": "websocket.accept"})
            await send({"type": "websocket.close", "code": code})
            return
        headers = {"WWW-Authenticate": "Bearer"} if isinstance(error, AuthRequired) else error_headers(error)
        response = problem_response(problem_for(error, instance=scope["path"]), headers=headers)
        await response(scope, receive, send)


def get_principal(request: Request) -> Principal:
    principal = getattr(request.state, "principal", None)
    if not isinstance(principal, Principal):  # pragma: no cover  # AuthGate guarantees it
        raise AuthRequired("sign in or send an API token")
    return principal


def session_only(what: str) -> Callable[[Request], Principal]:
    """A dependency that lets a browser session through and refuses API tokens (either scope)
    with 403 `auth.forbidden`: `what` finishes the sentence "API tokens cannot ...". For routes
    whose misuse by a leaked token would be worse than a write (scope model: openspan03.services.auth)."""

    def dependency(request: Request) -> Principal:
        principal = get_principal(request)
        if principal.via != "session":
            raise PermissionDenied(f"API tokens cannot {what}; sign in to the web app")
        return principal

    return dependency


get_session_principal = session_only("manage credentials")


def get_auth(request: Request) -> AuthService:
    auth: AuthService = request.app.state.auth
    return auth


def get_store(request: Request) -> Store:
    store: Store = request.app.state.store
    return store


def get_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


CurrentPrincipal = Annotated[Principal, Depends(get_principal)]
SessionPrincipal = Annotated[Principal, Depends(get_session_principal)]
Auth = Annotated[AuthService, Depends(get_auth)]
ClientIp = Annotated[str | None, Depends(client_ip)]
AppSettings = Annotated[Settings, Depends(get_settings)]


def get_can_locate(request: Request) -> bool:
    """Whether a perception provider is set up: only then does an ask `locate` anything."""
    return bool(request.app.state.registry.get("perception") is not None)


CanLocate = Annotated[bool, Depends(get_can_locate)]


def get_streams(request: Request) -> StreamManager:
    streams: StreamManager = request.app.state.streams
    return streams


def get_uploads(request: Request) -> UploadService:
    uploads: UploadService = request.app.state.uploads
    return uploads


def get_compiler(request: Request) -> AskCompiler:
    compiler: AskCompiler = request.app.state.ask_compiler
    return compiler


def get_frame_store(request: Request) -> FrameStore:
    frames: FrameStore = request.app.state.frame_store
    return frames


def get_thumbs(request: Request) -> ThumbnailCache:
    thumbs: ThumbnailCache = request.app.state.thumbs
    return thumbs


def get_frame_limiter(request: Request) -> RequestLimiter:
    limiter: RequestLimiter = request.app.state.frame_limiter
    return limiter


def get_clock(request: Request) -> Clock:
    clock: Clock = request.app.state.clock
    return clock


def get_executors(request: Request) -> Executors:
    executors: Executors = request.app.state.executors
    return executors


Thumbs = Annotated[ThumbnailCache, Depends(get_thumbs)]
FrameLimiter = Annotated[RequestLimiter, Depends(get_frame_limiter)]
AppStore = Annotated[Store, Depends(get_store)]
Streams = Annotated[StreamManager, Depends(get_streams)]
Uploads = Annotated[UploadService, Depends(get_uploads)]
Compiler = Annotated[AskCompiler, Depends(get_compiler)]
Frames = Annotated[FrameStore, Depends(get_frame_store)]
Pools = Annotated[Executors, Depends(get_executors)]
AppClock = Annotated[Clock, Depends(get_clock)]


def get_stream_policy(request: Request) -> UrlPolicy:
    """The camera URL policy (built once from the settings; the sources use the same one)."""
    policy: UrlPolicy = request.app.state.stream_policy
    return policy


def get_webhook_policy(request: Request) -> UrlPolicy:
    policy: UrlPolicy = request.app.state.webhook_policy
    return policy


def get_dispatcher(request: Request) -> WebhookDispatcher:
    dispatcher: WebhookDispatcher = request.app.state.webhooks
    return dispatcher


def get_monitors(request: Request) -> MonitorService:
    monitors: MonitorService = request.app.state.monitors
    return monitors


def get_links(request: Request) -> LinkService:
    links: LinkService = request.app.state.links
    return links


StreamPolicy = Annotated[UrlPolicy, Depends(get_stream_policy)]
Links = Annotated[LinkService, Depends(get_links)]
WebhookPolicy = Annotated[UrlPolicy, Depends(get_webhook_policy)]
Dispatcher = Annotated[WebhookDispatcher, Depends(get_dispatcher)]
Monitors = Annotated[MonitorService, Depends(get_monitors)]


# --- keyset cursors ---------------------------------------------------------------------------


def encode_cursor(*key: Any) -> str:  # noqa: ANN401  # cursor parts are JSON scalars
    """An opaque cursor for keyset paging: the sort key of the last item of a page."""
    raw = json.dumps(list(key), separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def decode_cursor(cursor: str, *types: type) -> tuple[Any, ...]:
    """The key encode_cursor packed; a cursor that is not one gives 422 request.invalid."""
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        value = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
    except ValueError, binascii.Error, UnicodeError:
        raise ValidationFailed("invalid cursor") from None
    if (
        not isinstance(value, list)
        or len(value) != len(types)
        or not all(
            isinstance(v, t) and not (t is int and isinstance(v, bool))
            for v, t in zip(value, types, strict=True)
        )
    ):
        raise ValidationFailed("invalid cursor")
    return tuple(value)


def problem_responses(*statuses: int) -> dict[int | str, dict[str, Any]]:
    """OpenAPI `responses` entries for problem+json errors with these statuses."""
    return {s: {"model": Problem, "content": {PROBLEM_MEDIA_TYPE: {}}} for s in statuses}
