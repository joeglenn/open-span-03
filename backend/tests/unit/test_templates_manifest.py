"""demos/manifest.json: schema, specs through the domain model, licences, and expected
accuracies that must equal the measured benchmark cells (task 7.2)."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import pytest

from openspan03.domain.asks import AskSpec
from openspan03.services.templates import Manifest, find_manifest, load_manifest
from tests.unit.templates_support import MANIFEST, REPO, real_manifest

DATA = REPO / "docs" / "benchmarks" / "data"
# expectation run names -> (csv file, run in the csv); "qwen3.5-2b" is the earlier fast model's
# round-1 run (64-256 image tokens); "decision-4b@it256" is the default fast model as shipped
# (the `default` profile); "decision-4b@it512" is the `quality` profile.
RUNS = {
    "qwen3.5-2b": ("accuracy-cells.csv", "qwen3.5-2b"),
    "decision-4b@it512": ("accuracy2-cells.csv", "decision-4b@it512"),
    "decision-4b@it256": ("accuracy2-cells.csv", "decision-4b@it256"),
}
DEFAULT_RUN = "decision-4b@it256"
KIND_OF_CELL = {"yes/no": "bool", "choice": "choice", "count": "count"}


@pytest.fixture(scope="module")
def manifest() -> Manifest:
    return load_manifest(MANIFEST)


def test_the_five_scenarios(manifest: Manifest) -> None:
    assert [t.id for t in manifest.templates] == ["wildlife", "security", "robot", "traffic", "screen"]
    for t in manifest.templates:
        assert 3 <= len(t.asks) <= 5
        assert t.clip is not None, f"{t.id}: every scenario ships with a verified clip"
        assert 20 <= t.clip.video.duration_s <= 90


def test_every_spec_validates_and_round_trips(manifest: Manifest) -> None:
    raw = real_manifest()
    for t, raw_t in zip(manifest.templates, raw["templates"], strict=True):
        for ask, raw_ask in zip(t.asks, raw_t["asks"], strict=True):
            again = AskSpec.model_validate(ask.spec.model_dump(mode="json"))
            assert again == ask.spec
            # hand-written specs are stored in canonical form: nothing is filled in on load
            assert ask.spec.model_dump(mode="json") == raw_ask["spec"], f"{t.id}: {ask.question}"


def test_the_set_covers_every_ask_feature(manifest: Manifest) -> None:
    specs = [a.spec for t in manifest.templates for a in t.asks]
    assert {s.kind for s in specs} == {"bool", "choice", "count", "window"}
    assert any(s.latch is not None for s in specs), "a latched 'has X happened' ask"
    assert any(s.alert is not None for s in specs), "an alert rule"
    assert sum(s.target is not None for s in specs) >= 10, "target phrases for localization"
    window = next(s for s in specs if s.kind == "window")
    assert window.context == "strip"
    assert window.window_s is not None


def test_choice_asks_can_say_none_or_cannot_tell(manifest: Manifest) -> None:
    """A presence choice without a 'none' option abstains on every empty frame (a compile
    defect seen before); every choice can also abstain."""
    for t in manifest.templates:
        for a in t.asks:
            keys = {o.key for o in a.spec.options}
            if a.spec.kind in ("choice", "count"):
                assert "abstain" in keys, (t.id, a.question)
            if a.spec.kind == "choice" and a.spec.target in ("animal", "vehicle"):
                assert "none" in keys, (t.id, a.question)


def _cell(run: str, scenario: str, kind: str) -> tuple[float, int]:
    file, name = RUNS[run]
    with (DATA / file).open() as f:
        for row in csv.DictReader(f):
            if (row["run"], row["scenario"], row["kind"]) == (name, scenario, kind):
                return round(float(row["accuracy"]) * 100, 1), int(row["n"])
    raise AssertionError(f"no cell {run} {scenario} {kind}")


def test_expected_accuracies_are_the_measured_cells(manifest: Manifest) -> None:
    """Nothing is promised that was not measured: every number is a benchmark cell."""
    measured = 0
    for t in manifest.templates:
        for a in t.asks:
            e = a.expect
            if not e.measured:
                assert not e.accuracy
                assert "Not measured" in e.note or "not measured" in e.note.lower() or "closest" in e.note
                continue
            measured += 1
            assert e.cell is not None
            scenario, kind = e.cell.split(" ", 1)
            for run, value in e.accuracy.items():
                acc, n = _cell(run, scenario, KIND_OF_CELL[kind])
                assert value == acc, (t.id, a.question, run)
                assert e.n == n, (t.id, a.question)
    assert measured >= 9
    assert all(not a.expect.measured for a in manifest.get("screen").asks)


def test_every_measured_ask_states_the_figure_of_the_default_model(manifest: Manifest) -> None:
    """The gallery quotes the fast model the install really runs (256 image tokens, the
    `default` profile), not only the quality profile's 512 run."""
    msg = "the quoted run changed: re-quote the gallery from its benchmark run"
    assert DEFAULT_RUN == "decision-4b@it256", msg
    for t in manifest.templates:
        for a in t.asks:
            if a.expect.measured:
                assert DEFAULT_RUN in a.expect.accuracy, (t.id, a.question)


