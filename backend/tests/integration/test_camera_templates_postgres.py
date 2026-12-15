"""The camera template tests of tests/unit, run against PostgreSQL, and what only a real database shows:
the rollback of a half-made stream, the link stored encrypted, one bad stored row, two creates of
one name at the same moment."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from openspan03.adapters.persistence.repositories import SqlStore
from openspan03.domain.camera_templates import CameraTemplate, TemplateAsk
from openspan03.errors import Conflict
from openspan03.ports.repositories import Store
from tests.unit.api_support import Api, assert_problem
from tests.unit.test_camera_templates import *  # noqa: F403  # the same tests, collected again here
from tests.unit.test_camera_templates import RTSP, URL, make

for _name in ("make_store_fixture",):
    globals().pop(_name, None)


@pytest.fixture(name="make_store")
def postgres_store(sql_store: SqlStore) -> Callable[[], Store]:
    """Every app in a test shares the one migrated, emptied database."""
    return lambda: sql_store


def test_a_link_with_credentials_is_stored_encrypted(api: Api, engine: AsyncEngine) -> None:
    secret = "s3cretpw"
    r = api.client.post(
        f"{URL}/front-door/apply", json={"uri": f"rtsp://viewer:{secret}@cam.example/x", "name": "Cred"}
    )
    assert r.status_code == 201, r.text

    async def column() -> str:
        async with engine.connect() as conn:
            return str(await conn.scalar(text("SELECT uri_encrypted FROM streams WHERE name = 'Cred'")))

    stored = asyncio.run(column())
    assert stored
    assert secret not in stored  # a ciphertext, not the link
    assert "cam.example" not in stored


def test_the_rollback_leaves_no_stream_row_in_the_database(
    tmp_path: Any, make_store: Callable[[], Store], engine: AsyncEngine
) -> None:
    from tests.unit.api_support import make_api  # noqa: PLC0415

    store = make_store()
    client, backend = make_api(tmp_path, store, max_asks_per_stream=2)
    with client:
        Api(client, store, tmp_path, backend).login()
        assert_problem(
            client.post(f"{URL}/front-door/apply", json={"uri": RTSP, "name": "Front"}), 409, "limit.asks"
        )

    async def counts() -> tuple[int, int]:
        async with engine.connect() as conn:
            streams = int(await conn.scalar(text("SELECT count(*) FROM streams")) or 0)
            asks = int(await conn.scalar(text("SELECT count(*) FROM asks")) or 0)
            return streams, asks

    assert asyncio.run(counts()) == (0, 0)


async def test_one_bad_stored_row_does_not_take_the_list_down(
    sql_store: SqlStore, engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    """A row edited by hand, or written by a release with another ask spec, is skipped and logged."""
    good = CameraTemplate.model_validate(
        {"id": "good", "name": "Good", "asks": [TemplateAsk.model_validate(_ask()).model_dump(mode="json")]}
        | {"created_at": "2026-12-15T10:00:00+00:00", "updated_at": "2026-12-15T10:00:00+00:00"}
    )
    async with sql_store.unit_of_work() as uow:
        await uow.camera_templates.add(good)
        await uow.commit()
    bad_spec = _ask()["spec"] | {"bogus": 1}
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO camera_templates (id, name, name_key, description, asks, created_at, updated_at) "  # noqa: E501
                "VALUES ('bad', 'Bad', 'bad', '', CAST(:asks AS jsonb), now(), now())"
            ),
            {"asks": f'[{{"question": "x", "spec": {_json(bad_spec)}}}]'},
        )
    caplog.set_level(logging.WARNING)
    async with sql_store.unit_of_work() as uow:
        assert [t.id for t in await uow.camera_templates.list_all()] == ["good"]
        assert await uow.camera_templates.get("bad") is None
        assert await uow.camera_templates.count() == 2  # the row is still there
    assert "camera template bad" in caplog.text


def test_the_list_route_survives_a_bad_row_and_the_row_can_be_deleted(api: Api, engine: AsyncEngine) -> None:
    made = make(api, name="Mine")

    async def put_bad() -> None:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO camera_templates (id, name, name_key, description, asks, created_at, updated_at) "  # noqa: E501
                    "VALUES ('bad', 'Bad', 'bad', '', CAST(:asks AS jsonb), now(), now())"
                ),
                {"asks": '[{"question": "x", "spec": {"kind": "bool", "bogus": 1}}]'},
            )

    asyncio.run(put_bad())
    r = api.client.get(URL)
    assert r.status_code == 200
    items = r.json()
    assert [t["id"] for t in items[:4]] == [
        "front-door",
        "driveway",
        "yard",
        "shop-office",
    ]  # built-ins always
    assert [t["id"] for t in items[4:]] == [made["id"]]
    assert_problem(api.client.get(f"{URL}/bad"), 404, "resource.not_found")
    assert api.client.delete(f"{URL}/bad").status_code == 204
    assert_problem(api.client.delete(f"{URL}/bad"), 404, "resource.not_found")


async def test_two_creates_of_one_name_at_once_end_in_one_row_and_one_conflict(sql_store: SqlStore) -> None:
    def template(i: int, name: str) -> CameraTemplate:
        return CameraTemplate.model_validate(
            {
                "id": f"t{i}",
                "name": name,
                "asks": [_ask()],
                "created_at": "2026-12-15T10:00:00+00:00",
                "updated_at": "2026-12-15T10:00:00+00:00",
            }
        )

    async def add(i: int, name: str) -> object:
        try:
            async with sql_store.unit_of_work() as uow:
                await uow.camera_templates.add(template(i, name))
                await uow.commit()
        except Conflict as exc:
            return exc
        return "added"

    results = await asyncio.gather(add(1, "Back door"), add(2, "BACK  door"))
    assert sorted(r if isinstance(r, str) else "conflict" for r in results) == ["added", "conflict"]
    async with sql_store.unit_of_work() as uow:
        assert await uow.camera_templates.count() == 1


def _ask() -> dict[str, Any]:
    from tests.unit.test_camera_templates import YES_NO  # noqa: PLC0415

    return {"question": "Is a person visible?", "spec": YES_NO}


def _json(value: object) -> str:
    import json  # noqa: PLC0415

    return json.dumps(value)
