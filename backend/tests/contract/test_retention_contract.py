"""Retention on live runs: the contract suite against the in-memory fakes."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.persistence.memory_fake import InMemoryMemoryRepository
from openspan03.adapters.persistence.retention_fake import InMemoryRetentionRepository
from tests.contract.suites.retention import (
    RetentionBudgetContract,
    RetentionContract,
    RetentionEnv,
    RetentionPartitionDropContract,
    RetentionReadersContract,
    RetentionSafetyContract,
    RetentionUnackedAlertsContract,
    RetentionWaitStoppedContract,
)


class TestFakeRetention(
    RetentionContract,
    RetentionReadersContract,
    RetentionBudgetContract,
    RetentionSafetyContract,
    RetentionWaitStoppedContract,
    RetentionPartitionDropContract,
    RetentionUnackedAlertsContract,
):
    @pytest.fixture(params=["fake"])
    def env(self, tmp_path: Path) -> RetentionEnv:
        store = InMemoryStore()

        async def no_partitions(start: datetime, months: int) -> None:
            return None

        return RetentionEnv(
            store=store,
            memory=InMemoryMemoryRepository(store),
            retention=InMemoryRetentionRepository(store),
            ensure_partitions=no_partitions,
            root=tmp_path / "frames",
        )
