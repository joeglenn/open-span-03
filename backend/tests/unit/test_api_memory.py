"""Memory routes: GET /memory/search and POST /memory/ask (server-sent events), on the
in-memory store with fake embedders and a scripted deep model; and the lifespan wiring
(note writers follow the streams, the maintenance task runs)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from openspan03.adapters.inference.memory_embedders import CaptionImageEmbedder, WordTextEmbedder
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.api.routers.memory import parse_sse
from openspan03.domain.memory import NoteLevel
from openspan03.domain.models import FrameRecord, new_id
from openspan03.errors import InferenceUnavailable
from openspan03.ports.inference import ChatMessage
from openspan03.ports.memory import MemoryRepository
from openspan03.ports.repositories import Store
from tests.contract.suites.memory import rollup, scene, seed_stream
from tests.runtime_support import T0
from tests.unit.api_support import (  # noqa: F401  # fixtures
    RED_Q,
    Api,
    assert_problem,
    clip_fixture,
    make_api,
    make_store_fixture,
)

REPLY = "The red van left the loading dock at 08:01 [2]."


class Chat:
    """The deep model: streams REPLY word by word, or fails after `fail_after` chunks."""

    def __init__(self) -> None:
        self.calls: list[Sequence[ChatMessage]] = []
        self.fail_after: int | None = None

    async def complete(
        self, messages: Sequence[ChatMessage], *, max_tokens: int = 512, json_schema: Any = None
    ) -> str:
        self.calls.append(messages)
        return '{"text": "A note.", "entities": []}'

    async def stream(self, messages: Sequence[ChatMessage], *, max_tokens: int = 512) -> AsyncIterator[str]:
        self.calls.append(messages)
        for i, word in enumerate(REPLY.split(" ")):
            if self.fail_after is not None and i >= self.fail_after:
                raise InferenceUnavailable("deep down")
            yield word + " "


NOTES = [
    "A red van parks at the loading dock.",
    "The red van leaves the loading dock.",
    "A cat sleeps on the wall.",
]


class MemoryApi(Api):
    chat: Chat
    stream_id: str
    other_id: str
    note_ids: list[str]
    keyframe_id: str


def seed(api: Api) -> tuple[str, str, list[str], str]:
    """Two streams; three scene notes (one minute apart, with vectors and a keyframe on
    the first) on the first, an hourly rollup on it and a van note on the other."""
    repo: MemoryRepository = api.client.app.state.memory_repo  # type: ignore[attr-defined]
    text, image = WordTextEmbedder(), CaptionImageEmbedder()

    async def go() -> tuple[str, str, list[str], str]:
        s, run_id = await seed_stream(api.store)
        other, _ = await seed_stream(api.store)
        frame = FrameRecord(id=new_id(), run_id=run_id, t_media_ms=0, wall_time=T0, path=f"{run_id}/0.jpg")
        await repo.put_keyframe(frame, await image.embed_image(b"van dock"))
        ids = []
        for i, body in enumerate(NOTES):
            kw: dict[str, Any] = {"run_id": run_id, "keyframe_id": frame.id} if i == 0 else {"run_id": run_id}
            note = scene(s.id, body, T0 + timedelta(minutes=i), **kw)
            await repo.add_note(note, (await text.embed_documents([body]))[0])
            ids.append(note.id)
        await repo.add_note(
            rollup(s.id, NoteLevel.HOUR, T0, "The red van came and went at the loading dock.")
        )
        await repo.add_note(scene(other.id, "A red van at the loading dock of the other site.", T0))
        return s.id, other.id, ids, frame.id

    result: tuple[str, str, list[str], str] = api.client.portal.call(go)  # type: ignore[union-attr]
    return result


@pytest.fixture
def mem(tmp_path: Path, make_store: Callable[[], Store]) -> Iterator[MemoryApi]:
    chat = Chat()
    store = make_store()
    client, backend = make_api(tmp_path, store, chat=chat)
    with client:
        a = MemoryApi(client, store, tmp_path, backend)
        a.login()
        a.chat = chat
        a.stream_id, a.other_id, a.note_ids, a.keyframe_id = seed(a)
        yield a


def search(api: Api, **params: Any) -> dict[str, Any]:
    r = api.client.get("/api/v1/memory/search", params=params)
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


# --- search ------------------------------------------------------------------------------------


def test_search_ranks_and_marks_evidence(mem: MemoryApi) -> None:
    body = search(mem, q="when did the red van leave the loading dock", stream_id=mem.stream_id, level=0)
    items = body["items"]
    assert body["query"] == "when did the red van leave the loading dock"
    assert {i["note"]["id"] for i in items[:2]} == {mem.note_ids[0], mem.note_ids[1]}  # the van notes first
    by_id = {i["note"]["id"]: i for i in items}
    assert by_id[mem.note_ids[1]]["evidence"] is True
    assert by_id.get(mem.note_ids[2], {"evidence": False})["evidence"] is False  # the cat
    assert set(by_id[mem.note_ids[0]]["ranks"]) <= {"text", "vector", "image"}
    first = by_id[mem.note_ids[0]]["note"]
    assert first["keyframe_url"] == f"/api/v1/frames/{mem.keyframe_id}.jpg"
    assert (first["level"], first["stream_id"], first["text"]) == (0, mem.stream_id, NOTES[0])
    assert all(i["note"]["stream_id"] == mem.stream_id and i["note"]["level"] == 0 for i in items)


def test_search_filters(mem: MemoryApi) -> None:
    q = "red van loading dock"
    every = {i["note"]["stream_id"] for i in search(mem, q=q)["items"]}
    assert every == {mem.stream_id, mem.other_id}
    other = search(mem, q=q, stream_id=mem.other_id)["items"]
    assert {i["note"]["stream_id"] for i in other} == {mem.other_id}
    both = search(mem, q=q, stream_id=[mem.stream_id, mem.other_id])["items"]
    assert len(both) == len(search(mem, q=q, limit=50)["items"])
    hourly = search(mem, q=q, level=2)["items"]
    assert [i["note"]["level"] for i in hourly] == [2]
    assert hourly[0]["note"]["wall_end"] == (T0 + timedelta(hours=1)).isoformat().replace("+00:00", "Z")
    later = search(mem, q=q, stream_id=mem.stream_id, level=0, since=(T0 + timedelta(seconds=30)).isoformat())
    assert {i["note"]["id"] for i in later["items"]} <= set(mem.note_ids[1:])
    assert len(search(mem, q=q, limit=1)["items"]) == 1


def test_search_validation(mem: MemoryApi) -> None:
    url = "/api/v1/memory/search"
    for params in (
        {},
        {"q": ""},
        {"q": "x" * 501},
        {"q": "van", "limit": 0},
        {"q": "van", "limit": 51},
        {"q": "van", "level": 4},
        {"q": "van", "since": "2026-01-01T00:00:00"},  # no zone
    ):
        assert_problem(mem.client.get(url, params=params), 422, "request.invalid")
    later, earlier = T0.isoformat(), (T0 - timedelta(hours=1)).isoformat()
    assert_problem(
        mem.client.get(url, params={"q": "van", "since": later, "until": earlier}), 422, "request.invalid"
    )


def test_memory_routes_need_auth(tmp_path: Path) -> None:
    client, _ = make_api(tmp_path, InMemoryStore())
    with client:
        assert_problem(client.get("/api/v1/memory/search", params={"q": "van"}), 401, "auth.required")
        assert_problem(client.post("/api/v1/memory/ask", json={"question": "van?"}), 401, "auth.required")


# --- ask ---------------------------------------------------------------------------------------


def ask(api: Api, **body: Any) -> list[tuple[str, dict[str, Any]]]:
    r = api.client.post("/api/v1/memory/ask", json=body)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["cache-control"] == "no-store"
    return parse_sse(r.text)


def test_ask_streams_citations_then_chunks_then_done(mem: MemoryApi) -> None:
    events = ask(mem, question="When did the red van leave the loading dock?", stream_ids=[mem.stream_id])
    kinds = [k for k, _ in events]
    assert kinds[0] == "citations"
    assert kinds[-1] == "done"
    assert set(kinds[1:-1]) == {"chunk"}
    head = events[0][1]
    assert head["mode"] == "model"
    cited = {c["note_id"] for c in head["citations"]}
    assert {mem.note_ids[0], mem.note_ids[1]} <= cited
    assert mem.note_ids[2] not in cited  # the cat is no evidence
    assert [c["n"] for c in head["citations"]] == list(range(1, len(cited) + 1))
    assert all(c["stream_id"] == mem.stream_id for c in head["citations"])
    keyframed = [c for c in head["citations"] if c["note_id"] == mem.note_ids[0]]
    assert keyframed[0]["keyframe_url"] == f"/api/v1/frames/{mem.keyframe_id}.jpg"
    text = "".join(str(d["text"]) for k, d in events if k == "chunk")
    assert text.strip() == REPLY
    assert events[-1][1] == {"chars": len(text)}
    assert len(mem.chat.calls) == 1


def test_ask_without_evidence_is_404_before_streaming(mem: MemoryApi) -> None:
    r = mem.client.post("/api/v1/memory/ask", json={"question": "Did a giraffe dance on the roof?"})
    assert_problem(r, 404, "memory.no_evidence")
    assert mem.chat.calls == []  # the deep model was never asked
    r = mem.client.post("/api/v1/memory/ask", json={"question": "a red van", "stream_ids": ["nope"]})
    assert_problem(r, 404, "memory.no_evidence")


def test_ask_without_the_deep_model_quotes_the_evidence(
    tmp_path: Path, make_store: Callable[[], Store]
) -> None:
    store = make_store()
    client, backend = make_api(tmp_path, store)  # no deep model
    with client:
        api = Api(client, store, tmp_path, backend)
        api.login()
        sid, _, _, _ = seed(api)
        events = ask(api, question="the red van at the loading dock", stream_ids=[sid], levels=[0])
    assert events[0][1]["mode"] == "extractive"
    text = "".join(str(d["text"]) for k, d in events if k == "chunk")
    assert "[1]" in text
    assert NOTES[0] in text or NOTES[1] in text
    assert events[-1] == ("done", {"chars": len(text)})


def test_a_deep_model_failing_mid_answer_still_ends_the_stream(mem: MemoryApi) -> None:
    mem.chat.fail_after = 3
    events = ask(mem, question="When did the red van leave the loading dock?")
    text = "".join(str(d["text"]) for k, d in events if k == "chunk")
    assert text.startswith(" ".join(REPLY.split(" ")[:3]))
    assert "cut off" in text
    assert events[-1][0] == "done"


def test_ask_validation(mem: MemoryApi) -> None:
    url = "/api/v1/memory/ask"
    for body in (
        {},
        {"question": ""},
        {"question": "x" * 501},
        {"question": "van", "levels": [9]},
        {"question": "van", "stream_ids": [""]},
        {"question": "van", "extra": 1},
        {"question": "van", "since": T0.isoformat(), "until": (T0 - timedelta(1)).isoformat()},
    ):
        assert_problem(mem.client.post(url, json=body), 422, "request.invalid")


def test_memory_events_are_documented(mem: MemoryApi) -> None:
    schema = mem.client.get("/openapi.json").json()
    for name in ("MemoryCitationsEvent", "MemoryChunkEvent", "MemoryDoneEvent", "MemorySearchOut"):
        assert name in schema["components"]["schemas"], name
    assert "text/event-stream" in schema["paths"]["/api/v1/memory/ask"]["post"]["responses"]["200"]["content"]


# --- lifespan ----------------------------------------------------------------------------------


def test_note_writers_follow_the_streams_and_maintenance_runs(mem: MemoryApi, clip: Path) -> None:
    tasks = mem.client.portal.call(lambda: asyncio.sleep(0, {t.get_name() for t in asyncio.all_tasks()}))  # type: ignore[union-attr]
    assert {"openspan03-memory", "openspan03-memory-maintenance"} <= tasks
    memory = mem.client.app.state.memory  # type: ignore[attr-defined]
    mem.backend.delay_s = 0.3
    sid = mem.file_stream(clip)["id"]
    mem.add_ask(sid, RED_Q)
    deadline = time.monotonic() + 5
    while memory.writer(sid) is None and time.monotonic() < deadline:
        time.sleep(0.02)
    writer = memory.writer(sid)
    assert writer is not None
    assert writer.run_id == mem.status(sid)["run_id"]
    mem.wait_done(sid)
    deadline = time.monotonic() + 5
    while memory.writer(sid) is not None and time.monotonic() < deadline:
        time.sleep(0.02)
    assert memory.writer(sid) is None  # the run ended: its writer is gone


# --- paging beyond the 50 of one page ---------------------------------------------------------


def _seed_many(api: MemoryApi, n: int) -> list[str]:
    repo: MemoryRepository = api.client.app.state.memory_repo  # type: ignore[attr-defined]
    text = WordTextEmbedder()

    async def go() -> list[str]:
        ids = []
        for i in range(n):
            body = f"A red van number {i} stops at the loading dock."
            note = scene(api.stream_id, body, T0 + timedelta(seconds=10 * i + 600))
            await repo.add_note(note, (await text.embed_documents([body]))[0])
            ids.append(note.id)
        return ids

    result: list[str] = api.client.portal.call(go)  # type: ignore[union-attr]
    return result


def test_search_pages_with_a_cursor_past_fifty_hits(mem: MemoryApi) -> None:
    seeded = set(_seed_many(mem, 120))
    q = {"q": "red van loading dock", "limit": 50}
    pages = [search(mem, **q)]
    while pages[-1]["next_cursor"] and len(pages) < 10:
        pages.append(search(mem, **q, cursor=pages[-1]["next_cursor"]))
    ids = [i["note"]["id"] for p in pages for i in p["items"]]
    assert len(pages) >= 2
    assert [len(p["items"]) for p in pages[:-1]] == [50] * (len(pages) - 1)
    assert pages[-1]["next_cursor"] is None
    assert len(ids) == len(set(ids))  # no hit twice
    assert (
        len(set(ids) & seeded) >= 90
    )  # far past the old limit of 50 (the best 100 per source, minus the other notes)
    scores = [i["score"] for p in pages for i in p["items"]]
    assert scores == sorted(scores, reverse=True)  # best first across page borders
    small = search(mem, **{**q, "limit": 7})
    assert [i["note"]["id"] for i in small["items"]] == ids[:7]  # the page size does not change the order


def test_a_cursor_that_is_not_one_is_refused(mem: MemoryApi) -> None:
    for bad in ("zzz", "W10", "WzEsMiwzXQ"):
        assert_problem(
            mem.client.get("/api/v1/memory/search", params={"q": "van", "cursor": bad}),
            422,
            "request.invalid",
        )
