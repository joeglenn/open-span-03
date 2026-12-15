"""The camera source against a real RTSP server (MediaMTX of deploy/compose.test.yml) and
local HTTP servers, with the shipped ffmpeg.

Footage: the feeder loops real clips from OPENSPAN03_BENCH_DIR / OPENSPAN03_BENCH_DERIVED_DIR
(mounted at /bench and /bench-derived) when they are there; otherwise `cam` is a small
generated picture and the 1080p/HEVC paths are skipped. Each test prints which it used.

A server outage and a stall are made with a TCP proxy in the test (the test container
cannot stop other containers): `stop()` drops every connection and refuses new ones,
`pause()` keeps the connections open but forwards nothing.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import functools
import glob
import io
import logging
import os
import ssl
import subprocess
import threading
import time
from collections.abc import AsyncIterator, Iterator
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import cv2
import numpy as np
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from openspan03.adapters.sources.egress import EgressProxy
from openspan03.adapters.sources.network import NetworkOptions, NetworkSource
from openspan03.adapters.sources.url_policy import UrlPolicy
from openspan03.domain.models import RunMode
from openspan03.logging import configure_logging
from openspan03.ports.sources import Frame, SourceStatus
from openspan03.services.executors import Executors
from openspan03.services.stream_runtime import Lifecycle, StreamRuntime
from tests.runtime_support import (
    FAST_CONFIG,
    RED,
    TruthBackend,
    make_deps,
    new_run,
    runtime_asks,
    stream_and_asks,
)

RTSP_HOST = os.environ.get("OPENSPAN03_TEST_RTSP_HOST", "")
BENCH = Path("/bench")
DERIVED = Path("/bench-derived")
REAL_CAM = BENCH / "general/clips/gen007.mp4"
PATHS = {
    "cam": ("720p H.264, real (gen007)" if REAL_CAM.is_file() else "generated testsrc2, mpeg4", True),
    "cam1080": ("1080p H.264, real (gen005 re-encode)", (DERIVED / "gen005-1080p-h264.mp4").is_file()),
    "hevc": ("720p HEVC, real (gen007 re-encode)", (DERIVED / "gen007-720p-hevc.mp4").is_file()),
}

pytestmark = pytest.mark.skipif(not RTSP_HOST, reason="no RTSP test server (run with ./x test-int)")

# The TCP proxy and the HTTP servers of these tests listen on loopback, which camera URLs
# may reach only with OPENSPAN03_ALLOW_LOOPBACK_SOURCES (a restreamer on the same host).
LOOPBACK = UrlPolicy.for_streams(allow_loopback=True)

# The real clip has a key frame every 10.4 s: the first frame can take that long.
QUICK = NetworkOptions(
    connect_timeout_s=20,
    stall_s=2,
    io_timeout_s=10,
    backoff_base_s=0.2,
    backoff_max_s=1,
)


def url(path: str = "cam", *, user: str = "viewer", password: str = "view-secret", host: str = "") -> str:  # noqa: S107
    return f"rtsp://{user}:{password}@{host or RTSP_HOST}/{path}"


@pytest.fixture(scope="module", autouse=True)
def feed_ready() -> None:
    """Wait until the feeder publishes (MediaMTX answers 404 until then)."""
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        done = subprocess.run(  # noqa: S603
            ["ffprobe", "-v", "error", "-rtsp_transport", "tcp", "-timeout", "3000000",  # noqa: S607
             "-show_entries", "stream=codec_name", "-of", "csv=p=0", url()],
            capture_output=True, text=True, check=False, timeout=15,
        )  # fmt: skip
        if done.returncode == 0 and done.stdout.strip():
            print(f"RTSP feed up: cam = {PATHS['cam'][0]} ({done.stdout.strip()})")
            return
        time.sleep(1)
    pytest.fail("the RTSP feed did not come up")


class Recorder:
    def __init__(self) -> None:
        self.statuses: list[SourceStatus] = []

    def __call__(self, status: SourceStatus) -> None:
        self.statuses.append(status)

    def states(self) -> list[tuple[str, str | None]]:
        return [(s.state, s.reason) for s in self.statuses]


async def collect(source: NetworkSource, seconds: float) -> list[Frame]:
    """Frames over `seconds` (counted from the first frame)."""
    frames: list[Frame] = []
    it = source.frames().__aiter__()
    first = await asyncio.wait_for(anext(it), 30)
    frames.append(first)
    end = time.monotonic() + seconds
    while (remaining := end - time.monotonic()) > 0:
        try:
            frames.append(await asyncio.wait_for(anext(it), remaining))
        except TimeoutError:
            break
    await it.aclose()  # type: ignore[attr-defined]
    return frames


def decodes(frame: Frame) -> bool:
    img = cv2.imdecode(np.frombuffer(frame.jpeg, np.uint8), cv2.IMREAD_COLOR)
    return img is not None and img.shape[:2] == (frame.height, frame.width)


# ---- frames at 5 fps ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["cam", "cam1080", "hevc"])
async def test_frames_arrive_at_5_fps(path: str) -> None:
    footage, present = PATHS[path]
    if not present:
        pytest.skip(f"{path}: no real clip mounted")
    source = NetworkSource(url(path), options=QUICK)
    frames = await collect(source, 6.0)
    await source.close()
    rate = (len(frames) - 1) / ((frames[-1].t_media_ms - frames[0].t_media_ms) / 1000)
    gaps = np.diff([f.t_media_ms for f in frames])
    print(f"{path} ({footage}): {len(frames)} frames, {rate:.2f} fps, gap p50 {np.median(gaps):.0f} ms, "
          f"max {gaps.max()} ms, dropped {source.dropped}, {frames[0].width}x{frames[0].height}")  # fmt: skip
    assert 4.5 <= rate <= 5.5
    assert gaps.max() < 600
    assert max(frames[0].width, frames[0].height) == 448
    assert all(decodes(f) for f in frames[::5])
    assert [f.seq for f in frames] == list(range(len(frames)))
    assert source.reconnects == 0


# ---- outage, auth, stall (through a proxy) -------------------------------------------------------


class TcpProxy:
    def __init__(self, target: str) -> None:
        host, port = target.rsplit(":", 1)
        self.target = (host, int(port))
        self.port = 0
        self.connections = 0
        self.flowing = asyncio.Event()
        self.flowing.set()
        self._server: asyncio.Server | None = None
        self._writers: set[asyncio.StreamWriter] = set()

    @property
    def address(self) -> str:
        return f"127.0.0.1:{self.port}"

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", self.port, reuse_address=True)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.close()
        for writer in list(self._writers):
            writer.transport.abort()
        self._writers.clear()
        if server is not None:
            await asyncio.wait_for(server.wait_closed(), 5)

    def pause(self) -> None:
        self.flowing.clear()

    def resume(self) -> None:
        self.flowing.set()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        try:
            up_r, up_w = await asyncio.open_connection(*self.target)
        except OSError:
            writer.transport.abort()
            return
        self._writers |= {writer, up_w}

        async def pipe(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
            with contextlib.suppress(Exception):
                while data := await r.read(65536):
                    await self.flowing.wait()
                    w.write(data)
                    await w.drain()
            w.transport.abort()

        await asyncio.gather(pipe(reader, up_w), pipe(up_r, writer))
        self._writers -= {writer, up_w}


@pytest.fixture
async def proxy() -> AsyncIterator[TcpProxy]:
    p = TcpProxy(RTSP_HOST)
    await p.start()
    yield p
    p.resume()
    await p.stop()


async def wait_for(predicate, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise TimeoutError
        await asyncio.sleep(0.05)


async def test_server_outage_degrades_then_recovers_by_itself(proxy: TcpProxy) -> None:
    rec = Recorder()
    source = NetworkSource(url(host=proxy.address), options=QUICK, on_status=rec, policy=LOOPBACK)
    frames: list[Frame] = []

    async def consume() -> None:
        async for frame in source.frames():
            frames.append(frame)

    task = asyncio.create_task(consume())
    await wait_for(lambda: len(frames) >= 10, 30)
    await proxy.stop()  # the server goes away: connections dropped, new ones refused
    down_at = time.monotonic()
    await wait_for(lambda: source.status.state == "degraded", 10)
    await asyncio.sleep(3)
    attempts_while_down = source.attempts
    before = len(frames)
    await proxy.start()  # and comes back on the same address
    await wait_for(lambda: source.status.state == "running" and len(frames) > before + 10, 30)
    took = time.monotonic() - down_at
    print(f"outage: degraded after {rec.statuses[1].detail!r}; states {rec.states()}; "
          f"{attempts_while_down} attempts; recovered {took:.1f} s after the drop")  # fmt: skip
    await source.close()
    await task
    states = rec.states()
    assert states[0] == ("running", None)
    assert states[1][0] == "degraded"
    assert states[1][1] in ("stalled", "unreachable")
    assert ("running", None) in states[2:]
    assert states[-1] == ("closed", None)
    gap = max(np.diff([f.t_media_ms for f in frames]))
    assert gap >= 3000  # wall-clock media time shows the outage
    assert [f.seq for f in frames] == list(range(len(frames)))


async def test_wrong_password_is_auth_failed_without_a_retry_storm(proxy: TcpProxy) -> None:
    rec = Recorder()
    source = NetworkSource(
        url(host=proxy.address, password="wrong-pass-123"), options=QUICK, on_status=rec, policy=LOOPBACK
    )
    task = asyncio.create_task(collect(source, 1))
    await wait_for(lambda: source.status.state == "degraded", 20)
    await asyncio.sleep(5)
    status = source.status
    print(f"wrong password: {status}; {proxy.connections} TCP connection(s) in about 5 s")
    assert status.reason == "auth_failed"
    assert status.retry_in_s is not None
    assert status.retry_in_s >= 30
    assert source.attempts == 1
    assert proxy.connections <= 2
    assert status.detail is not None
    assert "wrong-pass-123" not in status.detail
    await source.close()
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


async def test_stalled_stream_is_restarted_by_the_watchdog(proxy: TcpProxy) -> None:
    rec = Recorder()
    source = NetworkSource(url(host=proxy.address), options=QUICK, on_status=rec, policy=LOOPBACK)
    frames: list[Frame] = []

    async def consume() -> None:
        async for frame in source.frames():
            frames.append(frame)

    task = asyncio.create_task(consume())
    await wait_for(lambda: len(frames) >= 5, 30)
    proxy.pause()  # TCP stays up, no bytes move
    await wait_for(lambda: ("degraded", "stalled") in rec.states(), 10)
    assert source.attempts >= 2 or source.status.state == "degraded"
    proxy.resume()
    before = len(frames)
    await wait_for(lambda: len(frames) > before + 5, 40)
    print(f"stall: states {rec.states()}; {source.attempts} ffmpeg runs")
    await source.close()
    await task
    assert rec.states()[1] == ("degraded", "stalled")
    assert source.attempts >= 2


# ---- credentials ---------------------------------------------------------------------------------


async def test_password_with_graph_characters_and_nothing_leaks(caplog: pytest.LogCaptureFixture) -> None:
    secret = "v;e=r;y"
    caplog.set_level(logging.DEBUG)
    sink = io.StringIO()
    root = logging.getLogger()
    old = list(root.handlers)
    configure_logging("DEBUG", stream=sink)
    try:
        source = NetworkSource(url(user="odd", password=secret), options=QUICK)
        it = source.frames().__aiter__()
        await asyncio.wait_for(anext(it), 30)
        pid = source.pid
        assert pid is not None
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode()
        listing = [Path(p).read_bytes() for p in glob.glob("/proc/[0-9]*/cmdline")]
        await it.aclose()  # type: ignore[attr-defined]
        await source.close()
        bad = NetworkSource(url(user="odd", password="no;such=pw"), options=QUICK)
        bad_task = asyncio.create_task(collect(bad, 1))
        await wait_for(lambda: bad.status.reason == "auth_failed", 20)
        await bad.close()
        bad_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await bad_task
    finally:
        for h in list(root.handlers):
            root.removeHandler(h)
        for h in old:
            root.addHandler(h)
    print(f"ffmpeg command line: {cmdline}")
    assert "/dev/fd/" in cmdline
    assert secret not in cmdline
    assert RTSP_HOST.split(":")[0] not in cmdline
    assert not any(secret.encode() in c for c in listing)
    logs = sink.getvalue() + "\n".join(r.getMessage() for r in caplog.records)
    assert "no;such=pw" not in logs
    assert secret not in logs
    assert "no;such=pw" not in (bad.status.detail or "")


# ---- HTTP: MJPEG and live HLS (real frames when mounted) ------------------------------------


def real_jpegs(tmp: Path, n: int = 40) -> tuple[list[bytes], str]:
    clips = [BENCH / "security/clips/sec004.mp4", REAL_CAM]
    clip = next((c for c in clips if c.is_file()), None)
    if clip is None:
        frames = []
        for i in range(n):
            img = np.zeros((240, 320, 3), np.uint8)
            img[:, (i * 8) % 320 :] = (40, 80, 160)
            frames.append(cv2.imencode(".jpg", img)[1].tobytes())
        return frames, "generated"
    subprocess.run(  # noqa: S603
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(clip), "-vf", "fps=10",  # noqa: S607
         "-frames:v", str(n), "-q:v", "4", str(tmp / "%03d.jpg")],
        check=True,
    )  # fmt: skip
    return [p.read_bytes() for p in sorted(tmp.glob("*.jpg"))], f"real ({clip.name})"


@contextlib.contextmanager
def serve(handler: type[BaseHTTPRequestHandler]) -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, name="test-http", daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


@contextlib.asynccontextmanager
async def egress_for(policy: UrlPolicy, proxied: bool) -> AsyncIterator[object]:
    """The egress proxy of the app (a local proxy that applies the policy), or None."""
    if not proxied:
        yield None
        return
    proxy = EgressProxy(policy)
    await proxy.start()
    try:
        yield lambda resolved: proxy.url
    finally:
        await proxy.aclose()


@pytest.mark.parametrize("proxied", [False, True], ids=["direct", "through-egress-proxy"])
async def test_mjpeg_over_http(tmp_path: Path, proxied: bool) -> None:
    jpegs, footage = real_jpegs(tmp_path)

    class Mjpeg(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.end_headers()
            try:
                for i in range(600):
                    data = jpegs[i % len(jpegs)]
                    self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\n")
                    self.wfile.write(f"Content-Length: {len(data)}\r\n\r\n".encode() + data + b"\r\n")
                    self.wfile.flush()
                    time.sleep(0.1)  # a 10 fps camera
            except BrokenPipeError, ConnectionResetError:
                pass

    with serve(Mjpeg) as base:
        async with egress_for(LOOPBACK, proxied) as egress:
            source = NetworkSource(
                f"{base}/video.mjpg",
                options=QUICK,
                policy=LOOPBACK,
                egress=egress,  # type: ignore[arg-type]
            )
            frames = await collect(source, 5.0)
            await source.close()
    rate = (len(frames) - 1) / ((frames[-1].t_media_ms - frames[0].t_media_ms) / 1000)
    print(
        f"MJPEG over HTTP, proxied={proxied} ({footage}, 10 fps camera): {len(frames)} frames, {rate:.2f} fps"
    )
    assert 4.3 <= rate <= 5.7
    assert all(decodes(f) for f in frames[::4])


@pytest.mark.parametrize("proxied", [False, True], ids=["direct", "through-egress-proxy"])
async def test_live_hls(tmp_path: Path, proxied: bool) -> None:
    out = tmp_path / "hls"
    out.mkdir()
    real = DERIVED / "gen005-1080p-h264.mp4"  # real footage with a key frame every 2 s
    if real.is_file():
        source_args = ["-stream_loop", "-1", "-i", str(real), "-map", "0:v:0", "-c", "copy"]
        footage = "real (gen005 1080p H.264, stream copy)"
    else:
        source_args = [
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=640x360:rate=25",
            "-c:v",
            "mpeg4",
            "-g",
            "25",
            "-hls_segment_type",
            "fmp4",
        ]
        footage = "generated"
    writer = subprocess.Popen(  # noqa: S603
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-re", *source_args, "-an", "-f", "hls",  # noqa: S607
         "-hls_time", "1", "-hls_list_size", "6", "-hls_flags", "delete_segments", str(out / "live.m3u8")],
    )  # fmt: skip
    try:
        playlist = out / "live.m3u8"
        await wait_for(lambda: playlist.exists() and playlist.read_text().count("#EXTINF") >= 2, 60)
        handler = functools.partial(_QuietFiles, directory=str(out))
        with serve(handler) as base:  # type: ignore[arg-type]
            async with egress_for(LOOPBACK, proxied) as egress:
                source = NetworkSource(
                    f"{base}/live.m3u8",
                    options=QUICK,
                    policy=LOOPBACK,
                    egress=egress,  # type: ignore[arg-type]
                )
                frames = await collect(source, 8.0)
                await source.close()
    finally:
        writer.terminate()
        writer.wait(10)
    rate = (len(frames) - 1) / ((frames[-1].t_media_ms - frames[0].t_media_ms) / 1000)
    gaps = np.diff([f.t_media_ms for f in frames])
    print(f"live HLS, proxied={proxied} ({footage}): {len(frames)} frames, {rate:.2f} fps, "
          f"max gap {gaps.max()} ms, dropped {source.dropped}")  # fmt: skip
    assert 4.0 <= rate <= 6.0
    assert all(decodes(f) for f in frames[::5])


async def test_mjpeg_over_https_through_the_egress_proxy(tmp_path: Path) -> None:
    """HTTPS goes through the proxy as a CONNECT tunnel: the TLS session (a self-signed camera
    certificate, as most cameras have) stays between ffmpeg and the camera."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "camera.test")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(1).not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1)).sign(key, hashes.SHA256())
    )  # fmt: skip
    (tmp_path / "c.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (tmp_path / "k.pem").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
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
                    self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\n")
                    self.wfile.write(f"Content-Length: {len(data)}\r\n\r\n".encode() + data + b"\r\n")
                    self.wfile.flush()
                    time.sleep(0.1)
            except BrokenPipeError, ConnectionResetError, ssl.SSLError:
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Mjpeg)
    server.daemon_threads = True
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tmp_path / "c.pem", tmp_path / "k.pem")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, name="test-https", daemon=True)
    thread.start()
    try:
        async with egress_for(LOOPBACK, True) as egress:
            source = NetworkSource(
                f"https://127.0.0.1:{server.server_address[1]}/video.mjpg",
                options=QUICK, policy=LOOPBACK, egress=egress,  # type: ignore[arg-type]
            )  # fmt: skip
            frames = await collect(source, 5.0)
            await source.close()
    finally:
        server.shutdown()
        server.server_close()
    print(f"MJPEG over HTTPS through the egress proxy ({footage}): {len(frames)} frames")
    assert len(frames) >= 15
    assert all(decodes(f) for f in frames[::4])


