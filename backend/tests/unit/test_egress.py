"""Security review (task 8.3): the egress proxy applies the URL policy to every connection ffmpeg
opens over HTTP(S): redirect targets, playlist entries and name lookups.

The first group runs the proxy against plain sockets; the second runs the real ffmpeg of the
dev image (the production build) against a server that redirects to the app's own loopback
port, with and without the proxy.
"""

from __future__ import annotations

import asyncio
import os
import re
import socket
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace

import pytest

from openspan03.adapters.sources.egress import EgressProxy
from openspan03.adapters.sources.network import NetworkOptions, NetworkSource, build_network_command
from openspan03.adapters.sources.url_policy import UrlPolicy
from tests.unit.test_network_source import (
    ALLOW_ALL,
    FakeFfmpeg,
    fake,  # noqa: F401  # fixture
    fast_options,
    take,
)

# --- a server that records what it receives ---------------------------------------------------


@dataclass
class Server:
    host: str
    port: int
    requests: list[bytes] = field(default_factory=list)
    connections: int = 0


@contextmanager
def server(reply: Callable[[bytes], bytes], host: str = "127.0.0.1") -> Iterator[Server]:
    """A one-thread TCP server: for each connection it reads one request head and sends reply(head)."""
    sock = socket.socket()
    sock.bind((host, 0))
    sock.listen(16)
    info = Server(host, sock.getsockname()[1])
    stop = threading.Event()

    def run() -> None:
        sock.settimeout(0.1)
        while not stop.is_set():
            try:
                conn, _ = sock.accept()
            except TimeoutError, OSError:
                continue
            info.connections += 1
            conn.settimeout(2)
            try:
                head = b""
                while b"\r\n\r\n" not in head:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    head += chunk
                info.requests.append(head)
                conn.sendall(reply(head))
            except OSError:
                pass
            finally:
                conn.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        yield info
    finally:
        stop.set()
        thread.join(2)
        sock.close()


def ok(_: bytes) -> bytes:
    return b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nhi"


