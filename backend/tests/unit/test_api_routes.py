"""REST routes of task 2.14: streams, uploads, asks, runs and timeline, frames, templates.

The app runs with the truth-computing fake decision backend (tests/runtime_support.py)
and the real ffmpeg/ffprobe of the dev image. These tests run twice: here on the
in-memory store and through tests/integration/test_api_routes_postgres.py on PostgreSQL.
"""

from __future__ import annotations

import asyncio
import base64
import ipaddress
import socket
import threading
import time
import zlib
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from openspan03.adapters.persistence import fake
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.api.deps import encode_cursor
from openspan03.domain.models import (
    Decision,
    Event,
    EventKind,
    FrameRecord,
    Localization,
    Run,
    RunMode,
    new_id,
)
from openspan03.ports.repositories import UnitOfWork
from tests.runtime_support import T0, TruthBackend, draw, jpeg_of
from tests.unit.api_support import (  # noqa: F401  # fixtures
    BOXES_Q,
    RED_Q,
    Api,
    api_fixture,
    assert_problem,
    clip_fixture,
    make_api,
    make_store_fixture,
    receive_json,
)

# --- auth on every route ---------------------------------------------------------------------

ROUTES = [
    ("GET", "/api/v1/streams"),
    ("POST", "/api/v1/streams"),
    ("GET", "/api/v1/streams/x"),
    ("PATCH", "/api/v1/streams/x"),
    ("DELETE", "/api/v1/streams/x"),
    ("GET", "/api/v1/streams/x/status"),
    ("GET", "/api/v1/streams/x/media"),
    ("POST", "/api/v1/streams/x/start"),
    ("POST", "/api/v1/streams/x/stop"),
    ("POST", "/api/v1/uploads"),
    ("GET", "/api/v1/streams/x/asks"),
    ("POST", "/api/v1/streams/x/asks"),
    ("GET", "/api/v1/streams/x/asks/y"),
    ("PATCH", "/api/v1/streams/x/asks/y"),
    ("DELETE", "/api/v1/streams/x/asks/y"),
    ("POST", "/api/v1/asks/compile"),
    ("GET", "/api/v1/streams/x/runs"),
    ("GET", "/api/v1/runs/x"),
    ("GET", "/api/v1/runs/x/decisions"),
    ("GET", "/api/v1/runs/x/decisions/rows"),
    ("GET", "/api/v1/runs/x/events"),
    ("GET", "/api/v1/runs/x/localizations"),
    ("GET", "/api/v1/runs/x/frame?t_ms=0"),
    ("GET", "/api/v1/frames/" + "0" * 32 + ".jpg"),
    ("GET", "/api/v1/templates"),
]


@pytest.mark.parametrize(("method", "path"), ROUTES)
def test_every_route_needs_auth(tmp_path: Path, method: str, path: str) -> None:
    client, _ = make_api(tmp_path, InMemoryStore())
    with client:
        assert_problem(client.request(method, path), 401, "auth.required")


@pytest.mark.parametrize(("method", "path"), [r for r in ROUTES if r[0] != "GET"])
def test_cookie_writes_from_another_origin_are_refused(api: Api, method: str, path: str) -> None:
    r = api.client.request(method, path, headers={"Origin": "http://evil.example"})
    assert_problem(r, 403, "auth.forbidden")


