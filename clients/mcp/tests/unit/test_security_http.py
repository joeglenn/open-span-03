"""Security review (task 8.3): the HTTP transport on loopback, which needs no token, must refuse a
request a web page sends after DNS rebinding (a Host or Origin that is not loopback)."""

import httpx
import pytest

from openspan03_mcp.config import Config, Secret
from openspan03_mcp.server import build_server
from tests.unit.fake_api import TOKEN

INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "t", "version": "1"},
    },
}
HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


async def post(host: str, origin: str | None = None) -> int:
    config = Config(base_url="http://api.test", token=Secret(TOKEN), transport="http")
    app = build_server(config).streamable_http_app()
    headers = {**HEADERS, "Host": host} | ({"Origin": origin} if origin else {})
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8765") as client:
            return (await client.post("/mcp", json=INIT, headers=headers)).status_code


async def test_a_loopback_host_is_served() -> None:
    assert await post("127.0.0.1:8765") == 200


@pytest.mark.parametrize("host", ["evil.example", "evil.example:8765", "attacker.test:80"])
async def test_a_rebound_host_name_is_refused(host: str) -> None:
    assert await post(host) in (400, 403, 421)


async def test_a_page_from_another_origin_is_refused() -> None:
    assert await post("127.0.0.1:8765", origin="https://evil.example") in (400, 403, 421)
