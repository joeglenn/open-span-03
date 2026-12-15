"""`wait_for` and the live frame, against a scripted WebSocket server (a real socket on localhost)."""

import asyncio
import json
import time
from typing import Any

import pytest

from tests.unit.conftest import rig_for
from tests.unit.fake_api import ASK_COUNT, ASK_YN, RUN, STREAM, T0, TOKEN, FakeApi, iso, jpeg, serve_ws


def status_msg(state: str = "running", reason: str | None = None) -> str:
    return json.dumps(
        {
            "type": "status",
            "stream_id": STREAM,
            "run_id": RUN,
            "state": state,
            "reason": reason,
            "mode": "live",
        }
    )


def beat(t_ms: int, ask_id: str, state: str, answer: str, events: list[dict[str, Any]] | None = None) -> str:
    return json.dumps(
        {
            "type": "beat",
            "t_ms": t_ms,
            "effective_hz": 2.0,
            "loc": [],
            "events": events or [],
            "asks": [
                {
                    "ask_id": ask_id,
                    "answer": answer,
                    "confidence": 0.9,
                    "state": state,
                    "carried": False,
                    "probs": {},
                }
            ],
        }
    )


def scripted(*beats: str, before: float = 0.0, gap: float = 0.05, hold: float = 0.0):
    async def script(path: str, ws: Any) -> None:
        await ws.send(status_msg())
        await asyncio.sleep(before)
        for b in beats:
            await ws.send(b)
            await asyncio.sleep(gap)
        await asyncio.sleep(hold)
        await ws.close()

    return script


async def run_wait(fake: FakeApi, script: Any, *, max_wait_s: float = 300.0, **args: Any) -> dict[str, Any]:
    server, base = await serve_ws(script)
    try:
        async with rig_for(fake, ws_base_url=base, max_wait_s=max_wait_s) as r:
            return await r.ok("wait_for", stream_id=STREAM, **args)
    finally:
        server.close()


def event_for_beat() -> dict[str, Any]:
    return {"id": "e" * 32, "ask_id": ASK_YN, "kind": "state_change", "to": "on", "t_ms": 25_000}


async def test_change_returns_event_time_and_frame(fake: FakeApi) -> None:
    out = await run_wait(
        fake,
        scripted(
            beat(1000, ASK_YN, "off", "no"),
            beat(1500, ASK_YN, "off", "no"),
            beat(2000, ASK_YN, "on", "yes", [event_for_beat()]),
        ),
        ask_id=ASK_YN,
        until="change",
        timeout_s=10,
    )
    assert out["result"] == "changed" and out["value"] == "yes" and out["previous_value"] == "no"
    assert out["event"]["event_id"] == "e" * 32 and out["event"]["at"] == iso(
        T0 + __import__("datetime").timedelta(seconds=25)
    )
    assert out["frame"] == {"frame_id": "f" * 32, "how": "get_frame(frame_id=...)"}
    assert out["observed_at"].endswith("Z") and out["t_ms"] == 2000 and out["waited_s"] < 5
    assert any(p == "/events" for _, p, _ in fake.calls)


async def test_the_socket_is_opened_with_the_bearer_header(fake: FakeApi) -> None:
    seen: dict[str, Any] = {}

    async def script(path: str, ws: Any) -> None:
        seen["auth"] = ws.request.headers.get("Authorization")
        seen["path"] = path
        await ws.send(status_msg())
        await ws.send(beat(1, ASK_YN, "on", "yes"))

    out = await run_wait(fake, script, ask_id=ASK_YN, until="yes", timeout_s=5)
    assert seen["auth"] == f"Bearer {TOKEN}" and seen["path"] == f"/ws/runs/{RUN}"
    assert out["result"] == "already_true" and TOKEN not in json.dumps(out)


async def test_baseline_that_already_differs_returns_at_once(fake: FakeApi) -> None:
    out = await run_wait(
        fake,
        scripted(beat(1, ASK_YN, "on", "yes")),
        ask_id=ASK_YN,
        until="change",
        baseline="no",
        timeout_s=5,
    )
    assert out["result"] == "changed" and out["previous_value"] == "no" and out["value"] == "yes"


