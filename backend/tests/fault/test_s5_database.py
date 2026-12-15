# ruff: noqa: PLR0915, C416, E501, PT018
"""Scenario 5: the database container restarts, stops for 60 s, or freezes for 30 s (docker
pause: connections stay open and nothing answers) during a live run with an alert rule and a
webhook, with a second dispatcher on the same outbox.

Expected: the API does not crash or restart; `/readyz` says not ready while the database is
away and ready after; the stream shows `degraded` with the reason; the decisions of the
outage are buffered (cap: `WriterConfig.max_rows`) and stored afterwards without a hole or a
duplicate; sessions stay valid; an alert is delivered once by exactly one dispatcher."""

from __future__ import annotations

import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest

from openspan03.services.persistence_writer import WriterConfig
from tests.fault.dispatcher import SecondDispatcher
from tests.fault.support import (
    Api,
    Probe,
    Stack,
    gaps,
    iso_to_epoch,
    observe,
    record,
    run_episode,
    run_rows,
    span,
    yes_starts,
)

FLIP_S = 15


@dataclass(frozen=True)
class Fault:
    apply: str
    clear: str | None
    fault_s: int


FAULTS = {
    "restart": Fault("restart", None, 2),
    "stop_60s": Fault("stop", "start", span(40, 60)),
    "pause_30s": Fault("pause", "unpause", 30),
}


@pytest.fixture(scope="module")
def setup(stack: Stack) -> Iterator[dict[str, Any]]:
    stack.rig.node_control(flip_period_s=FLIP_S, restart_clock=1)
    hook = stack.api.json(
        "POST", "/webhooks", {"name": "s5 receiver", "url": "http://rig:9200/hook", "events": ["alert"]}
    )
    sid = stack.new_monitor("s5 camera", alert={"on": "yes", "min_duration_s": 0, "cooldown_s": 5})
    second = SecondDispatcher(stack.docker)
    second.start()
    yield {"sid": sid, "hook": hook["id"], "session": stack.session_api(), "second": second}
    second.stop()
    stack.rig.node_control(flip_period_s=20)
    stack.drop_monitor(sid)
    stack.api.call("DELETE", f"/webhooks/{hook['id']}")


