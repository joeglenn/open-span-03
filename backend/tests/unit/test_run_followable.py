"""`followable` and `source_kind` on runs (REST) and on the run socket's status messages;
`cadence_preset_applied` on streams and monitors.

Exact logic on the drawn truth clip; the same on a real RTSP feed is in
tests/integration/test_live_api_real.py.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from tests.unit.api_support import (  # noqa: F401  # fixtures
    RED_Q,
    Api,
    api_fixture,
    clip_fixture,
    make_store_fixture,
    receive_json,
)


def run_states(api: Api, stream_id: str) -> list[dict[str, Any]]:
    r = api.client.get(f"/api/v1/streams/{stream_id}/runs")
    assert r.status_code == 200, r.text
    body: list[dict[str, Any]] = r.json()
    return body


def test_live_run_is_followable_only_while_it_runs(api: Api, clip: Path) -> None:
    api.backend.delay_s = 0.05  # keep the run alive a while
    sid = api.file_stream(clip)["id"]
    api.seed_asks(sid, (RED_Q,))
    r = api.client.post(f"/api/v1/streams/{sid}/start", json={"mode": "live"})
    assert r.status_code == 200, r.text
    status = r.json()
    assert (status["followable"], status["source_kind"]) == (True, "file")
    run_id = status["run_id"]

    run = api.client.get(f"/api/v1/runs/{run_id}").json()
    assert (run["active"], run["followable"], run["source_kind"]) == (True, True, "file")
    listed = run_states(api, sid)[0]
    assert (listed["followable"], listed["source_kind"]) == (True, "file")
    with api.client.websocket_connect(f"/ws/runs/{run_id}") as ws:
        first = receive_json(ws)
        assert first["type"] == "status"
        assert (first["followable"], first["source_kind"]) == (True, "file")

    stopped = api.client.post(f"/api/v1/streams/{sid}/stop").json()
    assert (stopped["followable"], stopped["source_kind"]) == (False, "file")
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and api.client.get(f"/api/v1/runs/{run_id}").json()["active"]:
        time.sleep(0.05)
    run = api.client.get(f"/api/v1/runs/{run_id}").json()
    assert (run["active"], run["followable"], run["source_kind"]) == (False, False, "file")
    assert run_states(api, sid)[0]["followable"] is False
    assert api.status(sid)["followable"] is False
    with api.client.websocket_connect(f"/ws/runs/{run_id}") as ws:  # a finished run, from the store
        first = receive_json(ws)
        assert (first["followable"], first["source_kind"]) == (False, "file")


def test_batch_run_is_never_followable(api: Api, clip: Path) -> None:
    api.backend.delay_s = 0.05
    sid = api.file_stream(clip)["id"]
    api.seed_asks(sid, (RED_Q,))
    status = api.client.post(f"/api/v1/streams/{sid}/start", json={"mode": "batch"}).json()
    assert (status["mode"], status["followable"]) == ("batch", False)
    run = api.client.get(f"/api/v1/runs/{status['run_id']}").json()
    assert (run["active"], run["followable"], run["source_kind"]) == (True, False, "file")
    api.client.post(f"/api/v1/streams/{sid}/stop")


def test_never_run_stream_reports_kind_and_not_followable(api: Api, clip: Path) -> None:
    cam = api.client.post(
        "/api/v1/streams", json={"name": "c", "kind": "rtsp", "uri": "rtsp://cam.example/x"}
    )
    status = api.status(cam.json()["id"])
    assert (status["followable"], status["source_kind"], status["run_id"]) == (False, "rtsp", None)


def test_cadence_preset_is_reported_as_not_applied(api: Api, clip: Path) -> None:
    stream = api.file_stream(clip)
    assert stream["cadence_preset"] == "balanced"
    assert stream["cadence_preset_applied"] is False
    assert "does not apply" in stream["cadence_preset_note"]
    cam = api.client.post(
        "/api/v1/streams", json={"name": "cam", "kind": "rtsp", "uri": "rtsp://cam.example/x"}
    ).json()
    monitor = api.client.get(f"/api/v1/streams/{cam['id']}/monitor").json()
    assert monitor["cadence_preset_applied"] is False
    assert "does not apply" in monitor["cadence_preset_note"]
