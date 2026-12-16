"""The agent's flow through a real MCP client session, shared by the stdio and the HTTP test."""

import asyncio
import base64
import io
import json
import time
import uuid
from pathlib import Path
from typing import Any

from mcp import ClientSession
from PIL import Image


class Agent:
    """A thin wrapper over a ClientSession that parses results and keeps a record of every output."""

    def __init__(self, session: ClientSession, token: str, out_dir: Path | None = None) -> None:
        self.session = session
        self.token = token
        self.out_dir = out_dir
        self.record: dict[str, Any] = {}

    async def call(self, tool: str, /, **args: Any) -> dict[str, Any]:
        result = await self.session.call_tool(tool, {k: v for k, v in args.items() if v is not None})
        text = "".join(getattr(c, "text", "") for c in result.content)
        assert self.token not in text, f"{tool}: the API token leaked into the tool output"
        assert not result.isError, f"{tool} failed: {text}"
        data = dict(result.structuredContent or {})
        self.record.setdefault(tool, []).append({"arguments": args, "output": data})
        return data

    async def fail(self, tool: str, /, **args: Any) -> str:
        result = await self.session.call_tool(tool, {k: v for k, v in args.items() if v is not None})
        text = "".join(getattr(c, "text", "") for c in result.content)
        assert result.isError, f"{tool} should have failed: {text}"
        assert self.token not in text
        return text

    async def frame(self, **args: Any) -> tuple[Image.Image, dict[str, Any]]:
        result = await self.session.call_tool("get_frame", args)
        assert not result.isError, result.content
        images = [c for c in result.content if c.type == "image"]
        assert len(images) == 1 and images[0].mimeType == "image/jpeg"
        meta = json.loads(next(c.text for c in result.content if c.type == "text"))
        pic = Image.open(io.BytesIO(base64.b64decode(images[0].data)))
        pic.load()
        self.record.setdefault("get_frame", []).append(
            {"arguments": args, "output": {**meta, "image": f"<{pic.format} {pic.size[0]}x{pic.size[1]}>"}}
        )
        return pic, meta

    def save(self, name: str) -> None:
        if self.out_dir is not None:
            (self.out_dir / f"{name}.json").write_text(json.dumps(self.record, indent=1, default=str))


async def wait_until(predicate, timeout_s: float, what: str) -> Any:
    """Poll an async predicate (tests only: the tools themselves never poll)."""
    deadline = time.monotonic() + timeout_s
    last: Any = None
    while time.monotonic() < deadline:
        last = await predicate()
        if last:
            return last
        await asyncio.sleep(1.0)
    raise AssertionError(f"timed out after {timeout_s:g} s waiting for {what}; last: {last!r}")


async def check_public_cams(agent: Agent) -> None:
    """The starter list: present on servers with the webcam routes, a plain refusal on older ones."""
    result = await agent.session.call_tool("list_public_cams", {"limit": 3})
    text = "".join(getattr(c, "text", "") for c in result.content)
    if result.isError:
        assert "feature.missing" in text, text
        return
    cams = dict(result.structuredContent or {})
    agent.record.setdefault("list_public_cams", []).append({"arguments": {"limit": 3}, "output": cams})
    assert 0 < len(cams["cams"]) <= 3 and cams["total_matching"] >= len(cams["cams"])
    first = cams["cams"][0]
    assert first["cam_id"] and first["terms_status"] in ("permits", "unclear", "restricts")
    narrowed = await agent.call("list_public_cams", text=first["cam_id"][:12], limit=50)
    assert any(c["cam_id"] == first["cam_id"] for c in narrowed["cams"])
    if cams["next_cursor"]:
        page2 = await agent.call("list_public_cams", limit=3, cursor=cams["next_cursor"])
        assert {c["cam_id"] for c in page2["cams"]}.isdisjoint({c["cam_id"] for c in cams["cams"]})