class _QuietFiles(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass


# ---- the whole runtime on the real feed ------------------------------------------------------


async def test_runtime_on_the_rtsp_feed() -> None:
    pools = Executors.create(image_threads=2, io_threads=1)
    try:
        stream, asks = stream_and_asks((RED,))
        deps = make_deps(TruthBackend(), executors=pools)

        def factory(start_ms: int) -> NetworkSource:
            return NetworkSource(url(), options=QUICK, start_ms=start_ms)

        runtime = StreamRuntime(
            stream_id=stream.id, run=new_run(stream, RunMode.LIVE), asks=runtime_asks(asks),
            source_factory=factory, deps=deps, config=replace(FAST_CONFIG, stall_s=1.0),
        )  # fmt: skip
        await runtime.start()
        # The first frame waits for a key frame (every 10.4 s in the real clip).
        await wait_for(lambda: runtime.state is Lifecycle.RUNNING, 25)
        await asyncio.sleep(8)
        status = runtime.status()
        await runtime.stop()
    finally:
        pools.shutdown()
    print(f"runtime on RTSP ({PATHS['cam'][0]}): {status.state}, stats {dict(status.stats)}")
    assert status.state is Lifecycle.RUNNING
    assert status.stats["frames"] >= 25
    assert status.stats["beats"] >= 20
    assert status.stats["reconnects"] == 0
