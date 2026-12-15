"""A connection the server closed while it sat idle is not a dead server (real sockets).

The real install flapped: notes lost with `RemoteProtocolError`, deep and fast "down" for a
second or two with no server restart. llama-server closes a keep-alive connection after 5 s of
idleness and the app's health probe runs every 5 s, so a probe (or a request) regularly meets a
connection that is just being closed. See `tests/idle_closing_server.py`.
"""

from __future__ import annotations

import asyncio

import pytest

from openspan03.adapters.inference.endpoints import (
    EndpointClient,
    EndpointRegistry,
    ProviderConfig,
    build_endpoint,
)
from openspan03.clock import SystemClock
from openspan03.errors import InferenceUnavailable
from openspan03.metrics import BreakerState, EndpointState
from tests.contract.fake_llama import KEY, FakeLlama
from tests.idle_closing_server import running

IDLE = 0.05  # the stand-in's idle limit; the tests wait longer than this between calls
DECISION = {"model": "m", "messages": [], "max_tokens": 1, "logprobs": True}


def client(url: str) -> EndpointClient:
    return EndpointClient("deep", url, key=KEY, clock=SystemClock())


async def test_a_request_on_a_connection_the_server_closed_is_retried_on_a_new_one() -> None:
    llama = FakeLlama()
    async with running(llama, idle_close_s=IDLE) as server:
        c = client(server.url)
        await c.post_json("/v1/embeddings", {"input": ["a"]})
        await asyncio.sleep(IDLE * 3)
        body = await c.post_json("/v1/embeddings", {"input": ["b"]})  # main: InferenceUnavailable
        assert body["data"]
        assert server.stale_closed == 1
        assert server.connections == 2  # the retry opened a new connection
        await c.aclose()


async def test_a_get_on_a_closed_connection_is_retried_too() -> None:
    llama = FakeLlama()
    async with running(llama, idle_close_s=IDLE) as server:
        c = client(server.url)
        await c.get_json("/props")
        await asyncio.sleep(IDLE * 3)
        assert (await c.get_json("/props"))["total_slots"] == 1
        await c.aclose()


async def test_a_retry_is_made_once_not_in_a_loop() -> None:
    """A server that answers nothing at all is down: the second try fails too and says so."""
    llama = FakeLlama()
    async with running(llama) as server:
        c = client(server.url)
        server.drop_all = True
        with pytest.raises(InferenceUnavailable, match="cannot reach the endpoint"):
            await c.post_json("/v1/embeddings", {"input": ["x"]})
        assert server.stale_closed == 2  # the request and its one repeat
        await c.aclose()


async def test_a_post_the_caller_did_not_mark_idempotent_is_not_repeated() -> None:
    llama = FakeLlama()
    async with running(llama, idle_close_s=IDLE) as server:
        c = client(server.url)
        await c.post_json("/v1/embeddings", {"input": ["a"]})
        await asyncio.sleep(IDLE * 3)
        with pytest.raises(InferenceUnavailable):
            await c.post_json("/v1/embeddings", {"input": ["b"]}, retry=False)
        await c.aclose()


async def test_the_probe_of_a_closed_connection_does_not_mark_the_server_down() -> None:
    """The health probe is the call that meets the closing connection every time: it said
    `down`, tripped the breaker, and every stream waited for the 'dead' server."""
    llama = FakeLlama()
    async with running(llama, idle_close_s=IDLE) as server:
        endpoint = build_endpoint("fast", ProviderConfig(server.url, KEY), clock=SystemClock())
        registry = EndpointRegistry([endpoint], clock=SystemClock())
        assert await registry.probe("fast") is EndpointState.READY
        for _ in range(4):
            await asyncio.sleep(IDLE * 3)
            assert await registry.probe("fast") is EndpointState.READY
            assert endpoint.breaker.state is BreakerState.CLOSED
        assert server.stale_closed >= 4
        await registry.aclose()


