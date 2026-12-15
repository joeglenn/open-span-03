"""A TCP forwarder to the test database for tests that need to cut or freeze it."""

from __future__ import annotations

import asyncio


class Proxy:
    """A TCP forwarder to the test database that can be cut: `cut()` drops every open
    connection and refuses new ones, which is what a stopped database container looks like."""

    def __init__(self, host: str, port: int) -> None:
        self._target = (host, port)
        self._server: asyncio.Server | None = None
        self._links: list[asyncio.StreamWriter] = []
        self.frozen = asyncio.Event()  # set: bytes stop flowing, connections stay open
        self.port = 0

    async def start(self, port: int = 0) -> None:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", port)
        self.port = self._server.sockets[0].getsockname()[1]

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        upstream_reader, upstream_writer = await asyncio.open_connection(*self._target)
        self._links += [writer, upstream_writer]

        async def pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
            try:
                while data := await src.read(65536):
                    while self.frozen.is_set():
                        await asyncio.sleep(0.05)
                    dst.write(data)
                    await dst.drain()
            except OSError:
                pass
            finally:
                dst.close()

        await asyncio.gather(pipe(reader, upstream_writer), pipe(upstream_reader, writer))

    async def cut(self) -> None:
        if self._server is not None:
            self._server.close()
            self._server = None
        for link in self._links:
            link.transport.abort()
        self._links.clear()
        await asyncio.sleep(0.1)
