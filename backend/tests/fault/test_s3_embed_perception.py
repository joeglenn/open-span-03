# ruff: noqa: PT018, E501
"""Scenario 3: the embed endpoint (note vectors, search) and the perception endpoint (heatmaps,
boxes, tracks) are down or slow while a real clip runs as a live camera with a yes/no ask
and a count ask, both locating "person".

Expected: beats go on at the same pace, heatmaps and boxes stop (no stall) and come back,
counts fall back to the fast model's answer, notes keep being written and search falls back
to the text index, and the user is told which of this is missing."""

from __future__ import annotations

import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import pytest

from tests.fault.support import (
    Stack,
    in_background,
    iso_to_epoch,
    observe,
    record,
    run_episode,
    run_rows,
    span,
    timed,
)

FLIP_S = 12
COUNT_QUESTION = "How many people are in the frame?"


@dataclass(frozen=True)
class Fault:
    endpoint: str
    mode: str
    fault_s: int = field(default_factory=lambda: span(40, 60))  # 12 s and 8 s answers fit three times
    ms: int = 0


FAULTS = {
    "embed_down": Fault("embed", "refuse"),
    "embed_slow": Fault("embed", "slow", ms=12000),  # beyond the 10 s request timeout
    "perception_down": Fault("perception", "refuse"),
    "perception_slow": Fault("perception", "slow", ms=8000),  # beyond the 5 s request timeout
}


@pytest.fixture(scope="module")
def monitor(stack: Stack) -> Iterator[tuple[str, str]]:
    stack.rig.node_control(flip_period_s=FLIP_S)
    sid = stack.new_monitor("s3 camera", alert={"on": "yes", "min_duration_s": 0, "cooldown_s": 5})
    spec = stack.api.json("POST", "/asks/compile", {"question": COUNT_QUESTION})["spec"]
    ask = stack.api.json("POST", f"/streams/{sid}/asks", {"question": COUNT_QUESTION, "spec": spec})
    stack.wait_running(sid)
    yield sid, ask["id"]
    stack.rig.node_control(flip_period_s=20)
    stack.drop_monitor(sid)


def localizations(stack: Stack, sid: str) -> list[dict[str, Any]]:
    runs = stack.api.json("GET", f"/streams/{sid}/runs")
    items: list[dict[str, Any]] = []
    cursor = ""
    while True:
        page = stack.api.json(
            "GET", f"/runs/{runs[0]['id']}/localizations?limit=100" + (f"&cursor={cursor}" if cursor else "")
        )
        items += page["items"]
        cursor = page.get("next_cursor") or ""
        if not cursor or len(items) > 5000:
            return items


def search_probe(stack: Stack) -> dict[str, Any]:
    def call() -> dict[str, Any]:
        r = stack.api.call("GET", "/memory/search?q=person&limit=5", timeout=60)
        body = r.json() if r.status_code == 200 else {}
        items = body.get("items", [])
        ranks = sorted({k for i in items for k in i.get("ranks", {})})
        return {
            "status": r.status_code,
            "items": len(items),
            "sources": ranks,
            "keys": sorted(body),
            "method": body.get("method"),
            "note": body.get("note"),
            "skipped": [(k["source"], k["code"]) for k in body.get("skipped", [])],
        }

    result, took = timed(call)
    return {**(result if isinstance(result, dict) else {"error": result}), "seconds": round(took, 1)}


def vectors_status(stack: Stack) -> dict[str, Any] | None:
    """The `memory_vectors` block of system status (notes waiting for a text vector)."""
    status: dict[str, Any] | None = stack.api.json("GET", "/system/status").get("memory_vectors")
    return status


def wait_waiting_zero(stack: Stack, timeout_s: float = 60.0) -> int | None:
    """Seconds do not matter here, the number does: `waiting` once it is 0 (or the last value)."""
    deadline = time.time() + timeout_s
    waiting: int | None = None
    while time.time() < deadline:
        status = vectors_status(stack)
        waiting = status["waiting"] if status else None
        if waiting == 0:
            return 0
        time.sleep(2)
    return waiting


def note_counts(stack: Stack) -> tuple[int, int]:
    notes = int(stack.docker.sql("select count(*) from memory_notes"))
    vectors = int(stack.docker.sql("select count(*) from memory_note_vectors"))
    return notes, vectors


