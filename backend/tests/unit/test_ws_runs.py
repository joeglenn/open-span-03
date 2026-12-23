"""WebSocket /ws/runs/{id}: status first, beats in the plan 2.10 format, status changes,
resume with ?since_ms= (no gap, no duplicate), restarts on ask changes on the same
socket, slow consumers, close codes."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import WebSocket
from sqlalchemy import text

import openspan03.api.ws as ws_module
from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.adapters.persistence.fake import InMemoryStore, InMemoryUnitOfWork
from openspan03.api.deps import SESSION_COOKIE
from openspan03.api.schemas import StreamStatusOut
from openspan03.api.ws import Outbox, RunSession, SlowConsumer, replay_beats
from openspan03.domain.models import Ask, AskBeat, Beat, Decision, Event, EventKind, Run, RunMode, new_id
from openspan03.domain.retention import RunTrim
from openspan03.ports.repositories import Store, UnitOfWork
from openspan03.services.auth import sha256
from openspan03.services.stream_manager import StreamManager
from openspan03.services.stream_runtime import ASKS_CHANGED, beat_topic
from tests.runtime_support import T0
from tests.unit.api_support import (  # noqa: F401  # fixtures
    BOXES_Q,
    RED_Q,
    Api,
    api_fixture,
    clip_fixture,
    close_code,
    make_api,
    make_store_fixture,
    read_until_end,
    receive_json,
)

BEAT_KEYS = {"type", "t_ms", "effective_hz", "asks", "loc", "events"}
ASK_KEYS = {"ask_id", "answer", "confidence", "state", "carried", "probs", "value"}
STATUS_KEYS = {"type", "stream_id", "run_id", "mode", "state", "reason", "stats", "demand_hz", "effective_hz",
               "answers_hz", "capacity_hz", "dropped_rows", "head_ms", "source_kind", "followable",
               "reason_code", "detail", "raw", "notes", "image_detail", "image_detail_in_effect",
               "limited_by", "frame_side_in_effect", "frame_side_notes",
               "source_hz", "carried_hz", "server_time", "healthy",
               "kept_from_ms", "kept_from"}  # fmt: skip


def started(api: Api, clip: Path, *, delay_s: float) -> tuple[str, str, str]:
    api.backend.delay_s = delay_s
    sid = api.file_stream(clip)["id"]
    ask_id = api.add_ask(sid, RED_Q)["id"]  # the first ask starts the waiting run
    return sid, api.status(sid)["run_id"], ask_id


def stored_times(api: Api, run_id: str) -> set[int]:
    return {d.t_media_ms for d in api.read(lambda u: u.decisions.in_range(run_id))}


def beats_of(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [m for m in messages if m["type"] == "beat"]


# --- auth and bad requests -------------------------------------------------------------------


def test_needs_auth_4401(tmp_path: Path) -> None:
    client, _ = make_api(tmp_path, InMemoryStore())
    with client, client.websocket_connect("/ws/runs/x") as ws:
        assert close_code(ws) == 4401


def test_other_origin_is_4403(api: Api) -> None:
    with api.client.websocket_connect("/ws/runs/x", headers={"Origin": "http://evil.example"}) as ws:
        assert close_code(ws) == 4403


def test_unknown_run_and_bad_query(api: Api, clip: Path) -> None:
    with api.client.websocket_connect("/ws/runs/nope") as ws:
        assert close_code(ws) == 4404
    run_id = api.status(api.file_stream(clip)["id"])["run_id"]
    for bad in ("-1", "x", "1e3", "9" * 16):
        with api.client.websocket_connect(f"/ws/runs/{run_id}?since_ms={bad}") as ws:
            assert close_code(ws) == 4400


# --- live ------------------------------------------------------------------------------------


def test_status_first_then_beats_in_order(api: Api, clip: Path) -> None:
    sid, run_id, ask_id = started(api, clip, delay_s=0.3)
    with api.client.websocket_connect(f"/ws/runs/{run_id}") as ws:
        messages = read_until_end(ws)
    first = messages[0]
    assert set(first) == STATUS_KEYS
    assert (first["type"], first["stream_id"], first["run_id"]) == ("status", sid, run_id)
    assert {m["type"] for m in messages} == {"status", "beat"}  # nothing else on this socket
    beats = beats_of(messages)
    assert beats, messages
    times = [b["t_ms"] for b in beats]
    assert times == sorted(set(times))  # strictly increasing
    assert times[-1] == 3800  # the last beat of the 4 s clip
    for b in beats:
        assert set(b) == BEAT_KEYS
        assert b["loc"] == []
        assert b["effective_hz"] >= 0
        assert [set(a) for a in b["asks"]] == [ASK_KEYS]
        assert b["asks"][0]["ask_id"] == ask_id
    answered = [b["asks"][0] for b in beats if not b["asks"][0]["carried"]]
    assert {a["answer"] for a in answered} == {"yes", "no"}  # the red square comes and goes
    events = [e for b in beats for e in b["events"]]
    assert events, "the red square turning on is an event"
    assert set(events[0]) == {"id", "ask_id", "kind", "to", "t_ms"}
    assert events[0]["kind"] == "state_change"
    assert (messages[-1]["state"], messages[-1]["reason"], messages[-1]["head_ms"]) == (
        "stopped",
        "end of media",
        3800,
    )
    # every event published is also stored, with the same id
    stored = {e["id"] for e in api.client.get(f"/api/v1/runs/{run_id}/events").json()}
    assert {e["id"] for e in events} == stored  # latest-wins never drops an event


def test_a_waiting_run_starts_on_the_open_socket(api: Api, clip: Path) -> None:
    api.backend.delay_s = 0.05
    sid = api.file_stream(clip)["id"]
    run_id = api.status(sid)["run_id"]
    with api.client.websocket_connect(f"/ws/runs/{run_id}") as ws:
        first = receive_json(ws)
        assert (first["type"], first["state"], first["head_ms"]) == ("status", "idle", 0)
        api.add_ask(sid, RED_Q)
        messages = read_until_end(ws)
    assert [b["t_ms"] for b in beats_of(messages)][-1] == 3800


def test_an_ask_change_applies_on_the_same_socket_without_a_restart(api: Api, clip: Path) -> None:
    sid, run_id, red = started(api, clip, delay_s=0.2)
    with api.client.websocket_connect(f"/ws/runs/{run_id}") as ws:
        assert receive_json(ws)["type"] == "status"
        while receive_json(ws)["type"] != "beat":
            pass
        boxes = api.add_ask(sid, BOXES_Q)["id"]
        messages = read_until_end(ws)
    reasons = [m["reason"] for m in messages if m["type"] == "status"]
    assert ASKS_CHANGED not in reasons  # swapped in from the next beat: no stop, no restart
    beats = beats_of(messages)
    times = [b["t_ms"] for b in beats]
    assert times == sorted(set(times))
    assert all(b - a == 200 for a, b in pairwise(times))  # no beat lost across the swap
    assert {a["ask_id"] for a in beats[-1]["asks"]} == {red, boxes}


def test_ended_run_sends_its_status(api: Api, clip: Path) -> None:
    _, run_id, _ = api.run_clip(clip, (RED_Q,))
    with api.client.websocket_connect(f"/ws/runs/{run_id}") as ws:
        first = receive_json(ws)
    assert (first["type"], first["run_id"], first["state"], first["head_ms"]) == (
        "status",
        run_id,
        "stopped",
        3800,
    )


def _put_mark(api: Api, run_id: str, ms: int) -> None:
    """A retention mark on the run, in whichever store the test runs on (memory or PostgreSQL)."""
    store = api.store
    if isinstance(store, InMemoryStore):
        store.tables["run_trims"][run_id] = RunTrim(run_id, ms, T0)
        return
    engine = getattr(store, "engine")  # noqa: B009  # SqlStore

    async def put() -> None:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO run_trims (run_id, trimmed_to_ms, trimmed_to_at, updated_at) "
                    "VALUES (:r, :m, :a, now())"
                ),
                {"r": run_id, "m": ms, "a": T0},
            )

    portal = api.client.portal
    assert portal is not None
    portal.call(put)


def test_the_socket_status_says_where_retention_cut_the_run(api: Api, clip: Path) -> None:
    """The WebSocket status carries the run's retention mark as GET /streams/{id}/status does
    (it used to be always null, which reads as "nothing removed")."""
    _, run_id, _ = api.run_clip(clip, (RED_Q,))
    with api.client.websocket_connect(f"/ws/runs/{run_id}") as ws:
        assert receive_json(ws)["kept_from_ms"] is None
    _put_mark(api, run_id, 1200)
    with api.client.websocket_connect(f"/ws/runs/{run_id}") as ws:
        first = receive_json(ws)
    assert (first["kept_from_ms"], first["kept_from"]) == (1200, T0.isoformat().replace("+00:00", "Z"))


def test_replay_of_an_ended_run_matches_the_stored_decisions(api: Api, clip: Path) -> None:
    _, run_id, ask_ids = api.run_clip(clip)
    rows = api.client.get(
        f"/api/v1/runs/{run_id}/decisions/rows", params={"from_ms": 1001, "limit": 5000}
    ).json()["items"]
    expected = sorted({d["t_ms"] for d in rows})
    with api.client.websocket_connect(f"/ws/runs/{run_id}?since_ms=1000") as ws:
        assert receive_json(ws)["type"] == "status"
        beats = [receive_json(ws) for _ in expected]
    assert [b["t_ms"] for b in beats] == expected  # only beats after since_ms
    assert len(beats) >= 3
    by = {(d["t_ms"], d["ask_id"]): d for d in rows}
    for b in beats:
        assert [a["ask_id"] for a in b["asks"]] == ask_ids  # in ask order
        for a in b["asks"]:
            d = by.get((b["t_ms"], a["ask_id"]))
            if d is None:  # this ask was not due at this beat: its last answer, carried
                assert a["carried"] is True
            else:
                assert (a["answer"], a["state"], a["carried"]) == (d["answer"], d["state"], d["carried"])
    events = [e["id"] for b in beats for e in b["events"]]
    stored = api.client.get(f"/api/v1/runs/{run_id}/events", params={"from_ms": 1001}).json()
    assert events == [e["id"] for e in stored if e["confirmed"] is not False]


def test_resume_mid_run_has_no_gap_and_no_duplicate(api: Api, clip: Path) -> None:
    _, run_id, _ = started(api, clip, delay_s=0.5)  # three evaluations: 1.5 s
    deadline = time.monotonic() + 10
    while len(stored_times(api, run_id)) < 2 and time.monotonic() < deadline:
        time.sleep(0.02)
    with api.client.websocket_connect(f"/ws/runs/{run_id}?since_ms=0") as ws:
        messages = read_until_end(ws)
    times = [b["t_ms"] for b in beats_of(messages)]
    assert times == sorted(set(times))  # no duplicate, in order
    assert times[0] > 0  # since_ms is exclusive
    stored = {t for t in stored_times(api, run_id) if t > 0}
    assert stored <= set(times)  # no stored beat missed (no gap)
    switch = next(i for i, t in enumerate(times) if t not in stored)  # first live-only beat
    assert times[switch:] == list(range(times[switch], 4000, 200))  # batch: every live frame


def test_resume_from_the_future_sends_no_beats(api: Api, clip: Path) -> None:
    _, run_id, _ = started(api, clip, delay_s=0.3)
    with api.client.websocket_connect(f"/ws/runs/{run_id}?since_ms=99999") as ws:
        messages = read_until_end(ws)
    assert beats_of(messages) == []  # nothing after 99999, stored or live


def test_bus_overflow_closes_a_slow_consumer(api: Api, clip: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ws_module, "SUBSCRIPTION_SIZE", 2)
    sid, run_id, _ = started(api, clip, delay_s=1.0)
    bus = api.client.app.state.bus  # type: ignore[attr-defined]
    with api.client.websocket_connect(f"/ws/runs/{run_id}") as ws:
        assert receive_json(ws)["type"] == "status"

        def flood() -> None:
            for i in range(10):
                bus.publish(beat_topic(run_id), Beat(t_ms=100_000 + i, effective_hz=1.0))

        api.client.portal.call(flood)  # type: ignore[union-attr]
        assert close_code(ws) == 4429
    api.client.post(f"/api/v1/streams/{sid}/stop")


def test_client_leaving_ends_the_session(api: Api, clip: Path) -> None:
    sid, run_id, _ = started(api, clip, delay_s=0.2)
    bus = api.client.app.state.bus  # type: ignore[attr-defined]
    with api.client.websocket_connect(f"/ws/runs/{run_id}") as ws:
        assert receive_json(ws)["type"] == "status"
        assert bus._subs.get(beat_topic(run_id))
    deadline = time.monotonic() + 5
    while bus._subs.get(beat_topic(run_id)) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not bus._subs.get(beat_topic(run_id))  # unsubscribed: nothing left to grow
    api.client.post(f"/api/v1/streams/{sid}/stop")


# --- the session ends (M5) -------------------------------------------------------------------


def test_logout_closes_open_sockets_with_4401(api: Api, clip: Path) -> None:
    _, run_id, _ = started(api, clip, delay_s=0.5)  # about 10 s of beats
    with api.client.websocket_connect(f"/ws/runs/{run_id}") as ws:
        assert receive_json(ws)["type"] == "status"
        assert api.client.post("/api/v1/auth/logout").status_code == 204
        begun = time.monotonic()
        assert close_code(ws, timeout_s=5) == 4401
    assert time.monotonic() - begun < 2  # at once, not at the next periodic check


def test_an_expired_session_closes_its_sockets_with_4401(
    api: Api, clip: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sessions also end without a logout (expiry, deleted by maintenance): the socket
    re-checks its credential every AUTH_RECHECK_S."""
    monkeypatch.setattr(ws_module, "AUTH_RECHECK_S", 0.2)
    _, run_id, _ = started(api, clip, delay_s=0.5)
    with api.client.websocket_connect(f"/ws/runs/{run_id}") as ws:
        assert receive_json(ws)["type"] == "status"
        receive_json(ws)  # the socket is live

        session_id = sha256(api.client.cookies[SESSION_COOKIE])

        async def expire(uow: UnitOfWork) -> None:
            session = await uow.sessions.get(session_id)
            assert session is not None
            await uow.sessions.update(session.model_copy(update={"expires_at": session.created_at}))

        api.write(expire)
        assert close_code(ws, timeout_s=5) == 4401


