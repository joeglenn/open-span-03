"""The repository contract suite against PostgreSQL, plus storage details only SQL has."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from openspan03.adapters.persistence.crypto import SecretBox
from openspan03.adapters.persistence.db import make_engine
from openspan03.adapters.persistence.repositories import SqlStore
from openspan03.domain.models import Webhook
from openspan03.errors import DatabaseUnavailable
from openspan03.ports.repositories import Store
from tests.contract.suites.repositories import RepositoryContract, stream
from tests.integration.conftest import KEY


class TestPostgresRepositories(RepositoryContract):
    @pytest.fixture(params=["postgres"])
    def store(self, sql_store: SqlStore) -> Store:
        return sql_store


async def test_stream_uri_and_webhook_secret_encrypted_at_rest(sql_store: SqlStore) -> None:
    s = stream(uri="rtsp://admin:hunter2@camera.example/live")
    hook = Webhook(
        id="w1", name="ops", url="https://h.example", secret="s3cr3t-hmac", created_at=s.created_at
    )
    async with sql_store.unit_of_work() as u:
        await u.streams.add(s)
        await u.webhooks.add(hook)
        await u.commit()
    async with sql_store.engine.connect() as conn:
        raw_uri = await conn.scalar(text("SELECT uri_encrypted FROM streams"))
        raw_secret = await conn.scalar(text("SELECT secret_encrypted FROM webhooks"))
    assert raw_uri
    assert "hunter2" not in raw_uri
    assert "camera.example" not in raw_uri
    assert "s3cr3t" not in raw_secret
    async with sql_store.unit_of_work() as u:
        assert (await u.streams.get(s.id)) == s


async def test_ping_fails_when_database_unreachable() -> None:
    store = SqlStore(make_engine("postgresql://nobody:x@127.0.0.1:1/none"), SecretBox(KEY))
    with pytest.raises(DatabaseUnavailable):  # connection refused: the coded error, as for the API
        await store.ping()
    await store.close()
