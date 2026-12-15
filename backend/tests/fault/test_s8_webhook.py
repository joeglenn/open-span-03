# ruff: noqa: PT018, RUF007, E501
"""Scenario 8: the webhook receiver is slow or answers 500 for two minutes, or refuses an alert
for good (400). Alerts come every 30 s from the fake node's flipping answer.

Expected: the stream does not care, deliveries are retried with backoff (10 s doubling, jitter,
a breaker after five failures in a row), nothing is lost, a permanent failure goes to the dead
letters and can be requeued, and every alert is delivered once the receiver is back."""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

import pytest

from tests.fault.support import Stack, iso_to_epoch, observe, record, run_episode, span, wait_until

FLIP_S = 15


@pytest.fixture(scope="module")
def setup(stack: Stack) -> Iterator[dict[str, Any]]:
    stack.rig.node_control(flip_period_s=FLIP_S, restart_clock=1)
    hook = stack.api.json(
        "POST", "/webhooks", {"name": "s8 receiver", "url": "http://rig:9200/hook", "events": ["alert"]}
    )
    sid = stack.new_monitor("s8 camera", alert={"on": "yes", "min_duration_s": 0, "cooldown_s": 5})
    yield {"sid": sid, "hook": hook["id"]}
    stack.rig.node_control(flip_period_s=20)
    stack.drop_monitor(sid)
    stack.api.call("DELETE", f"/webhooks/{hook['id']}")


def attempts_by_alert(stack: Stack, t0: float) -> dict[str, list[tuple[float, str]]]:
    out: dict[str, list[tuple[float, str]]] = {}
    for d in stack.rig.deliveries():
        if d.get("alert_id") and d["t"] >= t0:
            out.setdefault(d["alert_id"], []).append((d["t"] - t0, d["mode"]))
    return out


def alerts_since(stack: Stack, sid: str, t0: float) -> list[dict[str, Any]]:
    items = stack.api.json("GET", f"/events?stream_id={sid}&kind=alert&limit=200")["items"]
    return [a for a in items if iso_to_epoch(a["at"]) >= t0]


CASES: dict[str, dict[str, Any]] = {
    "status_500_for_2min": {
        "mode": "status",
        "status": 500,
        "fault_s": span(75, 120),
    },  # 10 s backoff, doubling
    "slow_answer_past_timeout": {"mode": "slow", "ms": 15000, "fault_s": span(60, 75)},
    "permanent_400_then_requeue": {"mode": "status", "status": 400, "fault_s": span(40, 60)},
}


@pytest.fixture(scope="module", params=list(CASES))
def episode(request: pytest.FixtureRequest, stack: Stack, setup: dict[str, Any]) -> dict[str, Any]:
    name: str = request.param
    stack.heal()
    c = CASES[name]
    sid = setup["sid"]
    stack.rig.clear_deliveries()
    ep = run_episode(
        stack,
        sid,
        lambda: stack.rig.receiver(c["mode"], ms=c.get("ms", 0), status=c.get("status", 500)),
        lambda: None,
        pre_s=5,
        fault_s=c["fault_s"],
        recover_timeout_s=30,
        settle_s=0,
    )
    t_fault_end = time.time()
    obs = observe(stack, ep)
    in_fault = [a for a in alerts_since(stack, sid, ep.t_apply - 5) if iso_to_epoch(a["at"]) <= t_fault_end]
    obs["alerts_in_fault"] = len(in_fault)
    obs["attempts_in_fault"] = {
        a["id"][:8]: [(round(t), m) for t, m in v]
        for a in in_fault
        if (v := attempts_by_alert(stack, ep.t_apply - 5).get(a["id"]))
    }
    status_before = stack.api.json("GET", f"/webhooks/{setup['hook']}")
    obs["breaker_in_fault"] = status_before.get("breaker")
    dead_before = stack.api.json("GET", "/dead-letters?limit=100")["items"]
    obs["dead_letters_in_fault"] = len([d for d in dead_before if d["webhook_id"] == setup["hook"]])
    if name == "permanent_400_then_requeue":
        stack.rig.receiver("ok")
        n = stack.api.json("POST", f"/webhooks/{setup['hook']}/requeue-failed", {})["requeued"]
        obs["requeued"] = n
    else:
        stack.rig.receiver("ok")
    t_ok = time.time()

    def all_delivered() -> bool:
        got = attempts_by_alert(stack, ep.t_apply - 5)
        mine = [a for a in alerts_since(stack, sid, ep.t_apply - 5) if iso_to_epoch(a["at"]) <= t_fault_end]
        return all(any(m == "ok" for _, m in got.get(a["id"], [])) for a in mine)

    try:
        wait_until(all_delivered, 240, every=3, what="alerts of the fault delivered")
        obs["delivered_after_s"] = round(time.time() - t_ok, 1)
    except TimeoutError:
        obs["delivered_after_s"] = None
    time.sleep(10)
    got = attempts_by_alert(stack, ep.t_apply - 5)
    obs["ok_twice"] = len([k for k, v in got.items() if sum(1 for _, m in v if m == "ok") > 1])
    dead_after = [
        d
        for d in stack.api.json("GET", "/dead-letters?limit=100")["items"]
        if d["webhook_id"] == setup["hook"]
    ]
    obs["dead_letters_after"] = len(dead_after)
    obs["name"] = name
    obs["total_attempts"] = sum(len(v) for v in got.values())
    return obs


