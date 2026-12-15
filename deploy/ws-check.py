#!/usr/bin/env python3
"""Open a WebSocket without credentials and print how the server ends it (deploy/smoke.sh).

    deploy/ws-check.py <base url> <path>

Prints `close <code>` when the server accepts and then closes the connection,
`http <status>` when it refuses the upgrade, or `eof` when the connection just ends.
Standard library only, so it runs on any host with Python 3.
"""

from __future__ import annotations

import base64
import os
import socket
import ssl
import struct
import sys
from urllib.parse import urlsplit

CLOSE = 0x8


def check(base: str, path: str) -> str:
    url = urlsplit(base)
    if url.hostname is None:
        raise SystemExit(f"ws-check: not a URL: {base}")
    port = url.port or (443 if url.scheme == "https" else 80)
    sock: socket.socket = socket.create_connection((url.hostname, port), timeout=10)
    if url.scheme == "https":
        sock = ssl.create_default_context().wrap_socket(sock, server_hostname=url.hostname)
    key = base64.b64encode(os.urandom(16)).decode()
    request = (
        f"GET {path} HTTP/1.1\r\nHost: {url.netloc}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
    )
    sock.sendall(request.encode())
    stream = sock.makefile("rb")
    status = stream.readline().split()
    if len(status) < 2:
        return "eof"
    while stream.readline() not in (b"\r\n", b""):
        pass  # response headers
    if status[1] != b"101":
        return f"http {status[1].decode()}"
    while True:  # server frames are not masked
        head = stream.read(2)
        if len(head) < 2:
            return "eof"
        opcode, length = head[0] & 0x0F, head[1] & 0x7F
        if length == 126:
            (length,) = struct.unpack("!H", stream.read(2))
        elif length == 127:
            (length,) = struct.unpack("!Q", stream.read(8))
        payload = stream.read(length)
        if opcode == CLOSE:
            return f"close {struct.unpack('!H', payload[:2])[0] if len(payload) >= 2 else 1005}"


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("usage: ws-check.py <base url> <path>")
    print(check(sys.argv[1].rstrip("/"), sys.argv[2]))