def test_deleting_a_token_closes_its_sockets_with_4401(api: Api, clip: Path) -> None:
    _, run_id, _ = started(api, clip, delay_s=0.5)
    token = api.client.post("/api/v1/tokens", json={"name": "wall screen"}).json()
    cookies = dict(api.client.cookies)
    api.client.cookies.clear()
    bearer = {"Authorization": f"Bearer {token['token']}"}
    with api.client.websocket_connect(f"/ws/runs/{run_id}", headers=bearer) as ws:
        assert receive_json(ws)["type"] == "status"
        api.client.cookies.update(cookies)
        assert api.client.delete(f"/api/v1/tokens/{token['id']}").status_code == 204
        begun = time.monotonic()
        assert close_code(ws, timeout_s=5) == 4401
    assert time.monotonic() - begun < 2


def test_logout_closes_a_ping_socket_with_4401(api: Api) -> None:
    with api.client.websocket_connect("/ws/ping") as ws:
        ws.send_text("ping")
        assert ws.receive_text() == "pong"
        assert api.client.post("/api/v1/auth/logout").status_code == 204
        assert close_code(ws, timeout_s=5) == 4401


def test_ping_ignores_a_binary_message(api: Api) -> None:
    with api.client.websocket_connect("/ws/ping") as ws:
        ws.send_bytes(b"\x00")
        ws.send_text("ping")
        assert ws.receive_text() == "pong"