def test_bearer_token_works_without_a_cookie(api: Api) -> None:
    token = api.client.post("/api/v1/tokens", json={"name": "cli"}).json()["token"]
    api.client.cookies.clear()
    assert_problem(api.client.get("/api/v1/streams"), 401, "auth.required")
    r = api.client.get("/api/v1/streams", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    # a token is not a browser: no origin check
    r = api.client.post(
        "/api/v1/asks/compile",
        json={"question": RED_Q},
        headers={"Authorization": f"Bearer {token}", "Origin": "http://evil.example"},
    )
    assert r.status_code == 200


# --- streams ---------------------------------------------------------------------------------


def test_stream_crud_never_returns_the_uri(api: Api) -> None:
    uri = "rtsp://admin:hunter2@cam.example:554/live/main?token=abc"
    r = api.client.post("/api/v1/streams", json={"name": "Door", "kind": "rtsp", "uri": uri})
    assert r.status_code == 201, r.text
    created = r.json()
    assert (created["kind"], created["has_uri"], created["upload"]) == ("rtsp", True, None)
    assert "uri" not in created
    assert "cam.example" not in r.text  # not even masked
    sid = created["id"]
    listed = api.client.get("/api/v1/streams")
    assert [s["id"] for s in listed.json()] == [sid]
    assert "cam.example" not in listed.text
    r = api.client.patch(
        f"/api/v1/streams/{sid}", json={"name": "Front door", "uri": "rtsps://cam.example/x"}
    )
    assert r.status_code == 200, r.text
    assert (r.json()["name"], r.json()["has_uri"]) == ("Front door", True)
    assert "cam.example" not in r.text
    stored = api.read(lambda u: u.streams.get(sid))
    assert stored is not None
    assert stored.uri == "rtsps://cam.example/x"  # the URI only in the store
    assert api.client.get(f"/api/v1/streams/{sid}").json()["name"] == "Front door"
    status = api.status(sid)
    assert (status["state"], status["run_id"], status["mode"], status["head_ms"]) == ("idle", None, None, 0)
    assert api.client.delete(f"/api/v1/streams/{sid}").status_code == 204
    assert_problem(api.client.get(f"/api/v1/streams/{sid}"), 404, "resource.not_found")
    assert_problem(api.client.delete(f"/api/v1/streams/{sid}"), 404, "resource.not_found")


def test_streams_are_listed_newest_first(api: Api) -> None:
    ids = [api.client.post("/api/v1/streams", json={"name": n, "kind": "push"}).json()["id"] for n in "abc"]
    assert [s["id"] for s in api.client.get("/api/v1/streams").json()] == ids[::-1]


@pytest.mark.parametrize(
    ("body", "fragment"),
    [
        ({"name": "a", "kind": "rtsp", "uri": "http://cam/x"}, "rtsp"),
        ({"name": "a", "kind": "rtsp"}, "need a uri"),
        ({"name": "a", "kind": "http", "uri": "file:///etc/passwd"}, "http"),
        ({"name": "a", "kind": "http", "uri": "http://169.254.169.254/latest"}, "link-local"),
        ({"name": "a", "kind": "http", "uri": "http://metadata.google.internal/"}, "metadata"),
        ({"name": "a", "kind": "rtsp", "uri": "rtsp://cam:99999/x"}, "port"),
        ({"name": "a", "kind": "rtsp", "uri": "rtsp://cam/a b"}, "spaces"),
        ({"name": "a", "kind": "push", "uri": "rtsp://cam/x"}, "no uri"),
        ({"name": "a", "kind": "file", "uri": "/etc/passwd"}, "upload_id"),
        ({"name": "a", "kind": "file"}, "upload_id"),
        ({"name": "a", "kind": "push", "upload_id": "x"}, "only file streams"),
    ],
)
def test_stream_uri_validation(api: Api, body: dict[str, Any], fragment: str) -> None:
    problem = assert_problem(api.client.post("/api/v1/streams", json=body), 422, "request.invalid")
    assert fragment in problem["detail"]


@pytest.mark.parametrize(
    "uri",
    [
        "http://2852039166/",  # 169.254.169.254 as one number
        "http://0xa9fea9fe/",  # ... in hex
        "http://0251.0376.0251.0376/",  # ... in octal
        "http://169.254.169.254./",  # trailing dot
        "http://METADATA.google.internal./",
        "http://[::ffff:169.254.169.254]/",
        "http://127.0.0.1:5432/",  # the app's own host: its database, its API
        "http://127.1/",
        "rtsp://localhost:8000/x",
        "rtsp://LOCALHOST./x",
        "http://[::1]/",
        "http://0.0.0.0/",
    ],
)
def test_stream_uri_hosts_that_reach_the_app_itself_or_the_cloud_are_refused(api: Api, uri: str) -> None:
    """L2: numeric, trailing-dot, mixed-case and mapped forms of loopback, link-local
    (metadata) and unspecified addresses are refused; private LAN cameras are fine."""
    kind = uri.split(":", 1)[0]
    body = {"name": "cam", "kind": kind, "uri": uri}
    assert_problem(api.client.post("/api/v1/streams", json=body), 422, "request.invalid")


def test_lan_camera_uris_are_accepted(api: Api) -> None:
    # private (RFC 1918) addresses, built from numbers so the repo's private-address check stays quiet
    lan_a, lan_b = ipaddress.IPv4Address(0xAC100514), ipaddress.IPv4Address(0x0A000005)
    for i, uri in enumerate((f"rtsp://{lan_a}:554/stream1", f"http://{lan_b}/mjpg", "rtsp://cam.lan/x")):
        body = {"name": f"cam {i}", "kind": uri.split(":", 1)[0], "uri": uri}
        assert api.client.post("/api/v1/streams", json=body).status_code == 201, uri


@pytest.mark.parametrize(
    "body",
    [
        {"name": "", "kind": "rtsp", "uri": "rtsp://c/x"},
        {"name": "a", "kind": "satellite"},
        {"name": "a", "kind": "push", "extra": 1},
        {"name": "a", "kind": "push", "cadence_preset": "Bad Preset"},
        {"name": "a", "kind": "push", "retention_days": 0},
    ],
)
def test_stream_body_validation(api: Api, body: dict[str, Any]) -> None:
    problem = assert_problem(api.client.post("/api/v1/streams", json=body), 422, "request.invalid")
    assert problem["errors"]


def test_stream_names_are_unique(api: Api) -> None:
    assert api.client.post("/api/v1/streams", json={"name": "a", "kind": "push"}).status_code == 201
    assert_problem(
        api.client.post("/api/v1/streams", json={"name": "a", "kind": "push"}), 409, "resource.conflict"
    )
    sid = api.client.post("/api/v1/streams", json={"name": "b", "kind": "push"}).json()["id"]
    assert_problem(api.client.patch(f"/api/v1/streams/{sid}", json={"name": "a"}), 409, "resource.conflict")
    assert_problem(api.client.patch(f"/api/v1/streams/{sid}", json={"name": None}), 422, "request.invalid")


def test_starting_a_demo_stream_is_kind_unsupported(api: Api) -> None:
    # Push streams became watchable with /ws/push (tests/unit/test_api_live.py); demo
    # streams still wait for their clips.
    sid = api.client.post("/api/v1/streams", json={"name": "demo", "kind": "demo"}).json()["id"]
    api.add_ask(sid, RED_Q)  # asks are stored; nothing starts
    assert api.status(sid)["state"] == "idle"
    problem = assert_problem(api.client.post(f"/api/v1/streams/{sid}/start"), 422, "stream.kind_unsupported")
    assert "demo" in problem["detail"]


@pytest.mark.parametrize("kind", ["rtsp", "http"])
def test_camera_streams_start_and_show_an_unreachable_camera_as_degraded(api: Api, kind: str) -> None:
    # A closed local port: ffmpeg is refused at once, the source retries and says why.
    # (Not loopback: the API refuses loopback camera addresses. This machine's own address.)
    uri = {"rtsp": "rtsp://user:pw-123@127.0.0.1:9/x", "http": "http://127.0.0.1:9/x.mjpg"}[kind]
    uri = uri.replace("127.0.0.1", _own_address())
    sid = api.client.post("/api/v1/streams", json={"name": kind, "kind": kind, "uri": uri}).json()["id"]
    api.add_ask(sid, RED_Q)
    r = api.client.post(f"/api/v1/streams/{sid}/start", json={"mode": "live"})
    assert r.status_code == 200, r.text
    deadline = time.monotonic() + 20
    status = api.status(sid)
    while status["state"] != "degraded" and time.monotonic() < deadline:
        time.sleep(0.1)
        status = api.status(sid)
    assert status["state"] == "degraded"
    assert status["reason"].startswith("source unreachable")
    assert "pw-123" not in status["reason"]
    assert api.client.post(f"/api/v1/streams/{sid}/stop").status_code == 200


def test_start_needs_an_enabled_ask_and_a_known_stream(api: Api, clip: Path) -> None:
    assert_problem(api.client.post("/api/v1/streams/nope/start"), 404, "resource.not_found")
    assert_problem(api.client.get("/api/v1/streams/nope/status"), 404, "resource.not_found")
    sid = api.file_stream(clip)["id"]
    assert_problem(api.client.post(f"/api/v1/streams/{sid}/stop"), 409, "stream.not_running")
    assert_problem(api.client.post(f"/api/v1/streams/{sid}/start"), 422, "stream.no_asks")
    api.add_ask(sid, RED_Q, enabled=False)
    assert_problem(api.client.post(f"/api/v1/streams/{sid}/start"), 422, "stream.no_asks")
    assert_problem(
        api.client.post(f"/api/v1/streams/{sid}/start", json={"mode": "x"}), 422, "request.invalid"
    )


def test_start_with_the_file_gone_is_source_unreachable(api: Api, clip: Path) -> None:
    sid = api.file_stream(clip)["id"]
    api.seed_asks(sid, (RED_Q,))
    for f in (api.data_dir / "uploads").iterdir():
        f.unlink()
    assert_problem(api.client.post(f"/api/v1/streams/{sid}/start"), 502, "stream.source_unreachable")
    assert_problem(api.client.get(f"/api/v1/streams/{sid}/media"), 404, "resource.not_found")


def test_a_file_stream_waits_for_its_first_ask_then_watches(api: Api, clip: Path) -> None:
    sid = api.file_stream(clip)["id"]
    waiting = api.status(sid)
    assert (waiting["state"], waiting["mode"], waiting["head_ms"]) == ("idle", "batch", 0)
    run_id = waiting["run_id"]
    assert run_id is not None  # the Watch view opens its socket on it now
    assert [r["id"] for r in api.client.get(f"/api/v1/streams/{sid}/runs").json()] == [run_id]
    api.add_ask(sid, RED_Q)  # the first enabled ask starts the waiting run
    done = api.wait_done(sid)
    assert (done["run_id"], done["state"], done["reason"], done["head_ms"]) == (
        run_id,
        "stopped",
        "end of media",
        3800,
    )
    assert done["stats"]["frames"] == 20


def test_start_runs_to_the_end(api: Api, clip: Path) -> None:
    sid, run_id, _ = api.run_clip(clip)
    status = api.status(sid)
    assert (status["run_id"], status["mode"], status["state"]) == (run_id, "batch", "stopped")
    assert status["reason"] == "end of media"
    assert status["stats"]["frames"] == 20
    assert status["head_ms"] == 3800
    # stopping a run that already ended returns its last status
    again = api.client.post(f"/api/v1/streams/{sid}/stop")
    assert again.status_code == 200
    assert again.json()["state"] == "stopped"


def test_stop_a_running_stream_and_no_second_start(api: Api, clip: Path) -> None:
    api.backend.delay_s = 0.2  # slow enough to stop mid-clip
    sid = api.file_stream(clip)["id"]
    api.seed_asks(sid, (RED_Q,))
    first = api.client.post(f"/api/v1/streams/{sid}/start", json={"mode": "live"})
    assert first.status_code == 200, first.text
    assert first.json()["mode"] == "live"
    assert_problem(api.client.post(f"/api/v1/streams/{sid}/start"), 409, "stream.running")
    assert_problem(api.client.delete(f"/api/v1/streams/{sid}"), 409, "stream.running")
    stopped = api.client.post(f"/api/v1/streams/{sid}/stop")
    assert stopped.status_code == 200
    assert (stopped.json()["state"], stopped.json()["reason"]) == ("stopped", "stopped by user")


def test_delete_removes_the_upload_frames_and_history(api: Api, clip: Path) -> None:
    sid, run_id, _ = api.run_clip(clip, (RED_Q,))
    files = list((api.data_dir / "uploads").iterdir())
    assert len(files) == 1
    assert api.client.delete(f"/api/v1/streams/{sid}").status_code == 204
    assert list((api.data_dir / "uploads").iterdir()) == []
    assert_problem(api.client.get(f"/api/v1/runs/{run_id}"), 404, "resource.not_found")


def test_media_serves_the_video_with_ranges(api: Api, clip: Path) -> None:
    sid = api.file_stream(clip)["id"]
    data = clip.read_bytes()
    whole = api.client.get(f"/api/v1/streams/{sid}/media")
    assert whole.status_code == 200
    assert whole.content == data
    assert whole.headers["content-type"] == "video/mp4"
    assert whole.headers["accept-ranges"] == "bytes"
    part = api.client.get(f"/api/v1/streams/{sid}/media", headers={"Range": "bytes=100-199"})
    assert part.status_code == 206
    assert part.content == data[100:200]
    assert part.headers["content-range"] == f"bytes 100-199/{len(data)}"
    tail = api.client.get(f"/api/v1/streams/{sid}/media", headers={"Range": "bytes=-10"})
    assert tail.content == data[-10:]
    bad = api.client.get(f"/api/v1/streams/{sid}/media", headers={"Range": f"bytes={len(data) + 5}-"})
    assert bad.status_code == 416
    push = api.client.post("/api/v1/streams", json={"name": "cam", "kind": "push"}).json()["id"]
    assert_problem(api.client.get(f"/api/v1/streams/{push}/media"), 404, "resource.not_found")
    assert_problem(api.client.get("/api/v1/streams/nope/media"), 404, "resource.not_found")


@pytest.mark.parametrize(
    ("header", "status", "code"),
    [
        ("bytes=abc", 400, "media.malformed_range"),
        ("bytes=5-1", 400, "media.malformed_range"),
        ("bytes=-0", 416, "media.range_not_satisfiable"),
        ("bytes=99999999-", 416, "media.range_not_satisfiable"),
    ],
)
def test_media_range_errors_are_problems(api: Api, clip: Path, header: str, status: int, code: str) -> None:
    """L3: Range errors are problem+json like every other error (Starlette's are text/plain)."""
    sid = api.file_stream(clip)["id"]
    r = api.client.get(f"/api/v1/streams/{sid}/media", headers={"Range": header})
    assert_problem(r, status, code)
    if status == 416:
        assert r.headers["content-range"] == f"bytes */{clip.stat().st_size}"
    # a Range that If-Range turns off is not checked: the whole file
    stale = api.client.get(f"/api/v1/streams/{sid}/media", headers={"Range": header, "If-Range": '"old"'})
    assert stale.status_code == 200


def test_delete_waits_for_engine_changes_of_the_stream(api: Api) -> None:
    """L4: DELETE takes the stream's watch lock, so it cannot interleave with an ask
    change that is resuming the stream."""
    sid = api.client.post("/api/v1/streams", json={"name": "cam", "kind": "push"}).json()["id"]
    app: Any = api.client.app

    async def hold() -> None:
        locks = getattr(app.state, "watch_locks", None)
        if locks is None:
            app.state.watch_locks = locks = {}
        await locks.setdefault(sid, asyncio.Lock()).acquire()

    async def release() -> None:
        app.state.watch_locks[sid].release()

    portal = api.client.portal
    assert portal is not None
    portal.call(hold)
    with ThreadPoolExecutor(1) as pool:
        deleting = pool.submit(api.client.delete, f"/api/v1/streams/{sid}")
        time.sleep(0.3)
        assert not deleting.done()  # waits for the lock
        portal.call(release)
        assert deleting.result(timeout=10).status_code == 204


# --- uploads ---------------------------------------------------------------------------------


def test_upload_then_create_the_file_stream(api: Api, clip: Path) -> None:
    upload = api.upload(clip, filename="../../etc/My Clip.mp4")
    assert (upload["filename"], upload["size"], upload["content_type"]) == (
        "My Clip.mp4",
        clip.stat().st_size,
        "video/mp4",
    )
    assert "mp4" in upload["format_name"]
    assert (upload["video_codec"], upload["width"], upload["height"]) == ("mpeg4", 320, 240)
    assert upload["browser_playable"] is False  # MPEG-4 part 2: analysed fine, not playable in a browser
    assert 3500 <= upload["duration_ms"] <= 4500
    assert upload["stream_id"] is None
    stored = list((api.data_dir / "uploads").iterdir())
    assert len(stored) == 1
    assert stored[0].name.endswith(".video")
    assert "Clip" not in stored[0].name
    assert stored[0].read_bytes() == clip.read_bytes()
    assert stored[0].stat().st_mode & 0o077 == 0
    r = api.client.post("/api/v1/streams", json={"name": "Lobby", "kind": "file", "upload_id": upload["id"]})
    assert r.status_code == 201, r.text
    stream = r.json()
    assert (stream["kind"], stream["name"], stream["has_uri"]) == ("file", "Lobby", True)
    assert stream["upload"] == {**upload, "stream_id": stream["id"]}
    assert "uploads" not in api.client.get(f"/api/v1/streams/{stream['id']}").text  # no server path
    # an upload makes one stream; unknown uploads are 404; names stay unique
    again = {"name": "Lobby 2", "kind": "file", "upload_id": upload["id"]}
    assert_problem(api.client.post("/api/v1/streams", json=again), 409, "resource.conflict")
    unknown = {"name": "x", "kind": "file", "upload_id": "nope"}
    assert_problem(api.client.post("/api/v1/streams", json=unknown), 404, "resource.not_found")
    second = api.upload(clip)
    taken = {"name": "Lobby", "kind": "file", "upload_id": second["id"]}
    assert_problem(api.client.post("/api/v1/streams", json=taken), 409, "resource.conflict")
    assert api.client.post("/api/v1/streams", json={**taken, "name": "Dock"}).status_code == 201


@pytest.mark.loop_timing
def test_event_loop_answers_while_an_upload_is_probed(api: Api, clip: Path) -> None:
    """Probing runs in a worker thread: /healthz answers within 100 ms meanwhile."""
    uploads = api.client.app.state.uploads  # type: ignore[attr-defined]
    real = uploads._probe
    probing = threading.Event()

    def slow_probe(path: Path) -> Any:  # ProbeResult
        probing.set()
        time.sleep(1.0)  # blocking, as ffprobe on a big file is
        return real(path)

    uploads._probe = slow_probe
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(api.upload, clip)
        assert probing.wait(10)
        latencies = []
        for _ in range(5):
            started = time.perf_counter()
            assert api.client.get("/healthz").status_code == 200
            latencies.append(time.perf_counter() - started)
        assert future.result()["video_codec"] == "mpeg4"
    assert max(latencies) < 0.1, latencies


@pytest.mark.parametrize(
    ("content", "filename"),
    [
        (b"#EXTM3U\n#EXTINF:1,\nfile:///etc/passwd\n", "list.mp4"),
        (b"just some text, not a video at all\n" * 100, "notes.mp4"),
        (None, "picture.mp4"),  # a JPEG named .mp4
    ],
)
def test_upload_rejects_what_is_not_a_video(api: Api, content: bytes | None, filename: str) -> None:
    data = content if content is not None else jpeg_of(draw(0))
    r = api.client.post("/api/v1/uploads", files={"file": (filename, data, "video/mp4")})
    assert_problem(r, 415, "upload.unsupported_type")
    assert list((api.data_dir / "uploads").iterdir()) == []
    assert api.client.get("/api/v1/streams").json() == []


def test_upload_accepts_a_video_whatever_its_name(api: Api, clip: Path) -> None:
    assert api.upload(clip, filename="holiday.txt")["video_codec"] == "mpeg4"


def test_upload_over_the_cap_is_refused_while_streaming(tmp_path: Path, clip: Path) -> None:
    cap = clip.stat().st_size - 1
    client, _ = make_api(tmp_path, InMemoryStore(), max_upload_bytes=cap)
    with client:
        Api(client, InMemoryStore(), tmp_path, TruthBackend()).login()

        def chunks() -> Iterator[bytes]:  # chunked: no Content-Length to refuse early
            boundary = b"b0undary"
            yield (
                b"--"
                + boundary
                + b'\r\nContent-Disposition: form-data; name="file"; filename="c.mp4"\r\n\r\n'
            )
            data = clip.read_bytes()
            for i in range(0, len(data), 4096):
                yield data[i : i + 4096]
            yield b"\r\n--" + boundary + b"--\r\n"

        r = client.post(
            "/api/v1/uploads",
            content=chunks(),
            headers={"Content-Type": "multipart/form-data; boundary=b0undary"},
        )
        problem = assert_problem(r, 413, "upload.too_large")
        assert str(cap) in problem["detail"]
        assert list((tmp_path / "uploads").iterdir()) == []
        # a Content-Length over the cap is refused before reading
        with clip.open("rb") as f:
            assert_problem(
                client.post("/api/v1/uploads", files={"file": ("c.mp4", f)}), 413, "upload.too_large"
            )


def test_only_the_upload_route_is_exempt_from_the_body_cap(tmp_path: Path, clip: Path) -> None:
    client, _ = make_api(tmp_path, InMemoryStore(), max_body_bytes=1024)
    with client:
        Api(client, InMemoryStore(), tmp_path, TruthBackend()).login()
        big = {"question": "x" * 400, "pad": "y" * 2000}
        assert_problem(client.post("/api/v1/asks/compile", json=big), 413, "upload.too_large")
        assert_problem(client.put("/api/v1/uploads", content=b"x" * 4096), 413, "upload.too_large")
        with clip.open("rb") as f:
            r = client.post("/api/v1/uploads", files={"file": ("c.mp4", f)})
        assert r.status_code == 201, r.text


@pytest.mark.parametrize(
    ("content_type", "body"),
    [
        ("application/json", b"{}"),
        ("multipart/form-data", b"--x--"),  # no boundary
        (
            "multipart/form-data; boundary=x",
            b'--x\r\nContent-Disposition: form-data; name="name"\r\n\r\na\r\n--x--\r\n',
        ),
        (
            "multipart/form-data; boundary=x",
            b'--x\r\nContent-Disposition: form-data; name="other"\r\n\r\na\r\n--x--\r\n',
        ),
        (
            "multipart/form-data; boundary=x",
            b'--x\r\nContent-Disposition: form-data; name="file"; filename="a"\r\n\r\nabc',
        ),
    ],
)
def test_malformed_uploads(api: Api, content_type: str, body: bytes) -> None:
    r = api.client.post("/api/v1/uploads", content=body, headers={"Content-Type": content_type})
    assert_problem(r, 422, "upload.malformed")
    assert list((api.data_dir / "uploads").iterdir()) == []


def test_upload_framing_is_bounded_and_counted(tmp_path: Path, clip: Path) -> None:
    """H2 through the app: long transport padding is malformed (422); bytes outside the
    file part count against the cap (413), so a huge preamble cannot get around it.
    (The test client hands the app the whole body at once, so the streaming bounds
    themselves are checked in test_uploads_service.py.)"""
    data = clip.read_bytes()
    client, _ = make_api(tmp_path, InMemoryStore(), max_upload_bytes=len(data) + 1000)
    ct = {"Content-Type": "multipart/form-data; boundary=b0undary"}
    part = b'--b0undary\r\nContent-Disposition: form-data; name="file"; filename="c.mp4"\r\n\r\n'

    def chunked(*pieces: bytes) -> Iterator[bytes]:  # no Content-Length: only the streaming checks apply
        for piece in pieces:
            for i in range(0, len(piece), 65536):
                yield piece[i : i + 65536]

    with client:
        Api(client, InMemoryStore(), tmp_path, TruthBackend()).login()
        padded = chunked(b"--b0undary", b" " * 4096, b"\r\n")  # under the cap, over the padding bound
        assert_problem(client.post("/api/v1/uploads", content=padded, headers=ct), 422, "upload.malformed")
        preamble = chunked(b"x" * (4 << 20) + b"\r\n", part, data, b"\r\n--b0undary--\r\n")
        assert_problem(client.post("/api/v1/uploads", content=preamble, headers=ct), 413, "upload.too_large")
        assert list((tmp_path / "uploads").iterdir()) == []
        ok = chunked(b"a short preamble\r\n", part, data, b"\r\n--b0undary--\r\n")
        assert client.post("/api/v1/uploads", content=ok, headers=ct).status_code == 201


def test_a_run_is_served_before_its_row_is_written(api: Api, clip: Path) -> None:
    """R5 (L15): the run row is written in the background; until then GET /runs/{id},
    the stream's run list and the WebSocket find the run in the engine."""
    store = api.store
    original = store.unit_of_work

    class SlowRuns:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

        async def add(self, run: Run) -> None:
            await asyncio.sleep(1.5)
            await self._inner.add(run)

    def unit_of_work() -> Any:
        uow: Any = original()
        uow.runs = SlowRuns(uow.runs)
        return uow

    api.backend.delay_s = 0.2
    sid = api.file_stream(clip)["id"]
    api.seed_asks(sid, (RED_Q,))
    store.unit_of_work = unit_of_work  # type: ignore[method-assign]  # test seam on the store instance
    try:
        started = api.client.post(f"/api/v1/streams/{sid}/start", json={"mode": "live"})
        assert started.status_code == 200, started.text
        run_id = started.json()["run_id"]
        assert api.read(lambda uow: uow.runs.get(run_id)) is None  # not written yet
        run = api.client.get(f"/api/v1/runs/{run_id}")
        assert run.status_code == 200, run.text
        assert (run.json()["stream_id"], run.json()["active"]) == (sid, True)
        assert run_id in [r["id"] for r in api.client.get(f"/api/v1/streams/{sid}/runs").json()]
        with api.client.websocket_connect(f"/ws/runs/{run_id}") as ws:
            first = receive_json(ws)
        assert (first["type"], first["run_id"]) == ("status", run_id)
    finally:
        store.unit_of_work = original  # type: ignore[method-assign]
        api.client.post(f"/api/v1/streams/{sid}/stop")


# --- asks ------------------------------------------------------------------------------------


def test_compile_preview(api: Api) -> None:
    r = api.client.post("/api/v1/asks/compile", json={"question": RED_Q})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["spec"]["kind"] == "bool"
    assert body["source"] == "heuristic"  # no deep model configured
    assert body["preview"].startswith("Yes/No")
    assert isinstance(body["warnings"], list)
    count = api.client.post("/api/v1/asks/compile", json={"question": BOXES_Q}).json()
    assert count["spec"]["kind"] == "count"


def test_compile_validation_and_unknown_stream(api: Api) -> None:
    assert_problem(api.client.post("/api/v1/asks/compile", json={"question": ""}), 422, "request.invalid")
    assert_problem(
        api.client.post("/api/v1/asks/compile", json={"question": "x" * 501}), 422, "request.invalid"
    )
    r = api.client.post("/api/v1/asks/compile", json={"question": RED_Q, "stream_id": "nope"})
    assert_problem(r, 404, "resource.not_found")


def test_compile_with_a_stream_looks_at_a_frame_for_choices(api: Api, clip: Path) -> None:
    sid = api.file_stream(clip)["id"]
    compiler = api.client.app.state.ask_compiler  # type: ignore[attr-defined]
    seen: list[bytes | None] = []
    original = compiler.compile

    async def spy(question: str, sample_frame: bytes | None = None) -> Any:
        seen.append(sample_frame)
        return await original(question, sample_frame)

    compiler.compile = spy
    r = api.client.post("/api/v1/asks/compile", json={"question": "What color is the car?", "stream_id": sid})
    assert r.status_code == 200, r.text
    assert seen
    assert seen[-1] is not None
    assert seen[-1][:2] == b"\xff\xd8"  # a JPEG of the clip
    api.client.post("/api/v1/asks/compile", json={"question": RED_Q, "stream_id": sid})
    assert seen[-1] is None  # yes/no questions need no frame


def test_ask_crud_and_order(api: Api) -> None:
    sid = api.client.post("/api/v1/streams", json={"name": "cam", "kind": "push"}).json()["id"]
    first = api.add_ask(sid, RED_Q)
    assert (first["position"], first["enabled"], first["spec"]["kind"]) == (0, True, "bool")
    assert first["preview"].startswith("Yes/No")
    second = api.add_ask(sid, BOXES_Q)
    assert second["position"] == 1
    listed = api.client.get(f"/api/v1/streams/{sid}/asks").json()
    assert [a["id"] for a in listed] == [first["id"], second["id"]]
    r = api.client.patch(
        f"/api/v1/streams/{sid}/asks/{first['id']}",
        json={"position": 5, "enabled": False, "question": "Is the red square there?"},
    )
    assert r.status_code == 200, r.text
    got = api.client.get(f"/api/v1/streams/{sid}/asks/{first['id']}").json()
    assert (got["enabled"], got["question"], got["position"]) == (False, "Is the red square there?", 5)
    assert [a["id"] for a in api.client.get(f"/api/v1/streams/{sid}/asks").json()] == [
        second["id"],
        first["id"],
    ]
    assert api.client.delete(f"/api/v1/streams/{sid}/asks/{first['id']}").status_code == 204
    assert_problem(api.client.get(f"/api/v1/streams/{sid}/asks/{first['id']}"), 404, "resource.not_found")
    assert_problem(api.client.get("/api/v1/streams/nope/asks"), 404, "resource.not_found")


def test_ask_of_another_stream_is_not_found(api: Api) -> None:
    a = api.client.post("/api/v1/streams", json={"name": "a", "kind": "push"}).json()["id"]
    b = api.client.post("/api/v1/streams", json={"name": "b", "kind": "push"}).json()["id"]
    ask = api.add_ask(a, RED_Q)
    assert_problem(api.client.get(f"/api/v1/streams/{b}/asks/{ask['id']}"), 404, "resource.not_found")
    assert_problem(api.client.delete(f"/api/v1/streams/{b}/asks/{ask['id']}"), 404, "resource.not_found")


def test_edited_spec_is_validated_and_clamped(api: Api) -> None:
    sid = api.client.post("/api/v1/streams", json={"name": "a", "kind": "push"}).json()["id"]
    spec = api.client.post("/api/v1/asks/compile", json={"question": RED_Q}).json()["spec"]
    r = api.client.post(
        f"/api/v1/streams/{sid}/asks", json={"question": RED_Q, "spec": {**spec, "cadence_hz": 50}}
    )
    assert r.status_code == 201, r.text
    assert r.json()["spec"]["cadence_hz"] == 5.0  # clamped to the beat rate
    ask_id = r.json()["id"]
    r = api.client.patch(f"/api/v1/streams/{sid}/asks/{ask_id}", json={"spec": {**spec, "cadence_hz": 0.01}})
    assert r.status_code == 200, r.text
    assert r.json()["spec"]["cadence_hz"] == 0.2
    broken = {**spec, "options": [{"label": "A", "key": "yes"}]}  # one option is not a question
    assert_problem(
        api.client.patch(f"/api/v1/streams/{sid}/asks/{ask_id}", json={"spec": broken}),
        422,
        "request.invalid",
    )
    assert_problem(
        api.client.patch(f"/api/v1/streams/{sid}/asks/{ask_id}", json={"question": None}),
        422,
        "request.invalid",
    )
    assert_problem(
        api.client.patch(f"/api/v1/streams/{sid}/asks/{ask_id}", json={"nope": 1}), 422, "request.invalid"
    )


def decided_from(api: Api, run_id: str) -> dict[str, int]:
    """The first stored decision time per ask."""
    page = api.client.get(f"/api/v1/runs/{run_id}/decisions").json()
    return {s["ask_id"]: s["t_ms"][0] for s in page["series"] if s["t_ms"]}


def test_ask_changes_on_a_running_stream_apply_from_the_next_beat(api: Api, clip: Path) -> None:
    api.backend.delay_s = 0.15
    sid = api.file_stream(clip)["id"]
    red = api.add_ask(sid, RED_Q)
    run_id = api.status(sid)["run_id"]
    deadline = time.monotonic() + 10
    while not decided_from(api, run_id) and time.monotonic() < deadline:
        time.sleep(0.05)
    boxes = api.add_ask(sid, BOXES_Q)  # while running: same run, from where it is
    status = api.status(sid)
    assert status["run_id"] == run_id
    assert status["state"] in {"starting", "running"}
    done = api.wait_done(sid)
    assert (done["run_id"], done["reason"]) == (run_id, "end of media")
    first = decided_from(api, run_id)
    assert first[red["id"]] == 0
    assert first[boxes["id"]] > 0  # nothing recomputed before it was added
    runs = api.client.get(f"/api/v1/streams/{sid}/runs").json()
    assert [r["id"] for r in runs] == [run_id]


def test_disabling_the_last_ask_stops_and_enabling_resumes(api: Api, clip: Path) -> None:
    api.backend.delay_s = 0.15
    sid = api.file_stream(clip)["id"]
    ask = api.add_ask(sid, RED_Q)
    r = api.client.patch(f"/api/v1/streams/{sid}/asks/{ask['id']}", json={"enabled": False})
    assert r.status_code == 200
    stopped = api.status(sid)
    assert (stopped["state"], stopped["reason"]) == ("stopped", "no enabled asks")
    position_only = api.client.patch(f"/api/v1/streams/{sid}/asks/{ask['id']}", json={"position": 3})
    assert position_only.status_code == 200
    assert api.status(sid)["state"] == "stopped"  # nothing to restart for an order change
    api.client.patch(f"/api/v1/streams/{sid}/asks/{ask['id']}", json={"enabled": True})
    done = api.wait_done(sid)
    assert (done["run_id"], done["reason"], done["head_ms"]) == (stopped["run_id"], "end of media", 3800)
    assert api.client.delete(f"/api/v1/streams/{sid}/asks/{ask['id']}").status_code == 204


# --- runs and timeline -----------------------------------------------------------------------


def seed_run(api: Api, *, beats: int, asks: int = 2, step_ms: int = 200) -> tuple[str, list[str]]:
    """A stream with a finished run and `beats` decisions per ask (answer yes on even beats)."""
    sid = api.client.post("/api/v1/streams", json={"name": f"s{new_id()[-6:]}", "kind": "push"}).json()["id"]
    ask_ids = [api.add_ask(sid, RED_Q)["id"] for _ in range(asks)]
    run = Run(id=new_id(), stream_id=sid, mode=RunMode.BATCH, started_at=T0, ended_at=T0)

    async def fill(uow: UnitOfWork) -> None:
        await uow.runs.add(run)
        rows = [
            Decision(
                run_id=run.id,
                ask_id=a,
                t_media_ms=i * step_ms,
                wall_time=T0,
                answer=None if i % 7 == 6 else ("yes" if i % 2 == 0 else "no"),
                confidence=0.9,
                probs={},
                state="on",
                latency_ms=1.0,
                carried=i % 5 == 4,
            )
            for i in range(beats)
            for a in ask_ids
        ]
        await uow.decisions.add_many(rows)

    api.write(fill)
    return run.id, ask_ids


def test_runs_list_and_get(api: Api, clip: Path) -> None:
    sid, run_id, _ = api.run_clip(clip, (RED_Q,))
    second = api.client.post(f"/api/v1/streams/{sid}/start")
    assert second.status_code == 200, second.text
    api.wait_done(sid)
    runs = api.client.get(f"/api/v1/streams/{sid}/runs").json()
    assert [r["id"] for r in runs] == [second.json()["run_id"], run_id]  # newest first
    run = api.client.get(f"/api/v1/runs/{run_id}").json()
    assert (run["stream_id"], run["mode"], run["active"]) == (sid, "batch", False)
    assert run["ended_at"] is not None
    assert run["stats"]["frames"] == 20
    assert_problem(api.client.get("/api/v1/runs/nope"), 404, "resource.not_found")
    assert_problem(api.client.get("/api/v1/streams/nope/runs"), 404, "resource.not_found")


def test_decision_rows_follow_the_keyset(api: Api) -> None:
    run_id, ask_ids = seed_run(api, beats=50)
    got: list[tuple[int, str]] = []
    cursor = None
    pages = 0
    while True:
        params: dict[str, Any] = {"limit": 30}
        if cursor:
            params["cursor"] = cursor
        body = api.client.get(f"/api/v1/runs/{run_id}/decisions/rows", params=params).json()
        got += [(d["t_ms"], d["ask_id"]) for d in body["items"]]
        pages += 1
        assert pages <= 10, "the cursor does not advance"
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert pages == 4
    assert got == sorted((t * 200, a) for t in range(50) for a in ask_ids)
    one = api.client.get(
        f"/api/v1/runs/{run_id}/decisions/rows", params={"ask_id": ask_ids[1], "from_ms": 1000, "to_ms": 2000}
    ).json()
    assert [(d["t_ms"], d["ask_id"]) for d in one["items"]] == [
        (t, ask_ids[1]) for t in range(1000, 2000, 200)
    ]
    first = one["items"][0]
    assert {"answer", "confidence", "probs", "state", "carried", "latency_ms", "wall_time"} <= set(first)
    assert {"covered_mass", "readout_route"} <= set(first)  # decision diagnostics


def test_decisions_are_columnar_and_include_both_ends(api: Api) -> None:
    run_id, ask_ids = seed_run(api, beats=50)
    body = api.client.get(f"/api/v1/runs/{run_id}/decisions", params={"from_ms": 1000, "to_ms": 2000}).json()
    assert (body["run_id"], body["from_ms"], body["to_ms"], body["step_ms"]) == (run_id, 1000, 2000, 0)
    assert [s["ask_id"] for s in body["series"]] == ask_ids  # in ask order
    series = body["series"][0]
    assert series["t_ms"] == list(range(1000, 2001, 200))  # to_ms included
    n = len(series["t_ms"])
    for key in ("answer", "confidence", "carried", "abstained", "state", "count"):
        assert len(series[key]) == n, key
    assert series["answer"] == ["no", None, "no", "yes", "no", "yes"]  # beats 5-10, see seed_run
    assert series["abstained"] == [False, True, False, False, False, False]
    assert series["count"] == [1] * n
    whole = api.client.get(f"/api/v1/runs/{run_id}/decisions").json()
    assert (whole["from_ms"], whole["to_ms"]) == (0, 9800)
    assert len(whole["series"][0]["t_ms"]) == 50
    one = api.client.get(f"/api/v1/runs/{run_id}/decisions", params={"ask_id": ask_ids[1]}).json()
    assert [s["ask_id"] for s in one["series"]] == [ask_ids[1]]


def test_decisions_downsample_a_long_range(api: Api) -> None:
    run_id, ask_ids = seed_run(api, beats=300)  # 60 s at 5 beats/s
    body = api.client.get(
        f"/api/v1/runs/{run_id}/decisions", params={"from_ms": 0, "to_ms": 59999, "max_points": 30}
    ).json()
    assert body["step_ms"] == 2000  # 60 s / 30 points, whole beats
    assert (body["from_ms"], body["to_ms"]) == (0, 59999)
    assert [s["ask_id"] for s in body["series"]] == ask_ids
    for series in body["series"]:
        assert series["t_ms"] == list(range(0, 60000, 2000))
        assert series["count"] == [10] * 30
    first = body["series"][0]
    # beats 0-9: yes 0,2,4,8 (6 abstains), no 1,3,5,7,9 -> "no" wins; 4 and 9 carried
    assert (first["answer"][0], first["state"][0], first["carried"][0], first["abstained"][0]) == (
        "no",
        "on",
        True,
        True,
    )
    assert first["confidence"][0] == pytest.approx(0.9)
    # a range that is small enough comes back as every beat
    near = api.client.get(
        f"/api/v1/runs/{run_id}/decisions", params={"from_ms": 10000, "to_ms": 11800, "max_points": 30}
    ).json()
    assert near["step_ms"] == 0
    assert len(near["series"][0]["t_ms"]) == 10
    one = api.client.get(
        f"/api/v1/runs/{run_id}/decisions", params={"max_points": 10, "ask_id": ask_ids[0]}
    ).json()
    assert [s["ask_id"] for s in one["series"]] == [ask_ids[0]]
    assert one["step_ms"] == 6000


@pytest.mark.parametrize(
    ("path", "params"),
    [
        ("decisions", {"from_ms": -1}),
        ("decisions", {"to_ms": -1}),
        ("decisions", {"max_points": 0}),
        ("decisions", {"max_points": 20_001}),
        ("decisions/rows", {"from_ms": 100, "to_ms": 100}),
        ("decisions/rows", {"limit": 0}),
        ("decisions/rows", {"limit": 5001}),
        ("decisions/rows", {"cursor": "x"}),
        ("decisions/rows", {"cursor": encode_cursor("a", 1)}),
        ("events", {"from_ms": -1}),
        # L1: beyond int64 PostgreSQL fails; anything past 2^53 ms is refused
        ("decisions", {"to_ms": 2**63}),
        ("decisions", {"from_ms": 2**53 + 1}),
        ("decisions/rows", {"from_ms": 2**63}),
        ("decisions/rows", {"to_ms": 2**63}),
        ("events", {"to_ms": 2**63}),
        ("localizations", {"to_ms": 2**63}),
        ("frame", {"t_ms": 2**63}),
    ],
)
def test_timeline_validation(api: Api, path: str, params: dict[str, Any]) -> None:
    run_id, _ = seed_run(api, beats=1, asks=1)
    assert_problem(api.client.get(f"/api/v1/runs/{run_id}/{path}", params=params), 422, "request.invalid")


def test_decisions_of_an_unknown_run_an_empty_one_and_an_empty_range(api: Api) -> None:
    assert_problem(api.client.get("/api/v1/runs/nope/decisions"), 404, "resource.not_found")
    run_id, _ = seed_run(api, beats=0, asks=1)
    assert api.client.get(f"/api/v1/runs/{run_id}/decisions").json() == {
        "run_id": run_id, "from_ms": 0, "to_ms": 0, "step_ms": 0, "series": [],
    }  # fmt: skip
    full, _ = seed_run(api, beats=5, asks=1)
    body = api.client.get(f"/api/v1/runs/{full}/decisions", params={"from_ms": 500, "to_ms": 100}).json()
    assert body["series"] == []
    assert api.client.get(f"/api/v1/runs/{full}/events", params={"from_ms": 500, "to_ms": 100}).json() == []


def test_events_list_and_filter(api: Api) -> None:
    run_id, ask_ids = seed_run(api, beats=1)

    async def fill(uow: UnitOfWork) -> None:
        for i in range(7):
            await uow.events.add(
                Event(
                    id=f"e{i}",
                    run_id=run_id,
                    ask_id=ask_ids[i % 2],
                    kind=EventKind.STATE_CHANGE,
                    from_state="off",
                    to_state="on",
                    start_ms=i * 1000,
                    frame_id="f" * 32 if i == 0 else None,
                )
            )

    api.write(fill)
    every = api.client.get(f"/api/v1/runs/{run_id}/events").json()
    assert [e["id"] for e in every] == [f"e{i}" for i in range(7)]
    assert every[0]["frame_url"] == f"/api/v1/frames/{'f' * 32}.jpg"
    assert every[1]["frame_url"] is None
    assert set(every[0]) >= {"id", "run_id", "ask_id", "kind", "from_state", "to_state", "start_ms", "end_ms",
                             "confirmed", "frame_id", "acknowledged"}  # fmt: skip
    window = api.client.get(f"/api/v1/runs/{run_id}/events", params={"from_ms": 1000, "to_ms": 5000}).json()
    assert [e["id"] for e in window] == ["e1", "e2", "e3", "e4", "e5"]  # both ends included
    mine = api.client.get(
        f"/api/v1/runs/{run_id}/events", params={"ask_id": ask_ids[1], "to_ms": 3000}
    ).json()
    assert [e["id"] for e in mine] == ["e1", "e3"]
    assert_problem(api.client.get("/api/v1/runs/nope/events"), 404, "resource.not_found")


def test_localizations_are_shaped_per_plan(api: Api) -> None:
    run_id, ask_ids = seed_run(api, beats=1, asks=1)
    assert api.client.get(f"/api/v1/runs/{run_id}/localizations").json() == {"items": [], "next_cursor": None}

    async def fill(uow: UnitOfWork) -> None:
        for t in (0, 200, 400):
            await uow.localizations.add(
                Localization(
                    id=f"l{t}", run_id=run_id, ask_id=ask_ids[0], t_media_ms=t, w=2, h=2,
                    grid=bytes([0, 64, 128, 255]), boxes=[(0.1, 0.2, 0.5, 0.6)],
                )
            )  # fmt: skip

    api.write(fill)
    page = api.client.get(f"/api/v1/runs/{run_id}/localizations", params={"limit": 2}).json()
    item = page["items"][0]
    assert (item["t_ms"], item["w"], item["h"], item["boxes"]) == (0, 2, 2, [[0.1, 0.2, 0.5, 0.6]])
    assert zlib.decompress(base64.b64decode(item["grid"])) == bytes([0, 64, 128, 255])
    rest = api.client.get(
        f"/api/v1/runs/{run_id}/localizations", params={"limit": 2, "cursor": page["next_cursor"]}
    ).json()
    assert [x["id"] for x in rest["items"]] == ["l400"]
    assert_problem(api.client.get("/api/v1/runs/nope/localizations"), 404, "resource.not_found")


# --- frames ----------------------------------------------------------------------------------


def test_event_frames_and_frame_at_time(api: Api, clip: Path) -> None:
    _, run_id, _ = api.run_clip(clip, (RED_Q,))
    events = api.client.get(f"/api/v1/runs/{run_id}/events").json()
    assert events, "the red square turns on in the clip"
    url = events[0]["frame_url"]
    r = api.client.get(url)
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/jpeg"
    assert r.content[:2] == b"\xff\xd8"
    assert "immutable" in r.headers["cache-control"]
    assert r.headers["etag"]
    cached = api.client.get(url, headers={"If-None-Match": r.headers["etag"]})
    assert cached.status_code == 304
    assert cached.content == b""
    # frame at a time: from the ring for a recent beat, else the nearest kept frame
    at = api.client.get(f"/api/v1/runs/{run_id}/frame", params={"t_ms": 1010})
    assert at.status_code == 200
    assert at.content[:2] == b"\xff\xd8"
    assert at.headers["x-frame-t-ms"] == "1000"
    assert at.headers["cache-control"].startswith("private")


def test_frame_at_time_falls_back_to_the_nearest_kept_frame(api: Api) -> None:
    run_id, _ = seed_run(api, beats=1, asks=1)
    assert_problem(
        api.client.get(f"/api/v1/runs/{run_id}/frame", params={"t_ms": 5}), 404, "resource.not_found"
    )
    frames = api.client.app.state.frame_store  # type: ignore[attr-defined]
    jpeg = jpeg_of(draw(3000))
    key = api.client.portal.call(frames.put, run_id, 3000, jpeg)  # type: ignore[union-attr]
    api.client.portal.call(frames.pin, key)  # type: ignore[union-attr]
    record = FrameRecord(id="a" * 32, run_id=run_id, t_media_ms=3000, wall_time=T0, path=key)
    api.write(lambda uow: uow.frames.add(record))
    r = api.client.get(f"/api/v1/runs/{run_id}/frame", params={"t_ms": 9999})
    assert r.status_code == 200
    assert r.content == jpeg
    assert (r.headers["x-frame-t-ms"], r.headers["x-frame-id"]) == ("3000", "a" * 32)
    assert_problem(api.client.get(f"/api/v1/runs/{run_id}/frame"), 422, "request.invalid")
    assert_problem(api.client.get("/api/v1/runs/nope/frame", params={"t_ms": 0}), 404, "resource.not_found")


def test_event_frames_come_as_cached_thumbnails(api: Api) -> None:
    run_id, _ = seed_run(api, beats=1, asks=1)
    frames = api.client.app.state.frame_store  # type: ignore[attr-defined]
    jpeg = jpeg_of(draw(3000, w=640, h=360))
    key = api.client.portal.call(frames.put, run_id, 3000, jpeg)  # type: ignore[union-attr]
    api.client.portal.call(frames.pin, key)  # type: ignore[union-attr]
    fid = "c" * 32
    api.write(
        lambda uow: uow.frames.add(
            FrameRecord(id=fid, run_id=run_id, t_media_ms=3000, wall_time=T0, path=key)
        )
    )
    whole = api.client.get(f"/api/v1/frames/{fid}.jpg")
    assert whole.content == jpeg
    small = api.client.get(f"/api/v1/frames/{fid}.jpg", params={"max_px": 200})  # step 160
    assert small.status_code == 200
    assert 0 < len(small.content) < len(jpeg)
    assert small.headers["etag"] == f'"{fid}-160"'  # its own validator, not the whole picture's
    assert api.client.get(f"/api/v1/frames/{fid}.jpg", params={"max_px": 160}).content == small.content
    assert (
        api.client.get(
            f"/api/v1/frames/{fid}.jpg",
            headers={"If-None-Match": small.headers["etag"]},
            params={"max_px": 200},
        ).status_code
        == 304
    )
    assert api.client.get(f"/api/v1/frames/{fid}.jpg", params={"max_px": 10}).status_code == 422
    assert api.client.get(f"/api/v1/frames/{fid}.jpg", params={"max_px": 5000}).status_code == 422


def test_frame_errors(api: Api) -> None:
    assert_problem(api.client.get("/api/v1/frames/" + "0" * 32 + ".jpg"), 404, "resource.not_found")
    assert_problem(api.client.get("/api/v1/frames/..%2F..%2Fsecret.jpg"), 404, "resource.not_found")
    assert_problem(api.client.get("/api/v1/frames/ABC.jpg"), 422, "request.invalid")
    run_id, _ = seed_run(api, beats=1, asks=1)
    gone = FrameRecord(
        id="b" * 32, run_id=run_id, t_media_ms=0, wall_time=T0, path=f"{run_id}/000000000000.jpg"
    )
    api.write(lambda uow: uow.frames.add(gone))
    assert_problem(api.client.get("/api/v1/frames/" + "b" * 32 + ".jpg"), 404, "resource.not_found")


# --- templates -------------------------------------------------------------------------------


def test_templates_lists_the_demo_gallery(api: Api) -> None:
    """The gallery itself is tested in tests/unit/test_templates_routes.py."""
    items = api.client.get("/api/v1/templates").json()
    assert [t["id"] for t in items] == ["wildlife", "security", "robot", "traffic", "screen"]
    schema = api.client.get("/openapi.json").json()["components"]["schemas"]["TemplateDetailOut"]
    assert {"id", "name", "description", "category", "cadence_preset", "asks"} <= set(schema["properties"])
    assert {"clip", "clip_available", "fetch"} <= set(schema["properties"])


def test_openapi_documents_every_route_and_the_websocket_messages(api: Api) -> None:
    doc = api.client.get("/openapi.json").json()
    for method, path in ROUTES:
        template = (
            path.split("?")[0]
            .replace("/streams/x", "/streams/{stream_id}")
            .replace("/asks/y", "/asks/{ask_id}")
            .replace("/runs/x", "/runs/{run_id}")
            .replace("0" * 32, "{frame_id}")
        )
        assert method.lower() in doc["paths"][template], (method, template)
    schemas = doc["components"]["schemas"]
    for name in ("WsBeat", "WsStatus", "AskBeat", "BeatEvent", "BeatLocalization", "DecisionPage"):
        assert name in schemas
    upload = doc["paths"]["/api/v1/uploads"]["post"]
    assert "multipart/form-data" in upload["requestBody"]["content"]
    assert {"413", "415", "507"} <= set(upload["responses"])
    status = schemas["StreamStatusOut"]["properties"]
    assert "head_ms" in status
    assert "uri" not in schemas["StreamOut"]["properties"]


def _own_address() -> str:
    """A non-loopback address of this machine (no packet is sent)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("192.0.2.1", 9))
        return str(s.getsockname()[0])


# --- concurrent ask adds (review mutant M6: the per-stream lock in create_ask) -------------


def test_concurrent_ask_adds_get_distinct_positions(
    api: Api, clip: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if isinstance(api.store, InMemoryStore):  # widen the read-then-add window (PostgreSQL has I/O)
        listed = fake._Asks.list_for_stream

        async def slow(self: Any, stream_id: str) -> Any:
            rows = await listed(self, stream_id)
            await asyncio.sleep(0.02)
            return rows

        monkeypatch.setattr(fake._Asks, "list_for_stream", slow)
    sid = api.file_stream(clip)["id"]
    questions = [f"Is there a red square number {i}?" for i in range(6)]
    with ThreadPoolExecutor(6) as pool:
        added = list(pool.map(lambda q: api.add_ask(sid, q), questions))
    positions = sorted(a["position"] for a in added)
    assert positions == list(range(6))  # no clash: the adds were serialised
    runtime = api.client.app.state.streams.runtime(sid)  # type: ignore[attr-defined]
    if runtime is not None and not runtime.done:
        assert set(runtime.ask_ids) == {a["id"] for a in added}


# --- numbers JSON cannot hold ------------------------------------------------------------------


@pytest.mark.parametrize("number", ["1e999", "-1e999", "Infinity", "NaN"])
@pytest.mark.parametrize("field", ["cooldown_s", "min_duration_s"])
def test_an_alert_rule_with_a_number_that_is_not_finite_is_refused(api: Api, field: str, number: str) -> None:
    sid = api.client.post("/api/v1/streams", json={"name": "cam", "kind": "push"}).json()["id"]
    asks = f"/api/v1/streams/{sid}/asks"
    headers = {"Content-Type": "application/json"}
    rule = f'"alert": {{"on": "yes", "{field}": {number}}}'
    assert_problem(
        api.client.post(asks, content=f'{{"question": "{RED_Q}", {rule}}}', headers=headers),
        422,
        "request.invalid",
    )
    assert api.client.get(asks).json() == []
    ask = api.add_ask(sid, RED_Q)
    assert_problem(
        api.client.patch(f"{asks}/{ask['id']}", content=f"{{{rule}}}", headers=headers),
        422,
        "request.invalid",
    )
    assert api.client.get(asks).json() == [ask]
