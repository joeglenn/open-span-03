import json
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from openspan03.domain.models import (
    AskBeat,
    Beat,
    BeatEvent,
    BeatLocalization,
    Decision,
    Event,
    EventKind,
    Stream,
    StreamKind,
    Webhook,
)

WALL = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)

# The beat message from plan section 2.10, verbatim.
PLAN_BEAT = """
{"type": "beat", "t_ms": 22000, "effective_hz": 2.1,
 "asks": [{"ask_id": "a1", "answer": "yes", "confidence": 0.91, "state": "on", "carried": false,
           "probs": {"yes": 0.91, "no": 0.06, "abstain": 0.03}}],
 "loc": [{"ask_id": "a1", "w": 32, "h": 32, "grid": "<base64 zlib uint8>",
          "boxes": [[0.41, 0.52, 0.66, 0.93]]}],
 "events": [{"id": "e7", "ask_id": "a1", "kind": "state_change", "to": "on", "t_ms": 22000}]}
"""


def decision(**changes: Any) -> Decision:
    data: dict[str, Any] = {
        "run_id": "r1",
        "ask_id": "a1",
        "t_media_ms": 22000,
        "wall_time": WALL,
        "answer": "yes",
        "confidence": 0.91,
        "probs": {"yes": 0.91, "no": 0.06, "abstain": 0.03},
        "state": "on",
        "latency_ms": 41.5,
    }
    return Decision.model_validate(data | changes)


def event(**changes: Any) -> Event:
    data: dict[str, Any] = {
        "id": "e7",
        "run_id": "r1",
        "ask_id": "a1",
        "kind": "state_change",
        "from_state": "off",
        "to_state": "on",
        "start_ms": 22000,
        "end_ms": None,
        "confirmed": None,
        "frame_id": "f9",
        "acknowledged": False,
    }
    return Event.model_validate(data | changes)


MODELS: list[BaseModel] = [
    decision(),
    decision(answer=None, state=None, carried=True, probs={}, confidence=0.0),
    event(),
    event(kind="alert", ask_id=None, from_state=None, to_state=None, end_ms=23000, confirmed=True),
    Beat.model_validate_json(PLAN_BEAT),
    Beat(t_ms=0, effective_hz=0.0),
    AskBeat(ask_id="a2", answer="2+", confidence=0.6, state="2+", probs={"0": 0.1, "1": 0.3, "2+": 0.6}),
    BeatLocalization(ask_id="a1", w=32, h=32, grid="eJw=", boxes=[(0.0, 0.0, 1.0, 1.0)]),
    BeatEvent(id="e1", ask_id="a1", kind=EventKind.ALERT, to="on", t_ms=5),
]


@pytest.mark.parametrize("model", MODELS, ids=lambda m: type(m).__name__)
def test_json_round_trip(model: BaseModel) -> None:
    again = type(model).model_validate_json(model.model_dump_json())
    assert again == model


def test_plan_beat_parses_and_serialises_back() -> None:
    beat = Beat.model_validate_json(PLAN_BEAT)
    assert beat.asks[0].probs["yes"] == 0.91
    assert beat.loc[0].boxes == [(0.41, 0.52, 0.66, 0.93)]
    assert beat.events[0].kind is EventKind.STATE_CHANGE
    assert json.loads(beat.model_dump_json()) == json.loads(PLAN_BEAT)


def test_models_are_immutable() -> None:
    d = decision()
    with pytest.raises(ValidationError):
        d.answer = "no"  # type: ignore[misc]  # assigning to a frozen model on purpose


@pytest.mark.parametrize(
    "change",
    [
        {"confidence": 1.2},
        {"confidence": -0.1},
        {"probs": {"yes": 0.5, "no": 0.2}},
        {"probs": {"yes": 1.5, "no": -0.5}},
        {"t_media_ms": -1},
        {"latency_ms": -1.0},
        {"wall_time": datetime(2026, 1, 1)},
        {"extra": 1},
    ],
)
def test_decision_validation(change: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        decision(**change)


@pytest.mark.parametrize(
    "change",
    [{"kind": "explosion"}, {"start_ms": -5}, {"end_ms": 100}],
)
def test_event_validation(change: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        event(**change)


@pytest.mark.parametrize(
    "box",
    [(0.5, 0.5, 0.4, 0.9), (0.1, 0.1, 1.2, 0.5), (-0.1, 0.0, 0.5, 0.5)],
)
def test_boxes_are_normalised_and_ordered(box: tuple[float, float, float, float]) -> None:
    with pytest.raises(ValidationError):
        BeatLocalization(ask_id="a1", w=32, h=32, grid="", boxes=[box])


def test_beat_type_is_fixed() -> None:
    with pytest.raises(ValidationError):
        Beat.model_validate({"type": "status", "t_ms": 0, "effective_hz": 1.0})


def test_secrets_stay_out_of_repr() -> None:
    webhook = Webhook(id="w1", name="ops", url="https://hooks.example/x", secret="s3cr3t", created_at=WALL)
    stream = Stream(id="s1", name="door", kind=StreamKind.RTSP, uri="rtsp://cam:pw9@cam/1", created_at=WALL)
    assert "s3cr3t" not in repr(webhook)
    assert "s3cr3t" not in str(webhook)
    assert "pw9" not in repr(stream)
    assert webhook.secret == "s3cr3t"  # still there, and still serialised for storage
    assert stream.model_dump()["uri"] == "rtsp://cam:pw9@cam/1"