# --- replay to live handover (M6) ------------------------------------------------------------


class FakeSocket:
    """The server side of a WebSocket as RunSession uses it; records what is sent."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.gone = asyncio.Event()

    async def send_text(self, text: str) -> None:
        self.sent.append(json.loads(text))

    async def receive(self) -> dict[str, Any]:
        await self.gone.wait()
        return {"type": "websocket.disconnect"}

    def beats(self) -> list[dict[str, Any]]:
        return beats_of(self.sent)


class LiveEngine:
    """StreamManager as RunSession sees it: the run is live."""

    def __init__(self, run_id: str) -> None:
        self.live = SimpleNamespace(run_id=run_id, done=False)

    def runtime(self, stream_id: str) -> Any:
        return self.live


class HookedStore:
    """The store, with `hook(name, n)` awaited after each decisions.page/span call, `n`
    counting that name's calls: a writer that commits while a replay reads.

    After the hook the next statement sees what it committed, as under PostgreSQL's
    READ COMMITTED (the in-memory store otherwise reads one snapshot per unit of work).
    """

    def __init__(self, inner: Store, hook: Callable[[str, int], Awaitable[None]]) -> None:
        self.inner, self.hook = inner, hook
        self.calls = {"page": 0, "span": 0}

    def unit_of_work(self) -> Any:
        uow: Any = self.inner.unit_of_work()
        decisions, outer = uow.decisions, self

        def read_committed() -> None:
            if isinstance(uow, InMemoryUnitOfWork):  # read-only here: refresh the working copy
                uow._tx.reset()

        class Decisions:
            def __getattr__(self, name: str) -> Any:
                return getattr(decisions, name)

            async def page(self, *args: Any, **kwargs: Any) -> Any:
                rows = await decisions.page(*args, **kwargs)
                outer.calls["page"] += 1
                await outer.hook("page", outer.calls["page"])
                read_committed()
                return rows

            async def span(self, *args: Any, **kwargs: Any) -> Any:
                found = await decisions.span(*args, **kwargs)
                outer.calls["span"] += 1
                await outer.hook("span", outer.calls["span"])
                read_committed()
                return found

        uow.decisions = Decisions()
        return uow


def run_session(ws: FakeSocket, run: Run, asks: list[Ask], store: Any, bus: InMemoryEventBus) -> RunSession:
    return RunSession(
        cast("WebSocket", ws),
        run=run,
        asks=asks,
        store=cast("Store", store),
        bus=bus,
        streams=cast("StreamManager", LiveEngine(run.id)),
    )


def handover_run(api: Api, asks: int) -> tuple[Run, list[Ask]]:
    sid = api.client.post("/api/v1/streams", json={"name": f"s{new_id()[-6:]}", "kind": "push"}).json()["id"]
    api.seed_asks(sid, (RED_Q, BOXES_Q)[:asks])
    run = Run(id=new_id(), stream_id=sid, mode=RunMode.LIVE, started_at=T0)
    api.write(lambda uow: uow.runs.add(run))
    return run, api.read(lambda uow: uow.asks.list_for_stream(sid))


def rows(run: Run, asks: list[Ask], times: range) -> list[Decision]:
    return [
        Decision(
            run_id=run.id, ask_id=a.id, t_media_ms=t, wall_time=T0, answer="yes", confidence=0.9,
            probs={"yes": 0.9, "no": 0.1}, state="on", latency_ms=1.0, carried=False,
        )
        for t in times
        for a in asks
    ]  # fmt: skip


def live_beat(t: int, asks: list[Ask]) -> Beat:
    answers = [
        AskBeat(
            ask_id=a.id,
            answer="yes",
            confidence=0.9,
            state="on",
            carried=False,
            probs={"yes": 0.9, "no": 0.1},
        )
        for a in asks
    ]
    return Beat(t_ms=t, effective_hz=5.0, asks=answers)


def commit(store: Store, decisions: list[Decision]) -> Callable[[], Awaitable[None]]:
    async def run() -> None:
        async with store.unit_of_work() as uow:
            await uow.decisions.add_many(decisions)
            await uow.commit()

    return run


def test_handover_reads_one_consistent_view(api: Api) -> None:
    """M6: the writer commits beats before the first held live beat, and that beat,
    between the replay's reads. Nothing in between may be lost."""
    run, asks = handover_run(api, asks=1)
    api.client.portal.call(commit(api.store, rows(run, asks, range(200, 600, 200))))  # type: ignore[union-attr]
    writer = commit(api.store, rows(run, asks, range(600, 1200, 200)))

    done: list[bool] = []

    async def between(name: str, n: int) -> None:  # after the replay's first read, whichever it is
        if not done:
            done.append(True)
            await writer()

    async def scenario() -> list[int]:
        ws = FakeSocket()
        session = run_session(ws, run, asks, HookedStore(api.store, between), InMemoryEventBus())
        session.replaying = True
        session._offer(live_beat(1000, asks).model_dump(mode="json"))  # held while the replay runs
        async with asyncio.timeout(10):
            await session.replay(0)
        return [b["t_ms"] for b in ws.beats()]

    assert api.client.portal.call(scenario) == [200, 400, 600, 800, 1000]  # type: ignore[union-attr]