async def test_count_condition(fake: FakeApi) -> None:
    out = await run_wait(
        fake,
        scripted(beat(1, ASK_COUNT, "1", "1"), beat(2, ASK_COUNT, "2", "2"), beat(3, ASK_COUNT, "4", "4")),
        ask_id=ASK_COUNT,
        until="count_at_least",
        value=3,
        timeout_s=5,
    )
    assert (
        out["result"] == "matched"
        and out["value"] == 4
        and out["condition"] == {"until": "count_at_least", "value": 3}
    )
    out = await run_wait(
        fake,
        scripted(beat(1, ASK_COUNT, "3", "3")),
        ask_id=ASK_COUNT,
        until="count_equals",
        value=3,
        timeout_s=5,
    )
    assert out["result"] == "already_true"
    out = await run_wait(
        fake,
        scripted(beat(1, ASK_COUNT, "abstain", "abstain"), beat(2, ASK_COUNT, "unknown", "x")),
        ask_id=ASK_COUNT,
        until="count_at_most",
        value=5,
        timeout_s=1,
    )
    assert (
        out["result"] == "timed_out" and out["last_state"]["no_clear_reading"] is True
    )  # unclear never satisfies


async def test_choice_condition(fake: FakeApi) -> None:
    ask = "a3" + "0" * 30
    out = await run_wait(
        fake,
        scripted(beat(1, ask, "day", "day"), beat(2, ask, "night", "night")),
        ask_id=ask,
        until="choice_is",
        value="night",
        timeout_s=5,
    )
    assert out["result"] == "matched" and out["value"] == "night"


async def test_timeout_says_what_it_last_saw(fake: FakeApi) -> None:
    started = time.monotonic()
    out = await run_wait(
        fake,
        scripted(
            beat(
                1,
                ASK_YN,
                "off",
                "no",
            ),
            hold=5,
        ),
        ask_id=ASK_YN,
        until="yes",
        timeout_s=1,
    )
    assert out["result"] == "timed_out" and 0.9 <= time.monotonic() - started < 3
    assert out["last_state"]["value"] == "no" and "never held" in out["summary"]


async def test_timeout_without_any_reading_is_honest(fake: FakeApi) -> None:
    out = await run_wait(fake, scripted(hold=5), ask_id=ASK_YN, until="change", timeout_s=1)
    assert out["result"] == "timed_out" and out["last_state"] is None and "no reading" in out["summary"]


async def test_the_documented_maximum_caps_the_wait(fake: FakeApi) -> None:
    started = time.monotonic()
    out = await run_wait(fake, scripted(hold=10), max_wait_s=2.0, ask_id=ASK_YN, until="yes", timeout_s=3000)
    assert (
        out["result"] == "timed_out" and out["timeout_capped_to_s"] == 2.0 and time.monotonic() - started < 4
    )


async def test_a_stopped_stream_does_not_hang(fake: FakeApi) -> None:
    fake.status.update(state="stopped", reason="end of media", reason_code="ended")

    async def never(path: str, ws: Any) -> None:  # pragma: no cover - must not be used
        raise AssertionError("no socket needed for a stopped run")

    out = await run_wait(fake, never, ask_id=ASK_YN, until="change", timeout_s=30)
    assert (
        out["result"] == "run_not_active"
        and "start_watching" in out["summary"]
        and out["last_state"]["value"] == "yes"
    )


async def test_the_run_stopping_during_the_wait_is_reported(fake: FakeApi) -> None:
    async def script(path: str, ws: Any) -> None:
        await ws.send(status_msg())
        await ws.send(beat(1, ASK_YN, "off", "no"))
        await asyncio.sleep(0.1)
        fake.status.update(state="stopped", reason="source ended", reason_code="ended")
        await ws.send(status_msg("stopped", "source ended"))
        await asyncio.sleep(3)

    out = await run_wait(fake, script, ask_id=ASK_YN, until="yes", timeout_s=20)
    assert out["result"] == "run_not_active" and out["waited_s"] < 5


