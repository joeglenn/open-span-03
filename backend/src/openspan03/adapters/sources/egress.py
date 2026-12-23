"""Egress proxy: the URL policy for every connection ffmpeg opens over HTTP(S).

The camera source checks the pasted address before it starts ffmpeg, but ffmpeg then
follows redirects, reads HLS playlists whose segments and keys sit on other hosts, and
resolves names itself. A hostile server could answer with a redirect or a playlist entry
that leads to an address the policy refuses (the app's own port, the cloud metadata
service), or answer the name lookup differently the second time (DNS rebinding).

ffmpeg's `http_proxy` option sends every HTTP request, redirect target and playlist
entry through this small proxy, on 127.0.0.1 inside the API container. For each
connection it

1. takes the destination from the request (`CONNECT host:port` for HTTPS, an absolute
   URI for plain HTTP),
2. resolves the name once and applies the URL policy to every address (the same
   `UrlPolicy` object as the save-time check),
3. connects to one of the addresses it just checked (never to the name again), and
4. copies bytes. For HTTPS the TLS session stays between ffmpeg and the camera, so the
   certificate checks (and `tls_verify`) are ffmpeg's own.

A destination the URL policy refuses gets `451` (not `502`, which stays for a connection that
failed) and a log line with the host and the reason. ffmpeg prints the same generic text for
every 4xx status that is not 400, 401, 403 or 404 and never the refused address, so the
camera source learns what was refused another way: it reads the proxy's refusal log
(`mark` / `since`) for the time its attempt ran. A failed attempt that ended in that generic
4xx text while the proxy refused something shows as the reason `blocked` with the refused
host, not `unreachable`. Counts and the last refusal are in `GET /system/status` (`egress`).
Plain HTTP requests are forwarded in origin form on a connection
pinned to the checked address; a request for any other host on that connection, or one
with a body, is refused. RTSP does not go through this proxy (ffmpeg's RTSP client has no
proxy option); its policy check stays the one before each connection.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections import deque
from dataclasses import dataclass
from typing import Final
from urllib.parse import urlsplit

from openspan03.adapters.sources.url_policy import UrlPolicy, UrlRejected

log = logging.getLogger("openspan03.sources.egress")

MAX_HEAD_BYTES: Final = 16 * 1024  # request line and headers of one request
MAX_CONNECTIONS: Final = 64
MAX_REFUSALS_KEPT: Final = 64  # policy refusals kept for the sources to read
CHUNK: Final = 64 * 1024
_HOP_BY_HOP: Final = (b"proxy-connection", b"proxy-authorization")


class _Refused(Exception):
    """The request is not allowed; `reason` goes to the log, the client gets 502."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(slots=True)
class EgressStats:
    connections: int = 0
    refused: int = 0  # every refusal: policy, malformed request, failed connect
    refused_by_policy: int = 0  # the URL policy said no (answered 451)
    last_refusal: str = ""
    last_refused_host: str = ""  # the host (no path, no query) of the last policy refusal

    def as_dict(self) -> dict[str, int | str]:
        return {
            "connections": self.connections,
            "refused": self.refused,
            "refused_by_policy": self.refused_by_policy,
            "last_refusal": self.last_refusal,
            "last_refused_host": self.last_refused_host,
        }


class _HeadReader:
    """Reads request heads (up to the blank line) from a client, keeping what follows."""

    def __init__(self, reader: asyncio.StreamReader) -> None:
        self._reader = reader
        self._buf = bytearray()

    async def head(self) -> bytes | None:
        """The next head including its blank line; None at a clean end of the connection."""
        while True:
            end = self._buf.find(b"\r\n\r\n")
            if end >= 0:
                head = bytes(self._buf[: end + 4])
                del self._buf[: end + 4]
                return head
            if len(self._buf) > MAX_HEAD_BYTES:
                raise _Refused("request head too large")
            chunk = await self._reader.read(CHUNK)
            if not chunk:
                if self._buf:
                    raise _Refused("connection closed inside a request")
                return None
            self._buf += chunk

    def leftover(self) -> bytes:
        data = bytes(self._buf)
        self._buf.clear()
        return data