def test_handover_waits_for_the_database_to_reach_the_live_beats(api: Api) -> None:
    """W2: rows of the beats before the first held live beat arrive after the replay has
    read everything stored; the switch to live waits for them."""
    run, asks = handover_run(api, asks=1)
    api.client.portal.call(commit(api.store, rows(run, asks, range(200, 600, 200))))  # type: ignore[union-attr]
    writer = commit(api.store, rows(run, asks, range(600, 1200, 200)))

    async def scenario() -> list[int]:
        ws = FakeSocket()
        session = run_session(ws, run, asks, api.store, InMemoryEventBus())
        session.replaying = True
        session._offer(live_beat(1000, asks).model_dump(mode="json"))

        async def late() -> None:
            await asyncio.sleep(0.4)
            await writer()

        task = asyncio.create_task(late())
        async with asyncio.timeout(10):
            await session.replay(0)
            await task
        return [b["t_ms"] for b in ws.beats()]

    assert api.client.portal.call(scenario) == [200, 400, 600, 800, 1000]  # type: ignore[union-attr]


def test_live_beats_during_a_paged_replay_have_no_gap(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    """W3 and W10: live beats arrive while a replay reads pages that end inside a beat,
    and the writer stalls (their rows are not stored before the catch-up timeout): the
    socket still gets every beat once, in order, each replayed beat complete. Live beats
    must be held during the replay: an outbox keeps only the latest waiting beat."""
    monkeypatch.setattr(ws_module, "REPLAY_PAGE", 3)  # two asks: every page ends inside a beat
    monkeypatch.setattr(ws_module, "CATCH_UP_TIMEOUT_S", 0.5)
    run, asks = handover_run(api, asks=2)
    api.client.portal.call(commit(api.store, rows(run, asks, range(200, 1200, 200))))  # type: ignore[union-attr]
    bus = InMemoryEventBus()

    async def runtime(name: str, n: int) -> None:  # publishes live beats; their rows never arrive
        if name == "page" and n in (1, 2):
            bus.publish(beat_topic(run.id), live_beat(1000 + 200 * n, asks))

    async def scenario() -> list[dict[str, Any]]:
        ws = FakeSocket()
        session = run_session(ws, run, asks, HookedStore(api.store, runtime), bus)
        status = StreamStatusOut.of_stored(run.stream_id, run)
        serving = asyncio.create_task(ws_module._serve(session, since_ms=0, status=status))
        try:
            async with asyncio.timeout(10):
                while not any(b["t_ms"] >= 1400 for b in ws.beats()) and not serving.done():
                    await asyncio.sleep(0.02)
                await asyncio.sleep(0.2)  # anything sent after the last beat shows too
            ws.gone.set()
            async with asyncio.timeout(5):
                await serving
        finally:
            await session.cancel_tasks()
        return ws.beats()

    beats = api.client.portal.call(scenario)  # type: ignore[union-attr]
    assert [b["t_ms"] for b in beats] == list(range(200, 1600, 200))  # no gap, no duplicate
    for b in beats:  # a beat split across pages would show an ask as carried
        assert [(a["ask_id"], a["carried"]) for a in b["asks"]] == [(a.id, False) for a in asks], b


# --- units -----------------------------------------------------------------------------------


def beat(t: int, events: list[str] = ()) -> dict[str, Any]:  # type: ignore[assignment]
    return {"type": "beat", "t_ms": t, "events": [{"id": e} for e in events]}


async def test_outbox_latest_wins_for_beats_and_keeps_events() -> None:
    box = Outbox(max_messages=4, max_events=10)
    box.put(beat(0, ["e1"]))
    box.put({"type": "status"})
    box.put(beat(200, ["e2"]))
    box.put(beat(400))
    assert len(box) == 2
    assert box.replaced == 2
    assert await box.get() == {"type": "status"}
    assert await box.get() == beat(400, ["e1", "e2"])


async def test_outbox_is_bounded() -> None:
    box = Outbox(max_messages=3, max_events=2)
    for _ in range(3):
        box.put({"type": "status"})
    with pytest.raises(SlowConsumer):
        box.put({"type": "status"})
    events = Outbox(max_messages=10, max_events=2)
    events.put(beat(0, ["a", "b"]))
    with pytest.raises(SlowConsumer):
        events.put(beat(200, ["c"]))


async def test_outbox_get_waits() -> None:
    box = Outbox()
    task = asyncio.create_task(box.get())
    await asyncio.sleep(0)
    assert not task.done()
    box.put({"type": "ping"})
    assert await task == {"type": "ping"}


async def test_a_send_that_hangs_is_a_slow_consumer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ws_module, "SEND_TIMEOUT_S", 0.05)

    class Stuck:
        async def send_text(self, text: str) -> None:
            await asyncio.sleep(10)

    session = RunSession.__new__(RunSession)
    session.ws = Stuck()  # type: ignore[assignment]
    with pytest.raises(SlowConsumer):
        await session.send({"type": "ping"})


