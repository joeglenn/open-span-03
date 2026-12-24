"""Deleting a camera or an ask with weeks of readings takes longer than an API statement may (PostgreSQL)."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from sqlalchemy import text

from openspan03.adapters.persistence.crypto import SecretBox
from openspan03.adapters.persistence.db import DbLimits, make_engine
from openspan03.adapters.persistence.repositories import SqlStore
from openspan03.ports.repositories import Store
from tests.integration.conftest import KEY, database_url
from tests.unit.api_support import RED_Q, Api, api_fixture, assert_problem, clip_fixture  # noqa: F401  # fixtures

LIMITS = DbLimits(statement_s=0.4, command_s=2.0, lock_s=0.4)
SLOW = """CREATE OR REPLACE FUNCTION slow_delete() RETURNS trigger LANGUAGE plpgsql AS
          $$ BEGIN PERFORM pg_sleep(1); RETURN OLD; END $$"""


@pytest.fixture(name="make_store")
def postgres_store(sql_store: SqlStore) -> Callable[[], Store]:
    return lambda: sql_store


@pytest.fixture
def slow(api: Api) -> Iterator[Api]:
    """The app as it is deployed: its routes have a store with time limits. Each delete takes 1 s."""

    def run(*statements: str) -> None:
        async def execute(uow: Any) -> None:
            for statement in statements:
                await uow.connection.execute(text(statement))

        api.write(execute)

    tables = ("streams", "asks")
    run(
        SLOW,
        *(
            f"CREATE TRIGGER slow BEFORE DELETE ON {t} FOR EACH ROW EXECUTE FUNCTION slow_delete()"
            for t in tables
        ),
    )
    app: Any = api.client.app
    app.state.store = SqlStore(make_engine(database_url(), limits=LIMITS), SecretBox(KEY), limits=LIMITS)
    yield api
    assert api.client.portal is not None
    api.client.portal.call(app.state.store.close)
    run(*(f"DROP TRIGGER slow ON {t}" for t in tables))


def camera(api: Api) -> tuple[str, str]:
    r = api.client.post("/api/v1/streams", json={"name": "yard", "kind": "push"})
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    return sid, api.add_ask(sid, RED_Q)["id"]


def test_a_delete_may_take_longer_than_an_api_statement(slow: Api) -> None:
    sid, ask_id = camera(slow)
    r = slow.client.delete(f"/api/v1/streams/{sid}/asks/{ask_id}")
    assert r.status_code == 204, r.text
    slow.add_ask(sid, RED_Q)
    r = slow.client.delete(f"/api/v1/streams/{sid}")  # the camera, then its ask: 2 s
    assert r.status_code == 204, r.text
    assert slow.client.get("/api/v1/streams").json() == []


def test_requests_for_a_camera_that_is_being_deleted_wait_and_find_it_gone(slow: Api) -> None:
    sid, ask_id = camera(slow)
    url = f"/api/v1/streams/{sid}"
    with ThreadPoolExecutor(5) as pool:
        first = pool.submit(slow.client.delete, url)
        time.sleep(0.5)
        waiting = [
            pool.submit(slow.client.delete, url),
            pool.submit(slow.client.post, f"{url}/asks", json={"question": RED_Q}),
            pool.submit(slow.client.patch, f"{url}/asks/{ask_id}", json={"enabled": False}),
            pool.submit(slow.client.post, f"{url}/start", json={}),
        ]
        started = time.monotonic()
        assert slow.client.get(url).status_code == 200  # reading does not wait
        assert time.monotonic() - started < 0.4
        assert not first.done()
        assert first.result().status_code == 204
        for request in waiting:
            assert_problem(request.result(), 404, "resource.not_found")