def _split_authority(authority: str, default_port: int) -> tuple[str, int]:
    """`host`, `host:port`, `[v6]` or `[v6]:port` -> (host, port)."""
    try:
        parts = urlsplit(f"//{authority}")
        host, port = parts.hostname, parts.port
    except ValueError:
        raise _Refused("invalid destination") from None
    if not host or "@" in authority or "/" in authority:
        raise _Refused("invalid destination")
    return host, port or default_port


class EgressProxy:
    """A local forward proxy that applies a `UrlPolicy` to every destination."""

    def __init__(
        self,
        policy: UrlPolicy,
        *,
        name: str = "egress",
        host: str = "127.0.0.1",
        connect_timeout_s: float = 10.0,
        max_connections: int = MAX_CONNECTIONS,
    ) -> None:
        self.policy = policy
        self.name = name
        self.stats = EgressStats()
        self._host = host
        self._connect_timeout_s = connect_timeout_s
        self._slots = asyncio.Semaphore(max_connections)
        self._server: asyncio.Server | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._refusal_seq = 0
        self._refusals: deque[tuple[int, str]] = deque(maxlen=MAX_REFUSALS_KEPT)  # (n, "host: reason")

    @property
    def url(self) -> str:
        """`http://127.0.0.1:<port>`: the value for ffmpeg's `http_proxy` option."""
        if self._server is None or not self._server.sockets:
            raise RuntimeError("the egress proxy is not running")
        return f"http://{self._host}:{self._server.sockets[0].getsockname()[1]}"

    def mark(self) -> int:
        """A point in the refusal log: pass it to `since` when the attempt that began now ends."""
        return self._refusal_seq

    def since(self, mark: int) -> str | None:
        """The newest policy refusal (host and reason) after `mark`, or None."""
        for n, text in reversed(self._refusals):
            if n > mark:
                return text
        return None

    @property
    def running(self) -> bool:
        return self._server is not None

    async def start(self) -> None:
        if self._server is None:
            self._server = await asyncio.start_server(self._client, self._host, 0)

    async def aclose(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.close()
        for task in list(self._tasks):
            task.cancel()
        for task in list(self._tasks):
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        if server is not None:
            await server.wait_closed()

    # --- one client connection ------------------------------------------------------------

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        try:
            async with self._slots:
                await self._serve(reader, writer)
        except asyncio.CancelledError:
            raise
        except Exception:  # a broken connection must never reach the loop's handler
            log.debug("egress %s: connection ended with an error", self.name, exc_info=True)
        finally:
            with contextlib.suppress(Exception):
                writer.close()
            if task is not None:
                self._tasks.discard(task)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        heads = _HeadReader(reader)
        host: str | None = None
        try:
            first = await asyncio.wait_for(heads.head(), self._connect_timeout_s)
            if first is None:
                return
            method, target = _request_line(first)
            if method == b"CONNECT":
                host, port = _split_authority(target.decode("latin-1"), 443)
                up_reader, up_writer = await self._open(host, port)
                writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
                await writer.drain()
                if leftover := heads.leftover():  # TLS bytes sent before our answer: pass them on
                    up_writer.write(leftover)
                await _splice(reader, writer, up_reader, up_writer)
                return
            parts = urlsplit(target.decode("latin-1"))
            if parts.scheme != "http":
                raise _Refused("only absolute http:// requests and CONNECT are proxied")
            host, port = _split_authority(parts.netloc, 80)
            up_reader, up_writer = await self._open(host, port)
        except _Refused as exc:
            await self._refuse(writer, exc.reason)
            return
        except UrlRejected as exc:
            await self._refuse(writer, str(exc), policy=True, host=host)
            return
        except TimeoutError:
            await self._refuse(writer, "no complete request head in time")
            return
        await self._relay_http(heads, first, (host, port), writer, up_reader, up_writer)

    async def _open(self, host: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """Check `host` once and connect to one of the addresses that passed. They share the connect
        timeout: it is as long as ffmpeg's own, so a dead address must leave time for the next one."""
        addresses = await self.policy.check_host(host, port)
        self.stats.connections += 1
        last: Exception | None = None
        end = time.monotonic() + self._connect_timeout_s
        for i, address in enumerate(addresses):
            share = max(0.0, end - time.monotonic()) / (len(addresses) - i)
            try:
                return await asyncio.wait_for(asyncio.open_connection(address.split("%", 1)[0], port), share)
            except (OSError, TimeoutError) as exc:
                last = exc
        raise _Refused(f"cannot connect to {host}:{port}: {type(last).__name__}")

    async def _refuse(
        self,
        writer: asyncio.StreamWriter,
        reason: str,
        *,
        policy: bool = False,
        host: str | None = None,
    ) -> None:
        self.stats.refused += 1
        self.stats.last_refusal = reason
        if policy:
            self.stats.refused_by_policy += 1
            self.stats.last_refused_host = host or ""
            self._refusal_seq += 1
            self._refusals.append(
                (self._refusal_seq, f"{host}: {reason}" if host and host not in reason else reason)
            )
        log.warning("egress %s refused a connection: %s", self.name, reason)
        body = b"refused by the Open-Span-03 URL policy\n" if policy else b"cannot connect\n"
        status = b"451 Unavailable For Legal Reasons" if policy else b"502 Bad Gateway"
        head = (
            b"HTTP/1.1 " + status + b"\r\nContent-Type: text/plain\r\nConnection: close\r\n"
            b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n"
        )
        with contextlib.suppress(Exception):
            writer.write(head + body)
            await writer.drain()

    # --- plain HTTP: origin-form requests on a pinned connection -------------------------------

    async def _relay_http(  # noqa: PLR0917  # one call site: the client and origin ends of one connection
        self,
        heads: _HeadReader,
        first: bytes,
        origin: tuple[str, int],
        client: asyncio.StreamWriter,
        up_reader: asyncio.StreamReader,
        up_writer: asyncio.StreamWriter,
    ) -> None:
        async def requests() -> None:
            head: bytes | None = first
            try:
                while head is not None:
                    up_writer.write(_origin_form(head, origin))
                    await up_writer.drain()
                    head = await heads.head()
            except _Refused as exc:
                self.stats.refused += 1
                self.stats.last_refusal = exc.reason
                log.warning("egress %s refused a request: %s", self.name, exc.reason)
            finally:
                with contextlib.suppress(Exception):
                    if up_writer.can_write_eof():
                        up_writer.write_eof()

        async def responses() -> None:
            while data := await up_reader.read(CHUNK):
                client.write(data)
                await client.drain()

        tasks = [asyncio.create_task(requests()), asyncio.create_task(responses())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if tasks[1].done():  # the origin finished: ffmpeg gets what is left and the end
                with contextlib.suppress(Exception):
                    await client.drain()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            with contextlib.suppress(Exception):
                up_writer.close()


def _request_line(head: bytes) -> tuple[bytes, bytes]:
    line = head.split(b"\r\n", 1)[0].split(b" ")
    if len(line) != 3 or not line[2].startswith(b"HTTP/1."):
        raise _Refused("not an HTTP/1.x request")
    return line[0].upper(), line[1]


def _origin_form(head: bytes, origin: tuple[str, int]) -> bytes:
    """The request head with an absolute URI turned into the path, checked to be the same
    destination as the connection and to carry no body."""
    method, target = _request_line(head)
    parts = urlsplit(target.decode("latin-1"))
    if parts.scheme != "http" or _split_authority(parts.netloc, 80) != origin:
        raise _Refused("a request for another destination on a pinned connection")
    if method not in (b"GET", b"HEAD", b"OPTIONS"):
        raise _Refused(f"{method.decode('latin-1')} requests are not proxied")
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    lines = head.split(b"\r\n")
    kept = [lines[0].split(b" ")[0] + b" " + path.encode("latin-1") + b" " + lines[0].split(b" ")[2]]
    for line in lines[1:]:
        name = line.split(b":", 1)[0].strip().lower()
        if name in (b"content-length", b"transfer-encoding") and line.split(b":", 1)[1].strip() not in (
            b"",
            b"0",
        ):
            raise _Refused("a request with a body")
        if name in _HOP_BY_HOP:
            continue
        kept.append(line)
    return b"\r\n".join(kept)


async def _splice(
    a_reader: asyncio.StreamReader,
    a_writer: asyncio.StreamWriter,
    b_reader: asyncio.StreamReader,
    b_writer: asyncio.StreamWriter,
) -> None:
    """Copy both ways until either side ends; then close both."""

    async def pump(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
        while data := await src.read(CHUNK):
            dst.write(data)
            await dst.drain()

    tasks = [asyncio.create_task(pump(a_reader, b_writer)), asyncio.create_task(pump(b_reader, a_writer))]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        with contextlib.suppress(Exception):
            b_writer.close()
