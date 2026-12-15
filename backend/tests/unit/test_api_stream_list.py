"""GET /streams: the old full list, keyset paging, filters and `include=status,asks`."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tests.unit.api_support import (  # noqa: F401  # fixtures
    BOXES_Q,
    RED_Q,
    Api,
    api_fixture,
    assert_problem,
    clip_fixture,
    make_store_fixture,
)


def _cams(api: Api, n: int) -> list[str]:
    ids = []
    for i in range(n):
        r = api.client.post(
            "/api/v1/streams",
            json={"name": f"cam {i:02d}", "kind": "rtsp", "uri": f"rtsp://cam{i}.example/x"},
        )
        assert r.status_code == 201, r.text
        ids.append(r.json()["id"])
    return ids[::-1]  # newest first, the order of the list


def test_without_paging_the_list_is_the_whole_array_as_before(api: Api) -> None:
    ids = _cams(api, 5)
    r = api.client.get("/api/v1/streams")
    assert [s["id"] for s in r.json()] == ids
    assert "x-next-cursor" not in r.headers
    assert all(s["status"] is None and s["asks"] is None for s in r.json())  # nothing embedded unless asked


def test_keyset_paging_walks_every_stream_once(api: Api) -> None:
    ids = _cams(api, 7)
    seen, cursor = [], None
    for _ in range(10):
        r = api.client.get("/api/v1/streams", params={"limit": 3, **({"cursor": cursor} if cursor else {})})
        assert isinstance(r.json(), list)  # the body stays an array
        assert len(r.json()) <= 3
        seen += [s["id"] for s in r.json()]
        cursor = r.headers.get("x-next-cursor")
        if cursor is None:
            break
    assert seen == ids
    exact = api.client.get("/api/v1/streams", params={"limit": 7})
    assert "x-next-cursor" not in exact.headers  # a page that ends the list has no next cursor
    assert_problem(
        api.client.get("/api/v1/streams", params={"cursor": "not-a-cursor"}), 422, "request.invalid"
    )
    assert api.client.get("/api/v1/streams", params={"limit": 0}).status_code == 422
    assert api.client.get("/api/v1/streams", params={"limit": 201}).status_code == 422


def test_paging_is_stable_while_streams_are_added(api: Api) -> None:
    ids = _cams(api, 4)
    first = api.client.get("/api/v1/streams", params={"limit": 2})
    api.client.post("/api/v1/streams", json={"name": "late", "kind": "rtsp", "uri": "rtsp://late.example/x"})
    rest = api.client.get("/api/v1/streams", params={"limit": 5, "cursor": first.headers["x-next-cursor"]})
    assert [s["id"] for s in first.json()] + [
        s["id"] for s in rest.json()
    ] == ids  # the new one is not in this walk


def test_kind_and_state_filters(api: Api, clip: Path) -> None:
    cam_ids = _cams(api, 2)
    file_stream = api.file_stream(clip)["id"]

    def kinds(q: dict[str, Any]) -> list[str]:
        return sorted(s["kind"] for s in api.client.get("/api/v1/streams", params=q).json())

    assert kinds({"kind": "file"}) == ["file"]
    assert kinds({"kind": ["file", "rtsp"]}) == ["file", "rtsp", "rtsp"]
    idle = {s["id"] for s in api.client.get("/api/v1/streams", params={"state": "idle"}).json()}
    assert idle == {*cam_ids, file_stream}  # nothing has run
    assert api.client.get("/api/v1/streams", params={"state": "running"}).json() == []
    api.add_ask(file_stream, RED_Q)
    api.wait_done(file_stream)
    assert [
        s["id"] for s in api.client.get("/api/v1/streams", params={"state": "stopped,failed"}).json()
    ] == [file_stream]
    assert {s["id"] for s in api.client.get("/api/v1/streams", params={"state": ["idle"]}).json()} == set(
        cam_ids
    )
    assert_problem(api.client.get("/api/v1/streams", params={"state": "sleeping"}), 422, "request.invalid")
    assert api.client.get("/api/v1/streams", params={"kind": "teapot"}).status_code == 422
    # a filter and a page together: the page is filled from the matching streams only
    page = api.client.get("/api/v1/streams", params={"state": "idle", "limit": 1})
    assert len(page.json()) == 1
    assert "x-next-cursor" in page.headers


def test_include_status_and_asks_in_one_call(api: Api, clip: Path) -> None:
    stream_id, run_id, (red, boxes) = api.run_clip(clip)
    never = _cams(api, 1)[0]
    api.add_ask(never, RED_Q)
    items: list[dict[str, Any]] = api.client.get("/api/v1/streams", params={"include": "status,asks"}).json()
    by = {s["id"]: s for s in items}
    ran = by[stream_id]
    assert (ran["status"]["state"], ran["status"]["run_id"], ran["status"]["healthy"]) == (
        "stopped",
        run_id,
        False,
    )
    assert ran["status"]["server_time"] is not None
    assert [a["ask_id"] for a in ran["asks"]] == [red, boxes]
    assert {a["status"] for a in ran["asks"]} == {"run_not_active"}
    assert ran["asks"][0]["value"] == "yes"
    waiting = by[never]
    assert waiting["status"]["state"] == "idle"
    assert [(a["status"], a["value"]) for a in waiting["asks"]] == [("run_not_active", None)]
    only = api.client.get("/api/v1/streams", params=[("include", "status")]).json()
    assert all(s["status"] is not None and s["asks"] is None for s in only)
    assert_problem(
        api.client.get("/api/v1/streams", params={"include": "everything"}), 422, "request.invalid"
    )


def test_archived_asks_are_not_embedded(api: Api, clip: Path) -> None:
    stream_id, _, (red, boxes) = api.run_clip(clip)
    api.client.patch(f"/api/v1/streams/{stream_id}/asks/{boxes}", json={"archived": True})
    (item,) = [
        s
        for s in api.client.get("/api/v1/streams", params={"include": "asks"}).json()
        if s["id"] == stream_id
    ]
    assert [a["ask_id"] for a in item["asks"]] == [red]