async def check_camera_templates(agent: Agent, rtsp_url: str, streams_to_delete: list[str]) -> None:
    """The four built-in camera templates, and using one on a new link: one stream, its asks, not started."""
    listed = await agent.call("list_camera_templates", limit=10)
    built_in = [t for t in listed["templates"] if t["builtin"]]
    assert [t["template_id"] for t in built_in] == ["front-door", "driveway", "yard", "shop-office"]
    door = built_in[0]
    assert 3 <= len(door["asks"]) <= 5 and door["asks"][0]["number"] == 1 and door["untrusted_name"]
    name = f"mcp-template-{uuid.uuid4().hex[:6]}"
    used = await agent.call(
        "use_camera_template",
        template_id="front-door",
        url=rtsp_url,
        name=name,
        question_numbers=[1, 2],
    )
    streams_to_delete.append(used["stream_id"])
    assert used["created_stream"] is True and used["watching"] is False and used["name"] == name
    assert [a["untrusted_question"] for a in used["asks_added"]] == [
        a["untrusted_question"] for a in door["asks"][:2]
    ]
    assert "view-secret" not in json.dumps(used)  # the address's password is never echoed
    asks = await agent.call("list_asks", stream_id=used["stream_id"])
    assert asks["returned"] == 2
    again = await agent.call("use_camera_template", template_id="front-door", stream_id=used["stream_id"])
    assert len(again["skipped_already_asked"]) == 2 and len(again["asks_added"]) == len(door["asks"]) - 2


