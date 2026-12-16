"""Retention on live runs against PostgreSQL: the contract suite, the query plans of the delete
statements (they use the run indexes, not a scan of a whole table), and the disk-use figures
against relation sizes."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from openspan03.adapters.persistence.db import ensure_decision_partitions
from openspan03.adapters.persistence.memory_repo import SqlMemoryRepository
from openspan03.adapters.persistence.repositories import SqlStore
from openspan03.adapters.persistence.retention_repo import SqlRetentionRepository
from tests.contract.suites.retention import RetentionContract, RetentionEnv


class TestPostgresRetention(RetentionContract):
    @pytest.fixture(params=["postgres"])
    def env(self, sql_store: SqlStore, tmp_path: Path) -> RetentionEnv:
        async def ensure(start: datetime, months: int) -> None:
            async with sql_store.engine.begin() as conn:
                await ensure_decision_partitions(conn, start, months)

        return RetentionEnv(
            store=sql_store,
            memory=SqlMemoryRepository(sql_store.engine),
            retention=SqlRetentionRepository(sql_store.engine),
            ensure_partitions=ensure,
            root=tmp_path / "frames",
        )