def test_the_stream_does_not_care(episode: dict[str, Any]) -> None:
    assert episode["stuck_running_s"] <= 10 and episode["duplicate_rows"] == 0
    assert episode["healthz_fault"]["max_ms"] < 1500


def test_failed_deliveries_are_retried_with_backoff(episode: dict[str, Any]) -> None:
    if episode["name"] == "permanent_400_then_requeue":
        pytest.skip("a 400 is permanent: no retries")
    first: list[tuple[int, str]] = max(episode["attempts_in_fault"].values(), key=len, default=[])
    times = [t for t, m in first if m != "ok"]
    assert len(times) >= 2, first
    gaps = [b - a for a, b in zip(times, times[1:], strict=False)]
    assert all(g >= 4 for g in gaps), gaps  # 10 s doubling with jitter 0.5..1, never a hammering loop
    assert episode["total_attempts"] < 60, episode["total_attempts"]


def test_a_permanent_failure_is_a_dead_letter_and_can_be_requeued(episode: dict[str, Any]) -> None:
    if episode["name"] != "permanent_400_then_requeue":
        pytest.skip("400 case only")
    assert episode["dead_letters_in_fault"] >= 1, episode["dead_letters_in_fault"]
    assert episode["requeued"] >= 1 and episode["dead_letters_after"] == 0, (
        episode["requeued"],
        episode["dead_letters_after"],
    )


def test_every_alert_is_delivered_when_the_receiver_is_back(episode: dict[str, Any]) -> None:
    assert episode["delivered_after_s"] is not None and episode["delivered_after_s"] <= 150, episode[
        "delivered_after_s"
    ]
    assert episode["ok_twice"] == 0


def test_zz_record(episode: dict[str, Any]) -> None:
    e = episode
    bad = []
    if e["delivered_after_s"] is None or e["delivered_after_s"] > 150:
        bad.append("delivery after recovery")
    if e["ok_twice"]:
        bad.append("delivered twice")
    observed = (
        f"alerts in fault {e['alerts_in_fault']}; attempts (s from start, receiver mode) {e['attempts_in_fault']}; webhook breaker {e['breaker_in_fault']}; "
        f"dead letters in fault {e['dead_letters_in_fault']} after {e['dead_letters_after']}; requeued {e.get('requeued')}; "
        f"all delivered {e['delivered_after_s']} s after the receiver came back; delivered twice {e['ok_twice']}; total attempts {e['total_attempts']}; "
        f"stream {e['states_fault']}; healthz max {e['healthz_fault']['max_ms']} ms"
    )
    record(
        "8 webhook",
        e["name"],
        "backoff, nothing lost, dead letter and requeue, delivered once when back",
        observed + (f" PROBLEMS: {bad}" if bad else ""),
        "holds" if not bad else "defect",
        e["delivered_after_s"],
    )
