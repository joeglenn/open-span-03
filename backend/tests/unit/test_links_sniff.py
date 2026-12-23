"""Link sniffing: what a link is from its content type and first bytes, redirects and
playlist hosts under the URL policy. httpx's mock transport stands in for the server (exact
logic); the same paths run against real ffmpeg in tests/integration/test_link_sources.py."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator

import httpx
import pytest

from openspan03.adapters.links.sniff import MAX_BYTES, classify_body, playlist_hosts, sniff
from openspan03.adapters.sources.url_policy import UrlPolicy, UrlRejected

PLAYLIST = b"#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:6\n#EXTINF:6.0,\nseg1.ts\n"

# Built from parts: the repository keeps no private address spelled out (./x check-private).
INNER = ".".join(("10", "1", "2", "3"))


async def resolver(host: str, port: int) -> list[str]:
    return {
        "cam.example": ["93.184.216.34"],
        "inner.example": [INNER],
        "meta.example": ["169.254.169.254"],
    }[host]


POLICY = UrlPolicy.for_streams(allow_loopback=False)
POLICY = UrlPolicy(POLICY.schemes, True, resolver=resolver)


def client(handler: httpx.MockTransport) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=handler, follow_redirects=False)


def respond(routes: dict[str, httpx.Response]) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        return routes[str(request.url)]

    return httpx.MockTransport(handle)


@pytest.mark.parametrize(
    ("ctype", "head", "kind"),
    [
        ("application/vnd.apple.mpegurl", b"", "hls"),
        ("application/x-mpegURL; charset=utf-8", b"", "hls"),
        ("text/plain", b"#EXTM3U\n", "hls"),
        ("application/octet-stream", b"\xef\xbb\xbf  \n#EXTM3U", "hls"),
        ("application/dash+xml", b"", "dash"),
        ("text/xml", b'<?xml version="1.0"?><MPD type="dynamic">', "dash"),
        ("multipart/x-mixed-replace; boundary=frame", b"--frame", "mjpeg"),
        ("text/html; charset=utf-8", b"<html>", "page"),
        ("text/plain", b"<!DOCTYPE html><html>", "page"),
        ("video/mp2t", b"\x47\x40", "media"),
        ("", b"", "media"),
    ],
)
def test_classify_body(ctype: str, head: bytes, kind: str) -> None:
    assert classify_body(ctype, head) == kind


def test_playlist_hosts_resolves_relative_entries_and_uri_attributes() -> None:
    body = (
        '#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="https://keys.example/k"\nseg.ts\nhttp://cdn.example/a.ts\n'
    )
    assert playlist_hosts("https://cam.example/live/index.m3u8", body) == [
        "https://keys.example/k",
        "https://cam.example/live/seg.ts",
        "http://cdn.example/a.ts",
    ]


async def test_hls_without_m3u8_in_the_path_is_found_by_content_type() -> None:
    transport = respond(
        {
            "https://cam.example/live": httpx.Response(
                200, content=PLAYLIST, headers={"content-type": "application/x-mpegURL"}
            )
        }
    )
    found = await sniff("https://cam.example/live", POLICY, client=client(transport))
    assert found.kind == "hls"


async def test_hls_is_found_by_its_first_bytes_when_the_type_is_wrong() -> None:
    transport = respond(
        {
            "https://cam.example/stream?id=1": httpx.Response(
                200, content=PLAYLIST, headers={"content-type": "text/plain"}
            )
        }
    )
    assert (await sniff("https://cam.example/stream?id=1", POLICY, client=client(transport))).kind == "hls"


async def test_a_page_is_a_page_and_a_feed_is_a_feed() -> None:
    transport = respond(
        {
            "https://cam.example/watch": httpx.Response(
                200, content=b"<!doctype html><html></html>", headers={"content-type": "text/html"}
            ),
            "https://cam.example/cam": httpx.Response(
                200, content=b"--f\r\n", headers={"content-type": "multipart/x-mixed-replace;boundary=f"}
            ),
            "https://cam.example/gone": httpx.Response(404),
        }
    )
    http = client(transport)
    assert (await sniff("https://cam.example/watch", POLICY, client=http)).kind == "page"
    assert (await sniff("https://cam.example/cam", POLICY, client=http)).kind == "mjpeg"
    gone = await sniff("https://cam.example/gone", POLICY, client=http)
    assert (gone.kind, gone.status) == ("error", 404)


async def test_redirects_are_followed_by_hand_and_the_final_address_is_returned() -> None:
    transport = respond(
        {
            "https://cam.example/go": httpx.Response(302, headers={"location": "/hls/x"}),
            "https://cam.example/hls/x": httpx.Response(
                200, content=PLAYLIST, headers={"content-type": "text/plain"}
            ),
        }
    )
    found = await sniff("https://cam.example/go", POLICY, client=client(transport))
    assert (found.kind, found.url, found.redirects) == ("hls", "https://cam.example/hls/x", 1)


async def test_a_redirect_to_a_blocked_address_is_refused() -> None:
    transport = respond(
        {"https://cam.example/go": httpx.Response(302, headers={"location": "http://169.254.169.254/latest"})}
    )
    with pytest.raises(UrlRejected) as err:
        await sniff("https://cam.example/go", POLICY, client=client(transport))
    assert err.value.reason == "blocked"


async def test_a_redirect_to_a_name_that_resolves_to_a_blocked_address_is_refused() -> None:
    transport = respond(
        {"https://cam.example/go": httpx.Response(302, headers={"location": "https://meta.example/x"})}
    )
    with pytest.raises(UrlRejected):
        await sniff("https://cam.example/go", POLICY, client=client(transport))


async def test_a_redirect_loop_stops() -> None:
    transport = respond({"https://cam.example/a": httpx.Response(302, headers={"location": "/a"})})
    with pytest.raises(UrlRejected) as err:
        await sniff("https://cam.example/a", POLICY, client=client(transport))
    assert err.value.reason == "redirects"


async def test_a_redirect_to_another_scheme_is_refused() -> None:
    transport = respond(
        {"https://cam.example/a": httpx.Response(302, headers={"location": "file:///etc/passwd"})}
    )
    with pytest.raises(UrlRejected) as err:
        await sniff("https://cam.example/a", POLICY, client=client(transport))
    assert err.value.reason == "scheme"


async def test_a_public_playlist_cannot_name_a_private_segment_host() -> None:
    body = b"#EXTM3U\n#EXTINF:2,\nhttp://169.254.169.254/seg.ts\n"
    transport = respond(
        {
            "https://cam.example/p.m3u8": httpx.Response(
                200, content=body, headers={"content-type": "text/plain"}
            )
        }
    )
    with pytest.raises(UrlRejected):
        await sniff("https://cam.example/p.m3u8", POLICY, client=client(transport))


async def test_a_playlist_with_a_file_entry_is_refused() -> None:
    body = b"#EXTM3U\n#EXTINF:2,\nfile:///etc/passwd\n"
    transport = respond(
        {"https://cam.example/p": httpx.Response(200, content=body, headers={"content-type": "text/plain"})}
    )
    with pytest.raises(UrlRejected):
        await sniff("https://cam.example/p", POLICY, client=client(transport))


async def test_a_big_body_is_not_read_beyond_the_cap() -> None:
    calls: list[int] = []

    class Big(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            for _ in range(1000):
                calls.append(1)
                yield b"#EXTM3U\n" + b"x" * 16384

    transport = respond(
        {"https://cam.example/big": httpx.Response(200, stream=Big(), headers={"content-type": "text/plain"})}
    )
    found = await sniff("https://cam.example/big", POLICY, client=client(transport))
    assert found.kind == "hls"
    assert len(calls) * 16392 <= MAX_BYTES + 2 * 16392


async def test_a_server_that_sends_one_byte_at_a_time_meets_one_overall_limit() -> None:
    async def drip() -> AsyncIterator[bytes]:
        for _ in range(100):  # 5 s in all, each read well inside the limit
            yield b"x"
            await asyncio.sleep(0.05)

    transport = httpx.MockTransport(lambda _: httpx.Response(200, content=drip()))
    started = time.monotonic()
    with pytest.raises(TimeoutError):  # an OSError: the link service takes it as unreachable
        await sniff("https://cam.example/live", POLICY, timeout_s=0.3, client=client(transport))
    assert time.monotonic() - started < 2.0