async def test_a_restart_for_changed_asks_is_not_the_end(fake: FakeApi) -> None:
    async def script(path: str, ws: Any) -> None:
        await ws.send(status_msg())
        await ws.send(status_msg("stopped", "restarting with the changed asks"))
        await ws.send(status_msg())
        await ws.send(beat(2, ASK_YN, "on", "yes"))

    out = await run_wait(fake, script, ask_id=ASK_YN, until="yes", timeout_s=5)
    assert out["result"] == "already_true"


async def test_a_dropped_socket_reconnects_from_the_last_beat(fake: FakeApi) -> None:
    queries: list[str] = []

    async def script(path: str, ws: Any) -> None:
        queries.append(path)
        await ws.send(status_msg())
        if len(queries) == 1:
            await ws.send(beat(1000, ASK_YN, "off", "no"))
            await asyncio.sleep(0.05)
            await ws.close(code=1011)
            return
        await ws.send(beat(1500, ASK_YN, "on", "yes"))
        await asyncio.sleep(0.2)

    out = await run_wait(fake, script, ask_id=ASK_YN, until="yes", timeout_s=10)
    assert out["result"] == "matched" and len(queries) == 2 and queries[1].endswith("?since_ms=1000")


async def test_closed_for_authentication_is_a_plain_error(fake: FakeApi) -> None:
    async def script(path: str, ws: Any) -> None:
        await ws.close(code=4401)

    server, base = await serve_ws(script)
    try:
        async with rig_for(fake, ws_base_url=base) as r:
            text = await r.fail("wait_for", stream_id=STREAM, ask_id=ASK_YN, until="change", timeout_s=5)
        assert "auth.required" in text and TOKEN not in text
    finally:
        server.close()


async def test_unreachable_socket_gives_up_with_a_message(fake: FakeApi) -> None:
    async with rig_for(fake, ws_base_url="http://127.0.0.1:9") as r:
        text = await r.fail("wait_for", stream_id=STREAM, ask_id=ASK_YN, until="change", timeout_s=5)
    assert "live connection failed" in text and TOKEN not in text


async def test_condition_must_fit_the_question(fake: FakeApi) -> None:
    async with rig_for(fake) as r:
        assert "does not fit" in await r.fail(
            "wait_for", stream_id=STREAM, ask_id=ASK_YN, until="count_at_least", value=2
        )
        assert "whole number" in await r.fail(
            "wait_for", stream_id=STREAM, ask_id=ASK_COUNT, until="count_at_least"
        )
        assert "does not fit" in await r.fail("wait_for", stream_id=STREAM, ask_id=ASK_COUNT, until="yes")
        assert "option key" in await r.fail(
            "wait_for", stream_id=STREAM, ask_id="a3" + "0" * 30, until="choice_is"
        )
        assert (await r.call("wait_for", stream_id=STREAM, ask_id=ASK_YN, until="bogus")).isError
        assert "resource.not_found" in await r.fail("wait_for", stream_id=STREAM, ask_id="missing")


async def test_waiting_does_not_poll(fake: FakeApi) -> None:
    await run_wait(
        fake, scripted(beat(1, ASK_YN, "off", "no"), hold=1.2), ask_id=ASK_YN, until="yes", timeout_s=1
    )
    reads = [c for c in fake.calls if c[1].startswith("/runs/") or c[1] == "/events"]
    assert reads == []  # one status read and one ask read, then only the socket


# ---------------------------------------------------------------- live frame


