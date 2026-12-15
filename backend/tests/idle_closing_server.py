"""A real-socket stand-in for llama-server's connection handling, in front of the fake llama app.

What the real server does that an in-process transport cannot show (measured on the real
servers: every answer carries `Keep-Alive: timeout=5, max=100`, and a connection idle for
more than 5 s is closed):

- It closes a keep-alive connection that has been idle for `idle_close_s`. A client that sends
  its next request just as the close happens gets no answer at all: httpx raises
  `RemoteProtocolError: Server disconnected without sending a response`. A pool that checks the
  socket before reuse still loses this race whenever its own idle limit equals the server's
  (the health probe runs every 5 s). Here the close is applied when the request ARRIVES on a
  connection that has been idle too long, which is that race made deterministic: the request is
  read, the connection is closed, nothing is answered.
- `/health` is answered by the same process that runs the completion. `FakeLlama.busy_health_delay_s`
  makes it slow while a completion runs (the stand-in for a busy or shared GPU).

Real time, real sockets (`127.0.0.1`), so the httpx connection pool behaves as in production.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import httpx

from tests.contract.fake_llama import FakeLlama


@dataclass(slots=True)
class IdleClosingServer:
    llama: FakeLlama
    idle_close_s: float | None = None  # None: connections are never closed for idleness
    drop_all: bool = False  # every request is read and the connection closed without an answer
    stale_closed: int = 0  # requests that arrived on an expired connection and got no answer
    connections: int = 0
    requests: int = 0
    port: int = 0
    _server: asyncio.Server | None = None
    _tasks: set[asyncio.Task[None]] = field(default_factory=set)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
        for task in list(self._tasks):
            task.cancel()
        for task in list(self._tasks):
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        if self._server is not None:
            await self._server.wait_closed()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        self.connections += 1
        loop = asyncio.get_running_loop()
        last_served = loop.time()
        served = 0
        app = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.llama.app), base_url="http://app")
        try:
            while True:
                head = await reader.readuntil(b"\r\n\r\n")
                lines = head.decode("latin-1").split("\r\n")
                method, target, _ = lines[0].split(" ", 2)
                headers = {k.lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:] if ln)}
                body = await reader.readexactly(int(headers.get("content-length", "0")))
                expired = (
                    served > 0
                    and self.idle_close_s is not None
                    and loop.time() - last_served > self.idle_close_s
                )
                if self.drop_all or expired:
                    self.stale_closed += 1
                    return  # closed without a word
                self.requests += 1
                response = await app.request(
                    method, target, content=body, headers={k: v for k, v in headers.items() if k != "host"}
                )
                out = response.content
                writer.write(
                    b"HTTP/1.1 %d OK\r\n" % response.status_code
                    + b"Content-Type: "
                    + response.headers.get("content-type", "application/json").encode()
                    + b"\r\nKeep-Alive: timeout=5, max=100\r\nContent-Length: %d\r\n\r\n" % len(out)
                    + out
                )
                await writer.drain()
                last_served = loop.time()
                served += 1
        except asyncio.IncompleteReadError, ConnectionError:
            pass
        finally:
            await app.aclose()
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
            if task is not None:
                self._tasks.discard(task)


@contextlib.asynccontextmanager
async def running(llama: FakeLlama, *, idle_close_s: float | None = None) -> AsyncIterator[IdleClosingServer]:
    server = IdleClosingServer(llama=llama, idle_close_s=idle_close_s)
    await server.start()
    try:
        yield server
    finally:
        await server.stop()
