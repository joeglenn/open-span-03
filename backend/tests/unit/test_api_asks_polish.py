"""Asks: an alert rule at creation, archived (soft remove) versus DELETE (hard)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.api.routers import asks as asks_module
from tests.unit.api_support import (  # noqa: F401  # fixtures
    BOXES_Q,
    RED_Q,
    Api,
    api_fixture,
    assert_problem,
    clip_fixture,
    make_store_fixture,
)


def _camera(api: Api, name: str = "cam") -> str:
    r = api.client.post("/api/v1/streams", json={"name": name, "kind": "rtsp", "uri": "rtsp://cam.example/x"})
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def test_an_alert_rule_comes_with_the_ask(api: Api) -> None:
    sid = _camera(api)
    rule = {"on": "yes", "min_duration_s": 3, "cooldown_s": 120}
    r = api.client.post(f"/api/v1/streams/{sid}/asks", json={"question": RED_Q, "alert": rule})
    assert r.status_code == 201, r.text
    assert r.json()["spec"]["alert"] == rule
    got = api.client.get(f"/api/v1/streams/{sid}/asks/{r.json()['id']}").json()
    assert got["spec"]["alert"] == rule  # stored, not only echoed


def test_an_alert_rule_must_name_an_option_key(api: Api) -> None:
    sid = _camera(api)
    r = api.client.post(f"/api/v1/streams/{sid}/asks", json={"question": RED_Q, "alert": {"on": "banana"}})
    assert_problem(r, 422, "request.invalid")


def test_the_alert_field_wins_over_the_spec_alert_and_the_old_way_still_works(api: Api) -> None:
    sid = _camera(api)
    spec: dict[str, Any] = api.client.post("/api/v1/asks/compile", json={"question": RED_Q}).json()["spec"]
    old = api.client.post(
        f"/api/v1/streams/{sid}/asks", json={"question": RED_Q, "spec": {**spec, "alert": {"on": "yes"}}}
    )
    assert old.json()["spec"]["alert"]["on"] == "yes"
    both = api.client.post(
        f"/api/v1/streams/{sid}/asks",
        json={
            "question": RED_Q,
            "spec": {**spec, "alert": {"on": "yes"}},
            "alert": {"on": "no", "cooldown_s": 5},
        },
    )
    assert both.json()["spec"]["alert"] == {"on": "no", "min_duration_s": 0.0, "cooldown_s": 5.0}


def test_update_sets_and_removes_the_alert_rule(api: Api) -> None:
    sid = _camera(api)
    ask = api.add_ask(sid, RED_Q)
    assert ask["spec"]["alert"] is None
    url = f"/api/v1/streams/{sid}/asks/{ask['id']}"
    r = api.client.patch(url, json={"alert": {"on": "yes"}})
    assert r.status_code == 200
    assert r.json()["spec"]["alert"]["on"] == "yes"
    r = api.client.patch(url, json={"question": RED_Q + " "})  # no alert key: the rule stays
    assert r.json()["spec"]["alert"]["on"] == "yes"
    r = api.client.patch(url, json={"alert": None})
    assert r.json()["spec"]["alert"] is None
    assert_problem(api.client.patch(url, json={"alert": {"on": "nope"}}), 422, "request.invalid")


def test_archive_hides_the_ask_keeps_it_off_and_can_be_undone(api: Api) -> None:
    sid = _camera(api)
    keep, gone = (
        api.add_ask(sid, RED_Q),
        api.add_ask(sid, "How many white boxes are in the strip at the bottom?"),
    )
    url = f"/api/v1/streams/{sid}/asks/{gone['id']}"
    r = api.client.patch(url, json={"archived": True})
    assert r.status_code == 200, r.text
    assert (r.json()["archived"], r.json()["enabled"]) == (True, False)
    assert r.json()["archived_at"] is not None

    def ids(q: str) -> list[str]:
        return [a["id"] for a in api.client.get(f"/api/v1/streams/{sid}/asks{q}").json()]

    assert ids("") == [keep["id"]]
    assert ids("?include_archived=true") == [keep["id"], gone["id"]]
    assert api.client.get(url).json()["archived"] is True  # still readable by id
    assert_problem(api.client.patch(url, json={"enabled": True}), 422, "request.invalid")
    back = api.client.patch(url, json={"archived": False}).json()
    assert (back["archived"], back["archived_at"], back["enabled"]) == (False, None, False)
    assert ids("") == [keep["id"], gone["id"]]
    assert api.client.patch(url, json={"enabled": True}).json()["enabled"] is True


def test_archiving_twice_keeps_the_first_time_and_delete_is_hard(api: Api) -> None:
    sid = _camera(api)
    ask = api.add_ask(sid, RED_Q)
    url = f"/api/v1/streams/{sid}/asks/{ask['id']}"
    first = api.client.patch(url, json={"archived": True}).json()["archived_at"]
    assert api.client.patch(url, json={"archived": True}).json()["archived_at"] == first
    assert api.client.delete(url).status_code == 204
    assert_problem(api.client.get(url), 404, "resource.not_found")


def test_archive_keeps_the_readings_and_delete_erases_them(api: Api, clip: Path) -> None:
    stream_id, run_id, (red, boxes) = api.run_clip(clip)

    def rows(ask_id: str) -> int:
        async def count(uow: Any) -> int:
            return len([d for d in await uow.decisions.in_range(run_id) if d.ask_id == ask_id])

        return api.read(count)

    assert rows(red) > 0
    assert rows(boxes) > 0
    base = f"/api/v1/streams/{stream_id}/asks"
    assert api.client.patch(f"{base}/{red}", json={"archived": True}).status_code == 200
    assert api.client.delete(f"{base}/{boxes}").status_code == 204
    assert rows(red) > 0  # archived: history kept
    if not isinstance(api.store, InMemoryStore):  # the in-memory store has no foreign-key cascade
        assert rows(boxes) == 0  # deleted: erased (the same test runs on PostgreSQL)


async def test_at_most_two_sample_frames_are_decoded_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """POST /asks/compile with a stream_id decodes a file's first frame; each one is an ffmpeg."""
    running, peak = 0, 0

    class Source:
        def __init__(self, *_: object, **__: object) -> None: ...

        async def frames(self) -> AsyncIterator[Any]:
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(0.05)
            running -= 1
            yield type("F", (), {"jpeg": b"jpeg"})()

        async def close(self) -> None: ...

    monkeypatch.setattr(asks_module, "FfmpegFileSource", Source)
    # A fresh cap: a semaphore that once had to wait stays bound to that test's event loop.
    monkeypatch.setattr(asks_module, "_SAMPLES", asyncio.Semaphore(2))
    got = await asyncio.gather(*(asks_module._first_frame(Path("x.mp4")) for _ in range(5)))
    assert got == [b"jpeg"] * 5
    assert peak == 2
