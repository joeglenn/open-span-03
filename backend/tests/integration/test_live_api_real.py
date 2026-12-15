"""Phase 5 through the API on REAL footage, on PostgreSQL (tasks 5.2 to 5.5).

- RTSP: the test RTSP server (deploy/compose.test.yml) loops a real 720p H.264 clip
  (general/gen007). Create an rtsp stream, add an ask, start; beats arrive on /ws/runs,
  the same frames on /ws/preview; the feed is cut and restored (a TCP proxy in front of
  the server, as in test_camera_sources.py) and the stream shows `degraded`, then
  `running`, in GET /streams/{id}/status and in its monitor's health.
- Push: JPEG frames cut from a real clip are sent over /ws/push at 5 fps and become
  beats; a real 4096x2160 frame is refused (`bad_dimensions`).
- Alerts: a real clip watched in batch with a scripted model whose answer flaps; a local
  receiver checks the HMAC signature of each webhook request. One alert per incident.

The model is a fake (TruthBackend / a script): what runs on real footage is everything
around it (decoding, RTSP, sources, frames, the API, the database, the webhook path).
The proxy listens on loopback, which is what OPENSPAN03_ALLOW_LOOPBACK_SOURCES is for (a
camera relay on the same host); the receiver likewise (OPENSPAN03_ALLOW_LOOPBACK_WEBHOOKS).
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from openspan03.adapters.notify.webhooks import DELIVERY_HEADER, SIGNATURE_HEADER, verify
from openspan03.adapters.persistence.repositories import SqlStore
from openspan03.api.app import EngineOverrides, create_app
from openspan03.clock import SystemClock
from openspan03.config import Settings
from openspan03.domain.asks import Alert
from openspan03.domain.models import EventKind
from openspan03.domain.readout import readout_from_logprobs
from openspan03.ports.inference import DecisionRequest, DecisionResult
from openspan03.services import source_factory as sf
from openspan03.services.alerts import DispatcherConfig, IncidentTracker
from openspan03.services.preview import decode_preview
from tests.integration.test_camera_sources import TcpProxy
from tests.runtime_support import FAST_CONFIG, TruthBackend
from tests.unit.api_support import RED_Q, Api, receive_json

RTSP_HOST = os.environ.get("OPENSPAN03_TEST_RTSP_HOST", "")
BENCH = Path("/bench")
GEN007 = BENCH / "general/clips/gen007.mp4"  # 1280x720 H.264, 70.9 s
GEN005 = BENCH / "general/clips/gen005.mp4"  # 4096x2160
REAL = GEN007.is_file() and GEN005.is_file()
real_only = pytest.mark.skipif(not REAL, reason="no real footage mounted at /bench")


def make_client(tmp_path: Path, store: SqlStore, backend: Any = None, **settings: Any) -> TestClient:
    app = create_app(
        Settings(fast_url="http://127.0.0.1:9", data_dir=tmp_path, monitor_tick_s=0.5, **settings),
        store=store,
        clock=SystemClock(),
        engine=EngineOverrides(
            decision_backend=backend or TruthBackend(),
            runtime_config=FAST_CONFIG,
            dispatcher_config=DispatcherConfig(poll_s=0.2, backoff_base_s=0.2, max_attempts=3),
        ),
    )
    return TestClient(app)


def until(predicate: Callable[[], bool], timeout_s: float, what: str) -> float:
    started = time.monotonic()
    while not predicate():
        if time.monotonic() - started > timeout_s:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(0.1)
    return time.monotonic() - started


class ThreadedProxy:
    """test_camera_sources.TcpProxy on its own event loop thread (the app has another)."""

    def __init__(self, target: str) -> None:
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, name="test-proxy", daemon=True)
        self.thread.start()
        self.proxy = self._call(self._make(target))

    async def _make(self, target: str) -> TcpProxy:
        return TcpProxy(target)

    def _call(self, coro: Any) -> Any:
        future: Future[Any] = asyncio.run_coroutine_threadsafe(coro, self.loop)
        return future.result(30)

    def start(self) -> None:
        self._call(self.proxy.start())

    def stop(self) -> None:
        self._call(self.proxy.stop())

    def close(self) -> None:
        self.stop()
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        self.loop.close()


# --- RTSP: create, ask, start, beats and preview, outage and recovery -------------------------------

SECRET = "view-secret"  # the camera password of the test RTSP server
SENTENCES = {
    "unreachable": "The camera cannot be reached.",
    "stalled": "The camera stopped sending frames.",
}


class StepBackend(TruthBackend):
    """Truth-free fast model: the answer flips every 10 asks, so state changes (events) keep
    happening on the real footage. Frames are real; only the model is fake."""

    async def decide(self, request: DecisionRequest) -> DecisionResult:
        self.calls += 1
        readouts = []
        for spec in request.asks:
            yes = (self.red_calls // 10) % 2 == 1
            self.red_calls += 1
            p = 0.97 if yes else 0.03
            readouts.append(readout_from_logprobs({"A": math.log(p), "B": math.log(1 - p)}, spec.labels()))
        return DecisionResult(
            readouts=readouts, latency_ms=1.0, model="step", abstained=[False] * len(readouts)
        )


def assert_clean_cause(body: dict[str, Any], key: str, code: str | None) -> None:
    """The structured reason of a status or a monitor health: a stable code, one short sentence,
    the scrubbed raw text (at most 500 characters), notes; never the camera password."""
    assert SECRET not in json.dumps(body)
    assert body[key] == code, body
    if code is None:
        assert body["detail"] is None
        assert body["raw"] is None
        return
    assert body["detail"] == SENTENCES.get(code, body["detail"])
    assert len(body["detail"]) < 100
    assert "ffmpeg" not in body["detail"]
    assert "0x" not in body["detail"]
    if body["raw"] is not None:
        assert len(body["raw"]) <= 500
    assert isinstance(body["notes"], list)


def feed_events(c: TestClient, sid: str) -> list[dict[str, Any]]:
    r = c.get("/api/v1/events", params={"stream_id": sid, "limit": 200})
    assert r.status_code == 200, r.text
    items: list[dict[str, Any]] = r.json()["items"]
    return items


def acknowledge_first_event(c: TestClient, sid: str) -> dict[str, Any]:
    """Wait for a stored state change that has no end yet, acknowledge it, return it."""
    until(lambda: any(e["end_ms"] is None for e in feed_events(c, sid)), 40, "an open event")
    event = next(e for e in feed_events(c, sid) if e["end_ms"] is None)
    acked = c.post(f"/api/v1/events/{event['id']}/ack")
    assert acked.status_code == 200, acked.text
    assert acked.json()["acknowledged"] is True
    return event


def still_acknowledged(c: TestClient, sid: str, event_id: str) -> dict[str, Any]:
    """The event's feed row, after asserting the acknowledgement survived (later writes of the
    run set its end time); {} if it is not there."""
    rows = [e for e in feed_events(c, sid) if e["id"] == event_id]
    assert rows, event_id
    assert rows[0]["acknowledged"] is True, rows[0]
    assert event_id in {e["id"] for e in feed_events(c, sid) if e["acknowledged"]}
    return rows[0]


@pytest.mark.skipif(not RTSP_HOST, reason="no RTSP test server (run with ./x test-int)")
def test_rtsp_camera_through_the_api_with_an_outage(  # noqa: PLR0915  # one flow, step by step
    tmp_path: Path, sql_store: SqlStore
) -> None:
    proxy = ThreadedProxy(RTSP_HOST)
    proxy.start()
    try:
        with make_client(tmp_path, sql_store, StepBackend(), allow_loopback_sources=True) as c:
            api = Api(c, sql_store, tmp_path, TruthBackend())
            api.login()
            # quicker reconnects than a camera's defaults; key frames come every 10.4 s
            factories = sf.default_source_factories()
            factories.network = replace(factories.network, stall_s=3, backoff_base_s=0.5, backoff_max_s=2)
            uri = f"rtsp://viewer:view-secret@{proxy.proxy.address}/cam"
            r = c.post("/api/v1/streams", json={"name": "yard", "kind": "rtsp", "uri": uri})
            assert r.status_code == 201, r.text
            sid = r.json()["id"]
            assert r.json()["has_uri"]
            assert "view-secret" not in r.text
            question = "Is there a vehicle in the frame?"
            spec = c.post("/api/v1/asks/compile", json={"question": question}).json()["spec"]
            # the step model flips every 5 s: the default exit (4.5 s of "no") would hold the
            # event open past the test's wait for its end time
            spec["aggregate"]["exit_s"] = 0.5
            r = c.post(f"/api/v1/streams/{sid}/asks", json={"question": question, "spec": spec})
            assert r.status_code == 201, r.text
            r = c.post(f"/api/v1/streams/{sid}/start")
            assert r.status_code == 200, r.text
            assert r.json()["mode"] == "live"
            assert (r.json()["followable"], r.json()["source_kind"]) == (True, "rtsp")
            run_id = r.json()["run_id"]
            with (
                c.websocket_connect(f"/ws/runs/{run_id}") as runs_ws,
                c.websocket_connect(f"/ws/preview/{run_id}") as prev_ws,
            ):
                first_status = receive_json(runs_ws, timeout_s=30)
                assert first_status["type"] == "status"
                assert (first_status["followable"], first_status["source_kind"]) == (True, "rtsp")
                beats: list[int] = []
                first = time.monotonic()
                while len(beats) < 15:
                    m = receive_json(runs_ws, timeout_s=30)
                    if m["type"] == "beat":
                        beats.append(m["t_ms"])
                print(f"rtsp: 15 beats in {time.monotonic() - first:.1f} s, t_ms {beats[0]}..{beats[-1]}")
                previews = []
                for _ in range(5):
                    raw = prev_ws.receive_bytes()
                    previews.append(decode_preview(raw))
                beat_set = set(beats)
                while len(beat_set) < 200:  # beats published while the previews were read
                    m = receive_json(runs_ws, timeout_s=5)
                    if m["type"] == "beat":
                        beat_set.add(m["t_ms"])
                        if m["t_ms"] >= previews[-1].t_ms:
                            break
                assert all(p.t_ms in beat_set for p in previews), (
                    [p.t_ms for p in previews],
                    sorted(beat_set)[-10:],
                )
                assert all(p.jpeg[:2] == b"\xff\xd8" for p in previews)
                print(
                    f"preview: {len(previews)} frames, t_ms {[p.t_ms for p in previews]}, "
                    f"{len(previews[0].jpeg)} bytes"
                )
            status = api.status(sid)
            assert status["state"] == "running", status
            run = c.get(f"/api/v1/runs/{run_id}").json()
            listed = c.get(f"/api/v1/streams/{sid}/runs").json()[0]
            for item in (run, listed):  # while the run is live
                assert (item["active"], item["followable"], item["source_kind"]) == (True, True, "rtsp")
            assert (status["followable"], status["source_kind"]) == (True, "rtsp")
            assert_clean_cause(status, "reason_code", None)
            health = c.get(f"/api/v1/streams/{sid}/monitor").json()["health"]
            assert_clean_cause(health, "reason", None)
            assert health["notes"] == []
            # an event of the real footage is acknowledged, and stays so while the run rewrites it
            event = acknowledge_first_event(c, sid)
            # the camera goes away: degraded with the reason, in the status and the monitor health
            proxy.stop()
            took = until(lambda: api.status(sid)["state"] == "degraded", 20, "degraded")
            status = api.status(sid)
            health = c.get(f"/api/v1/streams/{sid}/monitor").json()["health"]
            print(f"outage: degraded after {took:.1f} s: {status['reason']!r}; monitor {health}")
            assert status["reason"].startswith("source "), status
            assert health["state"] == "degraded"
            assert health["source_outages"] >= 1
            code = status["reason_code"]
            assert code in SENTENCES, status  # cut: no first frame / connection closed
            assert_clean_cause(status, "reason_code", code)
            assert_clean_cause(health, "reason", code)
            assert status["raw"], status  # ffmpeg's own words, scrubbed, for a Details disclosure
            assert health["raw"]
            print(f"outage cause: {code!r}; detail {status['detail']!r}; raw {status['raw'][:120]!r}")
            assert still_acknowledged(c, sid, event["id"])
            time.sleep(2)
            assert health["last_frame_age_s"] is not None
            # and comes back
            proxy.start()
            took = until(lambda: api.status(sid)["state"] == "running", 60, "running again")
            health = c.get(f"/api/v1/streams/{sid}/monitor").json()["health"]
            print(f"recovered {took:.1f} s after the feed came back; monitor {health}")
            assert health["state"] == "running"
            assert health["last_frame_age_s"] < 5
            assert_clean_cause(health, "reason", None)
            assert_clean_cause(api.status(sid), "reason_code", None)
            # the answers keep flipping: the open event gets its end time (a rewrite of the
            # event by the run), and the acknowledgement must survive that
            until(lambda: still_acknowledged(c, sid, event["id"])["end_ms"] is not None, 40, "its end time")
            stopped = c.post(f"/api/v1/streams/{sid}/stop").json()
            assert stopped["state"] == "stopped"
            assert (stopped["followable"], stopped["source_kind"]) == (False, "rtsp")
            assert stopped["reason_code"] == "stopped"
            until(lambda: not c.get(f"/api/v1/runs/{run_id}").json()["active"], 10, "the run to end")
            run = c.get(f"/api/v1/runs/{run_id}").json()
            listed = c.get(f"/api/v1/streams/{sid}/runs").json()[0]
            for item in (run, listed):  # after the stop
                assert (item["active"], item["followable"], item["source_kind"]) == (False, False, "rtsp")
            assert api.status(sid)["followable"] is False
            with c.websocket_connect(f"/ws/runs/{run_id}") as ended_ws:
                last = receive_json(ended_ws, timeout_s=30)
                assert (last["followable"], last["source_kind"], last["reason_code"]) == (
                    False,
                    "rtsp",
                    "stopped",
                )
            # the run is over: the closing write of the event is stored, the acknowledgement kept
            final = still_acknowledged(c, sid, event["id"])
            assert final
            print(f"event {event['id'][:8]}: acknowledged, end_ms {final['end_ms']} (open when acknowledged)")
    finally:
        proxy.close()


# --- push: real frames over /ws/push ------------------------------------------------------------------


@pytest.fixture(scope="module")
def real_frames(tmp_path_factory: pytest.TempPathFactory) -> tuple[list[bytes], bytes]:
    if not REAL:
        pytest.skip("no real footage mounted at /bench")
    out = tmp_path_factory.mktemp("frames")
    subprocess.run(  # noqa: S603
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", "10", "-i", str(GEN007),  # noqa: S607
         "-t", "6", "-vf", "fps=5", "-q:v", "4", str(out / "f%03d.jpg")],
        check=True, timeout=120,
    )  # fmt: skip
    subprocess.run(  # noqa: S603
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", "3", "-i", str(GEN005),  # noqa: S607
         "-frames:v", "1", "-q:v", "6", str(out / "big.jpg")],
        check=True, timeout=120,
    )  # fmt: skip
    frames = [p.read_bytes() for p in sorted(out.glob("f*.jpg"))]
    return frames, (out / "big.jpg").read_bytes()


@real_only
def test_push_real_frames_through_the_api(
    tmp_path: Path, sql_store: SqlStore, real_frames: tuple[list[bytes], bytes]
) -> None:
    frames, big = real_frames
    with make_client(tmp_path, sql_store, push_max_bytes=8 * 1024 * 1024) as c:
        api = Api(c, sql_store, tmp_path, TruthBackend())
        api.login()
        sid = c.post("/api/v1/streams", json={"name": "webcam", "kind": "push"}).json()["id"]
        api.add_ask(sid, RED_Q)
        r = c.post(f"/api/v1/streams/{sid}/start")
        assert r.status_code == 200, r.text
        run_id = r.json()["run_id"]
        with (
            c.websocket_connect(f"/ws/push/{sid}") as push,
            c.websocket_connect(f"/ws/runs/{run_id}") as runs_ws,
        ):
            ready = receive_json(push)
            assert ready["type"] == "ready"
            hub = c.app.state.push_hub  # type: ignore[attr-defined]
            until(lambda: hub.source(sid) is not None, 10, "the push source")
            verdicts: list[dict[str, Any]] = []
            for jpeg in frames:
                push.send_bytes(jpeg)
                time.sleep(0.2)  # 5 fps, as the browser sends
            push.send_bytes(big)
            while len(verdicts) < len(frames) + 1:
                m = receive_json(push)
                if m["type"] in ("ack", "rejected"):
                    verdicts.append(m)
            acks = [v for v in verdicts if v["type"] == "ack"]
            refused = [v for v in verdicts if v["type"] == "rejected"]
            print(f"push: {len(frames)} real 1280x720 frames -> {len(acks)} acks; 4096x2160 -> {refused}")
            assert len(acks) >= len(frames) - 2  # superseded at most when two arrive at once
            assert refused[-1]["seq"] == len(frames)
            assert refused[-1]["reason"] == "bad_dimensions"
            beats = 0
            deadline = time.monotonic() + 15
            while beats < len(acks) // 2 and time.monotonic() < deadline:
                m = receive_json(runs_ws)
                beats += m["type"] == "beat"
            assert beats >= len(acks) // 2
        status = api.status(sid)
        print(
            f"push run: {status['state']}, frames {status['stats'].get('frames')}, "
            f"beats {status['stats'].get('beats')}"
        )
        assert status["stats"]["frames"] >= len(acks) // 2


# --- alerts: a flapping state on a real run, one signed alert per incident --------------------------


class FlappingBackend(TruthBackend):
    """Answers yes or no by call number: off, an incident that flaps, a long off gap,
    a second incident, off. (The model is the only fake: frames are real.)"""

    PATTERN: tuple[tuple[int, bool], ...] = (
        (6, False),
        # incident 1, flapping: each "no" run is long enough to exit on fresh readings
        # (carried beats do not count toward exit streaks)
        (3, True), (4, False), (3, True), (4, False), (4, True),
        (16, False),  # longer than the cooldown (calls are 0.5 to 2 s of media apart)
        (6, True),  # incident 2
    )  # fmt: skip

    def answer(self, i: int) -> bool:
        for n, value in self.PATTERN:
            if i < n:
                return value
            i -= n
        return False

    async def decide(self, request: DecisionRequest) -> DecisionResult:
        self.calls += 1
        readouts = []
        for spec in request.asks:
            yes = self.answer(self.red_calls)
            self.red_calls += 1
            p = 0.97 if yes else 0.03
            readouts.append(readout_from_logprobs({"A": math.log(p), "B": math.log(1 - p)}, spec.labels()))
        return DecisionResult(
            readouts=readouts, latency_ms=1.0, model="script", abstained=[False] * len(readouts)
        )


@pytest.fixture
def receiver() -> Iterator[dict[str, Any]]:
    rec: dict[str, Any] = {"bodies": [], "verified": [], "deliveries": [], "secret": None}
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            with lock:
                rec["verified"].append(verify(rec["secret"] or "", self.headers[SIGNATURE_HEADER], body))
                rec["deliveries"].append(self.headers[DELIVERY_HEADER])
                rec["bodies"].append(json.loads(body))
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, name="test-receiver", daemon=True)
    thread.start()
    rec["url"] = f"http://127.0.0.1:{server.server_address[1]}/hook"
    yield rec
    server.shutdown()
    server.server_close()


@real_only
def test_flapping_state_on_a_real_run_gives_one_signed_alert_per_incident(
    tmp_path: Path, sql_store: SqlStore, receiver: dict[str, Any]
) -> None:
    with make_client(tmp_path, sql_store, backend=FlappingBackend(), allow_loopback_webhooks=True) as c:
        api = Api(c, sql_store, tmp_path, TruthBackend())
        api.login()
        hook = c.post("/api/v1/webhooks", json={"name": "ops", "url": receiver["url"]}).json()
        receiver["secret"] = hook["secret"]
        assert c.post(f"/api/v1/webhooks/{hook['id']}/test").json()["ok"] is True
        sid = api.file_stream(GEN007, filename="gen007.mp4")["id"]
        compiled = c.post("/api/v1/asks/compile", json={"question": "Is a person at the gate?"}).json()[
            "spec"
        ]
        compiled["alert"] = {"on": "yes", "min_duration_s": 0, "cooldown_s": 6}
        compiled["cadence_hz"] = 2.0
        compiled["aggregate"]["exit_s"] = 0.5  # the default exit (4.5 s) would absorb the flapping under test
        r = c.post(
            f"/api/v1/streams/{sid}/asks", json={"question": "Is a person at the gate?", "spec": compiled}
        )
        assert r.status_code == 201, r.text
        status = api.wait_done(sid, timeout_s=120)
        assert status["reason"] == "end of media", status
        run_id = status["run_id"]
        changes = c.get(f"/api/v1/runs/{run_id}/events").json()
        # the expected incidents, from the stored state changes with the same rule
        tracker = IncidentTracker(rule=Alert(on="yes", cooldown_s=6))
        expected = []
        ons = 0
        for e in changes:
            if e["kind"] == "state_change" and e["confirmed"] is not False:
                ons += e["to_state"] == "on"
                state = {"on": "yes", "off": "no"}.get(e["to_state"], e["to_state"])
                action, _ = tracker.observe(state, e["start_ms"])
                if action == "fire":
                    expected.append(tracker.incident_start_ms)
        until(lambda: len(receiver["bodies"]) >= 1 + len(expected), 20, "the alerts")
        time.sleep(1.5)  # and nothing more arrives
        feed = c.get("/api/v1/events", params={"kind": "alert", "stream_id": sid}).json()["items"]
    alerts = [b for b in receiver["bodies"] if b["type"] == "alert"]
    print(f"real run gen007: {len(changes)} events, {ons} changes to yes, incidents {expected}, "
          f"alerts {[a['t_media_ms'] for a in alerts]}")  # fmt: skip
    assert len(expected) >= 2
    assert ons > len(expected)  # the state flapped inside an incident
    assert sorted(a["t_media_ms"] for a in alerts) == expected  # one alert per incident
    assert all(receiver["verified"])  # every request (the test one too) carries a valid signature
    assert len(set(receiver["deliveries"])) == len(receiver["deliveries"])
    assert sorted(e["start_ms"] for e in feed) == expected
    assert all(e["kind"] == EventKind.ALERT.value and e["stream_id"] == sid for e in feed)