@pytest.fixture(scope="module", params=list(FAULTS))
def episode(request: pytest.FixtureRequest, stack: Stack, monitor: tuple[str, str]) -> dict[str, Any]:
    sid, count_ask = monitor
    name: str = request.param
    stack.heal()
    f = FAULTS[name]
    probes: dict[str, Any] = {}
    counts: dict[str, Any] = {"before": note_counts(stack), "loc_before": len(localizations(stack, sid))}

    def apply() -> None:
        stack.rig.proxy(f.endpoint, f.mode, f.ms)
        probes["search"] = in_background(lambda: search_probe(stack), 15)

    def clear() -> None:
        counts["status_in_fault"] = vectors_status(stack)
        stack.rig.proxy(f.endpoint, "pass")

    ep = run_episode(
        stack,
        sid,
        apply,
        clear,
        pre_s=span(15, 30),
        fault_s=f.fault_s,
        recover_timeout_s=60,
        settle_s=span(
            25, 40
        ),  # the endpoint's status is probed every few seconds; the backfill is waited for below
    )
    counts["status_drained"] = wait_waiting_zero(stack)
    counts["after"] = note_counts(stack)
    probes["search_after"] = {"result": search_probe(stack)}
    for p in probes.values():
        if "thread" in p:
            p["thread"].join(70)
    obs = observe(stack, ep, f.endpoint)
    locs = localizations(stack, sid)

    def loc_times() -> list[float]:
        runs = stack.api.json("GET", f"/streams/{sid}/runs")
        started = iso_to_epoch(runs[0]["started_at"])
        return [started + (i["t_ms"] / 1000) for i in locs]

    times = loc_times()
    obs["loc_pre"] = sum(1 for t in times if ep.t_pre <= t < ep.t_apply)
    obs["loc_fault"] = sum(1 for t in times if ep.t_apply + 15 <= t <= ep.t_clear)
    obs["loc_after"] = sum(
        1 for t in times if ep.t_recovered is not None and ep.t_recovered + 5 <= t <= ep.t_end
    )
    obs["notes"] = counts
    obs["probes"] = {k: p.get("result") for k, p in probes.items()}
    count_rows = [r for r in run_rows(stack, sid)[0] if r["ask_id"] == count_ask]
    obs["count_rows_fault"] = sum(
        1 for r in count_rows if ep.t_apply + 8 <= iso_to_epoch(r["wall_time"]) <= ep.t_clear
    )
    obs["count_answers_fault"] = sorted(
        {str(r["answer"]) for r in count_rows if ep.t_apply + 8 <= iso_to_epoch(r["wall_time"]) <= ep.t_clear}
    )
    obs["name"], obs["endpoint"], obs["fault_s"] = name, f.endpoint, f.fault_s
    return obs


def test_the_event_loop_stays_responsive(episode: dict[str, Any]) -> None:
    lat = episode["healthz_fault"]
    assert lat["failed"] == 0 and lat["p95_ms"] < 250 and lat["max_ms"] < 1500, lat


def test_beats_are_not_stalled(episode: dict[str, Any]) -> None:
    assert episode["stuck_running_s"] <= 10
    assert episode["rows_in_fault"] >= 0.6 * episode["rows_per_s_pre"] * (episode["fault_s"] - 8), (
        episode["rows_in_fault"],
        episode["rows_per_s_pre"],
    )
    assert episode["recover_s"] is not None and episode["recover_s"] <= 30


def test_heatmaps_and_boxes_disappear_and_come_back(episode: dict[str, Any]) -> None:
    if episode["endpoint"] != "perception":
        pytest.skip("perception only")
    assert episode["loc_pre"] > 0, episode["loc_pre"]
    assert episode["loc_fault"] == 0, episode["loc_fault"]
    assert episode["loc_after"] > 0, episode["loc_after"]


def test_the_stream_names_the_missing_perception(episode: dict[str, Any]) -> None:
    if episode["endpoint"] != "perception":
        pytest.skip("perception only")
    reasons = " ".join(str(r) for _, r in episode["states_fault"])
    assert "perception" in reasons, episode["states_fault"]


def test_counts_fall_back_to_the_fast_answer(episode: dict[str, Any]) -> None:
    if episode["endpoint"] != "perception":
        pytest.skip("perception only")
    assert episode["count_rows_fault"] > 0, episode["count_rows_fault"]
    assert episode["count_answers_fault"] != ["None"], episode["count_answers_fault"]


def test_search_falls_back_to_text_and_still_answers(episode: dict[str, Any]) -> None:
    if episode["endpoint"] != "embed":
        pytest.skip("embed only")
    probe = episode["probes"]["search"]
    assert probe["status"] == 200 and probe["seconds"] <= 30, probe
    assert "vector" not in probe["sources"], probe