async def test_many_closed_connections_in_a_row_never_open_the_breaker() -> None:
    llama = FakeLlama()
    async with running(llama, idle_close_s=IDLE) as server:
        endpoint = build_endpoint("deep", ProviderConfig(server.url, KEY), clock=SystemClock())
        for _ in range(7):  # the breaker opens at five failures in a row
            await asyncio.sleep(IDLE * 3)
            await endpoint.client.post_json("/v1/embeddings", {"input": ["x"]})
        assert endpoint.breaker.state is BreakerState.CLOSED
        await endpoint.client.aclose()


async def test_a_pooled_connection_is_dropped_before_the_servers_own_limit() -> None:
    """llama-server advertises `Keep-Alive: timeout=5`: the pool must give up on an idle
    connection sooner, or the race above is the normal case at a 5 s probe interval."""
    c = client("http://127.0.0.1:1")
    pool = c._http._transport._pool  # type: ignore[attr-defined]
    assert pool._keepalive_expiry is not None
    assert pool._keepalive_expiry < 5.0
    await c.aclose()


# --- a busy server is not a down server ---------------------------------------------------------


async def test_a_slow_probe_while_the_server_is_answering_requests_leaves_it_ready() -> None:
    """The health check shares the process (and the GPU) with the completions. A probe that
    times out while real requests are being answered says 'busy', not 'warming' or 'down'."""
    llama = FakeLlama()
    async with running(llama) as server:
        endpoint = build_endpoint("deep", ProviderConfig(server.url, KEY), clock=SystemClock())
        registry = EndpointRegistry([endpoint], clock=SystemClock(), probe_timeout_s=0.2)
        assert await registry.probe("deep") is EndpointState.READY
        await endpoint.client.post_json("/v1/embeddings", {"input": ["a"]})  # answered just now
        llama.delay_s = 0.8
        llama.busy_health_delay_s = 0.6
        work = asyncio.create_task(endpoint.client.post_json("/v1/embeddings", {"input": ["b"]}))
        await asyncio.sleep(0.1)
        state = await registry.probe("deep")  # /health takes 0.6 s: over the probe's 0.2 s
        assert state is EndpointState.READY
        assert endpoint.breaker.state is BreakerState.CLOSED
        assert endpoint.detail is not None
        assert "busy" in endpoint.detail
        await work
        await registry.aclose()


async def test_a_slow_probe_of_a_server_that_answered_nothing_lately_is_still_warming() -> None:
    llama = FakeLlama()
    llama.health_delay_s = 0.6
    async with running(llama) as server:
        endpoint = build_endpoint("deep", ProviderConfig(server.url, KEY), clock=SystemClock())
        registry = EndpointRegistry([endpoint], clock=SystemClock(), probe_timeout_s=0.2)
        assert await registry.probe("deep") is EndpointState.WARMING
        await registry.aclose()


async def test_a_refused_probe_just_after_an_answer_does_not_trip_the_breaker() -> None:
    """A real request was answered a moment ago: one failed health check is no verdict."""
    llama = FakeLlama()
    async with running(llama) as server:
        endpoint = build_endpoint("deep", ProviderConfig(server.url, KEY), clock=SystemClock())
        registry = EndpointRegistry([endpoint], clock=SystemClock(), probe_timeout_s=0.2)
        assert await registry.probe("deep") is EndpointState.READY
        await endpoint.client.post_json("/v1/embeddings", {"input": ["a"]})
        llama.health_status = 500  # a failing health check while completions still work
        assert await registry.probe("deep") is EndpointState.READY
        assert endpoint.breaker.state is BreakerState.CLOSED
        await registry.aclose()


async def test_a_server_that_answers_nothing_is_down_after_the_window() -> None:
    llama = FakeLlama()
    async with running(llama) as server:
        endpoint = build_endpoint("deep", ProviderConfig(server.url, KEY), clock=SystemClock())
        registry = EndpointRegistry([endpoint], clock=SystemClock(), probe_timeout_s=0.2)
        llama.health_status = 500
        assert await registry.probe("deep") is EndpointState.DOWN  # no recent answer: a real verdict
        assert endpoint.breaker.state is BreakerState.OPEN
        await registry.aclose()
