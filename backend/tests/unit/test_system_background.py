"""System status: how much of the model's time background work takes (deep confirmations and notes)."""

from __future__ import annotations

from pathlib import Path

from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.api.routers.system import BACKGROUND_NOTE_SHARE, background_of
from openspan03.services.inference_scheduler import EndpointUsage
from tests.unit.api_support import Api, make_api


def usage(share: float, **per_min: float) -> EndpointUsage:
    return EndpointUsage(busy_share=share, per_min=per_min)


def test_the_counters_are_the_deep_models_usage() -> None:
    out = background_of(
        usage(0.43, confirmation=17.0, note=4.4, background=1.0), overloaded=True, configured=True
    )
    assert out.deep_busy_share == 0.43
    assert out.confirmations_per_min == 17.0
    assert out.notes_per_min == 4.4
    assert out.other_per_min == 1.0  # answers from memory, ask compiles


def test_one_sentence_says_so_when_cameras_are_limited_and_the_deep_model_is_busy() -> None:
    out = background_of(usage(0.43, confirmation=17.0, note=4.4), overloaded=True, configured=True)
    assert out.note is not None
    assert "43 %" in out.note
    assert "17 confirmations" in out.note
    assert "4 notes" in out.note
    assert out.note.count(".") == 1  # one sentence


def test_no_sentence_when_the_cameras_keep_up() -> None:
    out = background_of(usage(0.9, confirmation=30.0), overloaded=False, configured=True)
    assert out.note is None
    assert out.deep_busy_share == 0.9  # the numbers are still shown


def test_no_sentence_when_the_deep_model_is_mostly_idle() -> None:
    out = background_of(usage(BACKGROUND_NOTE_SHARE - 0.01, note=1.0), overloaded=True, configured=True)
    assert out.note is None


def test_without_a_deep_model_there_is_nothing_to_say() -> None:
    out = background_of(EndpointUsage(), overloaded=True, configured=False)
    assert (out.deep_busy_share, out.note) == (None, None)


def test_the_status_route_carries_the_counters(tmp_path: Path) -> None:
    store = InMemoryStore()
    client, backend = make_api(tmp_path, store)
    with client:
        api = Api(client, store, tmp_path, backend)
        api.login()
        cap = client.get("/api/v1/system/status").json()["capacity"]
    assert set(cap["background"]) >= {
        "deep_busy_share",
        "confirmations_per_min",
        "notes_per_min",
        "other_per_min",
        "note",
    }
