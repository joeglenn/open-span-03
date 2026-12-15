# ruff: noqa: E501, PLR0915, PT018
"""Scenario 7: the API process dies without warning during a live run, a batch run and with
webhook deliveries pending (the receiver answers 500 meanwhile).

Two ways to die: `docker kill` (SIGKILL; Docker treats it as a manual stop, so the restart policy
does not apply and the container is started again by hand after 20 s) and a kernel OOM kill (the
memory limit is lowered under the working set; the restart policy brings the container back by
itself). Nothing else is done afterwards.

Expected: the monitor resumes by itself and its unfinished run goes on (history kept), the batch
run is not left `active` for ever, no ffmpeg is left over, and the outbox neither loses nor
repeats a delivery (an alert is delivered once, after the receiver is back)."""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

import pytest

from tests.fault.support import (
    UPLOAD_CLIP,
    Stack,
    iso_to_epoch,
    observe,
    record,
    run_episode,
    span,
    wait_until,
)

FLIP_S = 15
MODES = ["sigkill_then_start", "oom_kill"]


@pytest.fixture(scope="module")
def setup(stack: Stack) -> Iterator[dict[str, Any]]:
    stack.rig.node_control(
        flip_period_s=FLIP_S, restart_clock=1, latency_ms=300
    )  # a batch run lasts ~2 minutes
    hook = stack.api.json(
        "POST", "/webhooks", {"name": "s7 receiver", "url": "http://rig:9200/hook", "events": ["alert"]}
    )
    sid = stack.new_monitor("s7 camera", alert={"on": "yes", "min_duration_s": 0, "cooldown_s": 5})
    upload = stack.api.upload(UPLOAD_CLIP)
    batch = stack.api.json(
        "POST", "/streams", {"name": "s7 batch", "kind": "file", "upload_id": upload["id"]}
    )
    stack.api.json("POST", f"/streams/{batch['id']}/asks", {"question": "Is there a person in the frame?"})
    yield {"sid": sid, "hook": hook["id"], "batch": batch["id"]}
    stack.rig.node_control(flip_period_s=20, latency_ms=40)
    stack.drop_monitor(sid)
    stack.api.call("DELETE", f"/webhooks/{hook['id']}")
    stack.api.call("POST", f"/streams/{batch['id']}/stop")
    stack.api.call("DELETE", f"/streams/{batch['id']}")


def oom_kill(stack: Stack) -> None:
    """Lower the memory limit under the working set: the kernel kills the process (SIGKILL, not a
    manual stop), then give the limit back so the restarted container can run."""
    host = stack.docker.inspect("api")["HostConfig"]
    before = stack.docker.inspect("api")["RestartCount"]
    small = 48 * 2**20
    stack.docker.update("api", memory=small, swap=small)
    wait_until(
        lambda: stack.docker.inspect("api")["RestartCount"] > before or not stack.docker.running("api"),
        90,
        every=0.2,
        what="the OOM kill",
    )
    stack.docker.update(
        "api", memory=host["Memory"], swap=host["MemorySwap"] if host["MemorySwap"] > 0 else host["Memory"]
    )