def decision(t: int, ask: str, answer: str | None, *, carried: bool = False) -> Decision:
    return Decision(
        run_id="r",
        ask_id=ask,
        t_media_ms=t,
        wall_time=T0,
        answer=answer,
        confidence=0.9 if answer else 0.0,
        probs={},
        state="on" if answer == "yes" else "off",
        latency_ms=1.0,
        carried=carried,
    )


def test_replay_beats_carry_order_and_events() -> None:
    rows = [
        decision(0, "b", "no"),
        decision(0, "a", "yes"),
        decision(200, "b", "yes"),
        decision(400, "a", "no"),
    ]
    events = [
        Event(id="e1", run_id="r", ask_id="b", kind=EventKind.STATE_CHANGE, to_state="on", start_ms=150),
        Event(id="e0", run_id="r", ask_id="a", kind=EventKind.STATE_CHANGE, to_state="on", start_ms=0),
        Event(id="x", run_id="r", ask_id="a", kind=EventKind.STATE_CHANGE, start_ms=0, confirmed=False),
    ]
    last: dict[str, AskBeat] = {}
    beats = replay_beats(rows, events, ["b", "a"], last)
    assert [b.t_ms for b in beats] == [0, 200, 400]
    assert [[a.ask_id for a in b.asks] for b in beats] == [["b", "a"]] * 3
    assert [(a.answer, a.carried) for a in beats[1].asks] == [("yes", False), ("yes", True)]
    assert [(a.answer, a.carried) for a in beats[2].asks] == [("yes", True), ("no", False)]
    assert [[e.id for e in b.events] for b in beats] == [["e0"], ["e1"], []]
    assert beats[1].events[0].t_ms == 150
    # `last` carries across pages
    more = replay_beats([decision(600, "a", "yes")], [], ["b", "a"], last)
    assert [(a.ask_id, a.carried) for a in more[0].asks] == [("b", True), ("a", False)]