def outside_address() -> str:
    """This container's own non-loopback address (a private range the camera policy allows)."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("192.0.2.1", 9))  # no packet is sent
        return str(probe.getsockname()[0])
    finally:
        probe.close()


async def raw(proxy: EgressProxy, request: bytes) -> bytes:
    host, port = proxy.url.removeprefix("http://").split(":")
    reader, writer = await asyncio.open_connection(host, int(port))
    writer.write(request)
    await writer.drain()
    data = await asyncio.wait_for(reader.read(65536), 5)
    writer.close()
    return data


# --- the proxy on its own -----------------------------------------------------------------------


async def test_a_plain_request_is_forwarded_in_origin_form() -> None:
    policy = UrlPolicy.for_streams(allow_loopback=True)
    proxy = EgressProxy(policy)
    await proxy.start()
    try:
        with server(ok) as srv:
            url = f"http://127.0.0.1:{srv.port}/live/a.mjpg?x=1"
            reply = await raw(
                proxy,
                (
                    f"GET {url} HTTP/1.1\r\nHost: 127.0.0.1:{srv.port}\r\n"
                    "Proxy-Connection: keep-alive\r\n\r\n"
                ).encode(),
            )
        assert reply.endswith(b"hi")
        assert srv.requests[0].startswith(b"GET /live/a.mjpg?x=1 HTTP/1.1\r\n")
        assert b"Proxy-Connection" not in srv.requests[0]
    finally:
        await proxy.aclose()


@pytest.mark.parametrize(
    "request_line",
    ["GET http://{addr}:{port}/ HTTP/1.1", "CONNECT {addr}:{port} HTTP/1.1"],
)
async def test_a_destination_the_policy_refuses_is_never_connected(request_line: str) -> None:
    proxy = EgressProxy(UrlPolicy.for_streams())  # loopback refused
    await proxy.start()
    try:
        with server(ok) as srv:
            line = request_line.format(addr="127.0.0.1", port=srv.port)
            reply = await raw(proxy, f"{line}\r\nHost: x\r\n\r\n".encode())
            await asyncio.sleep(0.2)
            assert reply.startswith(b"HTTP/1.1 451")
            assert srv.connections == 0
        assert proxy.stats.refused == 1
        assert "loopback" in proxy.stats.last_refusal
    finally:
        await proxy.aclose()


@pytest.mark.parametrize(
    "host", ["2852039166", "0xa9fea9fe", "[::ffff:169.254.169.254]", "metadata.google.internal"]
)
async def test_other_spellings_of_blocked_addresses_are_refused(host: str) -> None:
    proxy = EgressProxy(UrlPolicy.for_streams())
    await proxy.start()
    try:
        reply = await raw(proxy, f"CONNECT {host}:80 HTTP/1.1\r\n\r\n".encode())
        assert reply.startswith(b"HTTP/1.1 451")
    finally:
        await proxy.aclose()


async def test_the_name_is_resolved_once_and_the_checked_address_is_the_one_used() -> None:
    """DNS rebinding: the first lookup answers an allowed address, any later one a refused one.
    The proxy asks once and connects to what it checked, so the second answer never matters."""
    answers = [["127.0.0.1"], ["169.254.169.254"]]
    asked: list[str] = []

    async def resolver(host: str, port: int) -> list[str]:
        asked.append(host)
        return answers[min(len(asked) - 1, 1)]

    proxy = EgressProxy(replace(UrlPolicy.for_streams(allow_loopback=True), resolver=resolver))
    await proxy.start()
    try:
        with server(ok) as srv:
            reply = await raw(
                proxy, f"GET http://cam.example:{srv.port}/ HTTP/1.1\r\nHost: cam.example\r\n\r\n".encode()
            )
        assert reply.endswith(b"hi")
        assert asked == ["cam.example"]
        assert srv.connections == 1
    finally:
        await proxy.aclose()


async def test_a_name_that_resolves_to_a_refused_address_is_refused() -> None:
    async def resolver(host: str, port: int) -> list[str]:
        return ["93.184.216.34", "169.254.169.254"]  # one good address does not excuse a bad one

    proxy = EgressProxy(replace(UrlPolicy.for_streams(), resolver=resolver))
    await proxy.start()
    try:
        reply = await raw(proxy, b"CONNECT cam.example:443 HTTP/1.1\r\n\r\n")
        assert reply.startswith(b"HTTP/1.1 451")
    finally:
        await proxy.aclose()


async def test_a_second_request_for_another_host_on_a_pinned_connection_is_refused() -> None:
    proxy = EgressProxy(UrlPolicy.for_streams(allow_loopback=True))
    await proxy.start()
    try:
        with server(lambda _: b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n") as srv:
            host, port = proxy.url.removeprefix("http://").split(":")
            reader, writer = await asyncio.open_connection(host, int(port))
            writer.write(f"GET http://127.0.0.1:{srv.port}/a HTTP/1.1\r\nHost: x\r\n\r\n".encode())
            writer.write(b"GET http://127.0.0.2:80/b HTTP/1.1\r\nHost: y\r\n\r\n")
            await writer.drain()
            await asyncio.wait_for(reader.read(65536), 5)
            await asyncio.sleep(0.3)
            writer.close()
        assert proxy.stats.refused == 1
        assert len(srv.requests) == 1
    finally:
        await proxy.aclose()


async def test_a_request_with_a_body_is_refused() -> None:
    proxy = EgressProxy(UrlPolicy.for_streams(allow_loopback=True))
    await proxy.start()
    try:
        with server(ok) as srv:
            reply = await raw(
                proxy,
                f"POST http://127.0.0.1:{srv.port}/ HTTP/1.1\r\nContent-Length: 4\r\n\r\nabcd".encode(),
            )
        assert reply == b""  # the connection is closed without forwarding anything
        assert proxy.stats.refused == 1
    finally:
        await proxy.aclose()


async def test_a_connect_tunnel_carries_bytes_both_ways() -> None:
    proxy = EgressProxy(UrlPolicy.for_streams(allow_loopback=True))
    await proxy.start()
    try:
        with server(lambda head: b"pong:" + head[:4]) as srv:
            host, port = proxy.url.removeprefix("http://").split(":")
            reader, writer = await asyncio.open_connection(host, int(port))
            writer.write(f"CONNECT 127.0.0.1:{srv.port} HTTP/1.1\r\n\r\n".encode())
            await writer.drain()
            established = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
            assert established.startswith(b"HTTP/1.1 200")
            writer.write(b"ping\r\n\r\n")
            await writer.drain()
            assert (await asyncio.wait_for(reader.read(100), 5)).startswith(b"pong:ping")
            writer.close()
    finally:
        await proxy.aclose()


async def test_a_head_that_never_ends_is_cut_off() -> None:
    proxy = EgressProxy(UrlPolicy.for_streams(), connect_timeout_s=0.3)
    await proxy.start()
    try:
        assert (await raw(proxy, b"GET http://x/ HTTP/1.1\r\nX: " + b"a" * 20_000)).startswith(
            b"HTTP/1.1 502"
        )
        host, port = proxy.url.removeprefix("http://").split(":")
        reader, writer = await asyncio.open_connection(host, int(port))
        writer.write(b"GET http://x/ HTTP/1.1\r\n")  # a head that stops: the timeout ends it
        await writer.drain()
        assert (await asyncio.wait_for(reader.read(100), 5)).startswith(b"HTTP/1.1 502")
        writer.close()
    finally:
        await proxy.aclose()


# --- what the camera source hands ffmpeg --------------------------------------------------------


def test_the_proxy_reaches_ffmpeg_for_http_and_not_for_rtsp() -> None:
    web = build_network_command(
        "http://cam.example/live.mjpg", NetworkOptions(http_proxy="http://127.0.0.1:9")
    )
    assert web.graph is not None
    assert "http_proxy=http" in web.graph
    assert "httpproxy" in web.graph  # https is tunnelled by ffmpeg's httpproxy protocol
    rtsp = build_network_command("rtsp://cam.example/s", NetworkOptions(http_proxy="http://127.0.0.1:9"))
    assert rtsp.graph is not None
    assert "http_proxy" not in rtsp.graph
    assert "httpproxy" not in rtsp.graph
    plain = build_network_command("http://cam.example/live.mjpg", NetworkOptions())
    assert plain.graph is not None
    assert "http_proxy" not in plain.graph
    assert "httpproxy" not in plain.graph


@pytest.mark.parametrize("resolved", [False, True])
async def test_a_source_asks_for_the_proxy_that_matches_where_its_address_came_from(
    fake: FakeFfmpeg,  # noqa: F811  # the fixture imported above
    resolved: bool,
) -> None:
    """Pasted addresses use the camera proxy; an address a page lookup returned uses the stricter
    proxy that also refuses the LAN ranges."""
    asked: list[bool] = []

    def egress(is_resolved: bool) -> str:
        asked.append(is_resolved)
        return f"http://127.0.0.1:{9 if is_resolved else 8}"

    fake.set_plan({"frames": 2, "interval": 0.05})
    source = NetworkSource(
        "http://cam.example/live.mjpg", options=fast_options(fake), policy=ALLOW_ALL, egress=egress
    )
    source._resolved = resolved  # what _prepare sets after a page lookup
    assert await take(source, 1)
    await source.close()
    assert asked[0] is resolved
    graph = fake.runs()[0]["graph"].replace("\\", "")  # the graph's escaping is not what is tested
    port = re.search(r"http_proxy=http://127\.0\.0\.1:(\d)", graph)
    assert port is not None
    assert port.group(1) == ("9" if resolved else "8")


# --- real ffmpeg --------------------------------------------------------------------------------


def run_ffmpeg(url: str, proxy: str | None) -> str:
    cmd = build_network_command(url, NetworkOptions(http_proxy=proxy, io_timeout_s=3.0))
    assert cmd.graph is not None
    read_fd, write_fd = os.pipe()
    os.write(write_fd, cmd.graph.encode())
    os.close(write_fd)
    argv = [a.replace("{graph_fd}", str(read_fd)) for a in cmd.argv]
    try:
        done = subprocess.run(argv, pass_fds=(read_fd,), capture_output=True, timeout=30, check=False)  # noqa: S603
    finally:
        os.close(read_fd)
    return done.stderr.decode(errors="replace")


def redirect_to(location: str) -> Callable[[bytes], bytes]:
    def reply(_: bytes) -> bytes:
        head = f"HTTP/1.1 302 Found\r\nLocation: {location}\r\n"
        return (head + "Content-Length: 0\r\nConnection: close\r\n\r\n").encode()

    return reply


def playlist_with(segment: str) -> Callable[[bytes], bytes]:
    body = f"#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\n{segment}\n#EXT-X-ENDLIST\n".encode()

    def reply(_: bytes) -> bytes:
        head = b"HTTP/1.1 200 OK\r\nContent-Type: application/vnd.apple.mpegurl\r\nConnection: close\r\n"
        return head + f"Content-Length: {len(body)}\r\n\r\n".encode() + body

    return reply


@pytest.mark.parametrize("kind", ["redirect", "playlist"])
async def test_ffmpeg_cannot_be_sent_to_the_loopback_port_by_a_redirect_or_a_playlist(kind: str) -> None:
    """A camera URL on a private address passes the policy. Its server then answers a redirect or a
    playlist naming the app's own host (a loopback port): without the proxy ffmpeg connects to
    it, with the proxy it is refused. (The control run proves the test can see the connection.)"""
    outside = outside_address()
    with server(ok) as inner:  # stands for a service on the app's own loopback
        target = f"http://127.0.0.1:{inner.port}/secret"
        make = redirect_to if kind == "redirect" else playlist_with
        with server(make(target), host=outside) as camera:
            entry = f"http://{outside}:{camera.port}/live.m3u8"

            await asyncio.to_thread(run_ffmpeg, entry, None)  # control: no proxy
            assert inner.connections >= 1, "the control run did not reach the inner port"
            inner.connections = 0
            inner.requests.clear()

            proxy = EgressProxy(UrlPolicy.for_streams())
            await proxy.start()
            try:
                stderr = await asyncio.to_thread(run_ffmpeg, entry, proxy.url)
            finally:
                await proxy.aclose()
            time.sleep(0.2)
            assert inner.connections == 0, stderr
            assert proxy.stats.refused >= 1


# --- review 2, finding 7: a refusal must not look like "camera unreachable" -----------------------


async def watch_a_camera(url: str, proxy: EgressProxy, seconds: float = 4.0) -> list[object]:
    """Run the real camera source on `url` through `proxy` and return the statuses it reported."""
    from openspan03.adapters.sources.network import NetworkSource  # noqa: PLC0415

    statuses: list[object] = []
    source = NetworkSource(
        url,
        options=NetworkOptions(
            io_timeout_s=3.0, backoff_base_s=0.2, backoff_max_s=0.5, connect_timeout_s=10.0
        ),
        policy=UrlPolicy.for_streams(),
        egress=lambda resolved: proxy.url,
        refusals=lambda resolved: proxy,
        on_status=statuses.append,
    )

    async def drain() -> None:
        async for _ in source.frames():
            pass

    task = asyncio.create_task(drain())
    await asyncio.sleep(seconds)
    await source.close()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    return statuses


@pytest.mark.parametrize("scheme", ["http", "https"])
async def test_a_redirect_to_a_refused_address_is_blocked_not_unreachable(scheme: str) -> None:
    """The camera is reachable; its server redirects to the app's own loopback port, which the
    policy refuses. The status must say `blocked` (with the refused host), not `unreachable`."""
    outside = outside_address()
    with server(ok) as inner:
        with server(
            redirect_to(f"{scheme}://127.0.0.1:{inner.port}/secret?token=abc"), host=outside
        ) as camera:
            proxy = EgressProxy(UrlPolicy.for_streams())
            await proxy.start()
            try:
                statuses = await watch_a_camera(f"http://{outside}:{camera.port}/live.m3u8", proxy)
            finally:
                await proxy.aclose()
        assert inner.connections == 0
    degraded = [s for s in statuses if getattr(s, "state", None) == "degraded"]
    assert degraded, statuses
    first = degraded[0]
    assert first.reason == "blocked", first  # type: ignore[attr-defined]
    assert "127.0.0.1" in first.detail  # type: ignore[attr-defined]
    assert "secret" not in first.detail  # type: ignore[attr-defined]
    assert "token" not in first.detail  # type: ignore[attr-defined]
    assert proxy.stats.refused >= 1


async def test_refusal_counts_and_the_last_refused_host_are_kept_apart_from_failed_connects() -> None:
    proxy = EgressProxy(UrlPolicy.for_streams())
    await proxy.start()
    try:
        assert (await raw(proxy, b"CONNECT 127.0.0.1:9 HTTP/1.1\r\n\r\n")).startswith(b"HTTP/1.1 451")
        assert (await raw(proxy, b"GET http://x/ HTTP/1.1\r\n\r\n" + b"x")).startswith(
            b"HTTP/1.1"
        )  # a failed lookup or connect
        stats = proxy.stats.as_dict()
        assert isinstance(stats["refused_by_policy"], int)
        assert isinstance(stats["refused"], int)
        assert stats["refused_by_policy"] >= 1
        assert stats["last_refused_host"] in ("127.0.0.1", "x")
        assert stats["refused"] >= stats["refused_by_policy"]
        mark = proxy.mark()
        assert proxy.since(mark) is None
        assert (await raw(proxy, b"CONNECT 169.254.169.254:443 HTTP/1.1\r\n\r\n")).startswith(b"HTTP/1.1 451")
        found = proxy.since(mark)
        assert found is not None
        assert "169.254.169.254" in found
        assert proxy.since(proxy.mark()) is None  # a later attempt starts clean
    finally:
        await proxy.aclose()


def test_a_genuine_camera_4xx_is_still_unreachable_and_the_proxy_alone_decides_blocked() -> None:
    from openspan03.adapters.sources.network import classify  # noqa: PLC0415

    generic = "Error : Server returned 4XX Client Error, but not one of 40{0,1,3,4}"
    assert classify(generic, code=1, had_frames=False) == "unreachable"  # a camera answering 410
    assert classify(generic, code=1, had_frames=False, refused=True) == "blocked"
    # a refusal alone does not turn another failure into `blocked`
    assert classify("Connection refused", code=1, had_frames=False, refused=True) == "unreachable"
    assert (
        classify(
            "Error : Server returned 403 Forbidden (access denied)", code=1, had_frames=False, refused=True
        )
        == "auth_failed"
    )
