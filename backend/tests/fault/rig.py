# ruff: noqa: PLR0911
"""The fault rig: TCP/HTTP fault proxies, a webhook receiver and a control API.

    python -m tests.fault.rig        # inside the fault-test stack (deploy/fault-test)

One process, one event loop. Each `FaultProxy` listens on a port and forwards to an
upstream (the fake inference node, the RTSP server); the fault is chosen on command and
removed on command:

| mode      | what the client sees                                                        |
|-----------|-----------------------------------------------------------------------------|
| `pass`    | the upstream, unchanged                                                     |
| `refuse`  | connection refused; open connections are reset (the host is down)           |
| `hang`    | the connection opens, nothing ever comes back (a frozen server)            |
| `slow`    | every answer is held back `ms` milliseconds                                 |
| `http500` | every request is answered with `500` and a JSON error                       |
| `cut`     | the first half of each answer arrives, then the connection is reset        |
| `badauth` | the client's `Authorization` header is replaced by a wrong one (the password changed) |

A mode change resets the connections that are open, so the new mode applies at once
(what a restarted or frozen server does to its clients). `Receiver` is a webhook target
that records every attempt and can answer slowly, with a status code, or not at all.
The control API (`GET /state`, `POST /proxy/<name>`, `POST /receiver`,
`GET /receiver/deliveries`, `GET /receiver/archive`, `POST /receiver/reset`) is plain JSON over HTTP.
A reset moves the recorded attempts to the archive (with the time of the reset) instead of
forgetting them: a test that judges alerts it did not see arrive can then tell \"never sent\"
from \"sent, then cleared from the list\".
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import time
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

CHUNK = 65536
AUTH_LINE = re.compile(rb"(?im)^Authorization:[^\r\n]*")
WRONG_AUTH = b"Authorization: Basic Zm9vOmJhcg=="  # foo:bar
ERROR_BODY = b'{"error":{"code":500,"message":"injected fault"}}'


class Mode(StrEnum):
    PASS = "pass"
    REFUSE = "refuse"
    HANG = "hang"
    SLOW = "slow"
    HTTP500 = "http500"
    CUT = "cut"
    BADAUTH = "badauth"


def _abort(writer: asyncio.StreamWriter) -> None:
    transport = writer.transport
    if not transport.is_closing():
        transport.abort()


async def read_request(reader: asyncio.StreamReader) -> tuple[str, str, dict[str, str], bytes] | None:
    """One HTTP/1.1 request (headers and a Content-Length body); None on a closed socket."""
    try:
        head = await reader.readuntil(b"\r\n\r\n")
    except asyncio.IncompleteReadError, ConnectionError, asyncio.LimitOverrunError:
        return None
    lines = head.decode("latin-1").split("\r\n")
    parts = lines[0].split(" ")
    if len(parts) < 2:
        return None
    headers = {}
    for line in lines[1:]:
        if ":" in line:
            key, _, value = line.partition(":")
            headers[key.strip().lower()] = value.strip()
    try:
        body = await reader.readexactly(int(headers.get("content-length", "0")))
    except asyncio.IncompleteReadError, ConnectionError, ValueError:
        return None
    return parts[0], parts[1], headers, body


async def write_response(
    writer: asyncio.StreamWriter, status: int, body: bytes, *, ctype: str = "application/json"
) -> None:
    reason = {200: "OK", 404: "Not Found", 429: "Too Many Requests", 500: "Internal Server Error"}.get(
        status, "Status"
    )
    writer.write(
        f"HTTP/1.1 {status} {reason}\r\nContent-Type: {ctype}\r\nContent-Length: {len(body)}\r\n"
        "Connection: keep-alive\r\n\r\n".encode()
        + body
    )
    await writer.drain()


@dataclass(slots=True)
class FaultProxy:
    name: str
    listen_port: int
    target_host: str
    target_port: int
    host: str = "0.0.0.0"  # noqa: S104 - inside the test network
    mode: Mode = Mode.PASS
    delay_ms: int = 0
    connections: int = 0  # accepted so far
    _server: asyncio.Server | None = field(default=None, repr=False)
    _open: set[asyncio.StreamWriter] = field(default_factory=set, repr=False)

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, self.host, self.listen_port)
        if self.listen_port == 0:
            self.listen_port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        self._stop_listening()
        self._reset_open()

    def _stop_listening(self) -> None:
        if self._server is not None:
            self._server.close()
            self._server = None

    def _reset_open(self) -> None:
        for writer in list(self._open):
            _abort(writer)
        self._open.clear()

    async def set_mode(self, mode: Mode | str, delay_ms: int = 0) -> None:
        mode = Mode(mode)
        self.mode, self.delay_ms = mode, delay_ms
        self._reset_open()
        if mode is Mode.REFUSE:
            self._stop_listening()
        elif self._server is None:
            await self.start()

    # --- connections -------------------------------------------------------------------------

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        self._open.add(writer)
        try:
            match self.mode:
                case Mode.HANG:
                    while await reader.read(CHUNK):
                        pass  # read and swallow, never answer
                case Mode.HTTP500:
                    while (request := await read_request(reader)) is not None:
                        del request
                        await write_response(writer, 500, ERROR_BODY)
                case _:
                    await self._forward(reader, writer)
        except ConnectionError, OSError, asyncio.CancelledError:
            pass
        finally:
            self._open.discard(writer)
            _abort(writer)

    async def _forward(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            up_reader, up_writer = await asyncio.open_connection(self.target_host, self.target_port)
        except OSError:
            return
        self._open.add(up_writer)
        try:
            await asyncio.gather(self._pipe(reader, up_writer, False), self._pipe(up_reader, writer, True))
        finally:
            self._open.discard(up_writer)
            _abort(up_writer)

    async def _pipe(self, src: asyncio.StreamReader, dst: asyncio.StreamWriter, answer: bool) -> None:
        mode, delay = self.mode, self.delay_ms
        with contextlib.suppress(ConnectionError, OSError):
            while data := await src.read(CHUNK):
                if not answer and mode is Mode.BADAUTH:
                    data = AUTH_LINE.sub(WRONG_AUTH, data)
                if answer and mode is Mode.SLOW:
                    await asyncio.sleep(delay / 1000)
                if answer and mode is Mode.CUT:
                    dst.write(data[: max(1, len(data) // 2)])
                    await dst.drain()
                    _abort(dst)
                    return
                dst.write(data)
                await dst.drain()
        _abort(dst)


# --- webhook receiver -----------------------------------------------------------------------------


@dataclass(slots=True)
class Receiver:
    """A webhook target. `mode`: ok, slow (answer after `ms`), status (answer `status`), hang."""

    port: int
    mode: str = "ok"
    ms: int = 0
    status: int = 500
    attempts: list[dict[str, Any]] = field(default_factory=list)
    archive: list[dict[str, Any]] = field(default_factory=list)  # attempts removed by a reset
    seq: int = 0
    _server: asyncio.Server | None = field(default=None, repr=False)

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "0.0.0.0", self.port)  # noqa: S104

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while (request := await read_request(reader)) is not None:
                _, path, headers, body = request
                mode, ms, code = self.mode, self.ms, self.status
                try:
                    alert_id = json.loads(body).get("alert_id")
                except ValueError, AttributeError:
                    alert_id = None
                self.seq += 1
                self.attempts.append(
                    {
                        "seq": self.seq,
                        "alert_id": alert_id,
                        "t": time.time(),
                        "mono": time.monotonic(),
                        "path": path,
                        "delivery": headers.get("x-openspan03-delivery"),
                        "event": headers.get("x-openspan03-event"),
                        "mode": mode,
                        "bytes": len(body),
                    }
                )
                if mode == "hang":
                    await asyncio.sleep(3600)
                if mode == "slow":
                    await asyncio.sleep(ms / 1000)
                await write_response(writer, code if mode == "status" else 200, b'{"ok":true}')
        except ConnectionError, OSError, asyncio.CancelledError:
            pass
        finally:
            _abort(writer)


# --- control API ----------------------------------------------------------------------------------


class Rig:
    def __init__(self, proxies: list[FaultProxy], receiver: Receiver, control_port: int) -> None:
        self.proxies = {p.name: p for p in proxies}
        self.receiver = receiver
        self.control_port = control_port

    async def start(self) -> None:
        for proxy in self.proxies.values():
            await proxy.start()
        await self.receiver.start()
        server = await asyncio.start_server(self._control, "0.0.0.0", self.control_port)  # noqa: S104
        async with server:
            await server.serve_forever()

    def state(self) -> dict[str, Any]:
        return {
            "proxies": {
                n: {"mode": p.mode.value, "ms": p.delay_ms, "connections": p.connections}
                for n, p in self.proxies.items()
            },
            "receiver": {
                "mode": self.receiver.mode,
                "ms": self.receiver.ms,
                "attempts": len(self.receiver.attempts),
            },
        }

    async def handle(self, method: str, path: str, body: dict[str, Any]) -> tuple[int, Any]:
        parts = [p for p in path.split("?", maxsplit=1)[0].split("/") if p]
        if method == "GET" and parts == ["state"]:
            return 200, self.state()
        if method == "POST" and len(parts) == 2 and parts[0] == "proxy" and parts[1] in self.proxies:
            await self.proxies[parts[1]].set_mode(body.get("mode", "pass"), int(body.get("ms", 0)))
            return 200, self.state()
        if method == "POST" and parts == ["receiver"]:
            self.receiver.mode = str(body.get("mode", "ok"))
            self.receiver.ms = int(body.get("ms", 0))
            self.receiver.status = int(body.get("status", 500))
            return 200, self.state()
        if method == "GET" and parts == ["receiver", "deliveries"]:
            return 200, self.receiver.attempts
        if method == "GET" and parts == ["receiver", "archive"]:
            return 200, self.receiver.archive
        if method == "POST" and parts == ["receiver", "reset"]:
            cleared = time.time()
            self.receiver.archive.extend({**a, "cleared_at": cleared} for a in self.receiver.attempts)
            self.receiver.attempts.clear()
            return 200, self.state()
        if method == "POST" and parts == ["reset"]:
            for proxy in self.proxies.values():
                await proxy.set_mode(Mode.PASS)
            self.receiver.mode = "ok"
            return 200, self.state()
        return 404, {"error": f"no route {method} {path}"}

    async def _control(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while (request := await read_request(reader)) is not None:
                method, path, _, raw = request
                try:
                    status, payload = await self.handle(method, path, json.loads(raw) if raw else {})
                except (ValueError, KeyError) as exc:
                    status, payload = 400, {"error": str(exc)}
                await write_response(writer, status, json.dumps(payload).encode())
        except ConnectionError, OSError:
            pass
        finally:
            _abort(writer)


def default_rig() -> Rig:
    env = os.environ.get
    node = env("RIG_NODE_HOST", "node")
    rtsp = env("RIG_RTSP_HOST", "rtsp")
    proxies = [
        FaultProxy("fast", 8101, node, 9001),
        FaultProxy("deep", 8102, node, 9001),
        FaultProxy("embed", 8104, node, 9001),
        FaultProxy("perception", 8105, node, 9002),
        FaultProxy("camera", 8554, rtsp, 8554),
    ]
    return Rig(proxies, Receiver(9200), 9100)


if __name__ == "__main__":
    asyncio.run(default_rig().start())
