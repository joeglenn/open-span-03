"""The install's own webcam lists: `<data dir>/webcams.d/*.json`, merged with the shipped list.

A local list never replaces the shipped one. Its entries are marked `source: "local"`; the
terms fields are optional; a bad entry is reported (API and log) and the rest still load; an id
that clashes with the shipped list is won by the local entry, with a note.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest

from openspan03.domain.ask_rules import analyse
from openspan03.services.webcams import Webcam, load_local_webcams, load_webcams, merge_webcams
from tests.unit.api_support import Api, api_fixture, assert_problem, make_store_fixture  # noqa: F401

REPO = Path(__file__).resolve().parents[3]
SHIPPED = load_webcams(REPO / "demos" / "webcams.json")


def cam(cam_id: str = "my-feeder", **over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": cam_id,
        "title": "My feeder",
        "place": "Somewhere",
        "category": "wildlife",
        "link": "https://example.com/feed/live.m3u8",
        "asks": ["Is a bird at the feeder?", "How many birds are in view?"],
    }
    return base | over


def write(directory: Path, name: str, body: Any) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(body if isinstance(body, str) else json.dumps(body))
    return path


def test_a_minimal_local_entry_is_enough(tmp_path: Path) -> None:
    write(tmp_path, "mine.json", {"version": 1, "cams": [cam()]})
    cams, problems = load_local_webcams(tmp_path)
    assert problems == []
    [one] = cams
    assert one.source == "local"
    assert one.cam.terms is None
    assert one.cam.owner is None
    assert one.cam.link_kind == "direct"  # the path says HLS
    assert [a.spec for a in one.cam.asks] == [analyse(q).spec for q in cam()["asks"]]
    assert one.cam.asks[0].question == "Is a bird at the feeder?"


def test_the_kind_of_a_page_link_is_resolved(tmp_path: Path) -> None:
    write(
        tmp_path,
        "mine.json",
        {"version": 1, "cams": [cam(link="https://www.youtube.com/watch?v=abc123DEF45")]},
    )
    [one], _ = load_local_webcams(tmp_path)
    assert one.cam.link_kind == "resolved"


def test_terms_a_time_zone_and_full_asks_are_kept(tmp_path: Path) -> None:
    spec = analyse("Is it snowing?").spec.model_dump(mode="json", exclude_none=True)
    entry = cam(
        terms={"statement": "no statement found"},
        timezone="America/Edmonton",
        owner="Someone",
        asks=[{"question": "Is it snowing?", "spec": spec}, "Is the road wet?"],
    )
    write(tmp_path, "mine.json", {"version": 1, "cams": [entry]})
    [one], problems = load_local_webcams(tmp_path)
    assert problems == []
    assert one.cam.terms is not None
    assert one.cam.terms.statement == "no statement found"
    assert one.cam.terms.url is None
    assert one.cam.timezone == "America/Edmonton"
    assert [a.question for a in one.cam.asks] == ["Is it snowing?", "Is the road wet?"]


def test_a_bad_entry_is_reported_per_entry_and_the_others_load(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    bad_asks = cam("no-asks", asks=[])
    bad_link = cam("bad-link", link="https://169.254.169.254/latest")
    unknown = cam("unknown-field", bogus=1)
    write(
        tmp_path, "mine.json", {"version": 1, "cams": [cam(), bad_asks, bad_link, unknown, cam("also-fine")]}
    )
    with caplog.at_level(logging.WARNING):
        cams, problems = load_local_webcams(tmp_path)
    assert [c.cam.id for c in cams] == ["my-feeder", "also-fine"]
    assert [(p.file, p.entry, p.id) for p in problems] == [
        ("mine.json", 1, "no-asks"),
        ("mine.json", 2, "bad-link"),
        ("mine.json", 3, "unknown-field"),
    ]
    assert all(p.error for p in problems)
    assert "bad-link" in caplog.text
    assert "mine.json" in caplog.text


def test_a_broken_file_is_one_problem_and_other_files_load(tmp_path: Path) -> None:
    write(tmp_path, "a-broken.json", "{not json")
    write(tmp_path, "b-wrong.json", {"version": 2, "cams": []})
    write(tmp_path, "c-list.json", ["not", "an", "object"])
    write(tmp_path, "d-good.json", {"version": 1, "cams": [cam()]})
    write(tmp_path, "notes.txt", "ignored")
    cams, problems = load_local_webcams(tmp_path)
    assert [c.cam.id for c in cams] == ["my-feeder"]
    assert [(p.file, p.entry) for p in problems] == [
        ("a-broken.json", None),
        ("b-wrong.json", None),
        ("c-list.json", None),
    ]


def test_a_missing_directory_is_no_local_cams(tmp_path: Path) -> None:
    assert load_local_webcams(tmp_path / "nope") == ([], [])


def test_a_duplicate_id_inside_local_files_is_won_by_the_later_file(tmp_path: Path) -> None:
    write(tmp_path, "a.json", {"version": 1, "cams": [cam(title="first")]})
    write(tmp_path, "b.json", {"version": 1, "cams": [cam(title="second")]})
    cams, problems = load_local_webcams(tmp_path)
    [one] = cams
    assert one.cam.title == "second"
    assert one.note is not None
    assert "a.json" in one.note
    assert problems == []


def test_the_merge_keeps_the_shipped_list_and_a_local_id_wins_with_a_note(tmp_path: Path) -> None:
    clash = SHIPPED.cams[0].id
    write(tmp_path, "mine.json", {"version": 1, "cams": [cam(), cam(clash, title="Mine instead")]})
    local, _ = load_local_webcams(tmp_path)
    merged = merge_webcams(SHIPPED.cams, local)
    ids = [m.cam.id for m in merged]
    assert len(ids) == len(set(ids)) == len(SHIPPED.cams) + 1
    assert [m.cam.id for m in merged if m.source == "shipped"] == [c.id for c in SHIPPED.cams[1:]]
    winner = next(m for m in merged if m.cam.id == clash)
    assert (winner.source, winner.cam.title) == ("local", "Mine instead")
    assert winner.note is not None
    assert "shipped" in winner.note
    assert isinstance(SHIPPED.cams[0], Webcam)


def test_the_shipped_entries_stay_strict(tmp_path: Path) -> None:
    entry = cam()
    with pytest.raises(ValueError, match="terms"):
        Webcam.model_validate(
            entry
            | {
                "shows": "x",
                "link_kind": "direct",
                "owner": "o",
                "checked_on": "2026-12-09",
                "source_page": "https://example.com/",
            }
        )


# ---- the route ------------------------------------------------------------------------------------


def build_api(tmp_path: Path, **settings: Any) -> Any:
    from tests.unit.test_api_live import build  # noqa: PLC0415

    return build(tmp_path, **settings)


def test_the_route_serves_both_lists_and_marks_the_local_ones(tmp_path: Path) -> None:
    write(tmp_path / "webcams.d", "mine.json", {"version": 1, "cams": [cam(timezone="America/Edmonton")]})
    client, store = build_api(tmp_path)
    with client as c:
        Api(c, store, tmp_path, None).login()  # type: ignore[arg-type]
        body = c.get("/api/v1/webcams").json()
        by_id = {b["id"]: b for b in body}
        assert {b["source"] for b in body} == {"shipped", "local"}
        assert len(body) == len(SHIPPED.cams) + 1
        mine = by_id["my-feeder"]
        assert mine["source"] == "local"
        assert mine["terms"] is None
        assert mine["owner"] is None
        assert mine["timezone"] == "America/Edmonton"
        assert mine["link_kind"] == "direct"
        shipped = by_id[SHIPPED.cams[0].id]
        assert shipped["source"] == "shipped"
        assert shipped["terms"]["statement"]
        assert c.get("/api/v1/webcams/my-feeder").json() == mine
        assert c.get("/api/v1/webcams/problems").json() == []


def test_the_route_reports_bad_entries_and_still_lists_the_rest(tmp_path: Path) -> None:
    write(tmp_path / "webcams.d", "mine.json", {"version": 1, "cams": [cam(), cam("bad", asks=[])]})
    client, store = build_api(tmp_path)
    with client as c:
        Api(c, store, tmp_path, None).login()  # type: ignore[arg-type]
        assert len(c.get("/api/v1/webcams").json()) == len(SHIPPED.cams) + 1
        [problem] = c.get("/api/v1/webcams/problems").json()
        assert (problem["file"], problem["entry"], problem["id"]) == ("mine.json", 1, "bad")
        assert problem["error"]


def test_a_local_file_is_picked_up_without_a_restart(tmp_path: Path) -> None:
    client, store = build_api(tmp_path)
    with client as c:
        Api(c, store, tmp_path, None).login()  # type: ignore[arg-type]
        assert len(c.get("/api/v1/webcams").json()) == len(SHIPPED.cams)
        write(tmp_path / "webcams.d", "mine.json", {"version": 1, "cams": [cam()]})
        assert len(c.get("/api/v1/webcams").json()) == len(SHIPPED.cams) + 1
        write(tmp_path / "webcams.d", "mine.json", {"version": 1, "cams": [cam(), cam("second-one")]})
        assert len(c.get("/api/v1/webcams").json()) == len(SHIPPED.cams) + 2


def test_a_custom_directory_setting_and_the_file_setting_stay_apart(tmp_path: Path) -> None:
    other = tmp_path / "elsewhere"
    write(other, "mine.json", {"version": 1, "cams": [cam()]})
    client, store = build_api(tmp_path, webcams_dir=other)
    with client as c:
        Api(c, store, tmp_path, None).login()  # type: ignore[arg-type]
        ids = [b["id"] for b in c.get("/api/v1/webcams").json()]
        assert "my-feeder" in ids
        assert SHIPPED.cams[0].id in ids


def test_the_problems_route_needs_sign_in(api: Api) -> None:
    api.client.cookies.clear()
    assert_problem(api.client.get("/api/v1/webcams/problems"), 401, "auth.required")