# the subset figures a note quotes: (cell of the ask) -> [(subset in the csv, kind)]
NOTE_SUBSETS = {
    "wildlife choice": [("wildlife_night", "choice"), ("wildlife_small", "choice")],
    "wildlife count": [("wildlife_night", "count")],
}


def test_the_subset_figures_in_the_notes_are_the_csv_figures_of_all_three_runs(manifest: Manifest) -> None:
    with (DATA / "accuracy2-subsets.csv").open() as f:
        subsets = {
            (r["run"], r["subset"], r["kind"]): round(float(r["accuracy"]) * 100, 1)
            for r in csv.DictReader(f)
        }
    with (DATA / "accuracy-subsets.csv").open() as f:
        round1 = {
            (r["run"], r["subset"], r["kind"]): round(float(r["accuracy"]) * 100, 1)
            for r in csv.DictReader(f)
        }
    checked = 0
    for t in manifest.templates:
        for a in t.asks:
            for subset, kind in NOTE_SUBSETS.get(a.expect.cell or "", []):
                for key in (("decision-4b@it512", subset, kind), (DEFAULT_RUN, subset, kind)):
                    assert f"{subsets[key]:.1f} %" in a.expect.note, (t.id, a.question, key)
                    checked += 1
                assert f"{round1[('qwen3.5-2b', subset, kind)]:.1f} %" in a.expect.note, (
                    t.id,
                    a.question,
                    subset,
                )
    assert checked == 6


def test_downloads_are_capped_and_checksummed(manifest: Manifest) -> None:
    total = 0
    for t in manifest.templates:
        assert t.clip is not None
        for part in t.clip.parts:
            assert part.url.startswith("https://")
            assert len(part.sha256) == 64
            total += part.size
    assert total <= manifest.max_total_bytes <= 300_000_000


def test_every_source_is_attributed_with_its_licence_line(manifest: Manifest) -> None:
    attributions = (REPO / "demos" / "ATTRIBUTIONS.md").read_text()
    for t in manifest.templates:
        assert t.clip is not None
        for source in t.clip.sources:
            assert source.page_url in attributions, t.id
            assert source.license_quote in attributions, t.id
        for part in t.clip.parts[:1]:
            assert part.url.split("/")[2] in attributions, t.id  # the download host


def test_no_ucf_crime() -> None:
    text = MANIFEST.read_text().lower()
    assert "ucf" not in text
    assert "crcv" not in text


def test_find_manifest_uses_the_source_tree_copy(tmp_path: Path) -> None:
    assert find_manifest(None) == MANIFEST
    assert find_manifest(tmp_path / "missing.json") is None


def _mutate(data: dict[str, Any], change: str) -> None:  # one branch per case
    wl = data["templates"][0]
    if change == "duplicate id":
        data["templates"][1]["id"] = "wildlife"
    elif change == "http url":
        wl["clip"]["parts"][0]["url"] = "http://example.org/a.jpg"
    elif change == "credentials in url":
        wl["clip"]["parts"][0]["url"] = "https://user:pw@example.org/a.jpg"
    elif change == "bad sha256":
        wl["clip"]["parts"][0]["sha256"] = "abc"
    elif change == "bool without no":
        wl["asks"][2]["spec"]["options"] = [
            *wl["asks"][2]["spec"]["options"][:1],
            {"label": "B", "key": "maybe", "description": ""},
        ]
    elif change == "over the cap":
        data["max_total_bytes"] = 1000
    elif change == "generated with parts":
        data["templates"][4]["clip"]["parts"] = wl["clip"]["parts"][:1]
    elif change == "download without build":
        wl["clip"]["build"] = None
    elif change == "clip too short":
        wl["clip"]["video"]["duration_s"] = 10
    elif change == "measured without a cell":
        wl["asks"][0]["expect"]["cell"] = None
    elif change == "two asks only":
        wl["asks"] = wl["asks"][:2]
    elif change == "unknown field":
        wl["surprise"] = 1


@pytest.mark.parametrize(
    "change",
    [
        "duplicate id",
        "http url",
        "credentials in url",
        "bad sha256",
        "bool without no",
        "over the cap",
        "generated with parts",
        "download without build",
        "clip too short",
        "measured without a cell",
        "two asks only",
        "unknown field",
    ],
)
def test_invalid_manifests_are_refused(tmp_path: Path, change: str) -> None:
    data = real_manifest()
    _mutate(data, change)
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match=r"manifest.json|URLs must be"):
        load_manifest(path)


def test_http_urls_only_where_allowed(tmp_path: Path) -> None:
    data = real_manifest()
    data["templates"][0]["clip"]["parts"][0]["url"] = "http://127.0.0.1:9/a.jpg"
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(data))
    assert load_manifest(path, schemes=("http", "https")).templates[0].id == "wildlife"
