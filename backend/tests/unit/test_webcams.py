"""The starter list of public webcams (demos/webcams.json) and its route.

The file is a list of pointers: each cam has its owner, the terms that permit open viewing
(quoted, with the page they are on), the date they were read and asks compiled with the
heuristic compiler. These tests check its shape and that nothing in it needs a resolver the
link text does not say it needs; whether each feed is live today is the opt-in test in
tests/live/test_public_feeds.py.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from openspan03.adapters.sources.url_policy import UrlPolicy
from openspan03.domain.ask_rules import analyse
from openspan03.services.links import path_hint
from openspan03.services.webcams import Webcam, WebcamManifest, find_webcams, load_webcams
from tests.unit.api_support import Api, api_fixture, assert_problem, make_store_fixture  # noqa: F401

REPO = Path(__file__).resolve().parents[3]
FILE = REPO / "demos" / "webcams.json"


@pytest.fixture(scope="module")
def manifest() -> WebcamManifest:
    return load_webcams(FILE)


def test_the_file_is_found_from_the_source_tree() -> None:
    assert find_webcams() == FILE
    assert find_webcams(Path("/nonexistent/webcams.json")) is None


def test_the_starter_list_has_the_agreed_spread(manifest: WebcamManifest) -> None:
    cams = manifest.cams
    assert len(cams) >= 6
    assert len({c.owner for c in cams}) >= 3
    assert sum(c.link_kind == "direct" for c in cams) >= 2
    assert sum(c.link_kind == "resolved" and "youtube.com" in c.link for c in cams) >= 2
    assert len({c.category for c in cams}) >= 4


def test_every_cam_says_what_its_terms_allow_and_the_status_matches_the_quote(
    manifest: WebcamManifest,
) -> None:
    """`terms_status` is shown with every cam: `permits` needs a quoted owner statement that
    allows open use; `restricts` needs a quoted limit; every quote is short and every entry says
    where it was read."""
    permit_words = ("public domain", "not subject to copyright", "copyright free")
    limit_words = ("robot", "prohibited", "will not use", "no copying", "scraper")
    for cam in manifest.cams:
        assert cam.terms_status in ("permits", "unclear", "restricts"), cam.id
        text = cam.terms.statement.lower()
        assert len(cam.terms.statement) <= 320, cam.id
        if cam.terms_status == "permits":
            assert any(w in text for w in permit_words), cam.id
        if cam.terms_status == "restricts":
            assert any(w in text for w in limit_words), cam.id
        if cam.terms_status == "unclear":
            assert cam.terms.note, f"{cam.id}: an unclear entry says why"
        if cam.link_kind == "resolved":
            assert "youtube" in (cam.terms.note or "").lower() or "youtube" in text, cam.id
    assert {c.terms_status for c in manifest.cams} == {"permits", "unclear", "restricts"}
    assert all(c.timezone for c in manifest.cams)


def test_the_list_is_wide_and_every_id_is_unique(manifest: WebcamManifest) -> None:
    kinds = {c.category for c in manifest.cams}
    assert {
        "bird",
        "wildlife",
        "aquarium",
        "rail",
        "airport",
        "harbour",
        "beach",
        "street",
        "mountain",
        "space",
    } <= kinds
    assert len({c.owner for c in manifest.cams}) >= 20
    assert len({c.link for c in manifest.cams}) == len(manifest.cams)


def test_every_cam_names_its_owner_its_terms_and_the_date_they_were_read(manifest: WebcamManifest) -> None:
    for cam in manifest.cams:
        assert cam.owner
        assert len(cam.terms.statement) >= 20, cam.id
        assert cam.terms.url.startswith("https://")
        assert cam.source_page.startswith("https://")
        assert date(2026, 12, 14) <= cam.checked_on <= date(2027, 12, 31), cam.id
        assert cam.shows
        assert cam.shows != "TBD"


def test_links_pass_the_stream_url_policy_and_the_kind_matches_the_text(manifest: WebcamManifest) -> None:
    policy = UrlPolicy.for_streams()
    for cam in manifest.cams:
        policy.check_literal(cam.link)
        assert urlsplit(cam.link).scheme == "https"
        if cam.link_kind == "direct":
            assert path_hint(cam.link) == "hls", cam.id  # a playlist whose path says so
        else:
            assert path_hint(cam.link) is None, cam.id  # a page: the resolver is needed


def test_links_carry_no_tokens_or_logins(manifest: WebcamManifest) -> None:
    for cam in manifest.cams:
        parts = urlsplit(cam.link)
        assert parts.username is None
        assert not parts.query or parts.netloc.endswith("youtube.com"), cam.id
        assert not parts.query or set(parts.query.split("&")) == {f"v={parts.query[2:]}"}, cam.id


def test_suggested_asks_are_what_the_heuristic_compiler_makes_of_the_question(
    manifest: WebcamManifest,
) -> None:
    for cam in manifest.cams:
        assert 2 <= len(cam.asks) <= 4
        for ask in cam.asks:
            assert ask.spec == analyse(ask.question).spec, f"{cam.id}: {ask.question}"


def test_the_file_holds_no_media_and_stays_small() -> None:
    assert FILE.stat().st_size < 150_000
    text = FILE.read_text()
    for banned in ("base64", "data:image", ".jpg", ".png", ".mp4", '.ts"', "192.168", "127.0.0.1"):
        assert banned not in text, banned


def test_an_invalid_file_is_refused(tmp_path: Path) -> None:
    good = json.loads(FILE.read_text())

    def write(data: object) -> Path:
        path = tmp_path / "w.json"
        path.write_text(json.dumps(data))
        return path

    dup = json.loads(json.dumps(good))
    dup["cams"].append(dup["cams"][0])
    with pytest.raises(ValueError, match="unique"):
        load_webcams(write(dup))
    plain = json.loads(json.dumps(good))
    plain["cams"][0]["link"] = "http://x.example/a.m3u8"
    with pytest.raises(ValueError, match="https"):
        load_webcams(write(plain))
    local = json.loads(json.dumps(good))
    local["cams"][0]["link"] = "https://localhost/a.m3u8"
    with pytest.raises(ValueError, match="not allowed"):
        load_webcams(write(local))
    no_terms = json.loads(json.dumps(good))
    del no_terms["cams"][0]["terms"]
    with pytest.raises(ValueError, match="terms"):
        load_webcams(write(no_terms))
    with pytest.raises(ValueError, match="version"):
        load_webcams(write({"version": 2, "cams": []}))


def test_the_image_ships_the_list() -> None:
    dockerfile = (REPO / "backend" / "Dockerfile").read_text()
    ignore = (REPO / ".dockerignore").read_text()
    assert "demos/webcams.json" in dockerfile
    assert "!demos/webcams.json" in ignore


# ---- the route ------------------------------------------------------------------------------------


def test_the_route_needs_sign_in(api: Api) -> None:
    api.client.cookies.clear()
    assert_problem(api.client.get("/api/v1/webcams"), 401, "auth.required")


def test_the_route_lists_and_gets_cams(api: Api, manifest: WebcamManifest) -> None:
    listed = api.client.get("/api/v1/webcams")
    assert listed.status_code == 200
    body = listed.json()
    assert [c["id"] for c in body] == [c.id for c in manifest.cams]
    first = body[0]
    for key in ("title", "place", "category", "shows", "link", "link_kind", "source_page", "owner", "terms",
                "checked_on", "asks"):  # fmt: skip
        assert key in first
    assert {"statement", "url"} <= set(first["terms"]) <= {"statement", "url", "gist", "note"}
    assert first["asks"][0]["spec"]["kind"] in ("bool", "count", "choice", "where", "event")
    one = api.client.get(f"/api/v1/webcams/{manifest.cams[0].id}")
    assert one.status_code == 200
    assert one.json() == first


def test_an_unknown_cam_is_a_404(api: Api) -> None:
    assert_problem(api.client.get("/api/v1/webcams/nope"), 404, "webcam.not_found")


def test_without_a_list_the_route_answers_with_an_empty_gallery(tmp_path: Path) -> None:
    from tests.unit.test_api_live import build  # noqa: PLC0415

    client, store = build(tmp_path, webcams_file=tmp_path / "missing.json")
    with client as c:
        Api(c, store, tmp_path, None).login()  # type: ignore[arg-type]
        assert c.get("/api/v1/webcams").json() == []


def test_a_webcam_model_rejects_unknown_fields() -> None:
    with pytest.raises(ValueError, match="extra"):
        Webcam.model_validate({"id": "x", "bogus": 1})