def test_ws_messages_are_in_the_openapi_components(api: Api) -> None:
    schemas = api.client.get("/openapi.json").json()["components"]["schemas"]
    assert set(schemas["WsBeat"]["properties"]) == BEAT_KEYS
    assert set(schemas["AskBeat"]["properties"]) == ASK_KEYS
    assert set(schemas["WsStatus"]["properties"]) == STATUS_KEYS


def test_a_repeated_or_older_t_ms_never_reaches_a_client() -> None:
    """A batch run stopped and resumed with changed asks while it processes its last frame
    publishes that frame's beat a second time. The connection sends one beat per media time:
    the second copy (and anything older than the last sent) is dropped, so `t_ms` strictly
    increases on a socket. docs/api.md says so."""
    from openspan03.adapters.eventbus.memory import InMemoryEventBus  # noqa: PLC0415
    from openspan03.api.ws import RunSession, beat_message  # noqa: PLC0415
    from openspan03.domain.models import AskBeat, Beat, Run, RunMode  # noqa: PLC0415
    from tests.runtime_support import T0  # noqa: PLC0415

    run = Run(id="r", stream_id="s", mode=RunMode.BATCH, started_at=T0)
    session = RunSession(
        None,  # type: ignore[arg-type]  # the socket is not touched by _offer
        run=run, asks=[], store=InMemoryStore(), bus=InMemoryEventBus(), streams=None,  # type: ignore[arg-type]
    )  # fmt: skip

    def beat(t: int, answer: str) -> dict[str, Any]:
        ask = AskBeat(ask_id="a", answer=answer, confidence=0.9, state="on" if answer == "yes" else "off")
        return beat_message(Beat(t_ms=t, effective_hz=1.0, asks=[ask]))

    for message in (
        beat(3600, "no"),
        beat(3800, "no"),
        beat(3800, "yes"),
        beat(3400, "no"),
        beat(4000, "yes"),
    ):
        session._offer(message)
    sent = []
    while len(session.outbox):
        sent.append(session.outbox._queue.popleft())
    # the outbox keeps the newest waiting beat (latest wins); what matters is what may be sent at all
    assert [m["t_ms"] for m in sent] == [4000]
    assert session.last_t == 4000
    session2 = RunSession(
        None, run=run, asks=[], store=InMemoryStore(), bus=InMemoryEventBus(), streams=None  # type: ignore[arg-type]
    )  # fmt: skip
    session2._offer(beat(3800, "no"))
    session2.outbox._queue.clear()
    session2._offer(beat(3800, "yes"))  # the same media time again: dropped
    assert len(session2.outbox) == 0


