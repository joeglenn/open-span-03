"""The perception service's /health, turned into the System page's panel: every field is
untrusted, so a short, odd, missing or oversized one must leave the rest intact."""

from __future__ import annotations

import json
from typing import Any

import pytest

from openspan03.adapters.inference.perception_report import (
    MAX_MODELS,
    MAX_PROBLEM_CHARS,
    MAX_PROBLEMS,
    PerceptionReport,
    clean_text,
    parse_health,
)

REV_A = "ed1e4dc6b74bf3935ae099e9d5eb30fa96528454"
REV_B = "cfd3195ba4ea9592eec887ded089f4c08eff231d"


def detector(ident: str, name: str, revision: str, *, loaded: bool, masks: bool) -> dict[str, Any]:
    return {
        "id": ident,
        "status": "ready" if loaded else "idle-unloaded",
        "model": name,
        "revision": revision,
        "device": "cuda (Test GPU 9000)",
        "dtype": "bfloat16",
        "licence": "Apache-2.0 (weights and code)",
        "masks": masks,
        "loaded": loaded,
    }


FULL: dict[str, Any] = {
    "status": "idle-unloaded",
    "model": "google/tipsv2-b14",
    "revision": REV_A,
    "device": "cuda (Test GPU 9000)",
    "dtype": "bfloat16",
    "torch": "2.99.0+test",
    "idle_unload_seconds": 300.0,
    "idle_seconds": 602.9,
    "queue": 0,
    "gpu_memory_allocated_mb": 184.0,
    "detector": detector("owlv2", "google/owlv2-base-patch16-ensemble", REV_B, loaded=False, masks=False),
    "detectors": {
        "sam3": detector("sam3", "facebook/sam3", "3" * 40, loaded=True, masks=True),
        "owlv2": detector("owlv2", "google/owlv2-base-patch16-ensemble", REV_B, loaded=False, masks=False),
    },
    "capabilities": {
        "heatmap": True,
        "zoom": True,
        "detect": True,
        "detectors": {"owlv2": True, "sam3": True, "yoloe": "not installed"},
    },
}


def parsed(body: dict[str, Any]) -> PerceptionReport:
    report = parse_health(body)
    assert report is not None
    return report


def test_a_full_answer() -> None:
    r = parsed(FULL)
    assert (r.status, r.detailed, r.runtime) == ("idle-unloaded", True, "PyTorch 2.99.0+test")
    assert [(m.id, m.role, m.state, m.default) for m in r.models] == [
        ("tips", "heatmaps", "not_loaded", False),
        ("owlv2", "boxes", "not_loaded", True),  # the default detector first, then by id
        ("sam3", "masks", "loaded", False),
    ]
    tips, owl, _ = r.models
    assert tips.name == "google/tipsv2-b14"
    assert tips.revision == REV_A
    assert (tips.device, tips.dtype) == ("cuda (Test GPU 9000)", "bfloat16")
    assert owl.name == "google/owlv2-base-patch16-ensemble"
    assert owl.licence == "Apache-2.0 (weights and code)"
    assert (r.idle_unload_seconds, r.gpu_memory_mb, r.queue) == (300.0, 184.0, 0)
    assert r.capabilities == ("heatmap", "zoom", "detect", "detector:owlv2", "detector:sam3")
    assert r.not_installed == ("yoloe",)
    assert r.problems == ()
    assert r.version is None  # this service does not report one


@pytest.mark.parametrize(
    ("status", "state"),
    [("ready", "loaded"), ("idle-unloaded", "not_loaded"), ("loading", "loading"), ("failed", "failed")],
)
def test_the_heatmap_model_follows_the_service_status(status: str, state: str) -> None:
    r = parsed({"status": status, "model": "google/tipsv2-b14", "last_error": "weights missing"})
    assert r.models[0].state == state
    assert bool(r.problems) is (status == "failed")


def test_a_minimal_answer_is_the_status_word_only() -> None:
    r = parsed({"status": "ready"})
    assert r.detailed is False
    assert (r.models, r.problems, r.capabilities, r.runtime) == ((), (), (), None)


def test_an_answer_that_is_not_perception_is_not_a_report() -> None:
    assert parse_health({"status": "dancing"}) is None
    assert parse_health({}) is None
    assert parse_health({"status": ["ready"]}) is None


def test_missing_fields_are_left_out_not_guessed() -> None:
    r = parsed({"status": "ready", "model": "google/tipsv2-b14", "detectors": {"owlv2": {"id": "owlv2"}}})
    tips, owl = r.models
    assert (tips.revision, tips.device, tips.dtype) == (None, None, None)
    assert (owl.name, owl.revision, owl.state, owl.default) == (None, None, "unknown", True)
    assert (r.idle_unload_seconds, r.gpu_memory_mb, r.queue) == (None, None, None)


def test_a_future_service_with_extra_fields_still_reads() -> None:
    body = {**FULL, "uptime_s": 99, "version": "2.1.0", "newthing": {"a": [1, 2]}}
    sam3 = FULL["detectors"]["sam3"]
    body["detectors"] = {**FULL["detectors"], "future": {**sam3, "id": "future", "extra": 1}}
    r = parsed(body)
    assert r.version == "2.1.0"
    assert [m.id for m in r.models] == ["tips", "owlv2", "future", "sam3"]


