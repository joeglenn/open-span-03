"""The fault proxy of the fault-injection suite (tests/fault/rig.py): every mode works and
the fault is removed on command. Fast (the gate runs it); the suite itself is `./x fault-test`."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator

import httpx
import pytest

from tests.fault.rig import FaultProxy, Mode, Receiver, Rig, read_request, write_response

SEEN_AUTH: list[str | None] = []


async def upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while (request := await read_request(reader)) is not None:
        SEEN_AUTH.append(request[2].get("authorization"))
        await write_response(writer, 200, b'{"answer":"' + b"x" * 4000 + b'"}')
    writer.close()


@pytest.fixture
async def proxy() -> AsyncIterator[FaultProxy]:
    server = await asyncio.start_server(upstream, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    p = FaultProxy("t", 0, "127.0.0.1", port, host="127.0.0.1")
    await p.start()
    yield p
    await p.stop()
    server.close()


def client(proxy: FaultProxy, timeout: float = 2.0) -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=f"http://127.0.0.1:{proxy.listen_port}", timeout=timeout)


async def test_pass_through(proxy: FaultProxy) -> None:
    async with client(proxy) as c:
        r = await c.post("/x", content=b"hello")
    assert r.status_code == 200
    assert len(r.content) > 4000


async def test_refuse_then_recover(proxy: FaultProxy) -> None:
    await proxy.set_mode(Mode.REFUSE)
    async with client(proxy) as c:
        with pytest.raises(httpx.ConnectError):
            await c.get("/x")
    await proxy.set_mode(Mode.PASS)
    async with client(proxy) as c:
        assert (await c.get("/x")).status_code == 200


async def test_refuse_resets_an_open_connection(proxy: FaultProxy) -> None:
    async with client(proxy) as c:
        assert (await c.get("/x")).status_code == 200  # keep-alive connection is pooled
        await proxy.set_mode(Mode.REFUSE)
        with pytest.raises(httpx.TransportError):
            await c.get("/x")


async def test_hang_never_answers_then_recovers(proxy: FaultProxy) -> None:
    await proxy.set_mode(Mode.HANG)
    async with client(proxy, timeout=0.4) as c:
        with pytest.raises(httpx.ReadTimeout):
            await c.get("/x")
    await proxy.set_mode(Mode.PASS)
    async with client(proxy) as c:
        assert (await c.get("/x")).status_code == 200


async def test_slow_delays_each_answer(proxy: FaultProxy) -> None:
    await proxy.set_mode(Mode.SLOW, 300)
    async with client(proxy) as c:
        t0 = time.monotonic()
        r = await c.get("/x")
        took = time.monotonic() - t0
    assert r.status_code == 200
    assert took >= 0.3


async def test_http500(proxy: FaultProxy) -> None:
    await proxy.set_mode(Mode.HTTP500)
    async with client(proxy) as c:
        first, second = await c.post("/x", content=b"a" * 100_000), await c.get("/x")
    assert (first.status_code, second.status_code) == (500, 500)  # also on a kept-alive connection
    assert first.json()["error"]["code"] == 500


async def test_cut_mid_response(proxy: FaultProxy) -> None:
    await proxy.set_mode(Mode.CUT)
    async with client(proxy) as c:
        with pytest.raises(httpx.RemoteProtocolError):
            await c.get("/x")


async def test_badauth_replaces_the_credentials(proxy: FaultProxy) -> None:
    auth = {"Authorization": "Basic dmlld2VyOnZpZXctc2VjcmV0"}
    for mode in (Mode.PASS, Mode.BADAUTH, Mode.PASS):
        await proxy.set_mode(mode)
        async with client(proxy) as c:  # a new connection each time: the proxy may close the old one
            await c.get("/x", headers=auth)
    assert SEEN_AUTH[-3:] == [
        "Basic dmlld2VyOnZpZXctc2VjcmV0",
        "Basic Zm9vOmJhcg==",
        "Basic dmlld2VyOnZpZXctc2VjcmV0",
    ]


async def test_receiver_records_and_answers_per_mode() -> None:
    receiver = Receiver(0)
    server = await asyncio.start_server(receiver._handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    rig = Rig([], receiver, 0)
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=2) as c:
        assert (
            await c.post("/hook", headers={"X-OpenSpan03-Delivery": "d1"}, content=b"{}")
        ).status_code == 200
        await rig.handle("POST", "/receiver", {"mode": "status", "status": 503})
        assert (
            await c.post("/hook", headers={"X-OpenSpan03-Delivery": "d1"}, content=b"{}")
        ).status_code == 503
    status, attempts = await rig.handle("GET", "/receiver/deliveries", {})
    assert status == 200
    assert [a["delivery"] for a in attempts] == ["d1", "d1"]
    server.close()


async def test_control_api_sets_and_resets_a_proxy(proxy: FaultProxy) -> None:
    rig = Rig([proxy], Receiver(0), 0)
    _, state = await rig.handle("POST", "/proxy/t", {"mode": "slow", "ms": 50})
    assert state["proxies"]["t"] == {"mode": "slow", "ms": 50, "connections": 0}
    _, state = await rig.handle("POST", "/reset", {})
    assert state["proxies"]["t"]["mode"] == "pass"
    status, _ = await rig.handle("POST", "/proxy/nope", {})
    assert status == 404