async def test_a_frozen_database_keeps_the_last_mark_and_the_socket(caplog: pytest.LogCaptureFixture) -> None:
    """S-C: the mark is read in the live pump; a database that does not answer must not end the
    connection. The last value is sent, and the failure is logged once."""
    from openspan03.domain.models import Run, RunMode  # noqa: PLC0415
    from openspan03.errors import DatabaseUnavailable  # noqa: PLC0415

    store = InMemoryStore()
    run = Run(id="r", stream_id="s", mode=RunMode.LIVE, started_at=T0)
    store.tables["run_trims"]["r"] = RunTrim("r", 1200, T0)
    session = RunSession(
        None, run=run, asks=[], store=store, bus=InMemoryEventBus(), streams=None  # type: ignore[arg-type]
    )  # fmt: skip
    status = StreamStatusOut.of_stored("s", run, None)
    first = await session.with_kept_from(status)
    assert first.kept_from_ms == 1200

    def frozen() -> Any:
        raise DatabaseUnavailable("the database does not answer")

    store.unit_of_work = frozen  # type: ignore[method-assign]
    for _ in range(3):
        session._kept_at = -ws_module.KEPT_FROM_TTL_S  # the cached value is old: read again
        with caplog.at_level("WARNING", logger="openspan03.api.ws"):
            again = await session.with_kept_from(status)
        assert again.kept_from_ms == 1200  # the last value, no exception
    assert caplog.text.count("could not be read") == 1
