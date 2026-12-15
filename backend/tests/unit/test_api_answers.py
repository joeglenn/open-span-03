"""GET /streams/{id}/answers, `value`, `age_ms`, `server_time`, `order=desc`, the WebSocket
snapshot and the one-vocabulary fields."""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from openspan03.domain.ask_rules import analyse
from openspan03.domain.asks import AskSpec
from openspan03.domain.models import Ask, Decision, Event, EventKind
from openspan03.services.answers import build_answers, stale_after_ms
from tests.runtime_support import T0
from tests.unit.api_support import (  # noqa: F401  # fixtures
    BOXES_Q,
    RED_Q,
    Api,
    api_fixture,
    assert_problem,
    clip_fixture,
    make_store_fixture,
    read_until_end,
    receive_json,
)

_NOW = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)


def _ask_of(
    question: str = RED_Q, *, ask_id: str = "a1", enabled: bool = True, cadence: float | None = None
) -> Ask:
    spec: AskSpec = analyse(question).spec
    if cadence is not None:
        spec = spec.model_copy(update={"cadence_hz": cadence})
    return Ask(id=ask_id, stream_id="s", question=question, spec=spec, enabled=enabled, created_at=T0)


def _decision(
    ask_id: str = "a1",
    *,
    t: int,
    age_ms: int,
    state: str | None,
    answer: str | None = "yes",
    carried: bool = False,
) -> Decision:
    return Decision(
        run_id="r", ask_id=ask_id, t_media_ms=t, answer=answer,
        wall_time=_NOW - timedelta(milliseconds=age_ms),
        confidence=0.9 if answer else 0.0, probs={"yes": 0.9, "no": 0.1} if answer else {}, state=state,
        latency_ms=1.0, carried=carried,
    )  # fmt: skip


def _change(ask_id: str, to_state: str, start_ms: int) -> Event:
    return Event(
        id="e",
        run_id="r",
        ask_id=ask_id,
        kind=EventKind.STATE_CHANGE,
        from_state="off",
        to_state=to_state,
        start_ms=start_ms,
    )


# --- the rules, with exact numbers -------------------------------------------------------------


def test_stale_threshold_follows_the_cadence() -> None:
    assert stale_after_ms(5.0) == 5000  # never under 5 s
    assert stale_after_ms(1.0) == 5000
    assert stale_after_ms(0.5) == 6000
    assert stale_after_ms(0.2) == 15_000
    assert stale_after_ms(None) == 5000


def test_each_answer_says_when_it_goes_stale() -> None:
    slow = _ask_of(cadence=0.2)
    got = build_answers([slow], {}, {}, run_active=True, now=_NOW)
    assert got[0].stale_after_ms == 15_000
    got = build_answers(
        [slow], {"a1": _decision(t=1000, age_ms=100, state="on")}, {}, run_active=True, now=_NOW
    )
    assert got[0].stale_after_ms == 15_000


def test_each_status_and_the_fields_that_go_with_it() -> None:
    a = _ask_of()
    d = _decision(t=10_000, age_ms=800, state="on")
    (cur,) = build_answers([a], {"a1": d}, {"a1": _change("a1", "on", 7_000)}, run_active=True, now=_NOW)
    assert (cur.status, cur.value, cur.state, cur.answer, cur.age_ms) == ("current", "yes", "on", "yes", 800)
    assert (cur.since_ms, cur.no_clear_reading, cur.confidence) == (7_000, False, 0.9)
    assert cur.since == d.wall_time - timedelta(milliseconds=3_000)  # media time between, as wall time
    (old,) = build_answers(
        [a],
        {"a1": _decision(t=10_000, age_ms=5_001, state="off", answer="no")},
        {},
        run_active=True,
        now=_NOW,
    )
    assert (old.status, old.value, old.since_ms) == ("stale", "no", None)
    (ended,) = build_answers([a], {"a1": d}, {}, run_active=False, now=_NOW)
    assert (ended.status, ended.value) == ("run_not_active", "yes")  # the last known value stays
    (none_yet,) = build_answers([a], {}, {}, run_active=True, now=_NOW)
    assert (none_yet.status, none_yet.value, none_yet.age_ms, none_yet.t_ms) == (
        "no_readings",
        None,
        None,
        None,
    )
    (no_run,) = build_answers([a], {}, {}, run_active=False, now=_NOW)
    assert no_run.status == "run_not_active"