@pytest.fixture(scope="module", params=list(FAULTS))
def episode(request: pytest.FixtureRequest, stack: Stack, setup: dict[str, Any]) -> dict[str, Any]:
    name: str = request.param
    stack.heal()
    f = FAULTS[name]
    sid: str = setup["sid"]
    session: Api = setup["session"]
    restarts_before = stack.docker.inspect("api")["RestartCount"]
    token_probe = Probe(lambda: stack.api.get("/auth/me").status_code)
    session_probe = Probe(lambda: session.get("/auth/me").status_code)
    list_probe = Probe(lambda: stack.api.get("/streams").status_code)

    def problem_call() -> tuple[int, str | None, bool]:
        r = stack.api.get("/streams")
        code = r.json().get("code") if r.status_code != 200 else None
        return r.status_code, code, "retry-after" in r.headers

    problem_probe = Probe(problem_call)

    def apply() -> None:
        if f.apply == "restart":
            stack.docker.action("db", "restart", t=5)
        else:
            stack.docker.action("db", f.apply)

    def clear() -> None:
        if f.clear:
            stack.docker.action("db", f.clear)

    def back() -> bool:
        try:
            ready = stack.anon.http.get("/readyz").status_code == 200
            st = stack.status(sid)
        except Exception:
            return False
        return ready and st["state"] == "running"

    ep = run_episode(
        stack,
        sid,
        apply,
        clear,
        pre_s=span(15, 30),
        fault_s=f.fault_s,
        recover_timeout_s=150,
        settle_s=span(
            60, 60
        ),  # alerts of the last seconds are delivered with the webhook backoff (10 s, doubling)
        recovered=back,
    )
    for p in (token_probe, session_probe, list_probe, problem_probe):
        p.stop()
    obs_problems = [v for v in problem_probe.values(ep.t_apply, ep.t_end) if isinstance(v, tuple)]
    obs = observe(stack, ep)
    w = stack.watcher
    assert w is not None
    obs["name"] = name
    obs["api_restarts"] = stack.docker.inspect("api")["RestartCount"] - restarts_before
    obs["api_running"] = stack.docker.running("api")
    obs["ready_codes"] = sorted({s.ready for s in w.ready_window(ep.t_apply, ep.t_clear + 5)})
    ready_back = next((s.t for s in w.ready_window(ep.t_clear, ep.t_end) if s.ready == 200), None)
    obs["ready_back_s"] = None if ready_back is None else round(ready_back - ep.t_clear, 1)
    first_503 = next((s.t for s in w.ready_window(ep.t_apply, ep.t_end) if s.ready != 200), None)
    obs["ready_down_after_s"] = None if first_503 is None else round(first_503 - ep.t_apply, 1)
    obs["token_codes"] = sorted({v for v in token_probe.values(ep.t_apply, ep.t_end)}, key=str)
    obs["session_codes"] = sorted({v for v in session_probe.values(ep.t_apply, ep.t_end)}, key=str)
    obs["session_after"] = session.get("/auth/me").status_code
    obs["problem_answers"] = obs_problems
    obs["list_codes"] = sorted({v for v in list_probe.values(ep.t_apply, ep.t_end)}, key=str)
    obs["slowest_request_s"] = round(
        max(p.slowest(ep.t_apply, ep.t_clear) for p in (token_probe, session_probe, list_probe)), 1
    )
    obs["unexpected_answer_log"] = []
    codes = {*obs["token_codes"], *obs["session_codes"], *obs["list_codes"]}
    if codes - {200, 503} or any(v[:2] != (503, "database.unavailable") for v in obs_problems if v[0] != 200):
        # a 500 where a coded 503 is expected: keep the API's own account of it (seen in 2 of 20 runs)
        obs["unexpected_answer_log"] = stack.docker.log_since("api", ep.t_apply - 1)
    # decisions: no hole larger than the outage plus the recovery, none stored twice
    rows, _ = run_rows(stack, sid)
    asks = sorted({r["ask_id"] for r in rows})
    ask_rows_gap = max((g for a in asks for _, g in gaps(rows, a)), default=0)
    obs["max_gap_ms"] = ask_rows_gap
    window_ms = int((ep.t_clear - ep.t_apply + (ep.recover_s or 0)) * 1000)
    obs["gap_budget_ms"] = window_ms + 8000
    in_outage = [r for r in rows if ep.t_apply <= iso_to_epoch(r["wall_time"]) <= ep.t_clear]
    obs["rows_stored_with_outage_wall_time"] = len(in_outage)
    # the run row and the timeline agree after the outage
    runs = stack.api.json("GET", f"/streams/{sid}/runs")
    run = stack.api.json("GET", f"/runs/{runs[0]['id']}")
    status = stack.status(sid)
    last_t = max((r["t_ms"] for r in rows if r["run_id"] == runs[0]["id"]), default=0)
    obs["run"] = {
        "active": run["active"],
        "ended_at": run["ended_at"],
        "head_ms": status["head_ms"],
        "last_row_ms": last_t,
        "lag_ms": status["head_ms"] - last_t,
    }
    # alerts: stored, delivered, delivered once
    node = stack.rig.node_control()
    alerts = stack.api.json("GET", f"/events?stream_id={sid}&kind=alert&limit=200")["items"]
    window_alerts = [a for a in alerts if ep.t_apply - 2 <= iso_to_epoch(a["at"]) <= ep.t_clear]
    obs["yes_starts_in_fault"] = yes_starts(node, ep.t_apply, ep.t_clear)
    obs["alerts_stored_in_fault"] = len(window_alerts)
    early = [
        (round(d["t"], 1), str(d.get("alert_id"))[:8], d["mode"])
        for d in stack.rig.deliveries(with_cleared=True)
        if d["t"] >= ep.t_apply
    ]
    obs["receiver_early"] = early
    time.sleep(20)  # the dispatchers poll every 5 s; give the outbox time after recovery
    # Judge each alert against everything the receiver recorded for it, also what a clear removed from
    # the list (the stream's first alert is delivered while the module starts, before any case).
    deliveries = stack.rig.deliveries(with_cleared=True)
    per_alert: dict[str, int] = {}
    for d in deliveries:
        if d.get("alert_id") and d["mode"] == "ok":
            per_alert[d["alert_id"]] = per_alert.get(d["alert_id"], 0) + 1
    obs["alerts_total"] = len(alerts)
    obs["alerts_delivered"] = len([a for a in alerts if per_alert.get(a["id"], 0) >= 1])
    obs["alerts_delivered_twice"] = len([a for a in alerts if per_alert.get(a["id"], 0) > 1])
    obs["alerts_undelivered"] = [a["id"][:8] for a in alerts if per_alert.get(a["id"], 0) == 0]
    obs["second_dispatcher"] = setup["second"].stats()
    obs["undelivered_log"] = []
    if obs["alerts_undelivered"]:  # what the outbox says about them (status, attempts, last error)
        log = stack.api.json("GET", f"/webhooks/{setup['hook']}/deliveries?limit=100")["items"]
        obs["undelivered_log"] = [
            str(i)[:1200] for i in log if any(prefix in str(i) for prefix in obs["alerts_undelivered"])
        ]
        archived = stack.rig.archived_deliveries()
        obs["undelivered_in_archive"] = [
            (a["alert_id"][:8], a["delivery"][:8], round(a["t"], 2), a["mode"], round(a["cleared_at"], 2))
            for a in archived
            if a.get("alert_id") and a["alert_id"][:8] in obs["alerts_undelivered"]
        ]
        obs["receiver_tail"] = [
            (round(d["t"], 1), d["mode"], str(d.get("alert_id"))[:8], d.get("delivery", "")[:8])
            for d in deliveries[-12:]
        ]
        obs["undelivered_alerts"] = [str(a)[:300] for a in alerts if a["id"][:8] in obs["alerts_undelivered"]]
    obs["cap_rows"] = WriterConfig().max_rows
    return obs


