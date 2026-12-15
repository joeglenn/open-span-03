# ruff: noqa: PT018  # one fact per tuple in the asserts
"""The per-stream `detail` setting through the API: stored, validated, reported as in effect or
not, applied to a running stream without a restart; the status view of the optional High detail
server and the capacity it adds. Nothing here changes a standard install."""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from openspan03.adapters.inference.endpoints import EndpointRegistry
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.api.app import create_app
from openspan03.clock import FakeClock
from tests.runtime_support import TruthBackend, make_truth_clip
from tests.unit.api_support import RED_Q, Api, assert_problem, make_api
from tests.unit.test_api import FAST_HASHER, Env, llama_transport, settings_for


@pytest.fixture(name="clip", scope="module")
def clip_fixture(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_truth_clip(tmp_path_factory.mktemp("clip") / "truth.mp4", seconds=4)


@pytest.fixture(name="hd_api")
def hd_api_fixture(tmp_path: Path) -> Iterator[tuple[Api, TruthBackend]]:
    """An install with a High detail server (a second truth backend)."""
    store = InMemoryStore()
    high = TruthBackend()
    client, backend = make_api(tmp_path, store, high_detail=high)
    with client:
        api = Api(client, store, tmp_path, backend)
        api.login()
        yield api, high


@pytest.fixture(name="api")
def api_fixture(tmp_path: Path) -> Iterator[Api]:
    store = InMemoryStore()
    client, backend = make_api(tmp_path, store)
    with client:
        api = Api(client, store, tmp_path, backend)
        api.login()
        yield api


def new_stream(api: Api, name: str, **extra: Any) -> dict[str, Any]:
    r = api.client.post("/api/v1/streams", json={"name": name, "kind": "push", **extra})
    assert r.status_code == 201, r.text
    body: dict[str, Any] = r.json()
    return body


# --- the setting -----------------------------------------------------------------------------------


def test_detail_defaults_to_standard(api: Api) -> None:
    s = new_stream(api, "a")
    assert (s["detail"], s["detail_in_effect"]) == ("standard", "standard")
    assert api.client.get(f"/api/v1/streams/{s['id']}").json()["detail"] == "standard"
    assert api.client.get("/api/v1/streams").json()[0]["detail"] == "standard"
    assert api.status(s["id"])["image_detail"] == "standard"


def test_high_is_accepted_without_a_server_and_reported_as_not_in_effect(api: Api) -> None:
    s = new_stream(api, "a", detail="high")
    assert (s["detail"], s["detail_in_effect"]) == ("high", "standard")
    got = api.client.get(f"/api/v1/streams/{s['id']}").json()
    assert (got["detail"], got["detail_in_effect"]) == ("high", "standard")
    listed = api.client.get("/api/v1/streams").json()
    assert (listed[0]["detail"], listed[0]["detail_in_effect"]) == ("high", "standard")
    status = api.status(s["id"])
    assert (status["image_detail"], status["image_detail_in_effect"]) == ("high", "standard")
    r = api.client.patch(f"/api/v1/streams/{s['id']}", json={"detail": "standard"})
    assert r.status_code == 200 and r.json()["detail"] == "standard"


def test_high_is_in_effect_where_a_server_is_set_up(hd_api: tuple[Api, TruthBackend]) -> None:
    api, _ = hd_api
    s = new_stream(api, "a", detail="high")
    assert (s["detail"], s["detail_in_effect"]) == ("high", "high")
    assert api.status(s["id"])["image_detail_in_effect"] == "high"
    other = new_stream(api, "b")
    assert (other["detail"], other["detail_in_effect"]) == ("standard", "standard")


def test_the_setting_is_stored_with_the_stream(hd_api: tuple[Api, TruthBackend]) -> None:
    api, _ = hd_api
    s = new_stream(api, "a")
    api.client.patch(f"/api/v1/streams/{s['id']}", json={"detail": "high"})
    stored = api.read(lambda u: u.streams.get(s["id"]))
    assert stored is not None and stored.detail == "high"
    api.client.patch(f"/api/v1/streams/{s['id']}", json={"name": "renamed"})  # other edits keep it
    assert api.client.get(f"/api/v1/streams/{s['id']}").json()["detail"] == "high"


@pytest.mark.parametrize("value", ["ultra", "", "HIGH", 1, True])
def test_a_bad_detail_is_refused(api: Api, value: Any) -> None:
    assert_problem(
        api.client.post("/api/v1/streams", json={"name": "a", "kind": "push", "detail": value}),
        422,
        "request.invalid",
    )
    s = new_stream(api, "b")
    assert_problem(
        api.client.patch(f"/api/v1/streams/{s['id']}", json={"detail": value}), 422, "request.invalid"
    )


def test_detail_cannot_be_set_to_null(api: Api) -> None:
    s = new_stream(api, "a", detail="high")
    assert_problem(
        api.client.patch(f"/api/v1/streams/{s['id']}", json={"detail": None}), 422, "request.invalid"
    )
    assert api.client.get(f"/api/v1/streams/{s['id']}").json()["detail"] == "high"


# --- a running stream ------------------------------------------------------------------------------


def test_changing_detail_on_a_running_stream_applies_within_a_few_beats_without_a_restart(
    hd_api: tuple[Api, TruthBackend], clip: Path
) -> None:
    api, high = hd_api
    api.backend.delay_s = 0.12  # the run lasts long enough to change the setting in the middle
    high.delay_s = 0.05
    sid = api.file_stream(clip)["id"]
    api.seed_asks(sid, (RED_Q,))
    assert api.client.post(f"/api/v1/streams/{sid}/start", json={"mode": "batch"}).status_code == 200
    deadline = time.monotonic() + 20
    while api.status(sid)["stats"].get("beats", 0) < 2:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    before = api.status(sid)
    assert (before["image_detail"], before["image_detail_in_effect"]) == ("standard", "standard")
    assert high.calls == 0
    r = api.client.patch(f"/api/v1/streams/{sid}", json={"detail": "high"})
    assert r.status_code == 200 and (r.json()["detail"], r.json()["detail_in_effect"]) == ("high", "high")
    while high.calls < 2:  # within a few beats
        assert time.monotonic() < deadline
        time.sleep(0.02)
    during = api.status(sid)
    assert during["run_id"] == before["run_id"]  # the same run: nothing restarted
    assert (during["image_detail"], during["image_detail_in_effect"]) == ("high", "high")
    assert during["stats"]["beats"] >= before["stats"]["beats"]  # nothing reset
    final = api.wait_done(sid)
    assert (final["state"], final["reason"]) == ("stopped", "end of media")
    assert final["run_id"] == before["run_id"] and final["stats"]["restarts"] == 0
    assert final["stats"]["high_detail_requests"] == high.calls  # the run's own record of where it went


def test_a_high_stream_without_a_server_runs_on_the_standard_one_with_a_note(api: Api, clip: Path) -> None:
    sid = api.file_stream(clip)["id"]
    api.client.patch(f"/api/v1/streams/{sid}", json={"detail": "high"})
    api.seed_asks(sid, (RED_Q,))
    assert api.client.post(f"/api/v1/streams/{sid}/start", json={"mode": "batch"}).status_code == 200
    final = api.wait_done(sid)
    assert final["state"] == "stopped" and final["stats"]["beats"] > 0
    assert api.backend.calls > 0
    assert (final["image_detail"], final["image_detail_in_effect"]) == ("high", "standard")


# --- system status and capacity ---------------------------------------------------------------------


def test_without_a_server_the_status_says_not_configured_and_nothing_else_changes(api: Api) -> None:
    body = api.client.get("/api/v1/system/status").json()
    assert body["high_detail"] == {
        "configured": False,
        "state": "unknown",
        "reachable": None,
        "sleeping": False,
        "model": None,
        "image_tokens": None,
        "detail": None,
    }
    assert [e["name"] for e in body["endpoints"]] == ["fast", "deep", "perception", "embed"]
    assert api.client.get("/readyz").status_code == 200


def _app_with_hd(
    tmp_path: Path, hd_transport: httpx.MockTransport | None
) -> tuple[TestClient, EndpointRegistry]:
    settings = settings_for(tmp_path, fast_hd_url="http://127.0.0.1:9")
    transports = {"fast": llama_transport("decision-4b", slots=1)}
    if hd_transport is not None:
        transports["fast_hd"] = hd_transport
    registry = EndpointRegistry.from_settings(settings, clock=FakeClock(), transports=transports)
    app = create_app(settings, store=InMemoryStore(), password_hasher=FAST_HASHER, registry=registry)
    return TestClient(app), registry


def test_a_down_high_detail_server_shows_in_its_own_block_and_not_in_the_pill_or_readyz(
    tmp_path: Path,
) -> None:
    client, registry = _app_with_hd(tmp_path, None)  # nothing listens on port 9
    with client:
        Env(client, client.app.state.store, FakeClock(), tmp_path).do_setup()  # type: ignore[attr-defined]
        portal = client.portal
        assert portal is not None
        portal.call(registry.probe_all)
        body = client.get("/api/v1/system/status").json()
        assert client.get("/readyz").status_code == 200
    assert body["high_detail"]["configured"] is True
    assert (body["high_detail"]["state"], body["high_detail"]["reachable"]) == ("down", False)
    rows = {e["name"]: e for e in body["endpoints"]}
    assert "fast_hd" not in rows
    assert rows["fast"]["state"] == "ready"  # the pill reads these rows: no problem from fast_hd


def test_an_asleep_high_detail_server_is_ready_and_not_a_problem(tmp_path: Path) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/props":
            return httpx.Response(
                200,
                json={"total_slots": 1, "is_sleeping": True, "default_generation_settings": {"n_ctx": 8192}},
            )
        return httpx.Response(200, json={"data": [{"id": "decision-4b-hd"}]})

    client, registry = _app_with_hd(tmp_path, httpx.MockTransport(handle))
    with client:
        Env(client, client.app.state.store, FakeClock(), tmp_path).do_setup()  # type: ignore[attr-defined]
        portal = client.portal
        assert portal is not None
        portal.call(registry.probe_all)
        body = client.get("/api/v1/system/status").json()
    hd = body["high_detail"]
    assert (hd["configured"], hd["state"], hd["reachable"], hd["sleeping"], hd["model"]) == (
        True,
        "ready",
        True,
        True,
        "decision-4b-hd",
    )
    assert "fast_hd" not in {e["name"] for e in body["endpoints"]}


def test_capacity_lists_the_high_detail_server_with_its_own_demand(hd_api: tuple[Api, TruthBackend]) -> None:
    api, _ = hd_api
    cap = api.client.get("/api/v1/system/status").json()["capacity"]
    names = [e["name"] for e in cap["endpoints"]]
    assert names == ["fast", "fast_hd"]
    by_name = {e["name"]: e for e in cap["endpoints"]}
    assert by_name["fast_hd"]["capacity_hz"] is None and by_name["fast_hd"]["demand_hz"] == 0.0


def test_capacity_lists_nothing_extra_without_a_server(api: Api) -> None:
    cap = api.client.get("/api/v1/system/status").json()["capacity"]
    assert [e["name"] for e in cap["endpoints"]] == ["fast"]


def test_the_new_fields_are_optional_in_the_schema_and_always_sent(api: Api) -> None:
    """Generated clients keep compiling for objects built without them (the frontend's fixtures
    and forms); the server still always sends them."""
    schemas = api.client.get("/openapi.json").json()["components"]["schemas"]
    for model, fields in (
        ("StreamCreateIn", {"detail"}),
        ("StreamOut", {"detail", "detail_in_effect"}),
        ("StreamStatusOut", {"image_detail", "image_detail_in_effect"}),
        ("WsStatus", {"image_detail", "image_detail_in_effect"}),
        ("SystemStatusOut", {"high_detail"}),
    ):
        assert not fields & set(schemas[model].get("required", [])), model
        assert fields <= set(schemas[model]["properties"]), model
    s = new_stream(api, "a")
    assert {"detail", "detail_in_effect"} <= set(s)
    assert {"image_detail", "image_detail_in_effect"} <= set(api.status(s["id"]))