def test_an_abstained_reading_is_flagged_and_unknown_has_no_value() -> None:
    a = _ask_of()
    (x,) = build_answers(
        [a],
        {"a1": _decision(t=1000, age_ms=100, state="unknown", answer=None)},
        {},
        run_active=True,
        now=_NOW,
    )
    assert (x.no_clear_reading, x.value, x.state, x.answer, x.status) == (
        True,
        None,
        "unknown",
        None,
        "current",
    )
    held = _decision(t=1000, age_ms=100, state="on", answer=None)  # abstained, but the debounced state stands
    (y,) = build_answers([a], {"a1": held}, {}, run_active=True, now=_NOW)
    assert (y.no_clear_reading, y.value) == (True, "yes")


def test_since_is_only_known_for_the_state_that_the_change_led_to() -> None:
    a = _ask_of()
    d = _decision(t=9_000, age_ms=0, state="off", answer="no")
    (x,) = build_answers([a], {"a1": d}, {"a1": _change("a1", "on", 4_000)}, run_active=True, now=_NOW)
    assert x.since_ms is None  # the newest change went to `on`, the ask now reads `off`


def test_a_slow_ask_is_not_stale_after_a_few_seconds() -> None:
    slow = _ask_of(cadence=0.2)
    (x,) = build_answers(
        [slow], {"a1": _decision(t=1, age_ms=9_000, state="on")}, {}, run_active=True, now=_NOW
    )
    assert x.status == "current"


# --- over HTTP ------------------------------------------------------------------------------------


def _camera(api: Api) -> str:
    r = api.client.post(
        "/api/v1/streams", json={"name": "cam", "kind": "rtsp", "uri": "rtsp://cam.example/x"}
    )
    return str(r.json()["id"])


def test_answers_of_a_stream_that_never_ran(api: Api) -> None:
    sid = _camera(api)
    api.add_ask(sid, RED_Q)
    body = api.client.get(f"/api/v1/streams/{sid}/answers").json()
    assert (body["run_id"], body["run_state"]) == (None, "idle")
    assert datetime.fromisoformat(body["server_time"]).tzinfo is not None
    (a,) = body["answers"]
    assert (a["status"], a["value"], a["age_ms"], a["enabled"], a["archived"]) == (
        "run_not_active",
        None,
        None,
        True,
        False,
    )
    assert_problem(api.client.get("/api/v1/streams/nope/answers"), 404, "resource.not_found")


def test_answers_after_a_finished_run_one_per_ask(api: Api, clip: Path) -> None:
    stream_id, run_id, (red, boxes) = api.run_clip(clip)
    body = api.client.get(f"/api/v1/streams/{stream_id}/answers").json()
    assert (body["run_id"], body["run_state"]) == (run_id, "stopped")
    by = {a["ask_id"]: a for a in body["answers"]}
    assert list(by) == [red, boxes]  # ask order
    assert {a["status"] for a in by.values()} == {"run_not_active"}
    assert (
        by[boxes]["value"] == "0"
    )  # the count is the median of 3 readings (0, 0, 0, 1 so far): text, not a number
    assert by[red]["value"] == "yes"  # the red square (2 s to 6 s) is still there
    assert by[red]["state"] == "on"
    assert by[red]["since_ms"] == 2000  # it turned on when the square appeared
    assert by[red]["t_ms"] >= 3600
    assert by[red]["age_ms"] is not None
    assert by[red]["age_ms"] >= 0
    # a hidden ask is left out unless asked for
    assert (
        api.client.patch(f"/api/v1/streams/{stream_id}/asks/{boxes}", json={"archived": True}).status_code
        == 200
    )
    got = api.client.get(f"/api/v1/streams/{stream_id}/answers").json()["answers"]
    assert [a["ask_id"] for a in got] == [red]
    got = api.client.get(f"/api/v1/streams/{stream_id}/answers?include_archived=true").json()["answers"]
    assert [a["ask_id"] for a in got] == [red, boxes]
    assert got[1]["archived"] is True


def test_answers_while_the_run_is_active(api: Api, clip: Path) -> None:
    api.backend.delay_s = 0.25
    sid = api.file_stream(clip)["id"]
    api.add_ask(sid, RED_Q)
    deadline = time.monotonic() + 20
    seen: dict[str, Any] = {}
    while time.monotonic() < deadline:
        body = api.client.get(f"/api/v1/streams/{sid}/answers").json()
        if body["run_state"] in ("running", "degraded") and body["answers"][0]["t_ms"] is not None:
            seen = body
            break
        time.sleep(0.05)
    assert seen, "no answer while the run was active"
    assert seen["answers"][0]["status"] in ("current", "stale")
    api.wait_done(sid)