def test_the_api_does_not_crash_and_the_event_loop_answers(episode: dict[str, Any]) -> None:
    assert episode["api_running"] and episode["api_restarts"] == 0
    lat = episode["healthz_fault"]
    assert lat["failed"] == 0 and lat["max_ms"] < 1500, lat


def test_readyz_is_not_ready_while_down_and_ready_after(episode: dict[str, Any]) -> None:
    if episode["name"] != "restart":
        assert 503 in episode["ready_codes"], episode["ready_codes"]
        assert episode["ready_down_after_s"] is not None and episode["ready_down_after_s"] <= 5, episode[
            "ready_down_after_s"
        ]
    assert episode["ready_back_s"] is not None and episode["ready_back_s"] <= 40, episode["ready_back_s"]


def test_the_stream_recovers_by_itself(episode: dict[str, Any]) -> None:
    assert episode["recover_s"] is not None and episode["recover_s"] <= 60, episode["recover_s"]


def test_requests_in_the_outage_end_in_a_coded_503_and_do_not_hang(episode: dict[str, Any]) -> None:
    """With the database away every authenticated route answers 503 `database.unavailable` (sessions and
    tokens live in it); a client must not wait for the whole outage."""
    assert episode["slowest_request_s"] <= 12, episode[
        "slowest_request_s"
    ]  # the API gives up after about 8 s
    assert set(episode["token_codes"]) <= {200, 503}, episode["token_codes"]
    # every refusal is the project's problem with a Retry-After, not a bare 5xx
    refused = [v for v in episode["problem_answers"] if v[0] != 200]
    assert all(v == (503, "database.unavailable", True) for v in refused), (
        refused,
        episode["unexpected_answer_log"],
    )
    if episode["name"] == "pause_30s":
        assert refused, "a frozen database for 30 s must have produced at least one 503"


def test_sessions_stay_valid(episode: dict[str, Any]) -> None:
    assert 401 not in episode["token_codes"] and 401 not in episode["session_codes"], (
        episode["token_codes"],
        episode["session_codes"],
    )
    assert episode["session_after"] == 200


