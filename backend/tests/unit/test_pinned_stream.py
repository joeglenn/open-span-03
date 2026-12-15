"""The pinned client's one-write stream closes its inner stream however the flush ends."""

from __future__ import annotations

import asyncio
import ssl
from typing import Any

import httpcore
import pytest

from openspan03.adapters.sources.pinned import _OneWriteStream


class _Inner(httpcore.AsyncNetworkStream):
    def __init__(self, write_error: BaseException | None = None) -> None:
        self.write_error = write_error
        self.closed = False
        self.written: list[bytes] = []

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return b""

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        if self.write_error is not None:
            raise self.write_error
        self.written.append(buffer)

    async def aclose(self) -> None:
        self.closed = True

    async def start_tls(
        self, ssl_context: ssl.SSLContext, server_hostname: str | None = None, timeout: float | None = None
    ) -> httpcore.AsyncNetworkStream:
        return self

    def get_extra_info(self, info: str) -> Any:
        return None


async def test_close_sends_the_held_request_then_closes() -> None:
    inner = _Inner()
    stream = _OneWriteStream(inner)
    await stream.write(b"GET / HTTP/1.1\r\n\r\n")
    await stream.aclose()
    assert inner.written == [b"GET / HTTP/1.1\r\n\r\n"]
    assert inner.closed


@pytest.mark.parametrize(
    "error",
    [httpcore.WriteError("reset"), httpcore.WriteTimeout("slow"), asyncio.CancelledError()],
    ids=["write-error", "write-timeout", "cancelled"],
)
async def test_the_inner_stream_is_closed_when_the_flush_raises(error: BaseException) -> None:
    inner = _Inner(write_error=error)
    stream = _OneWriteStream(inner)
    await stream.write(b"held request")  # held, not yet written
    if isinstance(error, httpcore.WriteError):
        await stream.aclose()  # a plain write error is swallowed
    else:
        with pytest.raises(type(error)):
            await stream.aclose()
    assert inner.closed