def test_decision_rows_have_value_age_and_the_newest_first_order(api: Api, clip: Path) -> None:
    _, run_id, (red, _) = api.run_clip(clip)
    base = f"/api/v1/runs/{run_id}/decisions/rows?ask_id={red}"
    asc = api.client.get(base + "&limit=1000").json()
    assert datetime.fromisoformat(asc["server_time"]).tzinfo is not None
    row = asc["items"][0]
    assert row["value"] == {"on": "yes", "off": "no", "unknown": None}[row["state"]]
    assert isinstance(row["age_ms"], int)
    assert row["age_ms"] >= 0
    desc = api.client.get(base + "&limit=1000&order=desc").json()
    assert [r["t_ms"] for r in desc["items"]] == [r["t_ms"] for r in reversed(asc["items"])]
    latest = api.client.get(base + "&limit=1&order=desc").json()
    assert latest["items"][0]["t_ms"] == asc["items"][-1]["t_ms"]
    assert latest["next_cursor"] is not None
    # paging newest first has no gap and no repeat
    seen: list[int] = []
    cursor = None
    while True:
        url = base + "&limit=7&order=desc" + (f"&cursor={cursor}" if cursor else "")
        page = api.client.get(url).json()
        seen += [r["t_ms"] for r in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == [r["t_ms"] for r in desc["items"]]
    assert api.client.get(base + "&order=sideways").status_code == 422


def test_status_and_system_status_carry_the_server_time(api: Api, clip: Path) -> None:
    sid = _camera(api)
    for url in (f"/api/v1/streams/{sid}/status", "/api/v1/system/status"):
        before = datetime.now(UTC)
        stamp = datetime.fromisoformat(api.client.get(url).json()["server_time"])
        assert abs((stamp - before).total_seconds()) < 5


def test_events_have_values_in_one_vocabulary(api: Api, clip: Path) -> None:
    _, run_id, _ = api.run_clip(clip)
    events = api.client.get(f"/api/v1/runs/{run_id}/events").json()
    on = next(e for e in events if e["to_state"] == "on")
    assert on["to_value"] == "yes"
    assert on["from_value"] == {"off": "no", "unknown": None, None: None}[on["from_state"]]


# --- the WebSocket snapshot -------------------------------------------------------------------


def test_snapshot_comes_after_status_and_before_the_beats(api: Api, clip: Path) -> None:
    api.backend.delay_s = 0.1
    sid = api.file_stream(clip)["id"]
    ask = api.add_ask(sid, RED_Q)["id"]
    run_id = api.status(sid)["run_id"]
    with api.client.websocket_connect(f"/ws/runs/{run_id}?snapshot=1") as ws:
        messages = read_until_end(ws)
    types = [m["type"] for m in messages]
    assert types[:2] == ["status", "snapshot"]
    assert types.count("snapshot") == 1
    assert "beat" in types[2:]
    snap = messages[1]
    assert snap["run_id"] == run_id
    assert datetime.fromisoformat(snap["server_time"]).tzinfo is not None
    assert [a["ask_id"] for a in snap["answers"]] == [ask]
    assert set(snap["answers"][0]) >= {"value", "state", "answer", "age_ms", "status", "no_clear_reading"}


def test_without_snapshot_nothing_changes_and_a_bad_value_is_refused(api: Api, clip: Path) -> None:
    sid = api.file_stream(clip)["id"]
    api.add_ask(sid, RED_Q)
    run_id = api.status(sid)["run_id"]
    with api.client.websocket_connect(f"/ws/runs/{run_id}") as ws:
        assert "snapshot" not in {m["type"] for m in read_until_end(ws)}
    with api.client.websocket_connect(f"/ws/runs/{run_id}?snapshot=0") as ws:
        assert receive_json(ws)["type"] == "status"
    with api.client.websocket_connect(f"/ws/runs/{run_id}?snapshot=maybe") as ws, pytest.raises(Exception):  # noqa: B017, PT011
        receive_json(ws)


def test_beats_carry_the_value_of_each_ask(api: Api, clip: Path) -> None:
    # The socket carries live beats only. The run starts with the first ask, so its decisions
    # are held until the socket is connected (the server subscribes before it sends the first
    # status); on a slow machine the run would otherwise be over before the connection is made.
    api.backend.gate = threading.Event()
    sid = api.file_stream(clip)["id"]
    api.add_ask(sid, RED_Q)
    run_id = api.status(sid)["run_id"]
    with api.client.websocket_connect(f"/ws/runs/{run_id}") as ws:
        assert receive_json(ws)["type"] == "status"
        api.backend.gate.set()
        beats = [m for m in read_until_end(ws) if m["type"] == "beat"]
    for b in beats:
        a = b["asks"][0]
        assert a["value"] == {"on": "yes", "off": "no", "unknown": None, None: None}[a["state"]]
    assert any(b["asks"][0]["value"] == "yes" for b in beats)
