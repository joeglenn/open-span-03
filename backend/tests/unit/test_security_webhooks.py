"""Second security review: webhook delivery against a hostile receiver or resolver.

The sender must connect to the address the URL policy approved (not look the name up again),
must not follow redirects, must not read more than a small cap of the answer, and must give
up after its deadline even when the receiver sends one byte at a time.
"""

from __future__ import annotations

import asyncio
import socket
import ssl
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from openspan03.adapters.notify.webhooks import HttpWebhookSender
from openspan03.adapters.sources.url_policy import UrlPolicy


@contextmanager
def tcp_server(handler: Callable[[socket.socket, bytes], None]) -> Iterator[tuple[int, list[bytes]]]:
    """A one-thread loopback server: handler(conn, request head) answers each connection."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(16)
    heads: list[bytes] = []
    stop = threading.Event()

    def run() -> None:
        sock.settimeout(0.1)
        while not stop.is_set():
            try:
                conn, _ = sock.accept()
            except TimeoutError, OSError:
                continue
            conn.settimeout(3)
            try:
                head = b""
                while b"\r\n\r\n" not in head:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    head += chunk
                heads.append(head)
                handler(conn, head)
            except OSError:
                pass
            finally:
                conn.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        yield sock.getsockname()[1], heads
    finally:
        stop.set()
        thread.join(2)
        sock.close()


def ok(conn: socket.socket, _: bytes) -> None:
    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nhi")


def fixed_resolver(*answers: list[str]) -> tuple[Callable[[str, int], object], list[str]]:
    """A resolver that gives its answers one lookup after the other (the last one repeats)."""
    seen: list[str] = []

    async def resolver(host: str, port: int) -> list[str]:
        seen.append(host)
        return list(answers[min(len(seen), len(answers)) - 1])

    return resolver, seen


def loopback_policy(resolver: object) -> UrlPolicy:
    return replace(UrlPolicy.for_webhooks(allow_loopback=True), resolver=resolver)  # type: ignore[arg-type]


async def test_the_request_goes_to_the_address_the_policy_approved() -> None:
    """A name the system resolver does not know (it would give NXDOMAIN, or a different answer
    on a rebinding server) is reached through the address the policy checked, and the receiver
    still sees its own name in `Host`."""
    resolver, seen = fixed_resolver(["127.0.0.1"])
    with tcp_server(ok) as (port, heads):
        sender = HttpWebhookSender(loopback_policy(resolver))
        try:
            result = await sender.send(f"http://hook.invalid:{port}/in", b"{}", {}, timeout_s=3)
        finally:
            await sender.aclose()
    assert result.ok, result
    assert f"Host: hook.invalid:{port}".lower() in heads[0].decode().lower()
    assert seen  # the policy's resolver was the one used


async def test_a_name_that_answers_differently_the_second_time_is_not_connected() -> None:
    """DNS rebinding: the check sees a good address, the connection's own lookup a refused one."""
    resolver, seen = fixed_resolver(["127.0.0.1"], ["169.254.169.254"])
    with tcp_server(ok) as (port, heads):
        sender = HttpWebhookSender(loopback_policy(resolver))
        try:
            result = await sender.send(f"http://rebind.invalid:{port}/in", b"{}", {}, timeout_s=3)
        finally:
            await sender.aclose()
    assert not result.ok
    assert "not allowed" in (result.error or "")
    assert not heads  # nothing reached the receiver
    assert len(seen) >= 2


async def test_a_redirect_is_not_followed() -> None:
    with tcp_server(ok) as (target_port, target_heads):

        def redirect(conn: socket.socket, _: bytes) -> None:
            location = f"http://127.0.0.1:{target_port}/x"
            conn.sendall(f"HTTP/1.1 302 Found\r\nLocation: {location}\r\nContent-Length: 0\r\n\r\n".encode())

        with tcp_server(redirect) as (port, _):
            sender = HttpWebhookSender(UrlPolicy.for_webhooks(allow_loopback=True))
            try:
                result = await sender.send(f"http://127.0.0.1:{port}/in", b"{}", {}, timeout_s=3)
            finally:
                await sender.aclose()
    assert result.status == 302
    assert result.permanent
    assert not target_heads


