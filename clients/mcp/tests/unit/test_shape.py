"""Exact logic of the pure helpers, with the boundaries."""

import pytest

from openspan03_mcp import shape


@pytest.mark.parametrize(
    ("until", "value", "target", "baseline", "expected"),
    [
        ("count_at_least", 3, 3, None, True),
        ("count_at_least", 2, 3, None, False),
        ("count_at_least", 11, 11, None, True),
        ("count_at_least", None, 3, None, False),
        ("count_at_most", 3, 3, None, True),
        ("count_at_most", 4, 3, None, False),
        ("count_equals", 3, 3, None, True),
        ("count_equals", 4, 3, None, False),
        ("count_at_least", "x", 3, None, False),
        ("yes", "yes", None, None, True),
        ("yes", "no", None, None, False),
        ("yes", None, None, None, False),
        ("no", "no", None, None, True),
        ("choice_is", "night", "night", None, True),
        ("choice_is", None, "night", None, False),
        ("choice_is_not", "day", "night", None, True),
        ("choice_is_not", None, "night", None, False),
        ("change", "yes", None, "no", True),
        ("change", "yes", None, "yes", False),
        ("change", None, None, "yes", True),
        ("change", None, None, None, False),
        ("bogus", "yes", None, None, False),
    ],
)
def test_condition_met(until: str, value: object, target: object, baseline: object, expected: bool) -> None:
    assert shape.condition_met(until, value, target, baseline) is expected


@pytest.mark.parametrize(
    ("kind", "state", "expected"),
    [
        ("yes_no", "on", ("yes", False)),
        ("yes_no", "off", ("no", False)),
        ("yes_no", "unknown", (None, True)),
        ("yes_no", None, (None, True)),
        ("yes_no", "waiting", (None, True)),
        ("count", "0", (0, False)),
        ("count", "10", (10, False)),
        ("count", "11_plus", (11, False)),
        ("count", "abstain", (None, True)),
        ("count", "junk", (None, True)),
        ("choice", "night", ("night", False)),
        ("choice", "abstain", (None, True)),
    ],
)
def test_normalise(kind: str, state: str | None, expected: tuple[object, bool]) -> None:
    assert shape.normalise(kind, state, None) == expected


def test_stale_limit_follows_the_cadence() -> None:
    assert shape.stale_after_s({"cadence_hz": 2.0}) == 5.0
    assert shape.stale_after_s({"cadence_hz": 1.0}) == 5.0
    assert shape.stale_after_s({"cadence_hz": 0.2}) == 15.0
    assert shape.stale_after_s(None) == 5.0


def test_ask_kinds() -> None:
    yes_no = {"kind": "bool", "options": [{"key": "yes"}, {"key": "no"}, {"key": "abstain"}]}
    assert shape.ask_kind(yes_no) == "yes_no"
    assert shape.ask_kind({**yes_no, "kind": "window"}) == "yes_no"
    assert shape.ask_kind({"kind": "window", "options": [{"key": "up"}, {"key": "down"}]}) == "choice"
    assert shape.ask_kind({"kind": "count", "options": []}) == "count"
    assert shape.frame_id_of("/api/v1/frames/abc123.jpg") == "abc123" and shape.frame_id_of(None) is None


def test_run_ended_ignores_a_restart_for_changed_asks() -> None:
    assert shape.run_ended({"state": "stopped", "reason": "end of media"}) is True
    assert shape.run_ended({"state": "stopped", "reason": "restarting with the changed asks"}) is False
    assert shape.run_ended({"state": "running"}) is False
    assert shape.run_is_active({"state": "degraded", "run_id": "r"}) is True
    assert shape.run_is_active({"state": "running", "run_id": None}) is False


@pytest.mark.parametrize("code", ["deep_endpoint_slow", "disk_full", "a_code_a_newer_server_adds"])
def test_stream_block_passes_any_reason_code_and_its_sentence_through(code: str) -> None:
    """The client keeps no table of codes: a code it has never heard of arrives as the server sent it."""
    status = {
        "state": "degraded",
        "reason_code": code,
        "detail": "A sentence.",
        "healthy": False,
        "notes": [],
    }
    block = shape.stream_block(status)
    assert block["reason_code"] == code
    assert block["detail"] == "A sentence."
    assert block["healthy"] is False
