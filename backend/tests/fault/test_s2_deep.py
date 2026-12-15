# ruff: noqa: E501, PLC0415, PT018
"""Scenario 2: the deep endpoint (confirmations, ask compile, memory answers) is down, hangs or
is slow while a real clip runs as a live camera.

A state change is checked by the deep model in the background. Expected: the change is
neither confirmed nor lost (it stands, unconfirmed, after at most the escalation deadline),
the beats are not affected, adding an ask falls back to the wording-only spec, and a question
to memory ends with an answer or a clear problem, never a hang."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest

from tests.fault.support import (
    EventPoller,
    Stack,
    compile_probe,
    in_background,
    iso_to_epoch,
    memory_ask_probe,
    observe,
    record,
    run_episode,
    span,
    wait_until,
)

FLIP_S = 12


@dataclass(frozen=True)
class Fault:
    mode: str
    fault_s: int
    ms: int = 0


FAULTS = {
    "down": Fault("refuse", span(45, 90)),
    "hang": Fault("hang", span(60, 90)),
    "slow_4s": Fault("slow", span(45, 75), 4000),  # inside the 6 s deadline of a live confirmation
    "slow_15s": Fault("slow", span(45, 75), 15000),  # beyond it
}


@pytest.fixture(scope="module")
def monitor(stack: Stack) -> Iterator[tuple[str, EventPoller, dict[str, Any]]]:
    stack.rig.node_control(flip_period_s=FLIP_S)
    sid = stack.new_monitor("s2 camera", alert={"on": "yes", "min_duration_s": 0, "cooldown_s": 5})
    poller = EventPoller(stack, sid)
    # healthy first: confirmed events, a deep compile, notes in memory
    wait_until(
        lambda: sum(1 for v in poller.first_seen.values() if v[1] is True) >= 2,
        120,
        what="two confirmed events",
    )
    notes = wait_until(
        lambda: stack.api.json("GET", "/memory/search?q=person&limit=3")["items"],
        180,
        every=5,
        what="a note in memory",
    )
    baseline = {
        "compile": compile_probe(stack, "Is a delivery van parked at the loading dock?", sid),
        "memory": memory_ask_probe(stack),
        "notes_found": len(notes),
    }
    yield sid, poller, baseline
    poller.stop()
    stack.rig.node_control(flip_period_s=20)
    stack.drop_monitor(sid)


@pytest.fixture(scope="module", params=list(FAULTS))
def episode(
    request: pytest.FixtureRequest, stack: Stack, monitor: tuple[str, EventPoller, dict[str, Any]]
) -> dict[str, Any]:
    sid, poller, baseline = monitor
    name: str = request.param
    stack.heal()
    f = FAULTS[name]
    probes: dict[str, Any] = {}

    def apply() -> None:
        stack.rig.proxy("deep", f.mode, f.ms)
        probes["compile"] = in_background(
            lambda: compile_probe(
                stack, f"Is a {name.replace('_', ' ')} delivery van parked at the dock?", sid
            ),
            10,
        )
        probes["add_ask"] = in_background(lambda: add_ask_probe(stack, sid), 12)
        probes["memory"] = in_background(lambda: memory_ask_probe(stack), 15)

    ep = run_episode(
        stack,
        sid,
        apply,
        lambda: stack.rig.proxy("deep", "pass"),
        pre_s=span(12, 20),
        fault_s=f.fault_s,
        recover_timeout_s=60,
        settle_s=span(30, 45),
    )
    for p in probes.values():
        p["thread"].join(100)
    obs = observe(stack, ep, "deep")
    new = poller.between(ep.t_apply, ep.t_clear)
    after = poller.between(ep.t_clear, ep.t_end)
    obs["events_in_fault"] = [
        (round(t - ep.t_apply, 1), conf) for _, (t, conf, _, _) in sorted(new, key=lambda kv: kv[1][0])
    ]
    obs["events_after"] = [
        (round(t - ep.t_clear, 1), conf) for _, (t, conf, _, _) in sorted(after, key=lambda kv: kv[1][0])
    ]
    obs["flips_expected"] = f.fault_s // FLIP_S
    # how long a change took to show: the stored event's wall time against the first time it was seen
    run = stack.api.json("GET", f"/runs/{stack.api.json('GET', f'/streams/{sid}/runs')[0]['id']}")
    started = iso_to_epoch(run["started_at"])
    obs["visible_after_s"] = sorted(
        round(t - (started + start_ms / 1000), 1) for _, (t, _, start_ms, _) in new
    )
    obs["probes"] = {k: p.get("result") for k, p in probes.items()}
    obs["baseline_compile"] = baseline["compile"]
    obs["baseline_memory"] = baseline["memory"]
    obs["events_after_total"] = len(poller.between(ep.t_apply, ep.t_end))
    obs["name"] = name
    obs["fault_s"] = f.fault_s
    return obs


def add_ask_probe(stack: Stack, sid: str) -> dict[str, Any]:
    """Adding an ask while the deep model is away: it must still be saved (heuristic spec)."""
    from tests.fault.support import timed

    def call() -> dict[str, Any]:
        r = stack.api.call(
            "POST",
            f"/streams/{sid}/asks",
            {"question": "Is there a bicycle in the frame?", "enabled": False},
            timeout=90,
        )
        if r.status_code == 201:
            stack.api.call("DELETE", f"/streams/{sid}/asks/{r.json()['id']}")
        return {"status": r.status_code}

    result, took = timed(call)
    return {**(result if isinstance(result, dict) else {"error": result}), "seconds": round(took, 1)}


def test_the_event_loop_stays_responsive(episode: dict[str, Any]) -> None:
    lat = episode["healthz_fault"]
    assert lat["failed"] == 0 and lat["p95_ms"] < 250 and lat["max_ms"] < 1500, lat


def test_beats_are_not_affected(episode: dict[str, Any]) -> None:
    assert episode["stuck_running_s"] <= 10
    assert episode["dropped_beats"][1] - episode["dropped_beats"][0] < 0.5 * 5 * (episode["fault_s"] + 60), (
        episode["dropped_beats"]
    )
    rows = episode["rows_in_fault"]
    assert rows >= 0.6 * episode["rows_per_s_pre"] * (episode["fault_s"] - 8), (
        rows,
        episode["rows_per_s_pre"],
    )


def test_changes_are_neither_lost_nor_rejected(episode: dict[str, Any]) -> None:
    events = episode["events_in_fault"]
    assert episode["events_after_total"] >= episode["flips_expected"] - 2, (
        episode["events_after_total"],
        episode["flips_expected"],
    )
    assert all(conf is not False for _, conf in events), events
    if episode["name"] in ("down", "hang", "slow_15s"):
        assert all(conf is None for _, conf in events), events  # unconfirmed, not confirmed by nobody


def test_a_stuck_confirmation_ends_by_the_deadline(episode: dict[str, Any]) -> None:
    """A change shows at most the confirmation deadline (6 s) and a beat after it was decided."""
    shown = episode["visible_after_s"]
    # An `on` change shows about 6 s after its onset (the deadline); an `off` change needs the 4.5 s exit
    # debounce first (its onset is dated 4.5 s before it is decided), so 11 to 13 s. Before the fix a queue
    # of hung confirmations made it 11 to 52 s.
    assert shown and max(shown) < 15, shown


def test_the_stream_says_what_is_missing(episode: dict[str, Any]) -> None:
    if episode["name"] in ("slow_4s", "slow_15s"):
        pytest.skip("a slow endpoint that answers is not shown as a problem")
    reasons = " ".join(str(r) for _, r in episode["states_fault"])
    assert "deep" in reasons, episode["states_fault"]


def test_adding_an_ask_never_fails(episode: dict[str, Any]) -> None:
    compiled = episode["probes"]["compile"]
    assert compiled["status"] == 200, compiled
    assert compiled["seconds"] <= 25, compiled
    if episode["name"] in ("down", "hang"):
        assert compiled["source"] == "heuristic" and any("deep model" in w for w in compiled["warnings"]), (
            compiled
        )
    # slow_4s / slow_15s: the deep model answers within the compile's own time limit, or the compile
    # falls back; since hung confirmations no longer hold the deep slot for long, 15 s can now be enough.
    assert compiled["source"] in ("deep", "heuristic"), compiled
    saved = episode["probes"]["add_ask"]
    assert saved["status"] == 201 and saved["seconds"] <= 25, saved


def test_a_question_to_memory_ends_with_an_answer_or_a_problem(episode: dict[str, Any]) -> None:
    ask = episode["probes"]["memory"]
    assert ask["status"] in (200, 404, 429, 503), ask
    assert ask["seconds"] <= 120, ask  # the configured answer_timeout_s; a hung model made the user wait 75 s


def test_confirmations_come_back_by_themselves(episode: dict[str, Any]) -> None:
    after = episode["events_after"]
    assert any(conf is True for _, conf in after), after
    first_true = min(t for t, conf in after if conf is True)
    assert first_true <= 40, first_true


def test_zz_record(episode: dict[str, Any]) -> None:
    e = episode
    bad = []
    if not any(conf is True for _, conf in e["events_after"]):
        bad.append("no confirmation after")
    if e["probes"]["compile"]["status"] != 200:
        bad.append("compile failed")
    observed = (
        f"stream {e['states_fault']}; events in fault {e['events_in_fault']} (unconfirmed = None), after {e['events_after']}; "
        f"shown after {e['visible_after_s']} s; compile {e['probes']['compile']} (healthy: {e['baseline_compile']}); "
        f"add ask {e['probes']['add_ask']}; memory ask {e['probes']['memory']}; rows in fault {e['rows_in_fault']} "
        f"(pre {e['rows_per_s_pre']}/s); dropped beats {e['dropped_beats']}; healthz p95 {e['healthz_fault']['p95_ms']} ms "
        f"max {e['healthz_fault']['max_ms']} ms; endpoint {e.get('endpoint_fault')}; event problems {e['event_problems']}"
    )
    record(
        "2 deep",
        e["name"],
        "changes stand unconfirmed, beats unaffected, compile falls back, memory answers or says why",
        observed + (f" PROBLEMS: {bad}" if bad else ""),
        "holds" if not bad else "defect",
        e["recover_s"],
    )
