"""Phase 5 wiring through the API (tasks 5.2, 5.3, 5.5, 5.6 and the lifespan).

Exact logic on drawn frames and a fake model: push verdicts and limits, preview frames
matching beats, webhooks CRUD and dead letters, the events feed, capacity shares, the
connect-time address check, clean shutdown. The same flows on real footage are in
tests/integration/test_live_api_real.py.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import anyio
import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketTestSession
from starlette.types import Message
from starlette.websockets import WebSocketDisconnect

from openspan03.adapters.persistence import fake
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.sources.url_policy import UrlRejected
from openspan03.api.app import EngineOverrides, create_app
from openspan03.clock import SystemClock
from openspan03.config import Settings
from openspan03.domain.models import Event, EventKind, OutboxItem, Run, RunMode, Stream, StreamKind, new_id
from openspan03.errors import DatabaseUnavailable
from openspan03.ports.inference import DecisionRequest, DecisionResult
from openspan03.ports.notify import DeliveryResult
from openspan03.ports.repositories import UnitOfWork
from openspan03.ports.sources import Frame
from openspan03.services import source_factory as sf
from openspan03.services.alerts import DispatcherConfig
from openspan03.services.preview import PREVIEW_HEADER_BYTES, decode_preview
from openspan03.services.stream_runtime import EVENTS_TOPIC, RunEvent
from tests.runtime_support import FAST_CONFIG, T0, TruthBackend, draw, jpeg_of, make_truth_clip
from tests.unit.api_support import (
    RED_Q,
    WS_TIMEOUT_S,
    Api,
    assert_problem,
    close_code,
    receive_json,
)
from tests.unit.test_monitors import EndlessSource

# --- helpers ---------------------------------------------------------------------------------


@dataclass
class ScriptedSender:
    results: list[DeliveryResult] = field(default_factory=list)
    calls: list[tuple[str, bytes, dict[str, str]]] = field(default_factory=list)

    async def send(
        self, url: str, body: bytes, headers: Mapping[str, str], *, timeout_s: float
    ) -> DeliveryResult:
        self.calls.append((url, body, dict(headers)))
        return self.results.pop(0) if self.results else DeliveryResult(True, status=200, latency_ms=3.0)


class SlowBackend(TruthBackend):
    """The truth backend at a fixed cost per answer: capacity is bounded and measurable."""

    def __init__(self, seconds_per_answer: float) -> None:
        super().__init__()
        self.cost = seconds_per_answer

    async def decide(self, request: DecisionRequest) -> DecisionResult:
        await asyncio.sleep(self.cost * len(request.asks))
        return await super().decide(request)


def build(
    tmp_path: Path,
    *,
    sender: ScriptedSender | None = None,
    backend: TruthBackend | None = None,
    **settings: Any,
) -> tuple[TestClient, InMemoryStore]:
    store = InMemoryStore()
    app = create_app(
        Settings(fast_url="http://127.0.0.1:9", data_dir=tmp_path, **settings),
        store=store,
        clock=SystemClock(),
        engine=EngineOverrides(
            decision_backend=backend or TruthBackend(),
            runtime_config=FAST_CONFIG,
            webhook_sender=sender,
            dispatcher_config=DispatcherConfig(poll_s=0.05, backoff_base_s=0.01, max_attempts=2),
        ),
    )
    return TestClient(app), store


@pytest.fixture
def live(tmp_path: Path) -> Iterator[Api]:
    client, store = build(tmp_path, sender=ScriptedSender(), push_max_bytes=64 * 1024, push_ws_idle_s=30.0)
    with client:
        api = Api(client, store, tmp_path, TruthBackend())
        api.login()
        yield api


def receive_raw(ws: WebSocketTestSession, *, timeout_s: float = WS_TIMEOUT_S) -> Message:
    async def get() -> Message:
        with anyio.fail_after(timeout_s):
            message: Message = await ws._send_rx.receive()
            return message

    try:
        message = ws.portal.call(get)
    except TimeoutError:
        raise AssertionError(f"no WebSocket message within {timeout_s:g} s") from None
    ws._raise_on_close(message)
    return message


def push_stream(api: Api, name: str = "webcam") -> str:
    r = api.client.post("/api/v1/streams", json={"name": name, "kind": "push"})
    assert r.status_code == 201, r.text
    sid: str = r.json()["id"]
    return sid


def until(predicate: Callable[[], bool], timeout_s: float = 10.0) -> None:
    deadline = time.monotonic() + timeout_s
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not met in time")
        time.sleep(0.02)


FRAME = jpeg_of(draw(1000))


def verdicts_of(ws: WebSocketTestSession, n: int) -> list[dict[str, Any]]:
    """The next `n` frame verdicts (acks and rejections), skipping status messages."""
    out: list[dict[str, Any]] = []
    while len(out) < n:
        m = receive_json(ws)
        if m["type"] != "status":
            out.append(m)
    return out


# --- lifespan ------------------------------------------------------------------------------------


async def test_lifespan_wires_sources_and_alerts_and_leaves_nothing_behind(tmp_path: Path) -> None:
    previous = sf.default_source_factories()
    app = create_app(
        Settings(fast_url="http://127.0.0.1:9", data_dir=tmp_path, push_max_fps=7),
        store=InMemoryStore(),
        engine=EngineOverrides(decision_backend=TruthBackend(), runtime_config=FAST_CONFIG),
    )
    before = asyncio.all_tasks()
    async with app.router.lifespan_context(app):
        state = app.state
        factories = sf.default_source_factories()
        assert factories is state.source_factories
        assert factories.push_hub is state.push_hub
        assert factories.policy is state.stream_policy
        assert state.push_hub.limits.max_fps == 7
        hub_source = state.push_hub.open("s")  # the hub checks JPEGs in the image pool
        assert (await hub_source.push(FRAME)).accepted
        names = {t.get_name() for t in asyncio.all_tasks()}
        assert {
            "openspan03-alerts",
            "openspan03-alerts-runs",
            "openspan03-webhooks",
            "openspan03-monitors",
        } <= names
        assert any(t.name.startswith("openspan03-image") for t in threading.enumerate())
    assert sf.default_source_factories() is previous
    leaked = [t.get_name() for t in asyncio.all_tasks() - before if not t.done()]
    assert leaked == []
    left = [t.name for t in threading.enumerate() if t.name.startswith("openspan03-")]
    assert left == []


# --- /ws/push ------------------------------------------------------------------------------------


def test_push_frames_are_acked_or_refused_with_a_reason(live: Api) -> None:
    c = live.client
    sid = push_stream(live)
    with c.websocket_connect(f"/ws/push/{sid}") as ws:
        ready = receive_json(ws)
        assert ready["type"] == "ready"
        assert ready["watching"] is False
        assert ready["limits"]["max_bytes"] == 64 * 1024
        ws.send_bytes(FRAME)
        assert receive_json(ws) == {
            "type": "rejected", "seq": 0, "reason": "not_watching",
            "detail": "the stream is not being watched",
        }  # fmt: skip
        live.add_ask(sid, RED_Q)
        r = c.post(f"/api/v1/streams/{sid}/start")  # push runs live by default
        assert r.status_code == 200, r.text
        assert r.json()["mode"] == "live"
        until(lambda: c.app.state.push_hub.source(sid) is not None)  # type: ignore[attr-defined]
        acks: list[dict[str, Any]] = []
        for _ in range(3):
            ws.send_bytes(FRAME)
            acks += verdicts_of(ws, 1)
            time.sleep(0.15)
        assert acks == [{"type": "ack", "seq": i} for i in (1, 2, 3)]
        ws.send_bytes(b"\xff\xd8 not a jpeg")
        ws.send_bytes(b"x" * (65 * 1024))
        ws.send_text("hello")
        got = verdicts_of(ws, 3)
        reasons = sorted(m["reason"] for m in got)
        assert reasons == ["not_binary", "not_jpeg", "too_large"], got
        # a burst faster than 10 frames/s (bursts of 5): some are too fast or superseded
        for _ in range(20):
            ws.send_bytes(FRAME)
        verdicts = verdicts_of(ws, 20)
        kinds = {m.get("reason", "ack") for m in verdicts}
        assert "ack" in kinds, kinds
        assert kinds & {"too_fast", "superseded"}, kinds
        assert sorted(m["seq"] for m in verdicts) == list(range(6, 26))  # text messages take no number
        status = live.status(sid)
        assert status["state"] in ("running", "starting")
        assert status["stats"]["frames"] >= 3


def test_one_producer_per_stream_and_closing_codes(live: Api) -> None:
    c = live.client
    sid = push_stream(live)
    with c.websocket_connect(f"/ws/push/{sid}") as first:
        assert receive_json(first)["type"] == "ready"
        with c.websocket_connect(f"/ws/push/{sid}") as second:
            assert close_code(second) == 4409
        first.send_bytes(FRAME)
        assert receive_json(first)["reason"] == "not_watching"
    with c.websocket_connect(f"/ws/push/{sid}") as again:  # the first one left: free again
        assert receive_json(again)["type"] == "ready"
    with c.websocket_connect("/ws/push/nope") as ws:
        assert close_code(ws) == 4404
    cam = c.post(
        "/api/v1/streams", json={"name": "cam", "kind": "rtsp", "uri": "rtsp://cam.example/x"}
    ).json()["id"]
    with c.websocket_connect(f"/ws/push/{cam}") as ws:
        assert close_code(ws) == 4400
    with c.websocket_connect(f"/ws/push/{sid}") as ws:
        receive_json(ws)
        assert c.post("/api/v1/auth/logout").status_code == 204
        assert close_code(ws, timeout_s=5) == 4401
    c.cookies.clear()
    with c.websocket_connect(f"/ws/push/{sid}") as ws:
        assert close_code(ws) == 4401


def test_idle_producer_is_closed(tmp_path: Path) -> None:
    client, store = build(tmp_path, push_ws_idle_s=0.3)
    with client as c:
        Api(c, store, tmp_path, TruthBackend()).login()
        sid = c.post("/api/v1/streams", json={"name": "w", "kind": "push"}).json()["id"]
        with c.websocket_connect(f"/ws/push/{sid}") as ws:
            assert receive_json(ws)["type"] == "ready"
            assert close_code(ws, timeout_s=5) == 4408


def test_batch_mode_is_refused_for_push(live: Api) -> None:
    sid = push_stream(live)
    live.add_ask(sid, RED_Q)
    assert_problem(
        live.client.post(f"/api/v1/streams/{sid}/start", json={"mode": "batch"}), 422, "request.invalid"
    )


# --- /ws/preview -------------------------------------------------------------------------------


@pytest.fixture(name="clip", scope="module")
def clip_fixture(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_truth_clip(tmp_path_factory.mktemp("clip") / "truth.mp4", seconds=4)


def test_preview_frames_are_the_beats_frames(live: Api, clip: Path) -> None:
    c = live.client
    sid = live.file_stream(clip)["id"]
    live.seed_asks(sid, (RED_Q,))
    r = c.post(f"/api/v1/streams/{sid}/start", json={"mode": "live"})  # real time: 4 s
    assert r.status_code == 200, r.text
    run_id = r.json()["run_id"]
    with (
        c.websocket_connect(f"/ws/runs/{run_id}") as beats_ws,
        c.websocket_connect(f"/ws/preview/{run_id}") as prev_ws,
    ):
        assert receive_json(beats_ws)["type"] == "status"
        beats: list[tuple[float, int]] = []
        previews: list[tuple[float, int, bytes]] = []
        deadline = time.monotonic() + 20
        done = False
        while not done and time.monotonic() < deadline:
            m = receive_json(beats_ws)
            if m["type"] == "beat":
                beats.append((time.monotonic(), m["t_ms"]))
            elif m["state"] in ("stopped", "failed") and m["reason"] == "end of media":
                done = True
            while True:  # drain what the preview socket has by now
                try:
                    raw = receive_raw(prev_ws, timeout_s=0.01)
                except AssertionError:
                    break
                frame = decode_preview(raw["bytes"])
                previews.append((time.monotonic(), frame.t_ms, frame.jpeg))
        assert done
        assert len(beats) >= 8
        beat_times = {t for _, t in beats}
        assert previews
        assert len(previews) >= len(beats) // 2
        assert {t for _, t, _ in previews} <= beat_times  # every preview frame is a beat's frame
        assert previews[-1][1] >= beats[-1][1] - 200  # and they end within one beat
        for _, _t_ms, jpeg in previews:
            assert jpeg[:2] == b"\xff\xd8"
            assert len(jpeg) > PREVIEW_HEADER_BYTES


def test_preview_auth_and_unknown_run(live: Api, clip: Path) -> None:
    c = live.client
    with c.websocket_connect("/ws/preview/nope") as ws:
        assert close_code(ws) == 4404
    sid = live.file_stream(clip)["id"]
    run_id = live.status(sid)["run_id"]
    with c.websocket_connect(f"/ws/preview/{run_id}") as ws:
        time.sleep(0.1)
        assert c.post("/api/v1/auth/logout").status_code == 204
        with pytest.raises(WebSocketDisconnect) as info:
            receive_raw(ws, timeout_s=5)
        assert info.value.code == 4401


# --- capacity (5.6) -------------------------------------------------------------------------------


def test_three_streams_share_capacity_evenly(tmp_path: Path) -> None:
    client, store = build(tmp_path, backend=SlowBackend(0.15))  # about 6.7 answers/s, 9 wanted
    with client as c:
        api = Api(c, store, tmp_path, TruthBackend())
        api.login()
        manager = c.app.state.streams  # type: ignore[attr-defined]
        sids = []
        for i in range(3):
            stream = Stream(
                id=new_id(), name=f"cam {i}", kind=StreamKind.RTSP, uri="rtsp://cam.example/x", created_at=T0
            )

            async def add(uow: Any, s: Stream = stream) -> None:
                await uow.streams.add(s)

            api.write(add)
            api.seed_asks(stream.id, (RED_Q, "How many white boxes are in the strip at the bottom?"))

            async def start(s: Stream = stream) -> None:
                async with store.unit_of_work() as uow:
                    asks = await uow.asks.list_for_stream(s.id)
                await manager.start(s, asks, mode=RunMode.LIVE, source_factory=EndlessSource)

            assert c.portal is not None
            c.portal.call(start)
            sids.append(stream.id)
        time.sleep(6)
        cap = c.get("/api/v1/system/status").json()["capacity"]
        for sid in sids:
            c.post(f"/api/v1/streams/{sid}/stop")
    print(cap)
    assert cap["capacity_hz"] is not None
    assert cap["demand_hz"] > cap["capacity_hz"]
    assert cap["overloaded"] is True  # beats were dropped: the model really cannot keep up
    assert {s["limited_by"] for s in cap["streams"]} == {"model"}
    shares = {s["stream_id"]: s for s in cap["streams"]}
    assert set(shares) == set(sids)
    for s in shares.values():
        assert 0.25 <= s["share"] <= 0.42, cap  # an even split is 1/3 each
    assert cap["endpoints"][0]["name"] == "fast"


# --- connect-time address check (task 7) -------------------------------------------------------


def test_a_camera_name_resolving_to_a_blocked_address_is_refused_at_connect(live: Api) -> None:
    c = live.client

    async def metadata(host: str, port: int) -> list[str]:
        return ["169.254.169.254"]

    factories = sf.default_source_factories()
    factories.policy = replace(factories.policy, resolver=metadata)
    body = {"name": "sneaky", "kind": "rtsp", "uri": "rtsp://camera.example.test/live"}
    sid = c.post("/api/v1/streams", json=body).json()["id"]  # saved: names are not resolved then
    live.add_ask(sid, RED_Q)
    assert c.post(f"/api/v1/streams/{sid}/start").status_code == 200
    deadline = time.monotonic() + 10
    status = live.status(sid)
    while "169.254.169.254" not in (status["reason"] or "") and time.monotonic() < deadline:
        time.sleep(0.05)
        status = live.status(sid)
    # refused before ffmpeg runs: the source fails for good (no retry storm against it)
    assert "resolves to 169.254.169.254, a link-local address" in status["reason"], status
    until(lambda: live.status(sid)["state"] == "failed")


def test_one_policy_for_saving_and_connecting(tmp_path: Path) -> None:
    client, store = build(tmp_path, allow_loopback_sources=True)
    with client as c:
        Api(c, store, tmp_path, TruthBackend()).login()
        state = c.app.state  # type: ignore[attr-defined]
        assert state.stream_policy is state.source_factories.policy
        assert state.stream_policy.allow_loopback
        ok = {"name": "relay", "kind": "rtsp", "uri": "rtsp://127.0.0.1:8554/relay"}
        assert c.post("/api/v1/streams", json=ok).status_code == 201  # a restreamer on this host
        bad = {"name": "meta", "kind": "http", "uri": "http://0xa9fea9fe/"}
        assert_problem(
            c.post("/api/v1/streams", json=bad), 422, "request.invalid"
        )  # link-local stays refused
    with pytest.raises(UrlRejected):
        state.stream_policy.check_literal("rtsp://[ff02::1]/x")  # multicast


# --- webhooks (5.5) -------------------------------------------------------------------------------


def test_webhooks_crud_secret_once_and_test_button(tmp_path: Path) -> None:
    sender = ScriptedSender()
    client, store = build(tmp_path, sender=sender)
    with client as c:
        Api(c, store, tmp_path, TruthBackend()).login()
        r = c.post(
            "/api/v1/webhooks", json={"name": "ops", "url": "https://hooks.example.com/a?token=s3cret"}
        )
        assert r.status_code == 201, r.text
        created = r.json()
        secret = created["secret"]
        assert secret.startswith("whsec_")
        assert len(secret) > 30
        assert created["url"] == "https://hooks.example.com/a"  # no query (it can hold a token)
        hid = created["id"]
        assert "secret" not in c.get(f"/api/v1/webhooks/{hid}").json()
        listed = c.get("/api/v1/webhooks").json()
        assert [h["id"] for h in listed] == [hid]
        assert "secret" not in listed[0]
        assert secret not in c.get("/api/v1/webhooks").text
        for url in ("http://169.254.169.254/x", "http://localhost/x", "ftp://a/x", "http://[::1]/x"):
            assert_problem(c.post("/api/v1/webhooks", json={"name": "x", "url": url}), 422, "request.invalid")
        assert_problem(
            c.post("/api/v1/webhooks", json={"name": "x", "url": "https://a.example", "events": ["nope"]}),
            422,
            "request.invalid",
        )
        r = c.post(f"/api/v1/webhooks/{hid}/test")
        assert r.json() == {"ok": True, "status": 200, "error": None, "latency_ms": 3.0, "permanent": False}
        url, _, headers = sender.calls[-1]
        assert url.endswith("?token=s3cret")
        assert headers["X-OpenSpan03-Event"] == "test"
        patched = c.patch(f"/api/v1/webhooks/{hid}", json={"enabled": False, "rotate_secret": True}).json()
        assert patched["enabled"] is False
        assert patched["secret"] != secret
        assert "secret" not in c.patch(f"/api/v1/webhooks/{hid}", json={"name": "ops 2"}).json()
        assert_problem(
            c.patch(f"/api/v1/webhooks/{hid}", json={"url": "http://0x7f000001/"}), 422, "request.invalid"
        )
        assert c.delete(f"/api/v1/webhooks/{hid}").status_code == 204
        assert_problem(c.get(f"/api/v1/webhooks/{hid}"), 404, "resource.not_found")
        assert_problem(c.post(f"/api/v1/webhooks/{hid}/test"), 404, "resource.not_found")


def test_delivery_log_dead_letters_and_requeue(tmp_path: Path) -> None:
    sender = ScriptedSender([DeliveryResult(False, status=410, error="HTTP 410", permanent=True)] * 3)
    client, store = build(tmp_path, sender=sender)
    with client as c:
        api = Api(c, store, tmp_path, TruthBackend())
        api.login()
        hid = c.post("/api/v1/webhooks", json={"name": "ops", "url": "https://hooks.example.com/a"}).json()[
            "id"
        ]
        now = c.app.state.clock.now()  # type: ignore[attr-defined]
        items = [
            OutboxItem(id=f"d{i}", webhook_id=hid, payload={"type": "alert", "alert_id": f"a{i}"},
                       next_attempt_at=now, created_at=now + timedelta(seconds=i))
            for i in range(3)
        ]  # fmt: skip

        async def add(uow: Any) -> None:
            for item in items:
                await uow.outbox.enqueue(item)

        api.write(add)
        c.app.state.webhooks.wake()  # type: ignore[attr-defined]
        until(lambda: len(c.get("/api/v1/dead-letters").json()["items"]) == 3)
        page = c.get("/api/v1/dead-letters", params={"limit": 2}).json()
        assert [d["id"] for d in page["items"]] == ["d2", "d1"]
        assert page["items"][0]["alert_id"] == "a2"
        assert page["items"][0]["last_error"] == "HTTP 410"
        rest = c.get("/api/v1/dead-letters", params={"limit": 2, "cursor": page["next_cursor"]}).json()
        assert [d["id"] for d in rest["items"]] == ["d0"]
        assert rest["next_cursor"] is None
        r = c.post("/api/v1/dead-letters/d1/requeue")
        assert r.status_code == 200
        assert r.json()["status"] in ("pending", "delivered")
        until(
            lambda: (
                c.get(f"/api/v1/webhooks/{hid}/deliveries", params={"status": "delivered"}).json()["items"]
                != []
            )
        )
        assert_problem(c.post("/api/v1/dead-letters/d1/requeue"), 409, "resource.conflict")
        assert_problem(c.post("/api/v1/dead-letters/zzz/requeue"), 404, "resource.not_found")
        assert c.post(f"/api/v1/webhooks/{hid}/requeue-failed").json() == {"requeued": 2}
        until(lambda: c.get("/api/v1/dead-letters").json()["items"] == [])
        log = c.get(f"/api/v1/webhooks/{hid}/deliveries").json()["items"]
        assert {d["status"] for d in log} == {"delivered"}
        assert len(log) == 3
        assert_problem(c.get("/api/v1/dead-letters", params={"cursor": "nonsense"}), 422, "request.invalid")


# --- events feed (5.5) ----------------------------------------------------------------------------


def test_events_feed_across_streams_with_filters_paging_and_ack(live: Api) -> None:
    c = live.client
    streams = [Stream(id=new_id(), name=n, kind=StreamKind.PUSH, created_at=T0) for n in ("a", "b")]
    runs = [
        Run(id=new_id(), stream_id=s.id, mode=RunMode.LIVE, started_at=T0 + timedelta(hours=i))
        for i, s in enumerate(streams)
    ]
    events = [
        Event(id=f"e{r_i}{k}", run_id=run.id, ask_id=None,
              kind=EventKind.ALERT if k % 2 else EventKind.STATE_CHANGE,
              to_state="on", start_ms=k * 60_000)
        for r_i, run in enumerate(runs) for k in range(4)
    ]  # fmt: skip

    async def seed(uow: Any) -> None:
        for s in streams:
            await uow.streams.add(s)
        for r in runs:
            await uow.runs.add(r)
        for e in events:
            await uow.events.add(e)

    live.write(seed)
    feed = c.get("/api/v1/events").json()
    assert [e["id"] for e in feed["items"]] == ["e13", "e12", "e11", "e10", "e03", "e02", "e01", "e00"]
    assert feed["items"][0]["stream_name"] == "b"
    assert feed["items"][0]["at"] == "2026-01-01T01:03:00Z"
    alerts = c.get("/api/v1/events", params={"kind": "alert", "stream_id": streams[0].id}).json()["items"]
    assert [e["id"] for e in alerts] == ["e03", "e01"]
    first = c.get("/api/v1/events", params={"limit": 3}).json()
    second = c.get("/api/v1/events", params={"limit": 3, "cursor": first["next_cursor"]}).json()
    assert [e["id"] for e in first["items"] + second["items"]] == ["e13", "e12", "e11", "e10", "e03", "e02"]
    window = c.get(
        "/api/v1/events", params={"since": "2026-01-01T00:01:00Z", "until": "2026-01-01T00:03:00Z"}
    ).json()
    assert [e["id"] for e in window["items"]] == ["e02", "e01"]
    assert c.post("/api/v1/events/e03/ack").json()["acknowledged"] is True
    assert c.post("/api/v1/events/e03/ack").json()["acknowledged"] is True  # twice is fine
    unacked = c.get("/api/v1/events", params={"kind": "alert", "acknowledged": "false"}).json()["items"]
    assert [e["id"] for e in unacked] == ["e13", "e11", "e01"]
    assert_problem(c.post("/api/v1/events/nope/ack"), 404, "resource.not_found")
    assert_problem(c.get("/api/v1/events", params={"since": "2026-01-01T00:00:00"}), 422, "request.invalid")
    assert_problem(c.get("/api/v1/events", params={"cursor": "bad"}), 422, "request.invalid")


def test_new_routes_need_auth(tmp_path: Path) -> None:
    client, _ = build(tmp_path)
    with client as c:
        for path in ("/api/v1/webhooks", "/api/v1/events", "/api/v1/monitors", "/api/v1/dead-letters"):
            assert_problem(c.get(path), 401, "auth.required")


def test_openapi_documents_push_messages(live: Api) -> None:
    schemas = live.client.get("/openapi.json").json()["components"]["schemas"]
    assert {
        "WsPushReady",
        "WsPushAck",
        "WsPushRejected",
        "MonitorOut",
        "EventFeedPage",
        "CapacityOut",
    } <= set(schemas)


# --- GET /streams/{id}/frame (the current frame of a running stream) -----------------------------


class OneFrameSource(EndlessSource):
    """A live camera that delivers one frame and then waits: the newest frame stays the same."""

    async def frames(self) -> AsyncIterator[Frame]:
        yield Frame(0, self.start_ms, T0, 320, 240, jpeg_of(draw(1000)))
        await self.closed.wait()


def _running_camera(api: Api, source: Any = None) -> str:
    """A live rtsp stream with one ask, running on the endless drawn source (or `source`)."""
    store, c = api.store, api.client
    manager = c.app.state.streams  # type: ignore[attr-defined]
    stream = Stream(
        id=new_id(), name="frame cam", kind=StreamKind.RTSP, uri="rtsp://cam.example/x", created_at=T0
    )

    async def add(uow: Any) -> None:
        await uow.streams.add(stream)

    api.write(add)
    api.seed_asks(stream.id, (RED_Q,))

    async def start() -> None:
        async with store.unit_of_work() as uow:
            asks = await uow.asks.list_for_stream(stream.id)
        await manager.start(stream, asks, mode=RunMode.LIVE, source_factory=source or EndlessSource)

    assert c.portal is not None
    c.portal.call(start)
    return stream.id


def _frame_when_ready(api: Api, sid: str, query: str = "") -> Any:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        r = api.client.get(f"/api/v1/streams/{sid}/frame{query}")
        if r.status_code == 200:
            return r
        assert r.status_code == 404, r.text
        time.sleep(0.05)
    raise AssertionError("no frame while the stream ran")


def test_a_running_stream_gives_its_newest_frame_as_it_was_analysed(live: Api) -> None:
    sid = _running_camera(live)
    r = _frame_when_ready(live, sid)
    assert r.headers["content-type"] == "image/jpeg"
    assert r.headers["cache-control"] == "no-store"
    assert int(r.headers["x-frame-t-ms"]) >= 0
    assert int(r.headers["x-frame-age-ms"]) >= 0
    runtime = live.client.app.state.streams.runtime(sid)  # type: ignore[attr-defined]
    assert r.headers["x-frame-run-id"] == runtime.run_id
    assert r.content == jpeg_of(draw(1000))  # the very JPEG of the source: nothing was decoded or re-encoded
    live.client.post(f"/api/v1/streams/{sid}/stop")


def test_max_px_makes_a_cached_smaller_copy_in_the_image_pool(
    live: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openspan03.api.routers import streams as streams_router  # noqa: PLC0415 - patched where it is used
    from openspan03.services.thumbnails import shrink as real  # noqa: PLC0415

    def spy(data: bytes, max_px: int) -> bytes:
        calls.append(threading.current_thread().name)
        return real(data, max_px)

    calls: list[str] = []
    monkeypatch.setattr(streams_router, "shrink", spy)
    sid = _running_camera(live, OneFrameSource)
    first = _frame_when_ready(live, sid, "?max_px=100")  # step 96
    body = first.content
    img = cv2.imdecode(np.frombuffer(body, np.uint8), cv2.IMREAD_COLOR)
    assert img is not None
    assert max(img.shape[:2]) == 96
    again = live.client.get(f"/api/v1/streams/{sid}/frame?max_px=127")  # the same step 96
    assert again.content == body
    assert len(calls) == 1  # made once, then served from the cache
    assert calls[0].startswith("openspan03-image")  # never on the event loop
    assert live.client.get(f"/api/v1/streams/{sid}/frame?max_px=31").status_code == 422
    assert live.client.get(f"/api/v1/streams/{sid}/frame?max_px=2049").status_code == 422
    live.client.post(f"/api/v1/streams/{sid}/stop")


def test_no_frame_while_the_stream_is_not_running(live: Api) -> None:
    sid = _running_camera(live)
    _frame_when_ready(live, sid)
    live.client.post(f"/api/v1/streams/{sid}/stop")
    problem = assert_problem(live.client.get(f"/api/v1/streams/{sid}/frame"), 404, "stream.no_frame")
    assert "not running" in problem["detail"]
    never = live.client.post(
        "/api/v1/streams", json={"name": "idle cam", "kind": "rtsp", "uri": "rtsp://idle.example/x"}
    ).json()["id"]
    assert_problem(live.client.get(f"/api/v1/streams/{never}/frame"), 404, "stream.no_frame")
    assert_problem(live.client.get("/api/v1/streams/nope/frame"), 404, "resource.not_found")


def test_frame_requests_are_rate_limited_per_credential(live: Api) -> None:
    sid = _running_camera(live)
    _frame_when_ready(live, sid)
    token = live.client.post("/api/v1/tokens", json={"name": "t"}).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    answers = [live.client.get(f"/api/v1/streams/{sid}/frame", headers=headers) for _ in range(30)]
    limited = [r for r in answers if r.status_code == 429]
    assert 10 <= len(answers) - len(limited) <= 14  # the burst of 10 (a little refills meanwhile)
    assert limited
    body = assert_problem(limited[0], 429, "frame.rate_limited")
    assert int(limited[0].headers["retry-after"]) >= 1
    assert body["status"] == 429
    # another credential (the session) has its own allowance
    assert live.client.get(f"/api/v1/streams/{sid}/frame").status_code == 200
    live.client.post(f"/api/v1/streams/{sid}/stop")


def test_a_read_token_may_fetch_the_frame(live: Api) -> None:
    sid = _running_camera(live)
    _frame_when_ready(live, sid)
    token = live.client.post("/api/v1/tokens", json={"name": "r", "scope": "read"}).json()["token"]
    assert (
        live.client.get(
            f"/api/v1/streams/{sid}/frame", headers={"Authorization": f"Bearer {token}"}
        ).status_code
        == 200
    )
    live.client.post(f"/api/v1/streams/{sid}/stop")


# --- question edits and the alert service -----------------------------------------------------


def watched_ask(api: Api, rule: dict[str, Any]) -> tuple[str, str, str]:
    """A running webcam stream (no frame yet, its run stored) with one ask: (stream, run, ask)."""
    sid = push_stream(api)
    r = api.client.post(f"/api/v1/streams/{sid}/asks", json={"question": RED_Q, "alert": rule})
    assert r.status_code == 201, r.text
    ask_id = r.json()["id"]
    hook = {"name": "ops", "url": "https://hooks.example.com/a", "events": ["alert"]}
    assert api.client.post("/api/v1/webhooks", json=hook).status_code == 201
    r = api.client.post(f"/api/v1/streams/{sid}/start")
    assert r.status_code == 200, r.text
    run_id = r.json()["run_id"]

    async def add(uow: UnitOfWork) -> None:
        if await uow.runs.get(run_id) is None:
            await uow.runs.add(Run(id=run_id, stream_id=sid, mode=RunMode.LIVE, started_at=T0))

    api.write(add)
    return sid, run_id, ask_id


def turn(api: Api, ids: tuple[str, str, str], state: str, t_ms: int) -> None:
    """What the runtime publishes when the ask's state changes."""
    sid, run_id, ask_id = ids
    event = Event(
        id=f"{state}-{t_ms}",
        run_id=run_id,
        ask_id=ask_id,
        kind=EventKind.STATE_CHANGE,
        to_state=state,
        start_ms=t_ms,
    )
    portal = api.client.portal
    assert portal is not None
    portal.call(lambda: state_of(api).bus.publish(EVENTS_TOPIC, RunEvent(stream_id=sid, event=event)))


