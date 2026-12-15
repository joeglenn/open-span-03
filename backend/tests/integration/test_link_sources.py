"""Links with the shipped ffmpeg and a local HTTP server: HLS found by its content (the path
says nothing), MJPEG found by its content type, a resolved address with a token that
expires, ffmpeg killed. Footage: the real clips of OPENSPAN03_BENCH_DIR when mounted (a real
1080p H.264 clip cut into HLS segments, real security-camera frames as MJPEG), else generated
pictures; each test prints which it used. The resolver is a fake (yt-dlp itself needs the
internet: tests/live/test_public_feeds.py runs it on real public cameras).
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import os
import signal
import subprocess
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import numpy as np
import pytest

from openspan03.adapters.sources.network import NetworkOptions, NetworkSource
from openspan03.adapters.sources.url_policy import UrlPolicy
from openspan03.clock import SystemClock
from openspan03.ports.links import ResolvedLink
from openspan03.ports.sources import Frame, SourceStatus
from openspan03.services.links import LinkService, LinkSettings
from tests.integration.test_camera_sources import DERIVED, collect, decodes, real_jpegs

LOOPBACK = UrlPolicy.for_streams(allow_loopback=True)  # a server on this host
QUICK = NetworkOptions(connect_timeout_s=25, stall_s=3, io_timeout_s=5, backoff_base_s=0.2, backoff_max_s=1)
PLAYLIST_TYPE = "application/vnd.apple.mpegurl"


class Edge:
    """A local HLS edge: `/live` (no .m3u8 in the path) answers with the writer's playlist when
    the token in its query is the valid one; segments are plain files."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.valid: set[str] | None = None  # None: any token
        self.playlist_requests = 0
        self.first_playlist = ""  # what the first request got: where ffmpeg starts
        self.content_type = PLAYLIST_TYPE
        edge = self

        class Handler(SimpleHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                pass

            def do_GET(self) -> None:
                parts = urlsplit(self.path)
                if parts.path == "/live":
                    edge.playlist_requests += 1
                    token = parse_qs(parts.query).get("t", [""])[0]
                    if edge.valid is not None and token not in edge.valid:
                        self.send_error(403, "token expired")
                        return
                    body = (edge.directory / "live.m3u8").read_bytes()
                    if not edge.first_playlist:
                        edge.first_playlist = body.decode()
                    self.send_response(200)
                    self.send_header("Content-Type", edge.content_type)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                super().do_GET()

        self._handler = functools.partial(Handler, directory=str(directory))

    @contextlib.contextmanager
    def serve(self) -> Iterator[str]:
        server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler)
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, name="test-edge", daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_address[1]}"
        finally:
            server.shutdown()
            server.server_close()


