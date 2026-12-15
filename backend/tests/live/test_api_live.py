"""Live: the HTTP API and the WebSocket on the real fast endpoint (`./x test-live`, task 2.17).

Skipped unless OPENSPAN03_FAST_URL and OPENSPAN03_LIVE_CLIP are set. The app runs as in
production minus PostgreSQL (in-memory store): the clip is uploaded through POST
/uploads (ffprobe) and POST /streams, two asks are compiled from plain questions and added
(the first starts the file's run, the second applies from the next beat), and
the WebSocket is read for WATCH_S seconds; then the run is stopped and the decisions
are read back over REST. Prints the measured rates.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.api.app import create_app
from openspan03.clock import SystemClock
from openspan03.config import Settings
from openspan03.services.auth import SETUP_CODE_FILE

CLIP = os.environ.get("OPENSPAN03_LIVE_CLIP", "")
pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(not os.environ.get("OPENSPAN03_FAST_URL"), reason="OPENSPAN03_FAST_URL not set"),
    pytest.mark.skipif(
        not CLIP or not Path(CLIP).is_file(), reason="OPENSPAN03_LIVE_CLIP not set or missing"
    ),
]
WATCH_S = 20.0
QUESTIONS = ("Is there a person in the frame?", "Is there a car or other vehicle in the frame?")


def wait_fast_ready(client: TestClient, timeout_s: float = 90.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    fast: dict[str, Any] = {}
    while time.monotonic() < deadline:
        endpoints = client.get("/api/v1/system/status").json()["endpoints"]
        fast = next(e for e in endpoints if e["name"] == "fast")
        if fast["state"] == "ready":
            return fast
        time.sleep(1.0)
    raise AssertionError(f"fast endpoint not ready: {fast}")


def test_api_and_websocket_on_the_real_fast_endpoint(tmp_path: Path) -> None:
    app = create_app(Settings(data_dir=tmp_path), store=InMemoryStore(), clock=SystemClock())
    with TestClient(app) as c:
        code = (tmp_path / SETUP_CODE_FILE).read_text().strip()
        assert (
            c.post("/api/v1/auth/setup", json={"code": code, "password": "live test password"}).status_code
            == 201
        )
        fast = wait_fast_ready(c)
        with Path(CLIP).open("rb") as f:
            up = c.post("/api/v1/uploads", files={"file": (Path(CLIP).name, f, "video/mp4")})
        assert up.status_code == 201, up.text
        upload = up.json()
        created = c.post("/api/v1/streams", json={"name": "live", "kind": "file", "upload_id": upload["id"]})
        assert created.status_code == 201, created.text
        sid = created.json()["id"]
        run_id = c.get(f"/api/v1/streams/{sid}/status").json()["run_id"]
        beats: list[dict[str, Any]] = []
        ask_ids: list[str] = []
        with c.websocket_connect(f"/ws/runs/{run_id}") as ws:
            assert ws.receive_json()["state"] == "idle"
            specs = []
            for q in QUESTIONS:
                spec = c.post("/api/v1/asks/compile", json={"question": q}).json()["spec"]
                specs.append({**spec, "cadence_hz": 5.0})  # every beat, to measure the rate
            for q, spec in zip(QUESTIONS, specs, strict=True):  # the second restarts the run at once
                r = c.post(f"/api/v1/streams/{sid}/asks", json={"question": q, "spec": spec})
                assert r.status_code == 201, r.text
                ask_ids.append(r.json()["id"])
            t0 = time.perf_counter()
            while time.perf_counter() - t0 < WATCH_S:
                m = ws.receive_json()
                if m["type"] == "beat":
                    beats.append(m)
                elif m["state"] in {"stopped", "failed"} and m["reason"] == "end of media":
                    break
            elapsed = time.perf_counter() - t0
            status = c.post(f"/api/v1/streams/{sid}/stop").json()
        stats = status["stats"]
        answered = [a for b in beats for a in b["asks"] if not a["carried"] and a["answer"] is not None]
        per_ask = {
            q: sorted(
                {str(a["answer"]) for b in beats for a in b["asks"] if a["ask_id"] == i and not a["carried"]}
            )
            for q, i in zip(QUESTIONS, ask_ids, strict=True)
        }
        times = [b["t_ms"] for b in beats]
        decisions = c.get(f"/api/v1/runs/{run_id}/decisions", params={"max_points": 50}).json()
        print(
            f"\nlive API: model {fast['model']}, clip {upload['video_codec']} "
            f"{upload['width']}x{upload['height']} "
            f"{upload['duration_ms'] / 1000:.1f} s; watched {elapsed:.1f} s: "
            f"{len(beats)} beats on the WebSocket ({len(beats) / elapsed:.2f}/s), "
            f"{len(answered)} fresh answers ({len(answered) / elapsed:.2f}/s); "
            f"engine: frames {stats['frames']}, beats {stats['beats']}, answers {stats['answers']} "
            f"= {stats['answers'] / elapsed:.2f} answers/s, abstained {stats['abstained']}, "
            f"failed beats {stats['failed_beats']}; final state {status['state']} ({status['reason']}); "
            f"REST step_ms {decisions['step_ms']}, {len(decisions['series'])} series; answers seen {per_ask}"
        )
        assert answered, "no answers arrived"
        assert times == sorted(set(times))
        evaluated = {a["ask_id"] for b in beats for a in b["asks"] if not a["carried"]}
        assert evaluated == set(ask_ids)  # every ask was evaluated (an answer or an abstention)
        assert stats["failed_beats"] == 0
        assert decisions["series"]