async def drive(agent: Agent, rtsp_url: str, streams_to_delete: list[str]) -> None:
    """list -> add_stream -> ask yes/no and count -> get_answers -> wait_for -> events -> frame -> memory -> remove."""
    tools = {t.name for t in (await agent.session.list_tools()).tools}
    assert {"add_stream", "ask", "get_answers", "wait_for", "get_frame"} <= tools

    listed = await agent.call("list_streams", limit=5)
    assert isinstance(listed["streams"], list) and "next_cursor" in listed

    name = f"mcp-flow-{uuid.uuid4().hex[:6]}"
    added = await agent.call("add_stream", url=rtsp_url, name=name)
    sid = added["stream_id"]
    streams_to_delete.append(sid)
    assert added["name"] == name and added["source_kind"] == "rtsp" and added["watching"] is False
    if added["checked"]:  # a server with the link check (docs/webcams.md)
        assert added["link_kind"] == "direct"
    assert "view-secret" not in json.dumps(added)  # the address's password is never echoed

    yes_no = await agent.call("ask", stream_id=sid, question="Is there a person in the frame?")
    count = await agent.call("ask", stream_id=sid, question="How many people are visible?")
    assert (yes_no["kind"], yes_no["options"][:2]) == ("yes_no", ["yes", "no"])
    assert count["kind"] == "count" and count["options"][0] == "0" and count["options"][-1] == "11_plus"
    dry = await agent.call("ask", stream_id=sid, question="Is a car parked?", dry_run=True)
    assert dry["saved"] is False
    asks = await agent.call("list_asks", stream_id=sid)
    assert {a["ask_id"] for a in asks["asks"]} == {yes_no["ask_id"], count["ask_id"]}

    await check_public_cams(agent)
    await check_camera_templates(agent, rtsp_url, streams_to_delete)

    started = await agent.call("start_watching", stream_id=sid)
    assert started["stream_id"] == sid

    async def answers_arrived() -> dict[str, Any] | None:
        got = await agent.call("get_answers", stream_id=sid)
        ready = [a for a in got["answers"] if a["status"] == "current" and a["value"] is not None]
        return got if len(ready) == 2 else None

    answers = await wait_until(answers_arrived, 90, "both answers to be current")
    listed_now = await agent.call("list_streams", limit=5)
    mine = next(s for s in listed_now["streams"] if s["stream_id"] == sid)
    assert mine["watching"] is True and {a["ask_id"] for a in mine["asks"]} == {
        yes_no["ask_id"],
        count["ask_id"],
    }
    by_id = {a["ask_id"]: a for a in answers["answers"]}
    yn, cnt = by_id[yes_no["ask_id"]], by_id[count["ask_id"]]
    assert yn["value"] in ("yes", "no") and isinstance(cnt["value"], int)
    assert (
        yn["current"] is True and 0 <= yn["age_s"] <= yn["stale_after_s"] and 0.0 <= yn["confidence"] <= 1.0
    )
    assert answers["stream"]["state"] in ("running", "degraded") and answers["read_at"].endswith("Z")

    # wait_for a change of the count (the fake model's count follows the picture and moves)
    changed = await agent.call(
        "wait_for", stream_id=sid, ask_id=count["ask_id"], until="change", timeout_s=60
    )
    assert changed["result"] == "changed", changed
    assert changed["value"] != changed["previous_value"] and changed["observed_at"].endswith("Z")
    assert changed["frame"]["how"].startswith("get_frame")
    already = await agent.call(
        "wait_for",
        stream_id=sid,
        ask_id=yes_no["ask_id"],
        until=yn["value"] if yn["value"] in ("yes", "no") else "yes",
        timeout_s=5,
    )
    assert already["result"] in ("already_true", "matched", "timed_out")
    timed_out = await agent.call(
        "wait_for", stream_id=sid, ask_id=count["ask_id"], until="count_at_least", value=11, timeout_s=3
    )
    assert (
        timed_out["result"] == "timed_out"
        and timed_out["last_state"] is not None
        and "Timed out" in timed_out["summary"]
    )

    async def has_events() -> dict[str, Any] | None:
        got = await agent.call("recent_events", stream_id=sid, limit=10)
        return got if any(e["frame_id"] for e in got["events"]) else None

    events = await wait_until(has_events, 60, "an event with a frame")
    event = next(e for e in events["events"] if e["frame_id"])
    assert event["stream_id"] == sid and event["kind"] == "state_change" and event["at"].endswith("Z")
    older = await agent.call("recent_events", stream_id=sid, limit=1)
    if older["next_cursor"]:
        page2 = await agent.call("recent_events", stream_id=sid, limit=1, cursor=older["next_cursor"])
        assert page2["events"][0]["event_id"] != older["events"][0]["event_id"]

    # the event's frame, and the stream's live frame: decodable, the right size
    pic, meta = await agent.frame(frame_id=event["frame_id"], max_px=320)
    assert max(pic.size) == 320 and meta["original_width"] > 320
    assert abs(pic.size[0] / pic.size[1] - meta["original_width"] / meta["original_height"]) < 0.02
    live, live_meta = await agent.frame(stream_id=sid)
    assert live_meta["source"] in ("live frame the model analysed",) or live_meta["source"].startswith(
        "kept frame"
    )
    assert (
        max(live.size) <= 768 and live_meta["width"] == live.size[0] and live_meta["height"] == live.size[1]
    )

    memory = await agent.call(
        "search_memory", query="a person walking", stream_id=sid, within_minutes=60, limit=5
    )
    assert memory["hits"] == [] or "untrusted_text" in memory["hits"][0]

    status = await agent.call("system_status")
    assert status["fast_model_up"] is True and any(s["stream_id"] == sid for s in status["streams"])
    assert status["streams"][0]["readings_per_second"] is not None

    # remove one ask: gone from the list, its history stays
    removed = await agent.call("remove_ask", stream_id=sid, ask_id=count["ask_id"])
    assert removed["removed"] is True
    left = await agent.call("list_asks", stream_id=sid)
    assert [a["ask_id"] for a in left["asks"]] == [yes_no["ask_id"]]
    history = await agent.call("recent_events", stream_id=sid, ask_id=count["ask_id"], limit=5)
    assert history["events"], "the removed ask's events are still there"
    assert "resource.not_found" in await agent.fail("get_answers", stream_id=sid, ask_id=count["ask_id"])

    stopped = await agent.call("stop_watching", stream_id=sid)
    assert stopped["watching"] is False
    after = await agent.call("get_answers", stream_id=sid)
    assert all(a["status"] != "current" for a in after["answers"]) or after["stream"]["state"] in (
        "stopped",
        "stopping",
    )

    # an address the server's own policy refuses: the reason reaches the agent, nothing is created
    refused = await agent.fail("add_stream", url="rtsp://169.254.169.254/latest/meta-data")
    assert "request.invalid" in refused or "blocked" in refused or "refused" in refused
