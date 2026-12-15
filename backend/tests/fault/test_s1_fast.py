# ruff: noqa: PT018, E501
"""Scenario 1: the fast endpoint (decisions) is down, hangs, is slow, answers 500 or cuts the answer.

A real clip runs as a live camera (a monitor) and a second real clip runs as one batch run
that is started while the fault is on. Each fault is applied mid-run, held, removed, and the
app must come back by itself. What a user sees is the stream's `state` and `reason` and the
system status of the endpoint; `/readyz` is about the database and the housekeeping only.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest

from tests.fault.support import (
    UPLOAD_CLIP,
    Stack,
    observe,
    record,
    run_episode,
    span,
    wait_until,
)


@dataclass(frozen=True)
class Fault:
    mode: str
    fault_s: int
    ms: int = 0


# Beat time = one frame at 5 frames a second = 200 ms: slow_2x answers after 400 ms, slow_10x after 2 s.
FAULTS = {
    "down": Fault("refuse", span(60, 180)),
    "hang": Fault("hang", span(60, 90)),  # the F1 window (about 33 s) plus the paused state after it
    "slow_2x": Fault("slow", span(40, 60), 400),
    "slow_10x": Fault("slow", span(40, 60), 2000),
    "http500": Fault("http500", span(30, 45)),
    "cut_mid_response": Fault("cut", span(30, 45)),
}


@pytest.fixture(scope="module")
def monitor(stack: Stack) -> Iterator[str]:
    sid = stack.new_monitor("s1 camera", alert={"on": "yes", "min_duration_s": 0, "cooldown_s": 5})
    yield sid
    stack.drop_monitor(sid)


@pytest.fixture(scope="module")
def batch(stack: Stack) -> Iterator[dict[str, Any]]:
    """A file stream of a second real clip; `frames` is what a fault-free run analyses."""
    upload = stack.api.upload(UPLOAD_CLIP)
    stream = stack.api.json(
        "POST", "/streams", {"name": "s1 batch", "kind": "file", "upload_id": upload["id"]}
    )
    sid = stream["id"]
    stack.api.json("POST", f"/streams/{sid}/asks", {"question": "Is there a person in the frame?"})
    if stack.watcher is not None:
        stack.watcher.stream_ids.append(sid)
    done = wait_until(
        lambda: (st := stack.status(sid))["state"] == "stopped" and st["reason"] == "end of media" and st, 300
    )
    yield {"id": sid, "frames": done["stats"]["frames"], "answers": done["stats"]["answers"]}
    stack.api.call("DELETE", f"/streams/{sid}")


def start_batch(stack: Stack, sid: str) -> None:
    stack.api.json("POST", f"/streams/{sid}/start", {"mode": "batch"}, ok=(200, 201, 409))


@pytest.fixture(scope="module", params=list(FAULTS))
def episode(
    request: pytest.FixtureRequest, stack: Stack, monitor: str, batch: dict[str, Any]
) -> dict[str, Any]:
    name: str = request.param
    stack.heal()
    f = FAULTS[name]
    sid = monitor
    started: list[float] = []

    def apply() -> None:
        stack.rig.proxy("fast", f.mode, f.ms)

        def later() -> None:
            start_batch(stack, batch["id"])
            started.append(1)

        threading.Timer(5, later).start()

    ep = run_episode(
        stack,
        sid,
        apply,
        lambda: stack.rig.proxy("fast", "pass"),
        pre_s=span(15, 30),
        fault_s=f.fault_s,
        recover_timeout_s=120,
    )
    obs = observe(stack, ep, "fast")
    final = wait_until(
        lambda: (st := stack.status(batch["id"]))["state"] in ("stopped", "failed") and st, 420, every=2
    )
    obs["batch"] = {
        "state": final["state"],
        "reason": final["reason"],
        "frames": final["stats"]["frames"],
        "of": batch["frames"],
    }
    obs["batch_states"] = stack.watcher.states(ep.t_apply, ep.t_end, batch["id"]) if stack.watcher else []
    obs["name"] = name
    return obs


def verdict(name: str, ok: bool, expected: str, observed: str) -> None:
    record("1 fast", name, expected, observed, "holds" if ok else "defect")


def test_the_event_loop_stays_responsive(episode: dict[str, Any]) -> None:
    lat = episode["healthz_fault"]
    assert lat["failed"] == 0 and lat["p95_ms"] < 250 and lat["max_ms"] < 1500, lat


def test_stream_state_tells_the_truth(episode: dict[str, Any]) -> None:
    """Not running with a reason, or still moving: never `running` while nothing is decided."""
    assert episode["stuck_running_s"] <= 10, (episode["states_fault"], episode["stuck_running_s"])
    if episode["name"] not in ("slow_2x", "slow_10x"):
        assert episode["first_not_running_s"] is not None and episode["first_not_running_s"] <= 20, episode[
            "states_fault"
        ]
        reasons = " ".join(str(r) for _, r in episode["states_fault"])
        assert "fast" in reasons, episode["states_fault"]


def test_the_system_status_names_the_endpoint(episode: dict[str, Any]) -> None:
    if episode["name"] in ("slow_2x", "slow_10x"):
        pytest.skip("a slow endpoint that still answers is not a state of its own")
    states = {s for s, _, _ in episode["endpoint_fault"]}
    assert states & {"down", "warming"}, episode["endpoint_fault"]
    assert episode["endpoint_after"] == ["ready"], episode["endpoint_after"]


def test_recovers_by_itself(episode: dict[str, Any]) -> None:
    assert episode["recover_s"] is not None and episode["recover_s"] <= 30, episode["recover_s"]


def test_beats_are_dropped_not_queued(episode: dict[str, Any]) -> None:
    assert episode.get("max_rows_per_s_after_clear", 0) <= 6, episode.get("max_rows_per_s_after_clear")
    assert episode["rows_per_s_after"] > 0.5 * episode["rows_per_s_pre"], (
        episode["rows_per_s_pre"],
        episode["rows_per_s_after"],
    )


def test_no_duplicate_or_broken_decisions(episode: dict[str, Any]) -> None:
    assert episode["duplicate_rows"] == 0
    assert episode["event_problems"] == [], episode["event_problems"]


def test_memory_is_bounded(episode: dict[str, Any]) -> None:
    """RSS of the API process (the working set also counts file cache): at most 40 MB more."""
    before, during, after = episode["mem_before"][1], episode["mem_end_of_fault"][1], episode["mem_after"][1]
    assert during - before < 40 and after - before < 40, (before, during, after)


def test_a_batch_run_started_in_the_fault_is_complete_afterwards(episode: dict[str, Any]) -> None:
    b = episode["batch"]
    assert (b["state"], b["reason"]) == ("stopped", "end of media"), b
    assert b["frames"] == b["of"], b


def test_zz_record(episode: dict[str, Any]) -> None:
    """One report row per fault."""
    e = episode
    bad = []
    if e["recover_s"] is None or e["recover_s"] > 30:
        bad.append("recovery")
    if e["stuck_running_s"] > 10:
        bad.append(f"running while stuck {e['stuck_running_s']} s")
    if e["batch"]["frames"] != e["batch"]["of"]:
        bad.append(f"batch frames {e['batch']['frames']}/{e['batch']['of']}")
    observed = (
        f"states {e['states_fault']}; first not running after {e['first_not_running_s']} s; "
        f"rows in fault {e['rows_in_fault']} (pre {e['rows_per_s_pre']}/s, after {e.get('rows_per_s_after')}/s, "
        f"burst {e.get('max_rows_per_s_after_clear')}/s); dropped beats {e.get('dropped_beats')}; "
        f"healthz p95 {e['healthz_fault']['p95_ms']} ms max {e['healthz_fault']['max_ms']} ms; "
        f"ready {e['ready_fault']}; mem MB {e['mem_before'][0]}->{e['mem_end_of_fault'][0]}->{e['mem_after'][0]}; "
        f"rss MB {e['mem_before'][1]}->{e['mem_end_of_fault'][1]}->{e['mem_after'][1]}; "
        f"endpoint {e.get('endpoint_fault')}; batch {e['batch']} {e['batch_states']}; "
        f"dup rows {e['duplicate_rows']}; event problems {e['event_problems']}; runs {e['runs']}"
    )
    verdict(
        e["name"],
        not bad,
        "state with a reason, beats dropped, recovery by itself <= 30 s, no duplicates",
        observed + (f" PROBLEMS: {bad}" if bad else ""),
    )
