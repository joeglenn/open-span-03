import json
from typing import Any

import pytest
from pydantic import ValidationError

from openspan03.domain.aggregation import HysteresisConfig, MajorityConfig, MedianConfig
from openspan03.domain.asks import (
    MAX_CADENCE_HZ,
    MIN_CADENCE_HZ,
    Alert,
    AskOption,
    AskSpec,
    HysteresisAggregate,
    MajorityAggregate,
    MedianAggregate,
)
from openspan03.domain.readout import Readout

# The example from plan section 2.4, verbatim.
PLAN_EXAMPLE = """
{
  "kind": "bool",
  "probe": "Is a person lying on the floor in this frame?",
  "options": [
    {"label": "A", "key": "yes", "description": "A person is lying on the floor."},
    {"label": "B", "key": "no", "description": "Nobody is lying on the floor."},
    {"label": "C", "key": "abstain", "description": "The frame does not show enough to tell."}
  ],
  "target": "person lying on the floor",
  "cadence_hz": 2.0,
  "context": "frame",
  "aggregate": {"type": "hysteresis", "enter_p": 0.7, "exit_p": 0.4, "enter_beats": 2, "exit_beats": 3,
                "latch": false},
  "abstain_below": 0.55,
  "escalate": {"on_transition": true, "low_confidence_streak": 5},
  "alert": {"on": "yes", "min_duration_s": 2, "cooldown_s": 60}
}
"""