def head_delay_s(first_playlist: str, frames: list[Frame]) -> float:
    """The median delay of the frames behind real time. The writer stamps every segment with
    its capture time (#EXT-X-PROGRAM-DATE-TIME); ffmpeg starts at the last segment of the first
    playlist it got, so frame i was captured at that stamp + i/5 s (no frame dropped before it)."""
    stamps = [
        ln.split(":", 1)[1] for ln in first_playlist.splitlines() if ln.startswith("#EXT-X-PROGRAM-DATE-TIME")
    ]
    start = datetime.fromisoformat(stamps[-1])
    delays = sorted((f.wall_time - start).total_seconds() - i * 0.2 for i, f in enumerate(frames))
    return delays[len(delays) // 2]


@contextlib.contextmanager
def hls_writer(out: Path, *, segment_s: int = 1) -> Iterator[str]:
    """ffmpeg cutting a real clip into live HLS segments (real time, looped)."""
    real = DERIVED / "gen005-1080p-h264.mp4"
    if real.is_file():
        source = ["-stream_loop", "-1", "-i", str(real), "-map", "0:v:0", "-c", "copy"]
        footage = "real (gen005 1080p H.264, stream copy)"
    else:
        source = [
            *("-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25"),
            *("-c:v", "mpeg4", "-g", str(25 * segment_s), "-hls_segment_type", "fmp4"),
        ]
        footage = "generated testsrc2"
    out.mkdir(exist_ok=True)
    flags = "delete_segments+program_date_time"
    writer = subprocess.Popen(  # noqa: S603
        [
            *("ffmpeg", "-hide_banner", "-loglevel", "error", "-re", *source, "-an", "-f", "hls"),
            *("-hls_time", str(segment_s), "-hls_list_size", "6", "-hls_flags", flags),
            str(out / "live.m3u8"),
        ],
    )
    try:
        playlist = out / "live.m3u8"
        deadline = time.monotonic() + 60
        while not (playlist.exists() and playlist.read_text().count("#EXTINF") >= 2):
            assert time.monotonic() < deadline, "the HLS writer did not start"
            time.sleep(0.1)
        yield footage
    finally:
        writer.terminate()
        writer.wait(10)


class Resolver:
    """Hands out a new token per lookup, like a page whose video address expires."""

    available = True

    def __init__(self, base: str) -> None:
        self.base = base
        self.calls = 0
        self.tokens: list[str] = []

    async def resolve(self, link: str) -> ResolvedLink:
        self.calls += 1
        token = f"TOK{self.calls}SECRETVALUE"
        self.tokens.append(token)
        return ResolvedLink(
            f"{self.base}/live?t={token}",
            "resolved",
            hls=True,
            title="A local harbour",
            live=True,
            width=1920,
            height=1080,
            extractor="Test",
        )


def service(resolver: Resolver | None, **kw: float) -> LinkService:
    return LinkService(
        LOOPBACK, resolver, LinkSettings(min_interval_s=kw.get("min_interval_s", 0.2)), SystemClock()
    )


def rate_of(frames: list[Frame]) -> float:
    return (len(frames) - 1) / ((frames[-1].t_media_ms - frames[0].t_media_ms) / 1000)


# ---- HLS that does not say so in its path -----------------------------------------------------


async def test_hls_without_m3u8_in_the_path_keeps_pacing_and_latest_wins(tmp_path: Path) -> None:
    with hls_writer(tmp_path / "hls") as footage, (edge := Edge(tmp_path / "hls")).serve() as base:
        edge_url = f"{base}/live"
        links = service(None)
        session = links.session(edge_url, "s1")
        sniffed = NetworkSource(edge_url, options=QUICK, policy=LOOPBACK, link=session)
        frames = await collect(sniffed, 10.0)
        await sniffed.close()
        # What it was before: the path decides, so the same feed is read like MJPEG.
        legacy = NetworkSource(edge_url, options=QUICK, policy=LOOPBACK)
        old = await collect(legacy, 10.0)
        await legacy.close()
    held = session.current
    assert held is not None
    assert (held.kind, held.hls) == ("direct", True)
    gaps = np.diff([f.t_media_ms for f in frames])
    print(f"HLS at /live, {footage}: by content {len(frames)} frames, {rate_of(frames):.2f} fps, "
          f"max gap {gaps.max()} ms, dropped {sniffed.dropped}, delay behind real time "
          f"{head_delay_s(edge.first_playlist, frames):.1f} s; by path only {len(old)} frames, "
          f"{rate_of(old):.2f} fps, dropped {legacy.dropped}")  # fmt: skip
    assert 4.0 <= rate_of(frames) <= 6.0
    # Few drops and far fewer than the path-only reading, whatever the load of the machine.
    assert sniffed.dropped * 4 <= len(frames)
    assert sniffed.dropped < legacy.dropped
    assert all(decodes(f) for f in frames[::5])


async def test_hls_with_long_segments_stays_at_5_fps(tmp_path: Path) -> None:
    with (
        hls_writer(tmp_path / "hls", segment_s=6) as footage,
        (edge := Edge(tmp_path / "hls")).serve() as base,
    ):
        session = service(None).session(f"{base}/live", "s1")
        slow = NetworkOptions(connect_timeout_s=40, stall_s=12, io_timeout_s=10)  # the defaults' shape
        source = NetworkSource(f"{base}/live", options=slow, policy=LOOPBACK, link=session)
        started = datetime.now(UTC)
        frames = await collect(source, 20.0)
        first = (frames[0].wall_time - started).total_seconds()
        await source.close()
    gaps = np.diff([f.t_media_ms for f in frames])
    print(f"HLS with 6 s segments, {footage}: first frame after {first:.1f} s, {len(frames)} frames, "
          f"{rate_of(frames):.2f} fps, max gap {gaps.max()} ms, dropped {source.dropped}, delay behind "
          f"real time {head_delay_s(edge.first_playlist, frames):.1f} s")  # fmt: skip
    assert 4.0 <= rate_of(frames) <= 6.0


async def test_a_playlist_served_as_plain_text_is_found_by_its_first_bytes(tmp_path: Path) -> None:
    edge = Edge(tmp_path / "hls")
    edge.content_type = "text/plain"
    with hls_writer(tmp_path / "hls"), edge.serve() as base:
        session = service(None).session(f"{base}/live", "s1")
        source = NetworkSource(f"{base}/live", options=QUICK, policy=LOOPBACK, link=session)
        frames = await collect(source, 6.0)
        await source.close()
    assert session.current is not None
    assert session.current.hls
    assert 4.0 <= rate_of(frames) <= 6.0


# ---- MJPEG found by its content type ------------------------------------------------------------


async def test_mjpeg_without_a_hint_in_the_path_is_sniffed_and_read_at_5_fps(tmp_path: Path) -> None:
    jpegs, footage = real_jpegs(tmp_path)

    class Mjpeg(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.end_headers()
            try:
                for i in range(300):
                    data = jpegs[i % len(jpegs)]
                    head = f"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: {len(data)}\r\n\r\n"
                    self.wfile.write(head.encode() + data + b"\r\n")
                    self.wfile.flush()
                    time.sleep(0.1)
            except BrokenPipeError, ConnectionResetError:
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Mjpeg)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name="test-mjpeg", daemon=True).start()
    try:
        link = f"http://127.0.0.1:{server.server_address[1]}/cam"
        session = service(None).session(link, "s1")
        source = NetworkSource(link, options=QUICK, policy=LOOPBACK, link=session)
        frames = await collect(source, 6.0)
        await source.close()
    finally:
        server.shutdown()
        server.server_close()
    assert session.current is not None
    assert (session.current.kind, session.current.hls) == ("direct", False)
    print(f"MJPEG at /cam ({footage}): {len(frames)} frames, {rate_of(frames):.2f} fps")
    assert 4.0 <= rate_of(frames) <= 6.0


