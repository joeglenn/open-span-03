"""The memory repository contract against the in-memory fake."""

from __future__ import annotations

from datetime import datetime

import pytest

from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.persistence.memory_fake import InMemoryMemoryRepository
from tests.contract.suites.memory import MemoryEnv, MemoryRepositoryContract


class TestFakeMemoryRepository(MemoryRepositoryContract):
    @pytest.fixture(params=["fake"])
    def env(self) -> MemoryEnv:
        store = InMemoryStore()

        async def no_partitions(start: datetime, months: int) -> None:
            return None

        return MemoryEnv(store=store, repo=InMemoryMemoryRepository(store), ensure_partitions=no_partitions)