async def test_an_endless_answer_is_cut_off_at_the_cap() -> None:
    sent = 0

    def endless(conn: socket.socket, head: bytes) -> None:
        nonlocal sent
        conn.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n")
        block = b"x" * 65536
        for _ in range(2000):
            conn.sendall(block)
            sent += len(block)

    with tcp_server(endless) as (port, _):
        sender = HttpWebhookSender(UrlPolicy.for_webhooks(allow_loopback=True))
        try:
            started = time.monotonic()
            result = await sender.send(f"http://127.0.0.1:{port}/in", b"{}", {}, timeout_s=5)
        finally:
            await sender.aclose()
    assert result.ok
    assert time.monotonic() - started < 3
    assert sent < 16 * 1024 * 1024  # it stopped reading; the sender did not drain 128 MiB


async def test_a_receiver_that_sends_one_byte_at_a_time_cannot_hold_the_delivery() -> None:
    """httpx's timeout is per read, so a drip of bytes inside it never expires. The delivery has
    a deadline of its own."""

    def drip(conn: socket.socket, head: bytes) -> None:
        conn.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n")
        for _ in range(40):
            time.sleep(0.4)
            conn.sendall(b"x")

    with tcp_server(drip) as (port, _):
        sender = HttpWebhookSender(UrlPolicy.for_webhooks(allow_loopback=True))
        try:
            started = time.monotonic()
            result = await asyncio.wait_for(
                sender.send(f"http://127.0.0.1:{port}/in", b"{}", {}, timeout_s=1.5), 10
            )
        finally:
            await sender.aclose()
    took = time.monotonic() - started
    assert not result.ok
    assert took < 3.5, took
    assert "timed out" in (result.error or "")


@pytest.mark.parametrize("scheme", ["file", "ftp", "gopher", "ws"])
async def test_only_http_schemes_are_sent(scheme: str) -> None:
    sender = HttpWebhookSender(UrlPolicy.for_webhooks())
    try:
        result = await sender.send(f"{scheme}://example.com/x", b"{}", {}, timeout_s=1)
    finally:
        await sender.aclose()
    assert not result.ok
    assert result.permanent


async def test_a_small_request_leaves_in_one_piece() -> None:
    """Head and body go out in one write: a receiver that answers from its first read and closes
    must not be able to close with the body unread, which resets the connection and loses the
    status it just sent (seen as `ReadError` on a loaded machine; the delivery was then retried
    although the receiver had taken it)."""
    resolver, _ = fixed_resolver(["127.0.0.1"])
    with tcp_server(ok) as (port, heads):
        sender = HttpWebhookSender(loopback_policy(resolver))
        try:
            result = await sender.send(f"http://hook.invalid:{port}/in", b'{"a":1}', {}, timeout_s=3)
        finally:
            await sender.aclose()
    assert result.ok, result
    assert heads[0].endswith(b"\r\n\r\n" + b'{"a":1}'), heads[0]


async def test_tls_checks_the_certificate_against_the_name_not_the_address(tmp_path: Path) -> None:
    """The connection goes to the checked address; SNI and the certificate check use the URL's name."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "hook.invalid")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("hook.invalid")]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_file, key_file = tmp_path / "c.pem", tmp_path / "k.pem"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(cert_file, key_file)
    names: list[str | None] = []
    server_ctx.sni_callback = lambda _s, server_name, _c: names.append(server_name)
    raw = socket.socket()
    raw.bind(("127.0.0.1", 0))
    raw.listen(4)
    port = raw.getsockname()[1]

    def serve() -> None:
        raw.settimeout(5)
        try:
            conn, _ = raw.accept()
            with server_ctx.wrap_socket(conn, server_side=True) as tls:
                tls.recv(4096)
                tls.sendall(b"HTTP/1.1 204 No Content\r\nConnection: close\r\n\r\n")
        except OSError:
            pass

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    client_ctx = ssl.create_default_context(cafile=str(cert_file))
    resolver, _ = fixed_resolver(["127.0.0.1"])
    sender = HttpWebhookSender(loopback_policy(resolver), ssl_context=client_ctx)
    try:
        result = await sender.send(f"https://hook.invalid:{port}/in", b"{}", {}, timeout_s=5)
    finally:
        await sender.aclose()
        thread.join(5)
        raw.close()
    assert result.ok, result
    assert names == ["hook.invalid"]
