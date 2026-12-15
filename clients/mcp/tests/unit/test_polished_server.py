"""The MCP tools against a server with the API polish (/answers, paged /streams, /frame, archived asks,
the memory cursor, `healthy`, token scope), and the same calls against an older one."""

import json
from typing import Any

import pytest

from openspan03_mcp import cli, shape
from openspan03_mcp.config import Config, Secret
from tests.unit.conftest import rig_for
from tests.unit.fake_api import (
    ASK_CHOICE,
    ASK_COUNT,
    ASK_YN,
    STREAM,
    TOKEN,
    FakeApi,
    jpeg,
)


def paths(fake: FakeApi) -> list[str]:
    return [f"{m} {p}" for m, p, _ in fake.calls]


def new_fake() -> FakeApi:
    fake = FakeApi()
    fake.polish = True
    return fake


async def test_get_answers_is_two_calls_and_the_same_shape_as_on_an_older_server() -> None:
    old = FakeApi()
    fresh = new_fake()
    async with rig_for(old) as r_old:
        before = await r_old.ok("get_answers", stream_id=STREAM)
    async with rig_for(fresh) as r:
        after = await r.ok("get_answers", stream_id=STREAM)
    calls = [c for c in paths(fresh) if c != "GET /system/status"]
    assert calls == [f"GET /streams/{STREAM}/status", f"GET /streams/{STREAM}/answers"]
    assert [a["ask_id"] for a in after["answers"]] == [a["ask_id"] for a in before["answers"]]
    for a_old, a_new in zip(before["answers"], after["answers"], strict=True):
        assert a_new["value"] == a_old["value"], a_new["question"]
        assert a_new["status"] == a_old["status"] == "current"
        assert a_new["current"] is True
        assert set(a_old) - {"since", "last_change_at"} <= set(a_new)
        assert a_new["stale_after_s"] == a_old["stale_after_s"]
    by = {a["ask_id"]: a for a in after["answers"]}
    assert by[ASK_YN]["value"] == "yes" and by[ASK_COUNT]["value"] == 3 and by[ASK_CHOICE]["value"] == "day"
    assert by[ASK_YN]["since"] is not None


async def test_stale_and_not_running_answers_come_through() -> None:
    fake = new_fake()
    fake.set_rows(age_s=20.0)
    async with rig_for(fake) as r:
        out = await r.ok("get_answers", stream_id=STREAM)
        assert {a["status"] for a in out["answers"]} == {"stale"} and not any(
            a["current"] for a in out["answers"]
        )
        assert "STALE" in out["answers"][0]["note"]
        fake.status["state"] = "stopped"
        out = await r.ok("get_answers", stream_id=STREAM, ask_id=ASK_YN)
        assert [a["status"] for a in out["answers"]] == ["run_not_active"]
        assert "resource.not_found" in await r.fail("get_answers", stream_id=STREAM, ask_id="nope")


async def test_list_streams_is_one_paged_call_with_the_asks_embedded() -> None:
    fake = new_fake()
    fake.streams += [
        {
            "id": f"{i:032x}",
            "name": f"S{i}",
            "kind": "file",
            "has_uri": False,
            "created_at": "2026-12-09T12:00:00Z",
            "upload": None,
        }
        for i in range(3)
    ]
    async with rig_for(fake) as r:
        page = await r.ok("list_streams", limit=2)
        assert page["returned"] == 2 and page["next_cursor"]
        rest = await r.ok("list_streams", limit=2, cursor=page["next_cursor"])
        assert rest["returned"] == 2 and rest["next_cursor"] is None
        names = [s["name"] for s in page["streams"] + rest["streams"]]
        assert sorted(names) == sorted(s["name"] for s in fake.streams)
        files = await r.ok("list_streams", source_kind="file")
        assert {s["source_kind"] for s in files["streams"]} == {"file"}
        gate = next(s for s in (await r.ok("list_streams"))["streams"] if s["stream_id"] == STREAM)
        assert [a["value"] for a in gate["asks"]] == ["yes", 3, "day"]
    listing = [p for p in paths(fake) if p.startswith("GET /streams") and "/status" not in p]
    assert all(p == "GET /streams" for p in listing), listing  # never one call per stream
    assert not any(p.startswith("GET /streams/") for p in paths(fake))
    sent = [q for m, p, q in fake.calls if (m, p) == ("GET", "/streams")]
    assert sent[0]["include"] == "status,asks" and sent[0]["limit"] == "2"


