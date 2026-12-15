# ruff: noqa: PLC0415, PT018, E501
"""Scenario 4: the camera drops. A real clip is looped as an RTSP camera; the fault proxy in
front of it cuts the connection (5 s, 60 s, 10 min), flaps it every 3 s for 2 minutes, or
changes the password after a good start (every `Authorization` header is replaced).

Expected: the source reconnects by itself, the stream shows `degraded` with a `source ...`
reason and goes back to `running`, one outage is one gap in the decisions (nothing is made up
for the missing time), no alert storm, and an incident that was running stays one incident."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest

from tests.fault.support import Stack, observe, record, run_episode, span


@dataclass(frozen=True)
class Cut:
    mode: str  # the proxy mode while the camera is gone
    fault_s: int
    flap_s: float = 0.0  # >0: alternate between the mode and pass every flap_s seconds
    recover_limit_s: int = 40


CUTS = {
    "cut_5s": Cut("refuse", 5),
    "cut_60s": Cut("refuse", span(45, 60)),  # the reconnect backoff tops out at 30 s
    "cut_10min": Cut("refuse", span(150, 600)),  # five tries at the 30 s cap, then the same again
    "flapping_3s_2min": Cut("refuse", span(60, 120), flap_s=3.0),
    "wrong_password": Cut("badauth", 90, recover_limit_s=130),
}


@pytest.fixture(scope="module")
def monitor(stack: Stack) -> Iterator[str]:
    # one incident while the answer is yes; a gap of 60 s away from yes before a new one
    stack.rig.node_control(flip_period_s=20)
    sid = stack.new_monitor("s4 camera", alert={"on": "yes", "min_duration_s": 0, "cooldown_s": 60})
    yield sid
    stack.drop_monitor(sid)


def alerts(stack: Stack, sid: str, t0: float, t1: float) -> int:
    items = stack.api.json("GET", f"/events?stream_id={sid}&kind=alert&limit=200")["items"]
    from tests.fault.support import iso_to_epoch

    return sum(1 for e in items if t0 <= iso_to_epoch(e["at"]) <= t1)


@pytest.fixture(scope="module", params=list(CUTS))
def episode(request: pytest.FixtureRequest, stack: Stack, monitor: str) -> dict[str, Any]:
    name: str = request.param
    stack.heal()
    cut = CUTS[name]
    flapper: dict[str, Any] = {"stop": threading.Event(), "thread": None}

    def flap() -> None:
        down = True
        while not flapper["stop"].wait(cut.flap_s):
            down = not down
            stack.rig.proxy("camera", cut.mode if down else "pass")

    def apply() -> None:
        stack.rig.proxy("camera", cut.mode)
        if cut.flap_s:
            flapper["thread"] = threading.Thread(target=flap, name="fault-flapper", daemon=True)
            flapper["thread"].start()

    def clear() -> None:
        flapper["stop"].set()
        if flapper["thread"] is not None:
            flapper["thread"].join(10)
        stack.rig.proxy("camera", "pass")

    n_before = len(stack.docker.processes("api"))
    t_start = time.time()
    ep = run_episode(
        stack,
        monitor,
        apply,
        clear,
        pre_s=span(12, 25),
        fault_s=cut.fault_s,
        recover_timeout_s=cut.recover_limit_s + 60,
        settle_s=span(10, 20),
    )
    obs = observe(stack, ep)
    mon = stack.api.json("GET", f"/streams/{monitor}/monitor")["health"]
    obs["monitor"] = {
        k: mon.get(k)
        for k in ("state", "reason", "reconnects", "source_outages", "restarts", "last_frame_age_s")
    }
    obs["alerts_in_episode"] = alerts(stack, monitor, t_start, time.time())
    obs["alert_budget"] = (ep.t_end - t_start) // 40 + 2  # at most one incident per two flips, plus slack
    obs["ffmpeg"] = sum(1 for _, comm in stack.docker.processes("api") if comm == "ffmpeg")
    obs["processes_before_after"] = (n_before, len(stack.docker.processes("api")))
    obs["name"] = name
    obs["limit"] = cut.recover_limit_s
    obs["window"] = (ep.t_apply, ep.t_clear)
    return obs


def test_the_event_loop_stays_responsive(episode: dict[str, Any]) -> None:
    lat = episode["healthz_fault"]
    assert lat["failed"] == 0 and lat["p95_ms"] < 250 and lat["max_ms"] < 1500, lat


def test_reconnects_by_itself(episode: dict[str, Any]) -> None:
    assert episode["recover_s"] is not None and episode["recover_s"] <= episode["limit"], (
        episode["recover_s"],
        episode["limit"],
    )


def test_the_stream_shows_the_source_trouble_with_a_reason(episode: dict[str, Any]) -> None:
    if episode["name"] == "cut_5s":
        pytest.skip("a 5 s cut may be over before the next status sample")
    degraded = [(s, r) for s, r in episode["states_fault"] if s == "degraded"]
    assert degraded, episode["states_fault"]
    assert all(str(r).startswith("source ") for _, r in degraded), degraded
    assert episode["stuck_running_s"] <= 10, episode["stuck_running_s"]


def test_the_wrong_password_is_named(episode: dict[str, Any]) -> None:
    if episode["name"] != "wrong_password":
        pytest.skip("only the password case")
    reasons = " ".join(str(r) for _, r in episode["states_fault"])
    assert "auth_failed" in reasons, episode["states_fault"]


def test_one_outage_is_one_gap_and_nothing_is_made_up(episode: dict[str, Any]) -> None:
    if episode["name"] == "cut_5s":
        pytest.skip("too short for a stable row count")
    if not episode["name"].startswith("flapping"):
        assert episode["rows_in_fault"] <= 3, episode[
            "rows_in_fault"
        ]  # nothing decided while there is no picture
    assert episode.get("max_rows_per_s_after_clear", 0) <= 6
    assert episode["duplicate_rows"] == 0


def test_the_run_goes_on_and_ffmpeg_is_not_leaked(episode: dict[str, Any]) -> None:
    assert episode["ffmpeg"] <= 1, episode["ffmpeg"]
    assert episode["monitor"]["state"] == "running", episode["monitor"]
    assert episode["runs"] <= 2, episode["runs"]


def test_no_alert_storm_and_the_incident_stays_one(episode: dict[str, Any]) -> None:
    assert episode["alerts_in_episode"] <= episode["alert_budget"], (
        episode["alerts_in_episode"],
        episode["alert_budget"],
    )
    assert episode["event_problems"] == [], episode["event_problems"]


def test_zz_record(episode: dict[str, Any]) -> None:
    e = episode
    bad = []
    if e["recover_s"] is None or e["recover_s"] > e["limit"]:
        bad.append("recovery")
    if e["ffmpeg"] > 1:
        bad.append("leaked ffmpeg")
    if e["alerts_in_episode"] > e["alert_budget"]:
        bad.append("alert storm")
    if e["stuck_running_s"] > 10:
        bad.append("running while stuck")
    observed = (
        f"states {e['states_fault'][:6]}; monitor {e['monitor']}; rows in fault {e['rows_in_fault']} "
        f"(pre {e['rows_per_s_pre']}/s, burst after {e.get('max_rows_per_s_after_clear')}/s); runs {e['runs']}; "
        f"alerts {e['alerts_in_episode']} (budget {e['alert_budget']}); ffmpeg {e['ffmpeg']}; "
        f"healthz p95 {e['healthz_fault']['p95_ms']} ms max {e['healthz_fault']['max_ms']} ms; "
        f"mem MB {e['mem_before'][0]}->{e['mem_end_of_fault'][0]}->{e['mem_after'][0]}"
    )
    record(
        "4 camera",
        e["name"],
        "reconnects by itself, degraded with a source reason, one gap, no alert storm",
        observed + (f" PROBLEMS: {bad}" if bad else ""),
        "holds" if not bad else "defect",
        e["recover_s"],
    )