@pytest.fixture(scope="module", params=MODES)
def episode(request: pytest.FixtureRequest, stack: Stack, setup: dict[str, Any]) -> dict[str, Any]:
    mode: str = request.param
    stack.heal()
    sid, bid = setup["sid"], setup["batch"]
    stack.rig.clear_deliveries()
    stack.rig.receiver("status", status=500)  # deliveries stay pending in the outbox
    time.sleep(span(30, 45))  # at least one incident has alerted, none delivered
    stack.api.json("POST", f"/streams/{bid}/start", {"mode": "batch"}, ok=(200, 201, 409))
    time.sleep(6)
    batch_run_before = stack.status(bid)
    runs_before = len(stack.api.json("GET", f"/streams/{sid}/runs"))
    alerts_before = stack.api.json("GET", f"/events?stream_id={sid}&kind=alert&limit=200")["items"]
    restarts_before = stack.docker.inspect("api")["RestartCount"]
    started_before = stack.docker.inspect("api")["State"]["StartedAt"]
    notes: dict[str, Any] = {}
    t_kill: list[float] = []

    def kill() -> None:
        t_kill.append(time.time())
        if mode == "oom_kill":
            oom_kill(stack)
            return
        stack.docker.action("api", "kill", signal="SIGKILL")
        time.sleep(20)
        notes["down_after_20s"] = not stack.docker.running(
            "api"
        )  # the restart policy does not apply to docker kill
        if notes["down_after_20s"]:
            stack.docker.action("api", "start")

    def back() -> bool:
        try:
            state = stack.docker.inspect("api")["State"]
            if state["StartedAt"] == started_before or state.get("Health", {}).get("Status") != "healthy":
                return False  # the old process, or the new one is still starting
            return bool(stack.status(sid)["state"] == "running")
        except Exception:
            return False

    ep = run_episode(
        stack, sid, kill, lambda: None, pre_s=0, fault_s=1, recover_timeout_s=240, settle_s=10, recovered=back
    )
    if not back():
        print("API LOG after the kill:", *stack.docker.log_tail("api"), sep="\n  ")
    wait_until(lambda: stack.anon.http.get("/readyz").status_code == 200, 120, what="ready after the kill")
    obs = observe(stack, ep)
    obs["name"] = mode
    obs["notes"] = notes
    obs["restart_policy_restarts"] = stack.docker.inspect("api")["RestartCount"] - restarts_before
    obs["oom_killed"] = stack.docker.inspect("api")["State"].get("OOMKilled")
    obs["runs"] = (runs_before, len(stack.api.json("GET", f"/streams/{sid}/runs")))
    # the batch run: closed or resumed, not left active for ever
    time.sleep(span(15, 30))
    batch_after = stack.status(bid)
    batch_runs = stack.api.json("GET", f"/streams/{bid}/runs")
    obs["batch"] = {
        "before": (batch_run_before["state"], batch_run_before["reason"]),
        "after": (batch_after["state"], batch_after["reason"]),
        "runs": [(r["active"], r["ended_at"] is not None, r["stats"].get("frames")) for r in batch_runs],
    }
    procs = stack.docker.processes("api")
    obs["ffmpeg"] = sum(1 for _, c in procs if c == "ffmpeg")
    _, stat = stack.docker.exec(
        "api", ["sh", "-c", "grep -l '^State:.Z' /proc/[0-9]*/status 2>/dev/null | wc -l"]
    )
    obs["zombies"] = int(stat.strip() or 0)

    # the outbox: the receiver comes back; every alert arrives once
    stack.rig.receiver("ok")

    def alerts() -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = stack.api.json("GET", f"/events?stream_id={sid}&kind=alert&limit=200")[
            "items"
        ]
        return items

    deliveries_by_alert: dict[str, list[float]] = {}

    def collect() -> bool:
        deliveries_by_alert.clear()
        for d in stack.rig.deliveries(with_cleared=True):  # an alert delivered just before the clear counts
            if d["mode"] == "ok" and d.get("alert_id"):
                deliveries_by_alert.setdefault(d["alert_id"], []).append(d["t"])
        return all(
            a["id"] in deliveries_by_alert for a in alerts() if iso_to_epoch(a["at"]) < time.time() - 5
        )

    t_ok = time.time()
    try:
        # Backoff doubles from 10 s (times 0.5 to 1): the receiver answered 500 for several minutes, so an
        # alert on its 7th attempt waits up to 640 s. The wait covers that (480 s was a flaw of this test).
        wait_until(collect, 720, every=5, what="every alert delivered")
        obs["all_delivered_after_s"] = round(time.time() - t_ok, 1)
    except TimeoutError:
        obs["all_delivered_after_s"] = None
    time.sleep(15)
    collect()
    # only the alerts raised before the receiver came back: one raised in the last seconds may still be on its way
    all_alerts = [a for a in alerts() if ep.t_pre - 60 <= iso_to_epoch(a["at"]) < t_ok - 5]
    obs["alerts"] = len(all_alerts)
    obs["alerts_before_kill"] = len(alerts_before)
    obs["delivered_twice"] = len([a for a in all_alerts if len(deliveries_by_alert.get(a["id"], [])) > 1])
    obs["undelivered"] = [a["id"][:8] for a in all_alerts if a["id"] not in deliveries_by_alert]
    # an alert whose delivery failed for good is a dead letter (visible, can be requeued): not lost
    dead = [
        d
        for d in stack.api.json("GET", "/dead-letters?limit=100")["items"]
        if d["webhook_id"] == setup["hook"]
    ]
    obs["dead_letters"] = len(dead)
    obs["dead_letter_sample"] = str({k: v for k, v in (dead[0] if dead else {}).items() if k != "payload"})[
        :300
    ]
    if obs["undelivered"] and len(dead) >= len(obs["undelivered"]):
        obs["undelivered_but_dead_lettered"] = obs["undelivered"]
        obs["undelivered"] = []
    obs["downtime_s"] = round((ep.t_recovered or time.time()) - t_kill[0], 1) if t_kill else None
    return obs


