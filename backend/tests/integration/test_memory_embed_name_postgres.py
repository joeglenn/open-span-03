"""The memory path against an embedding server that reports its model id the way a real
`llama-server` does: the model file's path without --alias, a name with --alias.

Every other memory test uses a fake embedder with a tidy name; that is how a real install ran
for days without storing one note or vector. Here the registry, the embedder, the note writer,
the backfill and the PostgreSQL repository are the real ones; only the llama-server is faked.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from openspan03.adapters.inference.breaker import CircuitBreaker
from openspan03.adapters.inference.endpoints import Endpoint, EndpointClient, EndpointRegistry
from openspan03.adapters.inference.memory_embedders import RegistryTextEmbedder
from openspan03.adapters.persistence.memory_repo import SqlMemoryRepository
from openspan03.adapters.persistence.repositories import SqlStore
from openspan03.clock import FakeClock
from openspan03.domain.memory import EmbedderId, NoteLevel
from openspan03.ports.memory import MemoryFilters
from openspan03.services.memory_backfill import VectorBackfill
from tests.contract.fake_llama import KEY, FakeLlama
from tests.contract.suites.memory import scene
from tests.unit.test_memory_service import NOTE, Env, settle

T0 = datetime(2026, 6, 1, 8, 0, tzinfo=UTC)
CASES = [
    ("/home/someone/models/open-span-03/node/embed.gguf", "embed.gguf"),  # native node, no --alias
    ("/models/embed.gguf", "embed.gguf"),  # Docker Compose, no --alias
    ("qwen3-embedding-0.6b", "qwen3-embedding-0.6b"),  # with --alias
]


async def embed_registry(model: str) -> EndpointRegistry:
    clock = FakeClock(T0)
    server = FakeLlama(model=model, embed_dim=16)
    client = EndpointClient("embed", "http://embed.test", key=KEY, clock=clock, transport=server.transport())
    endpoint = Endpoint(
        name="embed", kind="llama", required=False, client=client, breaker=CircuitBreaker("embed", clock)
    )
    registry = EndpointRegistry([endpoint], clock=clock)
    await registry.probe("embed")
    return registry


@pytest.mark.parametrize(("reported", "name"), CASES)
async def test_a_note_is_written_with_its_vector_and_found(
    sql_store: SqlStore, reported: str, name: str
) -> None:
    embedder = RegistryTextEmbedder(await embed_registry(reported))
    env = Env()
    repo = SqlMemoryRepository(sql_store.engine)
    env.store, env.repo = sql_store, repo  # type: ignore[assignment]
    env.deps = replace(env.deps, repo=repo, store=sql_store, text_embedder=embedder, image_embedder=None)
    writer, stream_id, run_id = await env.writer()
    for t in (0, 200, 400):
        await env.sample(run_id, t, 9.0)
    await settle(writer)
    await writer.stop()
    assert writer.stats.failed == 0, "the note writer must not drop the note"
    assert writer.stats.written == 1
    notes = await env.repo.recent(stream_id, level=NoteLevel.SCENE, limit=5)
    assert [n.text for n in notes] == [NOTE["text"]]
    identity = EmbedderId(name, 16)
    assert writer.stats.without_text_vector == 0
    assert (await env.repo.vector_backlog(identity)).waiting == 0  # it has its vector
    query = (await embedder.embed_queries(["red van"]))[0]
    hits = await env.repo.search_vector(query, MemoryFilters(), limit=5)
    assert [h.note.text for h in hits] == [NOTE["text"]]


@pytest.mark.parametrize(("reported", "name"), CASES)
async def test_a_note_written_without_a_vector_is_embedded_later(
    sql_store: SqlStore, reported: str, name: str
) -> None:
    from tests.contract.suites.memory import seed_stream  # noqa: PLC0415

    embedder = RegistryTextEmbedder(await embed_registry(reported))
    repo = SqlMemoryRepository(sql_store.engine)
    stream, run_id = await seed_stream(sql_store)
    await repo.add_note(scene(stream.id, "A red van parks at the gate.", T0, run_id=run_id))
    job = VectorBackfill(repo, embedder, FakeClock(T0))
    assert await job.step() == 1.0
    assert await job.step() == 30.0  # nothing left
    status = job.status()
    assert (status.state, status.reason, status.embedder) == ("idle", None, f"{name}#16")
    assert (status.waiting, status.embedded) == (0, 1)
    assert [h.note.text for h in await repo.search_text("red van", MemoryFilters(), limit=5)] == [
        "A red van parks at the gate."
    ]