def spec_dict(**changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(PLAN_EXAMPLE)
    data.update(changes)
    return data


def options(n: int) -> list[dict[str, str]]:
    return [{"label": chr(ord("A") + i), "key": f"k{i}", "description": f"option {i}"} for i in range(n)]


def choice(**changes: Any) -> dict[str, Any]:
    base = {
        "kind": "choice",
        "probe": "Which animal is in the frame?",
        "options": options(3),
        "aggregate": {"type": "majority", "window": 5, "min_votes": 3},
        "alert": None,
    }
    return spec_dict(**(base | changes))


def test_plan_example_parses_exactly() -> None:
    spec = AskSpec.model_validate_json(PLAN_EXAMPLE)
    assert spec.kind == "bool"
    assert [o.key for o in spec.options] == ["yes", "no", "abstain"]
    # the plan's example spells out the pre-benchmark defaults: an unedited stored default
    assert spec.aggregate == HysteresisAggregate()
    assert spec.alert is not None
    assert spec.alert.on == "yes"
    assert spec.escalate.low_confidence_streak == 5


def test_json_round_trip() -> None:
    spec = AskSpec.model_validate_json(PLAN_EXAMPLE)
    assert AskSpec.model_validate_json(spec.model_dump_json()) == spec
    dumped, example = json.loads(spec.model_dump_json()), json.loads(PLAN_EXAMPLE)
    assert dumped.pop("aggregate") == HysteresisAggregate().model_dump()
    example.pop("aggregate")
    assert dumped == example


@pytest.mark.parametrize(
    ("given", "stored"), [(0.01, MIN_CADENCE_HZ), (0.2, 0.2), (2.0, 2.0), (5.0, 5.0), (30.0, MAX_CADENCE_HZ)]
)
def test_cadence_is_clamped(given: float, stored: float) -> None:
    assert AskSpec.model_validate(spec_dict(cadence_hz=given)).cadence_hz == stored
    assert (MIN_CADENCE_HZ, MAX_CADENCE_HZ) == (0.2, 5.0)


@pytest.mark.parametrize("cadence", [0, -1, float("nan"), float("inf")])
def test_cadence_must_be_a_positive_number(cadence: float) -> None:
    with pytest.raises(ValidationError):
        AskSpec.model_validate(spec_dict(cadence_hz=cadence))


@pytest.mark.parametrize("value", [float("inf"), float("-inf"), float("nan")])
@pytest.mark.parametrize(
    ("part", "field"),
    [
        ("alert", "cooldown_s"),
        ("alert", "min_duration_s"),
        ("aggregate", "enter_p"),
        ("aggregate", "exit_p"),
        ("aggregate", "exit_s"),
        ("aggregate", "stale_s"),
        ("localize", "detect_hz"),
        (None, "abstain_below"),
        (None, "cadence_hz"),
    ],
)
def test_every_number_must_be_finite(part: str | None, field: str, value: float) -> None:
    """JSON has no Infinity or NaN: a stored one comes back as null."""
    data = spec_dict(localize={})
    (data if part is None else data[part])[field] = value
    with pytest.raises(ValidationError):
        AskSpec.model_validate(data)


def test_a_stored_alert_rule_whose_infinite_number_became_null_reads_as_the_defaults() -> None:
    spec = AskSpec.model_validate(spec_dict(alert={"on": "yes", "min_duration_s": None, "cooldown_s": None}))
    assert spec.alert == Alert(on="yes")


@pytest.mark.parametrize("n", [2, 24])
def test_two_to_twenty_four_options(n: int) -> None:
    assert len(AskSpec.model_validate(choice(options=options(n))).options) == n


@pytest.mark.parametrize("n", [0, 1, 25])
def test_option_count_out_of_range_is_rejected(n: int) -> None:
    with pytest.raises(ValidationError, match="options"):
        AskSpec.model_validate(choice(options=options(n)))


@pytest.mark.parametrize(
    ("field", "value"),
    [("label", "A"), ("key", "k0")],
)
def test_labels_and_keys_must_be_unique(field: str, value: str) -> None:
    opts = options(3)
    opts[1][field] = value
    with pytest.raises(ValidationError, match="unique"):
        AskSpec.model_validate(choice(options=opts))


@pytest.mark.parametrize("label", ["a", "AA", "1", ""])
def test_labels_are_single_capital_letters(label: str) -> None:
    opts = options(3)
    opts[0]["label"] = label
    with pytest.raises(ValidationError):
        AskSpec.model_validate(choice(options=opts))


@pytest.mark.parametrize("key", ["", "Yes", "a b", "x" * 41, "-x"])
def test_bad_keys_are_rejected(key: str) -> None:
    opts = options(3)
    opts[0]["key"] = key
    with pytest.raises(ValidationError):
        AskSpec.model_validate(choice(options=opts))


def test_count_keys_may_be_numbers() -> None:
    opts = [
        {"label": "A", "key": "0", "description": "none"},
        {"label": "B", "key": "1", "description": "one"},
        {"label": "C", "key": "2+", "description": "two or more"},
    ]
    spec = AskSpec.model_validate(
        choice(kind="count", options=opts, aggregate={"type": "median", "window": 5})
    )
    assert spec.aggregate == MedianAggregate(window=5)


def test_bool_needs_yes_and_no() -> None:
    with pytest.raises(ValidationError, match="yes"):
        AskSpec.model_validate(spec_dict(options=options(3), alert=None))


@pytest.mark.parametrize(
    ("kind", "aggregate"),
    [
        ("bool", {"type": "majority"}),
        ("choice", {"type": "hysteresis"}),
        ("count", {"type": "hysteresis"}),
        ("choice", {"type": "median"}),
    ],
)
def test_aggregate_must_fit_the_kind(kind: str, aggregate: dict[str, Any]) -> None:
    data = (
        spec_dict(kind=kind, aggregate=aggregate)
        if kind == "bool"
        else choice(kind=kind, aggregate=aggregate)
    )
    with pytest.raises(ValidationError, match="aggregate"):
        AskSpec.model_validate(data)


@pytest.mark.parametrize("aggregate", [{"type": "hysteresis"}, {"type": "majority"}])
def test_window_asks_take_hysteresis_or_majority(aggregate: dict[str, Any]) -> None:
    data = spec_dict(kind="window", context="strip", aggregate=aggregate)
    assert AskSpec.model_validate(data).kind == "window"


def test_alert_must_name_an_option_key() -> None:
    with pytest.raises(ValidationError, match="alert"):
        AskSpec.model_validate(spec_dict(alert={"on": "A", "min_duration_s": 2, "cooldown_s": 60}))


@pytest.mark.parametrize(
    "aggregate",
    [
        {"type": "hysteresis", "enter_p": 0.3, "exit_p": 0.5},
        {"type": "hysteresis", "enter_beats": 0},
        {"type": "majority", "window": 3, "min_votes": 4},
        {"type": "median", "window": 0},
    ],
)
def test_bad_aggregate_parameters_are_rejected(aggregate: dict[str, Any]) -> None:
    kind = {"hysteresis": "bool", "majority": "choice", "median": "count"}[aggregate["type"]]
    data = spec_dict(aggregate=aggregate) if kind == "bool" else choice(kind=kind, aggregate=aggregate)
    with pytest.raises(ValidationError):
        AskSpec.model_validate(data)


def test_aggregate_configs_for_the_domain() -> None:
    assert HysteresisAggregate(latch=True).config() == HysteresisConfig(
        enter_p=0.7, exit_p=0.1, enter_beats=2, exit_beats=3, latch=True, exit_s=4.5, stale_s=10.0
    )
    assert MajorityAggregate(window=7, min_votes=4).config() == MajorityConfig(window=7, min_votes=4)
    assert MedianAggregate(window=3).config() == MedianConfig(window=3)


@pytest.mark.parametrize(
    "change",
    [
        {"probe": ""},
        {"abstain_below": 1.5},
        {"context": "video"},
        {"kind": "yesno"},
        {"escalate": {"on_transition": True, "low_confidence_streak": 0}},
        {"alert": {"on": "yes", "min_duration_s": -1, "cooldown_s": 60}},
        {"unknown_field": 1},
    ],
)
def test_other_invalid_fields(change: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        AskSpec.model_validate(spec_dict(**change))


def test_defaults_from_question_only() -> None:
    spec = AskSpec(
        kind="bool",
        probe="Is the door open?",
        options=[AskOption(label="A", key="yes"), AskOption(label="B", key="no")],
    )
    assert spec.cadence_hz == 1.0
    assert spec.context == "frame"
    assert spec.aggregate == HysteresisAggregate()
    assert spec.alert is None
    assert spec.target is None


def test_keys_not_letters_are_what_gets_stored() -> None:
    spec = AskSpec.model_validate_json(PLAN_EXAMPLE)
    assert spec.labels() == ["A", "B", "C"]
    assert spec.key_for("B") == "no"
    readout = Readout(probs={"A": 0.8, "B": 0.15, "C": 0.05}, top="A", confidence=0.8, covered_mass=0.97)
    assert spec.keyed_probs(readout) == {"yes": 0.8, "no": 0.15, "abstain": 0.05}
    with pytest.raises(KeyError):
        spec.key_for("Z")


# --- the yes/no debounce settings (event benchmark) -------------------------------------------

LEGACY = {"type": "hysteresis", "enter_p": 0.7, "exit_p": 0.4, "enter_beats": 2, "exit_beats": 3}


def test_new_defaults() -> None:
    agg = HysteresisAggregate()
    assert (agg.enter_p, agg.exit_p, agg.enter_beats) == (0.5, 0.1, 1)
    assert (agg.exit_s, agg.stale_s, agg.sensitivity, agg.latch) == (4.5, 10.0, "responsive", False)
    assert agg.config().exit_s == 4.5


def test_a_stored_spec_with_the_old_defaults_reads_as_the_new_defaults() -> None:
    for latch in (False, None):
        data = {**LEGACY, "latch": latch} if latch is not None else dict(LEGACY)
        assert HysteresisAggregate.model_validate(data) == HysteresisAggregate()
    assert HysteresisAggregate.model_validate({"type": "hysteresis"}) == HysteresisAggregate()


@pytest.mark.parametrize(
    "custom",
    [{"enter_p": 0.8}, {"exit_p": 0.3}, {"enter_beats": 3}, {"exit_beats": 5}],
)
def test_a_stored_spec_with_edited_numbers_keeps_them_and_its_exit_by_count(custom: dict[str, Any]) -> None:
    agg = HysteresisAggregate.model_validate({**LEGACY, **custom})
    assert agg.exit_s is None
    for key, value in {**LEGACY, **custom}.items():
        if key != "type":
            assert getattr(agg, key) == value
    assert agg.stale_s == 10.0  # the new settings that have no old meaning get their defaults


def test_a_stored_latched_spec_keeps_its_numbers() -> None:
    agg = HysteresisAggregate.model_validate({**LEGACY, "latch": True})
    assert (agg.enter_p, agg.exit_p, agg.enter_beats, agg.exit_beats) == (0.7, 0.4, 2, 3)


def test_a_new_latched_spec_asks_for_more_than_a_state_ask() -> None:
    agg = HysteresisAggregate.model_validate({"type": "hysteresis", "latch": True})
    assert (agg.enter_p, agg.enter_beats) == (0.7, 2)
    explicit = HysteresisAggregate.model_validate(
        {"type": "hysteresis", "latch": True, "enter_p": 0.6, "enter_beats": 1}
    )
    assert (explicit.enter_p, explicit.enter_beats) == (0.6, 1)


def test_the_new_settings_are_in_the_dumped_spec_and_round_trip() -> None:
    spec = AskSpec.model_validate({**json.loads(PLAN_EXAMPLE), "aggregate": {"type": "hysteresis"}})
    dumped = json.loads(spec.model_dump_json())["aggregate"]
    assert dumped == {
        "type": "hysteresis",
        "enter_p": 0.5,
        "exit_p": 0.1,
        "enter_beats": 1,
        "exit_beats": 3,
        "latch": False,
        "exit_s": 4.5,
        "stale_s": 10.0,
        "sensitivity": "responsive",
    }
    assert AskSpec.model_validate_json(spec.model_dump_json()) == spec


@pytest.mark.parametrize(
    "bad",
    [
        {"exit_s": 0},
        {"exit_s": -2},
        {"exit_s": 301},
        {"stale_s": 0},
        {"stale_s": 4000},
        {"sensitivity": "wild"},
        {"enter_beats": 0},
        {"enter_p": 0.1, "exit_p": 0.2},
    ],
)
def test_bad_debounce_settings_are_rejected(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        AskSpec.model_validate(spec_dict(aggregate={"type": "hysteresis", **bad}))


def test_exit_by_count_can_be_asked_for_explicitly() -> None:
    agg = HysteresisAggregate(exit_s=None, exit_beats=4)
    assert agg.config().exit_s is None
    assert agg.config().exit_beats == 4


def test_strict_is_a_thin_mapping_onto_the_settings() -> None:
    strict = HysteresisAggregate(sensitivity="strict")
    cfg = strict.config()
    assert (cfg.enter_p, cfg.enter_beats) == (0.7, 3)
    assert (cfg.exit_p, cfg.exit_s) == (0.1, 4.5)  # nothing else moves
    higher = HysteresisAggregate(sensitivity="strict", enter_p=0.9, enter_beats=5).config()
    assert (higher.enter_p, higher.enter_beats) == (0.9, 5)  # a stricter value of its own stays
