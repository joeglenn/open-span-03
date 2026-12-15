"""Second security review: the network paths that do not go through ffmpeg's HTTP proxy.

* RTSP: ffmpeg follows an RTSP redirect to another host by itself.
* yt-dlp: its own requests go through the egress proxy.
* The link sniff connects to the address the policy checked.
"""

from __future__ import annotations

import asyncio
import socket
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace

import pytest

from openspan03.adapters.links import ytdlp
from openspan03.adapters.links.sniff import sniff
from openspan03.adapters.sources import network
from openspan03.adapters.sources.egress import EgressProxy
from openspan03.adapters.sources.url_policy import UrlPolicy, UrlRejected
from tests.unit.test_egress import ok as ok_reply
from tests.unit.test_egress import outside_address, run_ffmpeg, server
from tests.unit.test_security_webhooks import fixed_resolver, loopback_policy, tcp_server
from tests.unit.test_security_webhooks import ok as ok_handler


@contextmanager
def rtsp_server(reply: Callable[[bytes], bytes], host: str) -> Iterator[tuple[int, list[bytes]]]:
    """Answers each RTSP request with reply(request)."""
    sock = socket.socket()
    sock.bind((host, 0))
    sock.listen(8)
    seen: list[bytes] = []
    stop = threading.Event()

    def run() -> None:
        sock.settimeout(0.1)
        while not stop.is_set():
            try:
                conn, _ = sock.accept()
            except TimeoutError, OSError:
                continue
            conn.settimeout(2)
            try:
                while True:
                    request = conn.recv(4096)
                    if not request:
                        break
                    seen.append(request)
                    conn.sendall(reply(request))
            except OSError:
                pass
            finally:
                conn.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        yield sock.getsockname()[1], seen
    finally:
        stop.set()
        thread.join(2)
        sock.close()


def rtsp_redirect(location: str) -> Callable[[bytes], bytes]:
    """OPTIONS is answered normally; DESCRIBE gets a 302 to `location` (a hostile camera)."""

    def reply(request: bytes) -> bytes:
        lines = request.split(b"\r\n")
        cseq = next((ln.split(b":")[1].strip() for ln in lines if ln.lower().startswith(b"cseq")), b"1")
        head = b"RTSP/1.0 200 OK\r\nPublic: OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN\r\n"
        if lines[0].startswith(b"DESCRIBE"):
            head = b"RTSP/1.0 302 Moved Temporarily\r\nLocation: " + location.encode() + b"\r\n"
        return head.replace(b"\r\n", b"\r\nCSeq: " + cseq + b"\r\n", 1) + b"\r\n"

    return reply


async def redirect_run(monkeypatch: pytest.MonkeyPatch, whitelist: str) -> tuple[int, str]:
    """A hostile camera on a private address redirects DESCRIBE to the app's own loopback port;
    returns (connections the inner port got, ffmpeg's stderr)."""
    monkeypatch.setattr("openspan03.adapters.sources.network.RTSP_PROTOCOLS", whitelist)
    outside = outside_address()
    with server(ok_reply) as inner:
        location = f"rtsp://127.0.0.1:{inner.port}/secret"
        with rtsp_server(rtsp_redirect(location), outside) as (port, _):
            stderr = await asyncio.to_thread(run_ffmpeg, f"rtsp://{outside}:{port}/cam", None)
            time.sleep(0.2)
            return inner.connections, stderr


async def test_ffmpeg_does_not_follow_an_rtsp_redirect_under_the_protocol_whitelist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RTSP does not go through the egress proxy, and ffmpeg follows a 302 by itself. What stops
    it is the protocol whitelist of the camera command (`tcp,tls`): the redirect needs `rtsp`."""
    connections, stderr = await redirect_run(monkeypatch, network.RTSP_PROTOCOLS)
    assert connections == 0, stderr
    assert "not on whitelist" in stderr


async def test_control_without_rtsp_off_the_whitelist_the_redirect_is_followed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The proof that the test above can see a redirect and that the whitelist is the only
    thing in the way: allow `rtsp` and ffmpeg connects to the address in `Location`."""
    connections, stderr = await redirect_run(monkeypatch, "tcp,tls,rtsp")
    assert connections >= 1, stderr


# --- yt-dlp ---------------------------------------------------------------------------------


def test_the_resolver_hands_yt_dlp_the_egress_proxy() -> None:
    plain = ytdlp.build_argv("https://site.example/x", ytdlp.YtdlpOptions())
    assert "--proxy" not in plain
    argv = ytdlp.build_argv("https://site.example/x", ytdlp.YtdlpOptions(), "http://127.0.0.1:9")
    assert argv[argv.index("--proxy") + 1] == "http://127.0.0.1:9"
    assert argv.index("--proxy") < argv.index("--")  # an option, never read from the link


@pytest.mark.skipif(not ytdlp.available(), reason="yt-dlp is not installed (the webcams extra)")
async def test_every_request_of_the_real_yt_dlp_goes_to_the_proxy_which_refuses_a_blocked_address() -> None:
    """The real yt-dlp child looks up a YouTube link. The proxy's resolver says the site is the
    cloud metadata address: with the egress proxy as `--proxy` it sees the child's CONNECT and
    refuses it, and the child never reaches that address."""
    resolver_, seen = fixed_resolver(["169.254.169.254"])
    proxy = EgressProxy(replace(UrlPolicy.for_streams(), resolver=resolver_))  # type: ignore[arg-type]
    await proxy.start()
    try:
        resolver = ytdlp.YtdlpResolver(ytdlp.YtdlpOptions(timeout_s=30, socket_timeout_s=5))
        resolver.proxy = lambda: proxy.url
        with pytest.raises(Exception) as caught:  # noqa: PT011  # LinkProblem: the lookup fails
            await resolver.resolve("https://www.youtube.com/watch?v=aqz-KE-bpKQ")
        resolver.close()
        assert proxy.stats.refused >= 1, caught.value
        assert "youtube" in " ".join(seen)
    finally:
        await proxy.aclose()


# --- the link sniff ---------------------------------------------------------------------------


async def test_the_sniff_connects_to_the_address_the_policy_approved() -> None:
    resolver, _ = fixed_resolver(["127.0.0.1"])
    with tcp_server(ok_handler) as (port, heads):
        result = await sniff(f"http://cam.invalid:{port}/live", loopback_policy(resolver), timeout_s=3)
    assert result.status == 200
    assert f"host: cam.invalid:{port}" in heads[0].decode().lower()


async def test_the_sniff_refuses_a_name_that_answers_differently_the_second_time() -> None:
    resolver, _ = fixed_resolver(["127.0.0.1"], ["169.254.169.254"])
    with tcp_server(ok_handler) as (port, heads):
        with pytest.raises(Exception) as caught:  # noqa: PT011  # httpx.ConnectError: not allowed
            await sniff(f"http://rebind.invalid:{port}/live", loopback_policy(resolver), timeout_s=3)
        assert "not allowed" in str(caught.value)
        assert not heads


async def test_the_sniff_does_not_follow_a_redirect_to_a_refused_address() -> None:
    def redirect(conn: socket.socket, _: bytes) -> None:
        conn.sendall(b"HTTP/1.1 302 Found\r\nLocation: http://169.254.169.254/\r\nContent-Length: 0\r\n\r\n")

    with tcp_server(redirect) as (port, _), pytest.raises(UrlRejected):
        await sniff(
            f"http://127.0.0.1:{port}/",
            replace(UrlPolicy.for_streams(), allow_loopback=True),
            timeout_s=3,
        )


def test_the_module_imports_what_it_uses() -> None:
    assert sys.version_info >= (3, 14)
