"""Command line: `openspan03-mcp` (stdio by default) and the bearer-token guard of the HTTP transport."""

import argparse
import asyncio
import hmac
import json
import logging
import sys
from collections.abc import AsyncIterator, Sequence
from contextlib import aclosing, asynccontextmanager
from dataclasses import replace

import uvicorn
from mcp.server.fastmcp import FastMCP
from starlette.applications import Starlette
from starlette.types import ASGIApp, Receive, Scope, Send

from openspan03_mcp import __version__
from openspan03_mcp.client import ApiClient
from openspan03_mcp.config import MAX_WAIT_S, Config, load_config
from openspan03_mcp.errors import OpenSpan03Error, scrub
from openspan03_mcp.server import build_server


class BearerGuard:
    """Pure ASGI middleware: every HTTP request needs `Authorization: Bearer <token>` (constant-time compare)."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self._token = token.encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)  # lifespan
            return
        given = b""
        for key, value in scope.get("headers", []):
            if key == b"authorization":
                scheme, _, rest = value.partition(b" ")
                if scheme.lower() == b"bearer":
                    given = rest.strip()
                break
        if given and hmac.compare_digest(given, self._token):
            await self.app(scope, receive, send)
            return
        body = b'{"error":"unauthorized","detail":"send Authorization: Bearer <token>"}'
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"www-authenticate", b"Bearer"),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


class RedactFilter(logging.Filter):
    """Belt and braces: a log record never carries the tokens."""

    def __init__(self, secrets: tuple[str, ...]) -> None:
        super().__init__()
        self._secrets = secrets

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = scrub(record.getMessage(), self._secrets)
        record.args = None
        return True


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="openspan03-mcp",
        description="MCP server for Open-Span-03: a thin client of its HTTP API and WebSockets.",
        epilog="Environment: OPENSPAN03_URL, OPENSPAN03_API_TOKEN or OPENSPAN03_API_TOKEN_FILE, OPENSPAN03_TLS_VERIFY, "
        "OPENSPAN03_CA_BUNDLE, OPENSPAN03_MCP_READ_ONLY, OPENSPAN03_MCP_TRANSPORT, OPENSPAN03_MCP_HOST, OPENSPAN03_MCP_PORT, "
        "OPENSPAN03_MCP_HTTP_TOKEN or OPENSPAN03_MCP_HTTP_TOKEN_FILE. Flags win over the environment.",
    )
    p.add_argument("--url", help="base URL of Open-Span-03 (default http://127.0.0.1:8600)")
    p.add_argument("--token-file", help="file holding the API token (never pass a token on the command line)")
    p.add_argument("--insecure", action="store_true", help="do not verify the server's TLS certificate")
    p.add_argument("--ca-bundle", help="CA bundle (PEM) to verify the server's certificate with")
    p.add_argument(
        "--read-only",
        action="store_true",
        default=None,
        help="expose only the reading tools (also the case when the API token has the read scope)",
    )
    p.add_argument("--transport", choices=("stdio", "http"), help="stdio (default) or streamable HTTP")
    p.add_argument("--host", help="HTTP transport: address to listen on (default 127.0.0.1)")
    p.add_argument("--port", type=int, help="HTTP transport: port (default 8765)")
    p.add_argument(
        "--http-token-file",
        help="HTTP transport: file with the bearer token clients must send "
        "(required when --host is not loopback)",
    )
    p.add_argument("--max-wait-s", type=float, help=f"longest `wait_for` may block (default {MAX_WAIT_S:g})")
    p.add_argument("--frame-max-px", type=int, help="longest side of returned pictures (default 768)")
    p.add_argument(
        "--check", action="store_true", help="test the connection and the token, print the result, exit"
    )
    p.add_argument("--version", action="version", version=f"openspan03-mcp {__version__}")
    return p


async def check(config: Config) -> int:
    api = ApiClient(config)
    try:
        me = await api.get("/auth/me")
        system = await api.get("/system/status")
    except OpenSpan03Error as exc:
        print(f"FAILED: {scrub(str(exc), (config.token.reveal(),))}", file=sys.stderr)
        return 1
    finally:
        await api.aclose()
    scope = me.get("scope")  # servers before token scopes do not say: the token may do everything
    summary = {
        "ok": True,
        "openspan03_version": system.get("version"),
        "signed_in_as": me.get("username"),
        "via": me.get("via"),
        "token_scope": scope or "write (server does not report a scope)",
        "read_only": config.read_only or scope == "read",
        "api": "paged" if "server_time" in system else "basic (older server: some calls take more requests)",
    }
    if scope == "read" and not config.read_only:
        summary["note"] = "the token is read-only, so the writing tools are not offered"
    print(json.dumps(summary))
    return 0


async def token_is_read_scoped(config: Config) -> bool:
    """True when the server says the token may only read. An unreachable or older server says nothing: False."""
    api = ApiClient(config)
    try:
        me = await api.get("/auth/me")
    except OpenSpan03Error:
        return False
    finally:
        await api.aclose()
    return bool(me.get("scope") == "read")


async def run_stdio(server: FastMCP, api: ApiClient) -> None:
    async with aclosing(api):
        await server.run_stdio_async()


def http_app(server: FastMCP, api: ApiClient) -> Starlette:
    """The streamable HTTP app. All its sessions share `api`, which is closed when the app shuts down."""
    app = server.streamable_http_app()
    sessions = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        # Here and not after uvicorn.run(): the signal that stops uvicorn ends the process before it returns.
        async with aclosing(api), sessions(app):
            yield

    app.router.lifespan_context = lifespan
    return app


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        config = load_config(
            url=args.url,
            token_file=args.token_file,
            insecure=args.insecure,
            ca_bundle=args.ca_bundle,
            read_only=args.read_only,
            transport=args.transport,
            host=args.host,
            port=args.port,
            http_token_file=args.http_token_file,
            max_wait_s=args.max_wait_s,
            frame_max_px=args.frame_max_px,
        )
    except OpenSpan03Error as exc:
        print(f"openspan03-mcp: {exc}", file=sys.stderr)
        return 2
    logging.basicConfig(
        stream=sys.stderr, level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s"
    )
    for handler in logging.getLogger().handlers:
        handler.addFilter(RedactFilter((config.token.reveal(), config.http_token.reveal())))
    if args.check:
        return asyncio.run(check(config))
    if not config.read_only and asyncio.run(token_is_read_scoped(config)):
        config = replace(config, read_only=True)
        print(
            "openspan03-mcp: the API token has the read scope: only the reading tools are offered",
            file=sys.stderr,
        )
    api = ApiClient(config)
    server = build_server(config, api)
    if config.transport == "stdio":
        asyncio.run(run_stdio(server, api))
        return 0
    app: ASGIApp = http_app(server, api)
    if config.http_token:
        app = BearerGuard(app, config.http_token.reveal())
    print(
        f"openspan03-mcp: streamable HTTP on http://{config.host}:{config.port}/mcp"
        f" ({'bearer token required' if config.http_token else 'loopback only, no token'})",
        file=sys.stderr,
    )
    uvicorn.run(app, host=config.host, port=config.port, log_level="warning", access_log=False)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
