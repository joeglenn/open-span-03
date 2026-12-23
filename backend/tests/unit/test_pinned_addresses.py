"""A host name with several addresses: a dead one must not use up the time of the next one."""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace

import httpcore
import pytest

from openspan03.adapters.notify.webhooks import HttpWebhookSender
from openspan03.adapters.sources.egress import EgressProxy
from openspan03.adapters.sources.pinned import PinnedBackend
from openspan03.adapters.sources.url_policy import Resolver, UrlPolicy
from tests.unit.test_egress import ok, raw, server

DEAD, ALIVE = "192.0.2.1", "127.0.0.1"


async def dead_first(host: str, port: int) -> list[str]:
    return [DEAD, ALIVE]


async def dead_only(host: str, port: int) -> list[str]:
    return [DEAD, "192.0.2.2"]


async def refused_last(host: str, port: int) -> list[str]:
    return [DEAD, "169.254.169.254"]


def resolving_policy(resolver: Resolver) -> UrlPolicy:
    return replace(UrlPolicy.for_webhooks(allow_loopback=True), resolver=resolver)


@pytest.fixture(autouse=True)
def silent_address(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Connections to the documentation addresses get no answer; loopback is real."""
    tried: list[str] = []
    connect, tcp = asyncio.open_connection, httpcore.AnyIOBackend.connect_tcp

    async def open_connection(host: str, port: int) -> object:
        tried.append(host)
        if host.startswith("192.0.2."):
            await asyncio.sleep(3600)
        return await connect(host, port)

    async def connect_tcp(
        self: httpcore.AnyIOBackend, host: str, port: int, timeout: float | None = None, **options: object
    ) -> object:
        tried.append(host)
        if host.startswith("192.0.2."):
            await asyncio.sleep(3600 if timeout is None else timeout)
            raise httpcore.ConnectTimeout("no answer")
        return await tcp(self, host, port, timeout=timeout, **options)  # type: ignore[arg-type]

    monkeypatch.setattr("openspan03.adapters.sources.egress.asyncio.open_connection", open_connection)
    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", connect_tcp)
    return tried


async def test_a_webhook_reaches_the_second_address(silent_address: list[str]) -> None:
    with server(ok) as srv:
        sender = HttpWebhookSender(resolving_policy(dead_first))
        result = await sender.send(f"http://two.example:{srv.port}/hook", b"{}", {}, timeout_s=1.0)
        await sender.aclose()
    assert result.ok, result.error
    assert silent_address == [DEAD, ALIVE]


async def test_ffmpegs_proxy_reaches_the_second_address_within_its_one_limit() -> None:
    with server(ok) as srv:
        proxy = EgressProxy(resolving_policy(dead_first), connect_timeout_s=1.0)
        await proxy.start()
        started = time.monotonic()
        try:
            reply = await raw(
                proxy, f"GET http://two.example:{srv.port}/ HTTP/1.1\r\nHost: two.example\r\n\r\n".encode()
            )
        finally:
            await proxy.aclose()
    assert reply.startswith(b"HTTP/1.1 200")
    assert time.monotonic() - started < 0.95  # the dead address had its share, not the whole limit


async def test_dead_addresses_share_one_connect_timeout(silent_address: list[str]) -> None:
    backend = PinnedBackend(resolving_policy(dead_only))
    started = time.monotonic()
    with pytest.raises(httpcore.ConnectTimeout):
        await backend.connect_tcp("two.example", 80, timeout=0.4)
    assert time.monotonic() - started < 0.75
    assert silent_address == [DEAD, "192.0.2.2"]


async def test_one_refused_address_still_refuses_the_name(silent_address: list[str]) -> None:
    with pytest.raises(httpcore.ConnectError, match="not allowed"):
        await PinnedBackend(resolving_policy(refused_last)).connect_tcp("two.example", 80, timeout=0.4)
    assert silent_address == []