def state_of(api: Api) -> Any:
    app: Any = api.client.app
    return app.state


def test_an_alert_carries_the_words_of_an_edit_during_the_incident(live: Api) -> None:
    ids = sid, run_id, ask_id = watched_ask(live, {"on": "yes", "min_duration_s": 3})
    alerts = state_of(live).alerts
    turn(live, ids, "on", 1000)
    until(lambda: (run_id, ask_id) in alerts._timers)
    url = f"/api/v1/streams/{sid}/asks/{ask_id}"
    assert live.client.patch(url, json={"question": "Is the garden gate open?"}).status_code == 200
    turn(live, ids, "off", 5000)
    until(lambda: alerts.fired == 1)
    sent = state_of(live).webhooks.sender.calls
    until(lambda: len(sent) == 1)
    assert json.loads(sent[0][1])["ask"]["question"] == "Is the garden gate open?"


def test_a_wording_edit_does_not_start_a_run_that_ended(live: Api) -> None:
    sid, _, ask_id = watched_ask(live, {"on": "yes"})
    assert live.client.post(f"/api/v1/streams/{sid}/stop").status_code == 200
    told: list[str] = []
    state_of(live).streams.on_asks.append(lambda run, asks: told.append(run))
    url = f"/api/v1/streams/{sid}/asks/{ask_id}"
    assert live.client.patch(url, json={"question": "Is the garden gate open?"}).status_code == 200
    assert live.status(sid)["state"] == "stopped"
    assert told == []


def test_no_alert_of_an_ask_is_written_while_it_is_deleted_and_it_is_back_if_that_fails(
    live: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = sid, run_id, ask_id = watched_ask(live, {"on": "yes"})
    state = state_of(live)
    turn(live, ids, "off", 0)
    until(lambda: (run_id, ask_id) in state.alerts._trackers)
    during: list[int] = []

    async def slow_and_cancelled(self: object, _: str) -> None:
        event = Event(
            id="on-1", run_id=run_id, ask_id=ask_id, kind=EventKind.STATE_CHANGE, to_state="on", start_ms=1000
        )
        state.bus.publish(EVENTS_TOPIC, RunEvent(stream_id=sid, event=event))
        await asyncio.sleep(0.2)
        during.append(state.alerts.fired)
        raise DatabaseUnavailable("the statement was cancelled")

    with monkeypatch.context() as patch:
        patch.setattr(fake._Asks, "delete", slow_and_cancelled)
        assert live.client.delete(f"/api/v1/streams/{sid}/asks/{ask_id}").status_code == 503
    assert during == [0]
    until(lambda: state.alerts.fired == 1)
