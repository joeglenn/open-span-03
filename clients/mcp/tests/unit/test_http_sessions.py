"""One server process serves many MCP sessions: a client that leaves must not take the API client
the others share with it. It is closed when the process ends, on both transports."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from openspan03_mcp import cli
from openspan03_mcp.client import ApiClient
from openspan03_mcp.config import Config, Secret
from openspan03_mcp.server import build_server
from tests.unit.fake_api import TOKEN, FakeApi


@asynccontextmanager
async def http_server(fake: FakeApi) -> AsyncIterator[tuple[str, ApiClient]]:
    config = Config(base_url="http://api.test", token=Secret(TOKEN), transport="http")
    api = ApiClient(config, transport=fake.transport())
    app = cli.http_app(build_server(config, api), api)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error"))
    task = asyncio.create_task(server.serve())
    async with asyncio.timeout(10):
        while not server.started:
            await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}/mcp", api
    finally:
        server.should_exit = True
        await task


@asynccontextmanager
async def session(url: str) -> AsyncIterator[ClientSession]:
    async with streamablehttp_client(url) as (read, write, _), ClientSession(read, write) as s:
        await s.initialize()
        yield s


async def works(s: ClientSession) -> None:
    result = await s.call_tool("list_streams", {})
    assert not result.isError, result.content


async def test_a_second_session_works_after_the_first_one_left(fake: FakeApi) -> None:
    async with http_server(fake) as (url, _):
        async with session(url) as first:
            await works(first)
        async with session(url) as second:
            await works(second)


async def test_a_session_goes_on_when_an_overlapping_one_leaves(fake: FakeApi) -> None:
    async with http_server(fake) as (url, _), session(url) as first:
        async with session(url) as second:
            await works(second)
            await works(first)
        await works(first)


async def test_the_api_client_is_closed_when_the_http_server_ends(fake: FakeApi) -> None:
    async with http_server(fake) as (url, api):
        async with session(url) as s:
            await works(s)
        assert not api._http.is_closed
    assert api._http.is_closed


async def test_the_api_client_is_closed_when_stdio_ends(fake: FakeApi) -> None:
    config = Config(base_url="http://api.test", token=Secret(TOKEN))
    api = ApiClient(config, transport=fake.transport())
    server = build_server(config, api)
    seen: list[bool] = []

    async def until_stdin_ends() -> None:
        seen.append(api._http.is_closed)

    server.run_stdio_async = until_stdin_ends  # type: ignore[method-assign]
    await cli.run_stdio(server, api)
    assert seen == [False]
    assert api._http.is_closed