def test_search_says_that_it_ran_without_vectors(episode: dict[str, Any]) -> None:
    """The user can tell a text-only answer from a full one: `method` is `text` with a plain `note`
    and the skipped source while the embedding service is away, and `semantic` again afterwards."""
    if episode["endpoint"] != "embed":
        pytest.skip("embed only")
    probe = episode["probes"]["search"]
    assert probe["method"] == "text", probe
    assert probe["note"] and "words" in probe["note"], probe
    assert ("vector", "unavailable") in probe["skipped"] or ("vector", "timeout") in probe["skipped"], probe
    after = episode["probes"]["search_after"]
    assert after["method"] == "semantic" and after["note"] is None, after


def test_a_search_with_everything_up_says_semantic(episode: dict[str, Any]) -> None:
    if episode["endpoint"] != "perception":
        pytest.skip("perception down only: the text vectors still answer")
    probe = episode["probes"]["search"]
    assert probe["method"] == "semantic", probe  # the picture index is missing, the meaning index is not


def test_the_system_status_names_the_endpoint(episode: dict[str, Any]) -> None:
    states = {s for s, _, _ in episode["endpoint_fault"]}
    assert states & {"down", "warming"}, episode["endpoint_fault"]
    assert episode["endpoint_after"] == ["ready"], episode["endpoint_after"]


def test_notes_keep_being_written_and_missing_vectors_are_counted(episode: dict[str, Any]) -> None:
    """Notes are written while the embedding endpoint is away (none is lost) and system status counts
    the ones still waiting for a vector (embed_down: all of them wait; embed_slow: a slow answer may still arrive)."""
    if episode["endpoint"] != "embed":
        pytest.skip("embed only")
    (n0, _), (n1, _) = episode["notes"]["before"], episode["notes"]["after"]
    assert n1 > n0, episode["notes"]
    status = episode["notes"]["status_in_fault"]
    assert status is not None, "system status has no memory_vectors block"
    if episode["name"] == "embed_down":
        assert status["waiting"] > 0, episode["notes"]


def test_notes_written_while_embed_was_away_get_their_vectors_afterwards(episode: dict[str, Any]) -> None:
    """The backfill embeds them once the endpoint is back, and system status counted them while they waited."""
    if episode["endpoint"] != "embed":
        pytest.skip("embed only")
    (n0, v0), (n1, v1) = episode["notes"]["before"], episode["notes"]["after"]
    assert n1 - v1 <= n0 - v0, (
        f"notes without a vector: {n0 - v0} before, {n1 - v1} after the fault: {episode['notes']}"
    )
    waiting_in_fault = episode["notes"]["status_in_fault"]
    assert waiting_in_fault is not None, episode["notes"]
    if episode["name"] == "embed_down":
        assert waiting_in_fault["waiting"] > 0, waiting_in_fault
        assert waiting_in_fault["state"] in {"waiting_for_embedder", "backing_off"}, waiting_in_fault
    assert episode["notes"]["status_drained"] == 0, episode["notes"]  # `waiting` is 0 again


def test_zz_record(episode: dict[str, Any]) -> None:
    e = episode
    observed = (
        f"stream {e['states_fault']}; endpoint {e.get('endpoint_fault')}; rows in fault {e['rows_in_fault']} (pre {e['rows_per_s_pre']}/s); "
        f"localizations pre/fault/after {e['loc_pre']}/{e['loc_fault']}/{e['loc_after']}; count rows {e['count_rows_fault']} answers {e['count_answers_fault']}; "
        f"notes/vectors {e['notes']}; search {e['probes']['search']} after {e['probes']['search_after']}; "
        f"healthz p95 {e['healthz_fault']['p95_ms']} ms max {e['healthz_fault']['max_ms']} ms; mem RSS {e['mem_before'][1]}->{e['mem_end_of_fault'][1]}->{e['mem_after'][1]}"
    )
    bad = []
    if e["recover_s"] is None or e["recover_s"] > 30:
        bad.append("recovery")
    if e["stuck_running_s"] > 10:
        bad.append("stalled")
    record(
        "3 embed+perception",
        e["name"],
        "beats unaffected, boxes/heatmaps gone and back, search text-only with a reason, counts fall back",
        observed + (f" PROBLEMS: {bad}" if bad else ""),
        "holds" if not bad else "defect",
        e["recover_s"],
    )
