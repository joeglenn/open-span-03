"""The memory repository contract against PostgreSQL, plus what only SQL has (indexes)."""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from openspan03.adapters.persistence.db import ensure_decision_partitions
from openspan03.adapters.persistence.memory_repo import SqlMemoryRepository, index_name
from openspan03.adapters.persistence.repositories import SqlStore
from openspan03.domain.memory import EmbedderId
from openspan03.ports.memory import MemoryFilters
from tests.contract.suites.memory import T0, MemoryEnv, MemoryRepositoryContract, scene, seed_stream, vec


class TestPostgresMemoryRepository(MemoryRepositoryContract):
    @pytest.fixture(params=["postgres"])
    def env(self, sql_store: SqlStore) -> MemoryEnv:
        async def ensure(start: datetime, months: int) -> None:
            async with sql_store.engine.begin() as conn:
                await ensure_decision_partitions(conn, start, months)

        return MemoryEnv(
            store=sql_store, repo=SqlMemoryRepository(sql_store.engine), ensure_partitions=ensure
        )


async def _indexes(engine: AsyncEngine) -> dict[str, str]:
    async with engine.connect() as conn:
        rows = await conn.execute(
            text("SELECT indexname, indexdef FROM pg_indexes WHERE indexname LIKE 'ixv_%'")
        )
        return {r.indexname: r.indexdef for r in rows}


async def test_one_hnsw_index_per_embedder(sql_store: SqlStore) -> None:
    repo = SqlMemoryRepository(sql_store.engine)
    s, _ = await seed_stream(sql_store)
    a, b = EmbedderId("text-a", 4), EmbedderId("text-b", 3)
    await repo.add_note(scene(s.id, "one", T0), vec(1, 0, 0, 0, embedder=a))
    await repo.add_note(scene(s.id, "two", T0), vec(1, 0, 0, embedder=b))
    indexes = await _indexes(sql_store.engine)
    for embedder, dim in ((a, 4), (b, 3)):
        definition = indexes[index_name("memory_note_vectors", embedder)]
        assert "hnsw" in definition
        assert f"vector({dim})" in definition
        assert embedder.name in definition
    # A second repository (another process) finds them and creates nothing new.
    await SqlMemoryRepository(sql_store.engine).add_note(
        scene(s.id, "three", T0), vec(0, 1, 0, 0, embedder=a)
    )
    assert len(await _indexes(sql_store.engine)) == len(indexes)
    hits = await repo.search_vector(vec(1, 0, 0, 0, embedder=a), MemoryFilters(), limit=5)
    assert [h.note.text for h in hits] == ["one", "three"]
