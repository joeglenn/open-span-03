"""Memory: search the notes and ask questions about the past (docs/memory.md).

`GET /memory/search` returns the fused hits with their evidence flags. `POST /memory/ask`
streams an evidence-bound answer as server-sent events (`text/event-stream`), so the page
can show the cited notes before the first word arrives:

    event: citations   data: {"mode": "model"|"extractive", "citations": [...]}   (once, first)
    event: chunk       data: {"text": "..."}                                       (in order)
    event: done        data: {"chars": N}                                          (once, last)

When nothing in memory is evidence for the question the answer is a 404 problem
`memory.no_evidence`, before anything streams. A deep model that fails mid-answer ends
the text with a note saying so (the stream still ends with `done`).
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import AwareDatetime, BaseModel, ValidationError

from openspan03.api.deps import decode_cursor, encode_cursor, problem_responses
from openspan03.api.schemas import (
    MemoryAskIn,
    MemoryChunkEvent,
    MemoryCitationOut,
    MemoryCitationsEvent,
    MemoryDoneEvent,
    MemoryHitOut,
    MemoryNoteOut,
    MemorySearchOut,
    MemorySkippedOut,
)
from openspan03.errors import ValidationFailed
from openspan03.ports.memory import MemoryFilters
from openspan03.services.memory import Citation, MemoryAnswer, MemoryService

router = APIRouter(prefix="/api/v1/memory", tags=["memory"], responses=problem_responses(401, 403))

SSE = "text/event-stream"
PAGING_POOL = 100  # candidates per source behind the pages of one search


def get_memory(request: Request) -> MemoryService:
    memory: MemoryService = request.app.state.memory
    return memory


Memory = Annotated[MemoryService, Depends(get_memory)]


def filters_of(
    stream_ids: list[str], since: datetime | None, until: datetime | None, levels: list[int]
) -> MemoryFilters:
    try:
        return MemoryFilters(stream_ids=tuple(stream_ids), since=since, until=until, levels=tuple(levels))
    except ValueError as exc:  # until before since
        raise ValidationFailed(str(exc)) from exc


@router.get("/search", response_model=MemorySearchOut, responses=problem_responses(422, 429))
async def search_memory(
    memory: Memory,
    *,
    q: Annotated[str, Query(min_length=1, max_length=500, description="Plain words.")],
    stream_id: Annotated[list[str], Query(max_length=50, description="Only these streams (repeat).")] = [],  # noqa: B006  # FastAPI query lists
    since: Annotated[AwareDatetime | None, Query(description="Notes whose span ends after this.")] = None,
    until: Annotated[AwareDatetime | None, Query(description="Notes whose span starts before this.")] = None,
    level: Annotated[
        list[int], Query(max_length=4, description="0 note, 1 ten-minute, 2 hourly, 3 daily (repeat).")
    ] = [],  # noqa: B006  # FastAPI query lists
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
    cursor: Annotated[
        str | None,
        Query(max_length=500, description="`next_cursor` of the previous page (same query and filters)."),
    ] = None,
) -> MemorySearchOut:
    """Notes and rollups ranked by full text, text vectors and keyframe images, fused. `method`
    says whether vectors took part (`semantic`) or only the text index (`text`, with a `note`).
    `limit` is the page size (at most 50); with `next_cursor` as `cursor` the next page follows,
    up to the best 100 candidates of each source."""
    if any(not 0 <= v <= 3 for v in level):
        raise ValidationFailed("level must be between 0 and 3")
    if any(not s or len(s) > 64 for s in stream_id):
        raise ValidationFailed("stream_id must be 1-64 characters")
    after = decode_cursor(cursor, float, int, str) if cursor else None
    report = await memory.search_report(
        q,
        filters_of(stream_id, since, until, level),
        limit=limit,
        after=(after[0], after[1], after[2]) if after else None,
        per_source=PAGING_POOL,
    )
    return MemorySearchOut(
        query=q,
        next_cursor=encode_cursor(*report.next_key) if report.next_key else None,
        method="semantic" if report.method == "semantic" else "text",
        note=report.note,
        skipped=[MemorySkippedOut(source=k.source, code=k.code, detail=k.detail) for k in report.skipped],
        items=[
            MemoryHitOut(
                note=MemoryNoteOut.of(h.note),
                score=h.score,
                ranks=h.ranks,
                evidence=h.evidence,
                text_coverage=h.text_coverage,
                vector_distance=h.vector_distance,
                image_distance=h.image_distance,
            )
            for h in report.hits
        ],
    )


def _citation(c: Citation) -> MemoryCitationOut:
    url = f"/api/v1/frames/{c.keyframe_id}.jpg" if c.keyframe_id else None
    return MemoryCitationOut(
        n=c.n,
        note_id=c.note_id,
        stream_id=c.stream_id,
        run_id=c.run_id,
        level=c.level,
        wall_start=c.wall_start,
        wall_end=c.wall_end,
        start_ms=c.start_ms,
        end_ms=c.end_ms,
        keyframe_url=url,
        text=c.text,
        keyframe_sent=c.keyframe_sent,
    )


def sse(event: str, payload: BaseModel) -> bytes:
    return f"event: {event}\ndata: {payload.model_dump_json()}\n\n".encode()


async def _events(answer: MemoryAnswer) -> AsyncIterator[bytes]:
    yield sse(
        "citations",
        MemoryCitationsEvent(mode=answer.mode, citations=[_citation(c) for c in answer.citations]),
    )
    chars = 0
    async for chunk in answer.chunks:
        if chunk:
            chars += len(chunk)
            yield sse("chunk", MemoryChunkEvent(text=chunk))
    yield sse("done", MemoryDoneEvent(chars=chars))


@router.post(
    "/ask",
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "Server-sent events: `citations` (MemoryCitationsEvent), then `chunk` "
            "(MemoryChunkEvent) in order, then `done` (MemoryDoneEvent).",
            "content": {SSE: {"schema": {"type": "string"}}},
        },
        **problem_responses(404, 422, 429),
    },
)
async def ask_memory(memory: Memory, body: MemoryAskIn) -> StreamingResponse:
    """An answer from memory with numbered citations; 404 `memory.no_evidence` when
    nothing in memory answers the question; 429 `memory.busy` when the answers that may
    run at once are running (they share the deep model with the streams' checks)."""
    filters = filters_of(body.stream_ids, body.since, body.until, body.levels)
    answer = await memory.answer_from_memory(body.question, filters)  # NoEvidence: 404 here
    return StreamingResponse(
        _events(answer),
        media_type=SSE,
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


def parse_sse(text: str) -> list[tuple[str, dict[str, object]]]:
    """The events of a /memory/ask body, for tests and scripts."""
    out: list[tuple[str, dict[str, object]]] = []
    for block in text.split("\n\n"):
        if not block.strip():
            continue
        fields = dict(line.split(": ", 1) for line in block.splitlines())
        try:
            out.append((fields["event"], json.loads(fields["data"])))
        except (KeyError, ValueError, ValidationError) as exc:
            raise ValueError(f"bad event: {block!r}") from exc
    return out