def test_decisions_buffered_without_a_hole_or_a_duplicate(episode: dict[str, Any]) -> None:
    assert episode["dropped_rows"] == 0
    assert episode["duplicate_rows"] == 0
    assert episode["max_gap_ms"] <= episode["gap_budget_ms"], (
        episode["max_gap_ms"],
        episode["gap_budget_ms"],
    )
    assert episode["event_problems"] == []


def test_the_run_row_and_the_timeline_agree(episode: dict[str, Any]) -> None:
    run = episode["run"]
    assert run["active"] and run["ended_at"] is None, run
    assert 0 <= run["lag_ms"] <= 10000, run


def test_an_alert_raised_in_the_outage_is_delivered_after_it(episode: dict[str, Any]) -> None:
    if episode["name"] == "restart":
        pytest.skip("a 2 s restart may not contain an incident start")
    assert episode["yes_starts_in_fault"] >= 1
    assert episode["alerts_stored_in_fault"] >= episode["yes_starts_in_fault"] - 1, (
        episode["alerts_stored_in_fault"],
        episode["yes_starts_in_fault"],
    )
    assert episode["alerts_undelivered"] == [], episode["alerts_undelivered"]


def test_no_alert_is_delivered_twice_by_two_dispatchers(episode: dict[str, Any]) -> None:
    assert episode["alerts_delivered_twice"] == 0, episode["alerts_delivered_twice"]


def test_zz_record(episode: dict[str, Any]) -> None:
    e = episode
    bad = []
    if e["recover_s"] is None or e["recover_s"] > 60:
        bad.append("recovery")
    if e["alerts_stored_in_fault"] < e["yes_starts_in_fault"] - 1:
        bad.append(
            f"alerts lost in the outage ({e['alerts_stored_in_fault']} stored, {e['yes_starts_in_fault']} incidents)"
        )
    if e["slowest_request_s"] > 15:
        bad.append(f"a request waited {e['slowest_request_s']} s")
    if e["alerts_undelivered"] or e["alerts_delivered_twice"]:
        bad.append(f"alerts undelivered {e['alerts_undelivered']} twice {e['alerts_delivered_twice']}")
    if e["session_after"] != 200 or 401 in e["session_codes"]:
        bad.append("session")
    if e["max_gap_ms"] > e["gap_budget_ms"] or e["duplicate_rows"]:
        bad.append("decision hole or duplicate")
    observed = (
        f"api restarts {e['api_restarts']}; ready codes {e['ready_codes']}, 503 after {e['ready_down_after_s']} s, ready again {e['ready_back_s']} s after the fault; "
        f"stream {e['states_fault']}; token {e['token_codes']} session {e['session_codes']} (after {e['session_after']}) streams-list {e['list_codes']}; "
        f"max decision gap {e['max_gap_ms']} ms (budget {e['gap_budget_ms']}), dropped rows {e['dropped_rows']} (cap {e['cap_rows']} buffered), dup rows {e['duplicate_rows']}; "
        f"run {e['run']}; alerts {e['alerts_total']} stored ({e['alerts_stored_in_fault']} in the fault, {e['yes_starts_in_fault']} expected), "
        f"in archive {e.get('undelivered_in_archive')}, delivered {e['alerts_delivered']}, twice {e['alerts_delivered_twice']}, undelivered {e['alerts_undelivered']} {e['undelivered_log']} {e.get('receiver_tail')} early {e['receiver_early']}; second dispatcher (delivered, retried, dead) {e['second_dispatcher']}; "
        f"slowest request in the outage {e['slowest_request_s']} s; healthz max {e['healthz_fault']['max_ms']} ms; event problems {e['event_problems']}"
        + (
            f"; API log of the unexpected answer {e['unexpected_answer_log']}"
            if e["unexpected_answer_log"]
            else ""
        )
    )
    record(
        "5 database",
        e["name"],
        "no crash, readyz truthful, buffered and stored without hole, sessions valid, alerts once",
        observed + (f" PROBLEMS: {bad}" if bad else ""),
        "holds" if not bad else "defect",
        e["recover_s"],
    )