async def test_the_current_frame_is_one_call_and_falls_back_when_there_is_none() -> None:
    fake = new_fake()
    fake.frame_now = jpeg(1280, 720)
    async with rig_for(fake) as r:
        result = await r.call("get_frame", stream_id=STREAM, max_px=320)
        assert not result.isError
        text = "".join(getattr(c, "text", "") for c in result.content)
        assert "live frame the model analysed" in text and '"age_s": 0.4' in text
        assert any(p == f"GET /streams/{STREAM}/frame" for p in paths(fake))
        assert not any("/ws/" in p or "/runs/" in p for p in paths(fake))
        sent = next(q for m, p, q in fake.calls if p.endswith("/frame"))
        assert sent["max_px"] == "320"
        fake.frame_now = None  # not analysed a frame yet: the kept frame of the run is used
        result = await r.call("get_frame", stream_id=STREAM)
        assert not result.isError
        assert "kept frame" in "".join(getattr(c, "text", "") for c in result.content)


async def test_remove_ask_archives_on_a_new_server_and_disables_on_an_old_one() -> None:
    fake = new_fake()
    async with rig_for(fake) as r:
        await r.ok("remove_ask", stream_id=STREAM, ask_id=ASK_COUNT)
        patch = next(c for c in fake.calls if c[0] == "PATCH")
        assert patch[1].endswith(ASK_COUNT)
        assert next(a for a in fake.asks if a["id"] == ASK_COUNT)["archived"] is True
        shown = await r.ok("list_asks", stream_id=STREAM)
        assert ASK_COUNT not in [a["ask_id"] for a in shown["asks"]]
        answers = await r.ok("get_answers", stream_id=STREAM)
        assert ASK_COUNT not in [a["ask_id"] for a in answers["answers"]]
        with_removed = await r.ok("list_asks", stream_id=STREAM, include_removed=True)
        assert ASK_COUNT in [a["ask_id"] for a in with_removed["asks"]]
    old = FakeApi()
    async with rig_for(old) as r:
        await r.ok("remove_ask", stream_id=STREAM, ask_id=ASK_COUNT)
        assert "archived" not in next(a for a in old.asks if a["id"] == ASK_COUNT)


async def test_asks_changed_is_matched_by_code_and_by_text() -> None:
    base = {"state": "stopped", "run_id": "r"}
    assert not shape.run_ended({**base, "reason_code": "asks_changed", "reason": "anything"})
    assert not shape.run_ended({**base, "reason": "restarting with the changed asks"})
    assert shape.run_ended({**base, "reason_code": "stopped_by_user", "reason": "stopped"})


async def test_healthy_and_limited_by_reach_the_stream_block() -> None:
    fake = new_fake()
    fake.status.update(state="degraded", reason_code="reduced", healthy=True, limited_by="source")
    async with rig_for(fake) as r:
        out = await r.ok("get_answers", stream_id=STREAM)
        assert out["stream"]["healthy"] is True and out["stream"]["limited_by"] == "source"
        system = await r.ok("system_status")
        assert system["capacity"]["overloaded"] is False  # the server says so, not demand against capacity
        assert system["streams"][0]["limited_by"] == "source"
    old = FakeApi()
    async with rig_for(old) as r:
        out = await r.ok("get_answers", stream_id=STREAM)
        assert "healthy" not in out["stream"]
        assert (await r.ok("system_status"))["capacity"]["overloaded"] is True  # the old reading of it


async def test_memory_search_pages_past_fifty_with_the_servers_cursor() -> None:
    fake = new_fake()
    fake.memory = [
        {
            "note": {
                "id": f"n{i}",
                "stream_id": STREAM,
                "level": 0,
                "wall_start": "2026-12-09T11:00:00Z",
                "wall_end": "2026-12-09T11:01:00Z",
                "text": f"note {i}",
                "entities": [],
                "keyframe_url": None,
            },
            "score": 1.0 - i / 100,
            "evidence": False,
        }
        for i in range(5)
    ]
    async with rig_for(fake) as r:
        seen: list[str] = []
        cursor: str | None = None
        for _ in range(5):
            page = await r.ok("search_memory", query="x", limit=10, cursor=cursor)
            seen += [h["note_id"] for h in page["hits"]]
            cursor = page["next_cursor"]
            if cursor is None:
                break
        assert seen == [f"n{i}" for i in range(5)]


async def test_add_stream_and_set_detail() -> None:
    fake = new_fake()
    async with rig_for(fake) as r:
        out = await r.ok("add_stream", url="rtsp://cam.example/x", detail="high")
        assert fake.created_streams[0]["detail"] == "high"
        assert out["image_detail"] == "high" and "no High detail model" in out["detail_note"]
        done = await r.ok("set_detail", stream_id=STREAM, detail="high")
        assert done["image_detail"] == "high" and done["image_detail_in_effect"] == "standard"
        assert "no High detail model" in done["note"]
        back = await r.ok("set_detail", stream_id=STREAM, detail="standard")
        assert "Applies" in back["note"]
        assert (await r.call("set_detail", stream_id=STREAM, detail="ultra")).isError


