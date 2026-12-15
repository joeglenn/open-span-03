"""Auth and API tokens: /api/v1/auth/* and /api/v1/tokens."""

from __future__ import annotations

from fastapi import APIRouter, Request, Response, status

from openspan03.api.deps import (
    AppSettings,
    Auth,
    ClientIp,
    CurrentPrincipal,
    SessionPrincipal,
    problem_responses,
    request_cookie,
    session_cookie_name,
)
from openspan03.api.problem import Problem
from openspan03.api.schemas import (
    AuthStatusOut,
    LoginIn,
    MeOut,
    PasswordChangeIn,
    SetupIn,
    TokenCreatedOut,
    TokenCreateIn,
    TokenOut,
    TokenUpdateIn,
)
from openspan03.config import Settings
from openspan03.errors import TokenLimit
from openspan03.services.auth import SESSION_TTL

PROBLEMS = {
    s: {"model": Problem, "content": {"application/problem+json": {}}} for s in (401, 403, 404, 409, 422, 429)
}
# Token management needs a browser session: an API token gets 403 (scope model, services/auth.py).
TOKEN_PROBLEMS = problem_responses(401, 403)
TOKEN_ITEM_PROBLEMS = problem_responses(401, 403, 404)

router = APIRouter(prefix="/api/v1", responses={401: PROBLEMS[401]})


def _set_session_cookie(response: Response, cookie: str, settings: Settings) -> None:
    response.set_cookie(
        session_cookie_name(settings),
        cookie,
        max_age=int(SESSION_TTL.total_seconds()),
        httponly=True,
        samesite="strict",
        secure=settings.cookie_secure,
        path="/",
    )


@router.get("/auth/status", response_model=AuthStatusOut, tags=["auth"])
async def auth_status(auth: Auth) -> AuthStatusOut:
    """Public: whether first-run setup is still needed (no admin exists yet)."""
    return AuthStatusOut(setup_required=await auth.setup_required())


@router.post(
    "/auth/setup",
    status_code=status.HTTP_201_CREATED,
    response_model=MeOut,
    responses={409: PROBLEMS[409], 422: PROBLEMS[422], 429: PROBLEMS[429]},
    tags=["auth"],
)
async def setup(
    *, body: SetupIn, auth: Auth, ip: ClientIp, settings: AppSettings, request: Request, response: Response
) -> MeOut:
    """First run: set the admin password with the one-time code from `<data dir>/setup-code`."""
    previous = request_cookie(request.scope, settings)
    principal, cookie = await auth.setup(body.code, body.username, body.password, ip, previous)
    _set_session_cookie(response, cookie, settings)
    return MeOut.of(principal)


@router.post("/auth/login", response_model=MeOut, responses={429: PROBLEMS[429]}, tags=["auth"])
async def login(
    *, body: LoginIn, auth: Auth, ip: ClientIp, settings: AppSettings, request: Request, response: Response
) -> MeOut:
    """Sign in. Each sign-in gets a new session id; a session the browser still had is ended."""
    previous = request_cookie(request.scope, settings)
    principal, cookie = await auth.login(body.username, body.password, ip, previous)
    _set_session_cookie(response, cookie, settings)
    return MeOut.of(principal)


@router.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT, tags=["auth"])
async def logout(
    principal: CurrentPrincipal, auth: Auth, ip: ClientIp, settings: AppSettings, response: Response
) -> None:
    """End the session on the server (the cookie stops working everywhere) and clear it."""
    await auth.logout(principal, ip)
    response.delete_cookie(
        session_cookie_name(settings),
        path="/",
        httponly=True,
        samesite="strict",
        secure=settings.cookie_secure,
    )


@router.post(
    "/auth/password",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problem_responses(401, 403, 422, 429),
    tags=["auth"],
)
async def change_password(
    body: PasswordChangeIn, principal: SessionPrincipal, auth: Auth, ip: ClientIp
) -> None:
    """Change the admin password. Browser session only (an API token gets 403); the current
    password is required and wrong ones are rate limited like sign-in. On success every
    other session ends; this one and all API tokens stay valid."""
    await auth.change_password(principal, body.current_password, body.new_password, ip)


@router.get("/auth/me", response_model=MeOut, tags=["auth"])
async def me(principal: CurrentPrincipal) -> MeOut:
    return MeOut.of(principal)


@router.get("/tokens", response_model=list[TokenOut], responses=TOKEN_PROBLEMS, tags=["tokens"])
async def list_tokens(principal: SessionPrincipal, auth: Auth) -> list[TokenOut]:
    return [TokenOut.of(t) for t in await auth.list_tokens(principal)]


@router.post(
    "/tokens",
    status_code=status.HTTP_201_CREATED,
    response_model=TokenCreatedOut,
    responses=problem_responses(401, 403, 409, 422),
    tags=["tokens"],
)
async def create_token(
    body: TokenCreateIn, principal: SessionPrincipal, auth: Auth, ip: ClientIp, settings: AppSettings
) -> TokenCreatedOut:
    """Create an API token. The token is in this response only; store it now. Tokens are
    managed from a browser session only: an API token gets 403 here."""
    if len(await auth.list_tokens(principal)) >= settings.max_api_tokens:
        raise TokenLimit(
            f"this install holds {settings.max_api_tokens} API tokens (OPENSPAN03_MAX_API_TOKENS)"
        )
    record, secret = await auth.create_token(principal, body.name, body.expires_in_days, ip, body.scope)
    return TokenCreatedOut(**TokenOut.of(record).model_dump(), token=secret)


@router.get(
    "/tokens/{token_id}",
    response_model=TokenOut,
    responses=TOKEN_ITEM_PROBLEMS,
    tags=["tokens"],
)
async def get_token(token_id: str, principal: SessionPrincipal, auth: Auth) -> TokenOut:
    return TokenOut.of(await auth.get_token(principal, token_id))


@router.patch(
    "/tokens/{token_id}",
    response_model=TokenOut,
    responses=TOKEN_ITEM_PROBLEMS,
    tags=["tokens"],
)
async def update_token(
    token_id: str, body: TokenUpdateIn, principal: SessionPrincipal, auth: Auth, ip: ClientIp
) -> TokenOut:
    return TokenOut.of(await auth.rename_token(principal, token_id, body.name, ip))


@router.delete(
    "/tokens/{token_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=TOKEN_ITEM_PROBLEMS,
    tags=["tokens"],
)
async def delete_token(token_id: str, principal: SessionPrincipal, auth: Auth, ip: ClientIp) -> None:
    """Delete a token: it stops working at once, and WebSockets opened with it close (4401)."""
    await auth.delete_token(principal, token_id, ip)