# ---- a page: resolved, expired, killed ----------------------------------------------------------


async def test_a_resolved_address_is_looked_up_again_when_the_server_refuses_it(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with hls_writer(tmp_path / "hls") as footage, (edge := Edge(tmp_path / "hls")).serve() as base:
        resolver = Resolver(base)
        links = service(resolver)
        session = links.session("https://www.example.test/watch?v=abc", "s1")
        # The page link is not a public name here: the sniffer is bypassed by resolving at once.
        statuses: list[SourceStatus] = []
        source = NetworkSource(
            "https://www.example.test/watch?v=abc",
            options=QUICK,
            policy=UrlPolicy(UrlPolicy.for_streams().schemes, False),  # no DNS for the made-up page name
            link=_Fixed(session, links, resolver),
            on_status=statuses.append,
        )
        frames: list[Frame] = []
        it = source.frames().__aiter__()
        first = await asyncio.wait_for(anext(it), 40)
        frames.append(first)
        for _ in range(10):
            frames.append(await asyncio.wait_for(anext(it), 10))
        assert resolver.calls == 1
        edge.valid = {"TOK2SECRETVALUE"}  # the held token expires now; only the next one is good
        t0 = time.monotonic()
        while resolver.calls < 2 and time.monotonic() - t0 < 40:
            frames.append(await asyncio.wait_for(anext(it), 40))
        recovered = time.monotonic() - t0
        for _ in range(10):  # and frames keep coming on the new address
            frames.append(await asyncio.wait_for(anext(it), 20))
        await it.aclose()  # type: ignore[attr-defined]
        await source.close()
    print(f"resolved HLS ({footage}): expired token refused, looked up again after {recovered:.1f} s, "
          f"{len(frames)} frames, lookups {resolver.calls}")  # fmt: skip
    assert resolver.calls == 2
    times = [f.t_media_ms for f in frames]
    assert times == sorted(times)
    assert any(s.state == "degraded" for s in statuses)
    text = "\n".join(r.getMessage() + " " + str(vars(r)) for r in caplog.records)
    text += "\n".join(f"{s.reason} {s.detail}" for s in statuses)
    assert "SECRETVALUE" not in text  # the resolved address never reaches logs or statuses


async def test_ffmpeg_killed_is_restarted_on_the_held_address(tmp_path: Path) -> None:
    with hls_writer(tmp_path / "hls"), Edge(tmp_path / "hls").serve() as base:
        resolver = Resolver(base)
        links = service(resolver)
        session = links.session("https://www.example.test/watch?v=abc", "s1")
        source = NetworkSource(
            "https://www.example.test/watch?v=abc",
            options=QUICK,
            policy=UrlPolicy(UrlPolicy.for_streams().schemes, False),
            link=_Fixed(session, links, resolver),
        )
        it = source.frames().__aiter__()
        frames = [await asyncio.wait_for(anext(it), 40) for _ in range(6)]
        pid = source.pid
        assert pid is not None
        t0 = time.monotonic()
        os.kill(pid, signal.SIGKILL)
        got = 0
        while got < 5:
            frames.append(await asyncio.wait_for(anext(it), 30))
            got += 1
        back = time.monotonic() - t0
        await it.aclose()  # type: ignore[attr-defined]
        await source.close()
    print(f"ffmpeg killed: frames flowing again after {back:.1f} s, attempts {source.attempts}, "
          f"lookups {resolver.calls}")  # fmt: skip
    assert source.attempts >= 2
    assert source.pid != pid


class _Fixed:
    """A LinkSession for a made-up page name: the lookup skips the pasted link's own sniff
    (it would need DNS and the internet), the resolver and everything after it is the real
    LinkService."""

    def __init__(self, session: object, links: LinkService, resolver: Resolver) -> None:
        self._links = links
        self._resolver = resolver
        self._current: ResolvedLink | None = None
        self._stale = False
        self.link = "https://www.example.test/watch?v=abc"

    def invalidate(self) -> None:
        self._stale = True

    async def acquire(self) -> ResolvedLink:
        if self._current is not None and not self._stale:
            return self._current
        found = await self._links._check_found(await self._resolver.resolve(self.link), self.link)
        self._current, self._stale = found, False
        self._links.record("s1", found)
        return found