async def test_get_frame_uses_the_preview_socket_when_the_run_is_live(fake: FakeApi) -> None:
    wall_ms = int((fake.now.timestamp() - 2) * 1000)
    packet = b"OSPF" + (31_000).to_bytes(8, "big") + wall_ms.to_bytes(8, "big") + jpeg(448, 252)

    async def script(path: str, ws: Any) -> None:
        assert path == f"/ws/preview/{RUN}"
        await ws.send(packet)
        await asyncio.sleep(1)

    server, base = await serve_ws(script)
    try:
        async with rig_for(fake, ws_base_url=base) as r:
            result = await r.call("get_frame", stream_id=STREAM)
        meta = json.loads(next(c.text for c in result.content if c.type == "text"))
        assert meta["source"] == "live frame the model analysed" and meta["t_ms"] == 31_000
        assert 1.0 <= meta["age_s"] <= 4.0 and (meta["width"], meta["height"]) == (448, 252)
    finally:
        server.close()


@pytest.mark.parametrize("ms", [0])
async def test_preview_that_never_sends_falls_back(fake: FakeApi, ms: int) -> None:
    async def script(path: str, ws: Any) -> None:
        await asyncio.sleep(30)

    server, base = await serve_ws(script)
    from openspan03_mcp import service as svc_mod

    original = svc_mod.Service._live_frame

    async def quick(self: Any, run_id: str, wait_s: float = 0.4) -> Any:
        return await original(self, run_id, wait_s)

    svc_mod.Service._live_frame = quick  # type: ignore[method-assign]
    try:
        async with rig_for(fake, ws_base_url=base) as r:
            result = await r.call("get_frame", stream_id=STREAM)
        meta = json.loads(next(c.text for c in result.content if c.type == "text"))
        assert meta["source"].startswith("kept frame")
    finally:
        svc_mod.Service._live_frame = original  # type: ignore[method-assign]
        server.close()


async def test_progress_ticks_keep_a_long_wait_alive(fake: FakeApi, monkeypatch: pytest.MonkeyPatch) -> None:
    from openspan03_mcp import waiting
    from openspan03_mcp.client import ApiClient
    from openspan03_mcp.service import Service

    monkeypatch.setattr(waiting, "TICK_S", 0.2)
    ticks: list[tuple[float, float]] = []

    async def tick(elapsed: float, total: float) -> None:
        ticks.append((elapsed, total))

    server, base = await serve_ws(scripted(hold=5))
    from openspan03_mcp.config import Config, Secret

    api = ApiClient(
        Config(base_url="http://api.test", token=Secret(TOKEN)), transport=fake.transport(), ws_base_url=base
    )
    svc = Service(api)
    try:
        out = await waiting.wait_for(
            svc,
            stream_id=STREAM,
            ask_id=ASK_YN,
            until="yes",
            value=None,
            baseline=None,
            timeout_s=1.1,
            tick=tick,
        )
    finally:
        svc.close()
        await api.aclose()
        server.close()
    assert out["result"] == "timed_out" and len(ticks) >= 3 and ticks[-1][1] == 1.1


# --- a change the deep model has not confirmed yet (review 2, finding 14) ----------------------


@pytest.mark.parametrize(
    ("flags", "pending", "confirmed"),
    [
        ({"pending": True}, True, None),  # shown at once, the deep model is still checking
        ({"confirmed": True}, False, True),  # the verdict arrived with the match
        ({}, False, None),  # no escalation: nothing to wait for
    ],
)
async def test_a_match_says_whether_the_change_is_still_pending(
    fake: FakeApi, flags: dict[str, Any], pending: bool, confirmed: bool | None
) -> None:
    out = await run_wait(
        fake,
        scripted(
            beat(1000, ASK_YN, "off", "no"),
            beat(2000, ASK_YN, "on", "yes", [{**event_for_beat(), **flags}]),
        ),
        ask_id=ASK_YN,
        until="change",
        timeout_s=10,
    )
    assert out["result"] == "changed"
    assert out["pending"] is pending
    assert out["confirmed"] is confirmed
    if pending:
        assert "not confirmed" in out["note"]
        assert out["event"]["pending"] is True


async def test_a_match_without_an_event_is_not_pending(fake: FakeApi) -> None:
    out = await run_wait(
        fake, scripted(beat(1, ASK_YN, "on", "yes")), ask_id=ASK_YN, until="yes", timeout_s=5
    )
    assert out["result"] == "already_true"
    assert out["pending"] is False and out["confirmed"] is None