def test_one_detector_without_a_detectors_map_is_the_default() -> None:
    body = {"status": "ready", "model": "m", "detector": FULL["detector"]}
    r = parsed(body)
    assert [(m.id, m.default) for m in r.models] == [("tips", False), ("owlv2", True)]


@pytest.mark.parametrize(
    "bad",
    [None, 5, True, [], {}, "x" * 5000, float("nan")],
)
def test_wrong_types_never_raise(bad: object) -> None:
    body: dict[str, Any] = {"status": "ready"}
    keys = (
        "model revision device dtype torch idle_unload_seconds queue gpu_memory_allocated_mb "
        "detector detectors detectors_problems detector_problem capabilities"
    )
    for key in keys.split():
        body[key] = bad
    r = parsed(body)
    json.dumps(r, default=str)
    assert len(r.models) <= MAX_MODELS
    assert r.queue is None or r.queue >= 0


def test_wrong_types_inside_a_detector_keep_the_others() -> None:
    body = {
        "status": "ready",
        "detectors": {
            "owlv2": {"id": "owlv2", "model": 7, "revision": ["x"], "loaded": "yes", "masks": "true"},
            "sam3": "broken",
            "../evil": {"id": "../evil"},
            "yoloe": {"id": "yoloe", "loaded": False, "model": "yoloe-26l-seg"},
        },
    }
    r = parsed(body)
    assert [(m.id, m.name, m.state, m.role) for m in r.models] == [
        ("owlv2", None, "unknown", "boxes"),
        ("yoloe", "yoloe-26l-seg", "not_loaded", "boxes"),
    ]


def test_a_failed_status_beats_a_loaded_flag() -> None:
    body = {"status": "ready", "detectors": {"sam3": {"id": "sam3", "status": "failed", "loaded": True}}}
    assert parsed(body).models[0].state == "failed"


def test_long_strings_are_cut_and_lists_are_capped() -> None:
    long = "word " * 400
    body = {
        "status": "ready",
        "model": "m" * 5000,
        "device": long,
        "detector_problem": long,
        "detectors_problems": {f"d{i}": f"problem {i}" for i in range(50)},
        "detectors": {f"d{i}": {"id": f"d{i}", "model": "x" * 300} for i in range(50)},
        "capabilities": {f"c{i}": True for i in range(50)},
    }
    r = parsed(body)
    assert len(r.models) <= MAX_MODELS
    assert len(r.problems) == MAX_PROBLEMS
    assert all(len(p) <= MAX_PROBLEM_CHARS for p in r.problems)
    assert len(r.capabilities) <= 16
    assert all(m.name is None or len(m.name) <= 120 for m in r.models)
    assert all(m.device is None or len(m.device) <= 80 for m in r.models)


def test_a_model_directory_is_never_shown() -> None:
    body = {
        "status": "ready",
        "model": "/home/someone/models/tipsv2",
        "detectors": {"owlv2": {"id": "owlv2", "model": "C:\\models\\owlv2-base"}},
    }
    r = parsed(body)
    assert [m.name for m in r.models] == ["tipsv2", "owlv2-base"]
    assert "/home" not in repr(r)


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        ("sam3: no --sam3-dir given", "sam3: no --sam3-dir given"),
        ("sam3: /srv/models/sam3 not found", "sam3: <path> not found"),
        ("cannot read ~/models/x/config.json: denied", "cannot read <path>: denied"),
        ("see C:\\data\\sam3", "see <path>"),
        ("fetch http://192.0.2.7:8000/x failed", "fetch <address> failed"),
        ("host 198.51.100.5:8103 refused", "host <address> refused"),
        ("a\x00b\x1b[31m\n c", "a b [31m c"),
        ("google/owlv2 needs transformers", "google/owlv2 needs transformers"),
        ("   ", None),
        (12, None),
    ],
)
def test_words_from_the_service_lose_paths_and_addresses(raw: object, shown: str | None) -> None:
    assert clean_text(raw, 200) == shown


def test_a_detector_with_a_problem_is_listed_with_its_own_words() -> None:
    body = {
        "status": "ready",
        "model": "google/tipsv2-b14",
        "detector": None,
        "detector_problem": "owlv2: no --detector-dir given",
        "detectors": {},
        "detectors_problems": {"sam3": "sam3: no --sam3-dir given", "yoloe": "sam3: no --sam3-dir given"},
    }
    r = parsed(body)
    assert r.problems == ("owlv2: no --detector-dir given", "sam3: no --sam3-dir given")
    assert [m.id for m in r.models] == ["tips"]


def test_capability_names_are_short_plain_ids() -> None:
    caps = {"heatmap": True, "zoom": False, "A b": True, "detectors": {"x y": True, "yoloe": "installed"}}
    body = {"status": "ready", "capabilities": caps}
    r = parsed(body)
    assert r.capabilities == ("heatmap", "detector:yoloe")