async def test_a_failed_probe_is_not_remembered() -> None:
    fake = new_fake()
    async with rig_for(fake) as r:
        fake.auth_ok = False
        assert (await r.call("get_answers", stream_id=STREAM)).isError
        fake.auth_ok = True
        out = await r.ok("get_answers", stream_id=STREAM)
        assert any(p.endswith("/answers") for p in paths(fake))
        assert out["answers"]


async def test_the_server_is_probed_once() -> None:
    fake = new_fake()
    async with rig_for(fake) as r:
        for _ in range(3):
            await r.ok("get_answers", stream_id=STREAM)
    assert paths(fake).count("GET /system/status") == 1


def _patch_transport(fake: FakeApi, monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    real = httpx.AsyncClient

    def patched(*args: object, **kwargs: object) -> httpx.AsyncClient:
        kwargs["transport"] = fake.transport()
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr("openspan03_mcp.client.httpx.AsyncClient", patched)


async def test_check_reports_the_scope_of_the_token(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = new_fake()
    fake.scope = "read"
    _patch_transport(fake, monkeypatch)
    assert await cli.check(Config(base_url="http://api.test", token=Secret(TOKEN))) == 0
    out: dict[str, Any] = json.loads(capsys.readouterr().out)
    assert out["token_scope"] == "read" and out["read_only"] is True and out["api"] == "paged"
    assert "not offered" in out["note"]
    fake.scope = "write"
    assert await cli.check(Config(base_url="http://api.test", token=Secret(TOKEN))) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["token_scope"] == "write" and out["read_only"] is False and "note" not in out


async def test_a_read_scoped_token_makes_the_server_read_only(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = new_fake()
    _patch_transport(fake, monkeypatch)
    config = Config(base_url="http://api.test", token=Secret(TOKEN))
    assert await cli.token_is_read_scoped(config) is False
    fake.scope = "read"
    assert await cli.token_is_read_scoped(config) is True
    fake.auth_ok = False  # an unreachable or refusing server says nothing: leave the choice to the flag
    assert await cli.token_is_read_scoped(config) is False
    old = FakeApi()  # no scope reported (older server)
    _patch_transport(old, monkeypatch)
    assert await cli.token_is_read_scoped(config) is False


async def test_add_stream_takes_a_picture_size_and_says_what_is_in_effect() -> None:
    fake = new_fake()
    async with rig_for(fake) as r:
        out = await r.ok("add_stream", url="rtsp://cam.example/x", picture_size=896)
        assert fake.created_streams[0]["frame_max_side"] == 896
        assert (out["picture_size"], out["picture_size_in_effect"]) == (896, 896)
        plain = await r.ok("add_stream", url="rtsp://cam.example/y")
        assert (
            "frame_max_side" not in fake.created_streams[1]
            or fake.created_streams[1]["frame_max_side"] is None
        )
        assert "picture_size" not in plain and plain["picture_size_in_effect"] == 448
        assert (await r.call("add_stream", url="rtsp://cam.example/z", picture_size=100)).isError  # below 224


async def test_set_picture_size_applies_from_the_next_start_and_reports_a_cap() -> None:
    fake = new_fake()
    fake.frame_cap = 896
    async with rig_for(fake) as r:
        done = await r.ok("set_picture_size", stream_id=STREAM, picture_size=1920)
        assert (done["picture_size"], done["picture_size_in_effect"]) == (1920, 896)
        assert "caps" in done["picture_size_notes"][0]
        assert (
            "stop_watching" in done["note"]
        )  # the fake's run is active: it keeps its size until it starts again
        fake.status["state"] = "stopped"
        back = await r.ok("set_picture_size", stream_id=STREAM, picture_size="default")
        assert back["picture_size"] is None and back["picture_size_in_effect"] == 448
        assert "next starts" in back["note"]
        problem = await r.fail("set_picture_size", stream_id=STREAM, picture_size=500)
        assert "stream.frame_size_invalid" in problem


async def test_list_streams_shows_the_picture_size() -> None:
    fake = new_fake()
    async with rig_for(fake) as r:
        await r.ok("set_picture_size", stream_id=STREAM, picture_size=672)
        gate = next(s for s in (await r.ok("list_streams"))["streams"] if s["stream_id"] == STREAM)
        assert (gate["picture_size"], gate["picture_size_in_effect"]) == (672, 672)
