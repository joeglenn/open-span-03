import inspect
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import pytest
from mcp.client.session import ClientSession
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import CallToolResult

from openspan03_mcp.client import ApiClient
from openspan03_mcp.config import Config, Secret
from openspan03_mcp.server import build_server
from tests.unit.fake_api import TOKEN, FakeApi


@dataclass
class Rig:
    fake: FakeApi
    session: ClientSession
    config: Config

    async def call(self, name: str, /, **arguments: Any) -> CallToolResult:
        return await self.session.call_tool(name, {k: v for k, v in arguments.items() if v is not None})

    async def ok(self, name: str, /, **arguments: Any) -> dict[str, Any]:
        result = await self.call(name, **arguments)
        assert not result.isError, result.content
        assert result.structuredContent is not None
        return dict(result.structuredContent)

    async def fail(self, name: str, /, **arguments: Any) -> str:
        result = await self.call(name, **arguments)
        assert result.isError, result.content
        return "".join(getattr(c, "text", "") for c in result.content)


@asynccontextmanager
async def rig_for(
    fake: FakeApi, *, read_only: bool = False, ws_base_url: str | None = None, max_wait_s: float = 300.0
) -> AsyncIterator[Rig]:
    config = Config(
        base_url="http://api.test", token=Secret(TOKEN), read_only=read_only, max_wait_s=max_wait_s
    )
    api = ApiClient(config, transport=fake.transport(), ws_base_url=ws_base_url)
    server = build_server(config, api)
    async with create_connected_server_and_client_session(server._mcp_server) as session:
        yield Rig(fake, session, config)
    await api.aclose()


@pytest.fixture
def fake() -> FakeApi:
    return FakeApi()


def with_rig(fn: Callable[[Rig], Awaitable[None]]) -> Callable[[FakeApi], Awaitable[None]]:
    """Run a test with a `Rig` on the default fake: the MCP session must be opened and closed in the
    test's own task (anyio cancel scopes), so it cannot be a fixture."""

    async def wrapper(fake: FakeApi) -> None:
        async with rig_for(fake) as r:
            await fn(r)

    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    wrapper.__signature__ = inspect.Signature(  # type: ignore[attr-defined]
        [inspect.Parameter("fake", inspect.Parameter.POSITIONAL_OR_KEYWORD)]
    )
    return wrapper