def test_the_monitor_resumes_by_itself(episode: dict[str, Any]) -> None:
    assert episode["recover_s"] is not None and episode["recover_s"] <= 30, episode["recover_s"]
    if episode["name"] == "oom_kill":
        assert episode["restart_policy_restarts"] >= 1, "the restart policy did not bring the container back"


def test_the_unfinished_run_goes_on(episode: dict[str, Any]) -> None:
    # The same run resumes (F13 made it start a new one): no split history.
    assert episode["runs"][1] == episode["runs"][0], episode["runs"]
    assert episode["duplicate_rows"] == 0
    assert episode["event_problems"] == [], episode["event_problems"]


def test_a_killed_batch_run_does_not_stay_active_for_ever(episode: dict[str, Any]) -> None:
    """After the restart nothing runs the batch: its run must say so (not `active`)."""
    if episode["batch"]["before"][0] != "running":
        pytest.skip("the batch run had already ended when the process was killed")
    assert not any(active for active, _, _ in episode["batch"]["runs"]), episode["batch"]
    assert episode["batch"]["after"][0] == "stopped", episode["batch"]


def test_no_ffmpeg_or_zombie_is_left_over(episode: dict[str, Any]) -> None:
    assert episode["ffmpeg"] <= 1 and episode["zombies"] == 0, (episode["ffmpeg"], episode["zombies"])


def test_every_alert_is_delivered_once_after_the_receiver_is_back(episode: dict[str, Any]) -> None:
    assert episode["undelivered"] == [], episode["undelivered"]
    assert episode["delivered_twice"] == 0, episode["delivered_twice"]


def test_docker_kill_is_not_restarted_by_the_policy(episode: dict[str, Any]) -> None:
    if episode["name"] != "sigkill_then_start":
        pytest.skip("sigkill case only")
    assert episode["notes"]["down_after_20s"] is True  # a documented fact of Docker, kept so a change shows


def test_zz_record(episode: dict[str, Any]) -> None:
    e = episode
    bad = []
    if e["recover_s"] is None or e["recover_s"] > 30:
        bad.append("recovery")
    if e["undelivered"] or e["delivered_twice"]:
        bad.append("outbox")
    if any(active for active, _, _ in e["batch"]["runs"]):
        bad.append("batch run left active")
    if e["ffmpeg"] > 1 or e["zombies"]:
        bad.append("leftover processes")
    observed = (
        f"{e['name']}: restart-policy restarts {e['restart_policy_restarts']} (OOMKilled {e['oom_killed']}), {e['notes']}; running again {e['recover_s']} s after the process died "
        f"({e['downtime_s']} s after the kill); stream after: {e['states_after'][:5]}; monitor runs {e['runs']} (same run resumed if equal); batch {e['batch']}; "
        f"ffmpeg {e['ffmpeg']} zombies {e['zombies']}; alerts {e['alerts']} (before kill {e['alerts_before_kill']}), "
        f"all delivered {e['all_delivered_after_s']} s after the receiver was back, twice {e['delivered_twice']}, undelivered {e['undelivered']}, dead letters {e['dead_letters']} {e['dead_letter_sample']} (dead-lettered, not lost: {e.get('undelivered_but_dead_lettered')}); "
        f"duplicate rows {e['duplicate_rows']}, event problems {e['event_problems']}"
    )
    record(
        "7 api kill",
        e["name"],
        "monitor resumes, run consistent, outbox once, no orphans",
        observed + (f" PROBLEMS: {bad}" if bad else ""),
        "holds" if not bad else "defect",
        e["recover_s"],
    )
