"""End to end through the HTTP API and the WebSocket (task 2.17, backend part).

The real stack minus the model: PostgreSQL, the shipped ffprobe and ffmpeg, the disk
frame store and the stream engine, with the truth-computing fake decision backend in
place of the fast endpoint. A generated clip (red square from 2 s to 6 s, white boxes)
is uploaded, asks are compiled from plain questions, a batch run is started, the
WebSocket receives the beats in order, and the timeline is read back over REST
(downsampled and exact), with the event's thumbnail.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from openspan03.adapters.persistence.repositories import SqlStore
from tests.runtime_support import boxes_at, make_truth_clip, red_on
from tests.unit.api_support import Api, make_api, read_until_end

RED_Q = "Is there a red square in the frame?"
BOXES_Q = "How many white boxes are in the strip at the bottom?"


@pytest.fixture(scope="module")
def truth_clip(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_truth_clip(tmp_path_factory.mktemp("e2e") / "truth.mp4")  # 8 s


@pytest.fixture
def api(tmp_path: Path, sql_store: SqlStore) -> Iterator[Api]:
    client, backend = make_api(tmp_path, sql_store)
    with client:
        a = Api(client, sql_store, tmp_path, backend)
        a.login()
        yield a


def test_upload_compile_run_watch_and_read_back(api: Api, truth_clip: Path) -> None:
    c = api.client
    # 1. upload, then the file stream (its run waits for the first ask)
    upload = api.upload(truth_clip, filename="truth.mp4")
    assert upload["duration_ms"] >= 7500
    created = c.post("/api/v1/streams", json={"name": "Truth", "kind": "file", "upload_id": upload["id"]})
    assert created.status_code == 201, created.text
    sid = created.json()["id"]
    status = api.status(sid)
    run_id = status["run_id"]
    assert status["state"] == "idle"
    api.backend.delay_s = 0.1  # still running while the second ask is added

    with c.websocket_connect(f"/ws/runs/{run_id}") as ws:
        assert ws.receive_json()["state"] == "idle"
        # 2. asks from plain questions, through the compile preview; the first starts the run
        ask_ids = []
        for question in (RED_Q, BOXES_Q):
            preview = c.post("/api/v1/asks/compile", json={"question": question, "stream_id": sid}).json()
            assert preview["preview"]
            # the 8 s clip must show the change back to off: the default exit (4.5 s of "no") is too long
            if preview["spec"]["aggregate"]["type"] == "hysteresis":
                preview["spec"]["aggregate"]["exit_s"] = 1.0
            r = c.post(f"/api/v1/streams/{sid}/asks", json={"question": question, "spec": preview["spec"]})
            assert r.status_code == 201, r.text
            ask_ids.append(r.json()["id"])
        # 3. the WebSocket receives the beats in order, to the end of the clip
        messages = read_until_end(ws)
    red_id, boxes_id = ask_ids
    beats = [m for m in messages if m["type"] == "beat"]
    times = [b["t_ms"] for b in beats]
    assert times == sorted(set(times))
    assert times[-1] == 7800
    assert (messages[-1]["state"], messages[-1]["reason"], messages[-1]["head_ms"]) == (
        "stopped",
        "end of media",
        7800,
    )
    check_answers(beats, red_id, boxes_id)
    ws_events = [e for b in beats for e in b["events"] if e["ask_id"] == red_id]
    assert [e["to"] for e in ws_events] == ["on", "off"]

    check_timeline(
        api, sid=sid, run_id=run_id, red_id=red_id, ask_ids=ask_ids, ws_event_ids={e["id"] for e in ws_events}
    )


def check_answers(beats: list[dict[str, Any]], red_id: str, boxes_id: str) -> None:
    """Every fresh answer on the socket is the truth of its frame."""
    for b in beats:
        for a in b["asks"]:
            if a["carried"] or a["answer"] is None:
                continue
            if a["ask_id"] == red_id:
                assert a["answer"] == ("yes" if red_on(b["t_ms"]) else "no"), b
            if a["ask_id"] == boxes_id:
                assert a["answer"] == str(boxes_at(b["t_ms"])), b


def check_timeline(
    api: Api, *, sid: str, run_id: str, red_id: str, ask_ids: list[str], ws_event_ids: set[str]
) -> None:
    c = api.client
    # 4. the timeline over REST: downsampled for the whole run, every beat when zoomed in
    whole = c.get(
        f"/api/v1/runs/{run_id}/decisions", params={"from_ms": 0, "to_ms": 7999, "max_points": 8}
    ).json()
    assert whole["step_ms"] == 1000
    red = next(s for s in whole["series"] if s["ask_id"] == red_id)
    by_second = dict(zip([t // 1000 for t in red["t_ms"]], red["state"], strict=True))
    assert by_second[0] in {"off", "unknown"}  # before the hysteresis settles
    assert by_second[4] == "on"
    assert by_second[7] == "off"
    zoom = c.get(f"/api/v1/runs/{run_id}/decisions", params={"from_ms": 3000, "to_ms": 4000}).json()
    assert zoom["step_ms"] == 0
    assert {s["ask_id"] for s in zoom["series"]} <= set(ask_ids)
    events = c.get(f"/api/v1/runs/{run_id}/events", params={"ask_id": red_id}).json()
    assert [e["to_state"] for e in events] == ["on", "off"]
    assert {e["id"] for e in events} == ws_event_ids
    assert 1800 <= events[0]["start_ms"] <= 2600
    assert 5800 <= events[1]["start_ms"] <= 6800

    # 5. the event's thumbnail, a hover frame and the video itself
    thumb = c.get(events[0]["frame_url"])
    assert thumb.status_code == 200
    assert thumb.headers["content-type"] == "image/jpeg"
    hover = c.get(f"/api/v1/runs/{run_id}/frame", params={"t_ms": 4000})
    assert hover.status_code == 200
    assert hover.content[:2] == b"\xff\xd8"
    media = c.get(f"/api/v1/streams/{sid}/media", headers={"Range": "bytes=0-99"})
    assert media.status_code == 206
    run = c.get(f"/api/v1/runs/{run_id}").json()
    assert run["stats"]["last_t_media_ms"] == 7800
    assert run["ended_at"] is not None
