"""An httpx client that connects only to addresses the URL policy has just approved.

`UrlPolicy.check` looks a name up and judges every address; a client that then looks the name up
again can be sent elsewhere by a DNS server that answers differently the second time (DNS
rebinding). Here the connection itself asks the policy, and connects to one of the addresses
the policy returned, never to the name. The request keeps the URL's host name, so `Host`, the
TLS server name (SNI) and the certificate check are the server's own.

Used by webhook delivery and the link sniff. ffmpeg's HTTP(S) goes through the egress proxy
(egress.py), which does the same for ffmpeg.
"""

from __future__ import annotations

import contextlib
import ssl
import time
from typing import Any

import httpcore
import httpx

from openspan03.adapters.sources.url_policy import UrlPolicy, UrlRejected

_COALESCE_MAX = 64 * 1024  # a request up to this size leaves in one write


class _OneWriteStream(httpcore.AsyncNetworkStream):
    """Sends a small request (head and body) in one write instead of one per part.

    httpcore writes the head and then the body separately. A receiver that answers from the head
    alone and closes (common for simple handlers that never read the body) can then close with the
    body still on its way or unread: its close becomes a reset, and the client, which has not read
    the answer yet, gets `Connection reset by peer` instead of the status. In one write the whole
    request is in the receiver's first read. Held bytes leave before any read, on close and on
    start_tls; a failed write is left for the read to find, as httpcore does for the body.
    """

    def __init__(self, inner: httpcore.AsyncNetworkStream) -> None:
        self._inner = inner
        self._held = bytearray()
        self._timeout: float | None = None

    async def _flush(self) -> None:
        if self._held:
            data, self._held = bytes(self._held), bytearray()
            await self._inner.write(data, self._timeout)

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self._timeout = timeout
        if len(self._held) + len(buffer) > _COALESCE_MAX:
            await self._flush()
            await self._inner.write(buffer, timeout)
        else:
            self._held += buffer

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        with contextlib.suppress(httpcore.WriteError):  # the answer may be waiting anyway
            await self._flush()
        return await self._inner.read(max_bytes, timeout)

    async def aclose(self) -> None:
        # Held bytes still leave on close (a receiver may answer from them), but whatever the
        # flush raises (a write timeout, a cancellation), the inner stream is closed.
        try:
            with contextlib.suppress(httpcore.WriteError):
                await self._flush()
        finally:
            await self._inner.aclose()

    async def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.AsyncNetworkStream:
        await self._flush()
        return _OneWriteStream(await self._inner.start_tls(ssl_context, server_hostname, timeout))

    def get_extra_info(self, info: str) -> Any:  # noqa: ANN401  # httpcore's own signature
        return self._inner.get_extra_info(info)


class PinnedBackend(httpcore.AsyncNetworkBackend):
    """Connects to an address the URL policy has just checked, never to the name again.

    The policy resolves the host and applies its address block; the connection goes to one of
    exactly those addresses. The request itself still carries the URL's host name, so `Host`
    and the TLS server name (SNI and certificate check) are the receiver's own. A name that
    answers differently the second time (DNS rebinding) is therefore never connected to a
    refused address.
    """

    def __init__(self, policy: UrlPolicy) -> None:
        self._policy = policy
        self._inner = httpcore.AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,  # noqa: ANN401  # httpcore's own type alias is private
    ) -> httpcore.AsyncNetworkStream:
        try:
            addresses = await self._policy.check_host(host, port)
        except UrlRejected as exc:
            raise httpcore.ConnectError(f"URL not allowed: {exc}") from exc
        failure: Exception | None = None
        started = time.monotonic()
        for i, address in enumerate(addresses):
            # An equal share of the time left, so a dead address leaves some for the next one.
            share = (
                None
                if timeout is None
                else max(0.0, started + timeout - time.monotonic()) / (len(addresses) - i)
            )
            try:
                stream = await self._inner.connect_tcp(
                    address, port, timeout=share, local_address=local_address, socket_options=socket_options
                )
                return _OneWriteStream(stream)
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                failure = exc
        raise failure or httpcore.ConnectError(f"no address for {host}")

    async def connect_unix_socket(self, *args: object, **kwargs: object) -> httpcore.AsyncNetworkStream:
        raise httpcore.ConnectError("unix sockets are not allowed")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def pinned_client(
    policy: UrlPolicy,
    ssl_context: ssl.SSLContext | None = None,
    *,
    verify: bool = True,
    **client_options: Any,  # noqa: ANN401  # httpx.AsyncClient's own options (timeout, headers)
) -> httpx.AsyncClient:
    """An httpx client whose connections obey `policy` at connect time (see PinnedBackend)."""
    transport = httpx.AsyncHTTPTransport()
    transport._pool = httpcore.AsyncConnectionPool(  # httpx has no hook for a backend
        ssl_context=ssl_context or httpx.create_ssl_context(verify=verify),
        max_connections=20,
        max_keepalive_connections=5,
        keepalive_expiry=5.0,
        network_backend=PinnedBackend(policy),
    )
    return httpx.AsyncClient(transport=transport, follow_redirects=False, trust_env=False, **client_options)
