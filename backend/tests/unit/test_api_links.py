"""Pasting a page link through the API: create and edit, the resolve-check preview, the link
fields on streams and monitors, settings. A fake resolver and a fake sniffer stand in for
yt-dlp and the network (exact logic); real ffmpeg on a local server is in
tests/integration/test_link_sources.py, real public feeds in test_public_feeds.py."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from openspan03.adapters.links.sniff import SniffResult
from openspan03.config import Settings
from openspan03.ports.links import LinkProblem, ResolvedLink
from openspan03.services import links as links_mod
from openspan03.services import source_factory as sf
from openspan03.services.links import LinkService
from tests.runtime_support import TruthBackend
from tests.unit.api_support import Api, assert_problem
from tests.unit.test_api_live import build
from tests.unit.test_links_service import FakeResolver

YT = "https://www.youtube.com/watch?v=abc123"
NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _sniffer(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake(url: str, pol: Any, **_: object) -> SniffResult:
        await pol.check(url)
        return SniffResult("hls" if "cdn.example" in url else "page", url)

    monkeypatch.setattr(links_mod, "sniff", fake)


@pytest.fixture
def api(tmp_path: Path) -> Iterator[tuple[Api, FakeResolver]]:
    client, store = build(tmp_path, resolver_min_interval_s=0, resolver_preview_per_minute=3)
    with client:
        a = Api(client, store, tmp_path, TruthBackend())
        a.login()
        resolver = FakeResolver()
        service: LinkService = client.app.state.links  # type: ignore[attr-defined]
        service.resolver = resolver
        service.policy = replace(service.policy, resolver=_dns)  # public names only, no real DNS
        yield a, resolver


async def _dns(host: str, port: int) -> list[str]:
    return ["93.184.216.34"]


def test_settings_have_safe_defaults_and_parse_the_allow_list() -> None:
    s = Settings(fast_url="http://x.example:1", resolver_extractors="youtube, Twitch ,")
    assert s.link_resolver is True
    assert s.resolver_extractor_list() == ("youtube", "Twitch")
    assert s.resolver_max_concurrent == 2
    assert s.resolver_min_interval_s == 10.0
    assert Settings(fast_url="http://x.example:1").resolver_extractor_list() == ()


def test_the_app_wires_one_link_service_with_the_same_policy_into_the_source_factories(
    tmp_path: Path,
) -> None:
    client, _ = build(tmp_path)
    with client as c:
        state = c.app.state  # type: ignore[attr-defined]
        links = sf.default_source_factories().links
        assert links is state.links
        assert links is not None
        assert links.policy is state.stream_policy  # one policy for saving and connecting
        assert links.resolver is not None  # on by default; absent yt-dlp is reported, not fatal


def test_the_resolver_can_be_switched_off(tmp_path: Path) -> None:
    client, _ = build(tmp_path, link_resolver=False)
    with client as c:
        assert c.app.state.links.resolver is None  # type: ignore[attr-defined]


def test_a_page_link_is_accepted_when_a_stream_is_created_and_never_returned(
    api: tuple[Api, FakeResolver],
) -> None:
    a, resolver = api
    r = a.client.post("/api/v1/streams", json={"name": "harbour", "kind": "http", "uri": YT})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["has_uri"] is True
    assert "youtube" not in r.text
    assert body["link_kind"] is None  # decided when it connects
    assert body["link_title"] is None
    assert body["link_resolved_at"] is None
    assert resolver.calls == []  # saving does not look the page up


def test_direct_links_are_known_at_once(api: tuple[Api, FakeResolver]) -> None:
    a, _ = api
    for name, kind, uri in (
        ("a", "rtsp", "rtsp://cam.example/1"),
        ("b", "http", "https://cam.example/x/live.m3u8"),
    ):
        r = a.client.post("/api/v1/streams", json={"name": name, "kind": kind, "uri": uri})
        assert r.json()["link_kind"] == "direct"


def test_editing_the_link_to_a_page_works_and_bad_links_are_refused(api: tuple[Api, FakeResolver]) -> None:
    a, _ = api
    sid = a.client.post(
        "/api/v1/streams", json={"name": "c", "kind": "http", "uri": "https://cam.example/a.m3u8"}
    ).json()["id"]
    ok = a.client.patch(f"/api/v1/streams/{sid}", json={"uri": YT})
    assert ok.status_code == 200
    assert ok.json()["link_kind"] is None
    assert_problem(
        a.client.patch(f"/api/v1/streams/{sid}", json={"uri": "ftp://x.example/a"}), 422, "request.invalid"
    )
    assert_problem(
        a.client.patch(f"/api/v1/streams/{sid}", json={"uri": "http://169.254.169.254/x"}),
        422,
        "request.invalid",
    )


def test_resolve_check_needs_sign_in(tmp_path: Path) -> None:
    client, _ = build(tmp_path)
    with client as c:
        assert_problem(c.post("/api/v1/streams/resolve-check", json={"uri": YT}), 401, "auth.required")


def test_resolve_check_describes_a_live_page_without_storing_anything(api: tuple[Api, FakeResolver]) -> None:
    a, resolver = api
    r = a.client.post("/api/v1/streams/resolve-check", json={"uri": YT})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["problem"] is None
    assert (body["link_kind"], body["title"], body["live"]) == ("resolved", "A harbour", True)
    assert (body["width"], body["height"], body["extractor"]) == (640, 360, "Youtube")
    assert body["resolved_at"]
    assert "SECRET" not in r.text  # the video address is never sent
    assert "cdn.example" not in r.text
    assert a.client.get("/api/v1/streams").json() == []  # nothing stored
    assert len(resolver.calls) == 1


def test_resolve_check_of_a_direct_link(api: tuple[Api, FakeResolver]) -> None:
    a, resolver = api
    body = a.client.post("/api/v1/streams/resolve-check", json={"uri": "rtsp://cam.example/1"}).json()
    assert (body["ok"], body["link_kind"], body["title"]) == (True, "direct", None)
    assert resolver.calls == []


@pytest.mark.parametrize(
    ("problem", "code"),
    [
        (LinkProblem("feed_ended", raw="ERROR: ended"), "feed_ended"),
        (LinkProblem("feed_scheduled"), "feed_scheduled"),
        (LinkProblem("unsupported_link"), "unsupported_link"),
        (LinkProblem("resolver_timeout"), "resolver_timeout"),
    ],
)
def test_resolve_check_reports_the_coded_problem(
    api: tuple[Api, FakeResolver], problem: LinkProblem, code: str
) -> None:
    a, resolver = api
    resolver.problem = problem
    r = a.client.post("/api/v1/streams/resolve-check", json={"uri": YT})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert body["problem"]["code"] == code
    assert body["problem"]["detail"]
    assert body["link_kind"] is None


def test_resolve_check_without_the_resolver_says_how_to_enable_it(api: tuple[Api, FakeResolver]) -> None:
    a, _ = api
    a.client.app.state.links.resolver = None  # type: ignore[attr-defined]
    body = a.client.post("/api/v1/streams/resolve-check", json={"uri": YT}).json()
    assert body["problem"]["code"] == "resolver_missing"
    assert "openspan03[webcams]" in body["problem"]["detail"]


def test_resolve_check_refuses_what_a_stream_would_refuse(api: tuple[Api, FakeResolver]) -> None:
    a, _ = api
    for bad in ("ftp://x.example/a", "http://169.254.169.254/x", "not a link", "file:///etc/passwd"):
        assert_problem(
            a.client.post("/api/v1/streams/resolve-check", json={"uri": bad}), 422, "request.invalid"
        )


def test_resolve_check_is_rate_limited(api: tuple[Api, FakeResolver]) -> None:
    a, _ = api
    for _ in range(3):
        assert a.client.post("/api/v1/streams/resolve-check", json={"uri": YT}).status_code == 200
    r = a.client.post("/api/v1/streams/resolve-check", json={"uri": YT})
    assert_problem(r, 429, "link.rate_limited")
    assert int(r.headers["Retry-After"]) >= 1


def test_streams_and_monitors_carry_the_link_fields(api: tuple[Api, FakeResolver]) -> None:
    a, _ = api
    sid = a.client.post("/api/v1/streams", json={"name": "harbour", "kind": "http", "uri": YT}).json()["id"]
    state = a.client.app.state  # type: ignore[attr-defined]
    state.links.record(
        sid,
        ResolvedLink("https://cdn.example/x", "resolved", title="Harbour cam", live=True, resolved_at=NOW),
    )
    stream = a.client.get(f"/api/v1/streams/{sid}").json()
    assert (stream["link_kind"], stream["link_title"]) == ("resolved", "Harbour cam")
    assert stream["link_resolved_at"].startswith("2026-12-09T12:00:00")
    assert any(s["link_title"] == "Harbour cam" for s in a.client.get("/api/v1/streams").json())
    monitor = a.client.get(f"/api/v1/streams/{sid}/monitor").json()
    assert (monitor["link_kind"], monitor["link_title"]) == ("resolved", "Harbour cam")
    assert monitor["link_resolved_at"].startswith("2026-12-09T12:00:00")
    assert any(m["link_kind"] == "resolved" for m in a.client.get("/api/v1/monitors").json())
    assert "cdn.example" not in a.client.get(f"/api/v1/streams/{sid}").text


def test_deleting_a_stream_forgets_its_link_info(api: tuple[Api, FakeResolver]) -> None:
    a, _ = api
    sid = a.client.post("/api/v1/streams", json={"name": "h", "kind": "http", "uri": YT}).json()["id"]
    links = a.client.app.state.links  # type: ignore[attr-defined]
    links.record(sid, ResolvedLink("https://cdn.example/x", "resolved", title="t", resolved_at=NOW))
    assert a.client.delete(f"/api/v1/streams/{sid}").status_code == 204
    assert links.info(sid) is None


def test_openapi_documents_the_check_and_the_fields(api: tuple[Api, FakeResolver]) -> None:
    spec = api[0].client.get("/openapi.json").json()
    assert "/api/v1/streams/resolve-check" in spec["paths"]
    props = spec["components"]["schemas"]["StreamOut"]["properties"]
    assert {"link_kind", "link_title", "link_resolved_at"} <= set(props)
    assert {"link_kind", "link_title", "link_resolved_at"} <= set(
        spec["components"]["schemas"]["MonitorOut"]["properties"]
    )
