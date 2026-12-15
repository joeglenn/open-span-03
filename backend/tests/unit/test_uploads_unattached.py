"""Uploads that never become a stream (finding 6 of the second review).

If creating the stream fails after the upload (a name clash, a 503) the file stays. Nothing
listed or deleted such uploads and no pass removed them, so a token that can write could fill
the disk with them. Now a maintenance pass deletes the ones older than
`OPENSPAN03_UNATTACHED_UPLOAD_HOURS`, and `DELETE /uploads/{id}` discards one at once. Both
leave an upload that belongs to a stream alone. Runs on PostgreSQL too
(tests/integration/test_uploads_unattached_postgres.py).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.ports.repositories import Store
from tests.unit.api_support import Api, assert_problem, make_api

HERON = Path(__file__).parent.parent / "fixtures" / "camera_trap_heron.webm"
SHORT_H = 0.00002  # 72 ms


@pytest.fixture(name="make_store")
def make_store_fixture() -> Callable[[], Store]:
    return InMemoryStore


@pytest.fixture(name="env")
def env_fixture(tmp_path: Path, make_store: Callable[[], Store]) -> Iterator[Api]:
    store = make_store()
    client, backend = make_api(tmp_path, store, unattached_upload_hours=SHORT_H)
    api = Api(client, store, tmp_path, backend)
    with client:
        api.login()
        yield api


def _stored(api: Api, upload: dict[str, Any]) -> list[Path]:
    """The upload's file on disk (found by size: the stored name is random)."""
    return [p for p in (api.data_dir / "uploads").glob("*.video") if p.stat().st_size == upload["size"]]


def _sweep(api: Api) -> None:
    time.sleep(0.15)  # older than the setting
    maintenance = api.client.app.state.maintenance  # type: ignore[attr-defined]
    portal = api.client.portal
    assert portal is not None
    assert portal.call(maintenance.run_once) is True


def test_an_unattached_upload_is_deleted_by_the_maintenance_pass(env: Api) -> None:
    upload = env.upload(HERON)
    assert len(_stored(env, upload)) == 1
    _sweep(env)
    assert _stored(env, upload) == []
    r = env.client.post("/api/v1/streams", json={"name": "late", "kind": "file", "upload_id": upload["id"]})
    assert_problem(r, 404, "resource.not_found")  # the form then uploads again


def test_an_upload_that_belongs_to_a_stream_is_kept(env: Api) -> None:
    stream = env.file_stream(HERON, name="kept stream")
    env.upload(HERON)
    assert len(list((env.data_dir / "uploads").glob("*.video"))) == 2
    _sweep(env)
    assert len(list((env.data_dir / "uploads").glob("*.video"))) == 1
    assert env.client.get(f"/api/v1/streams/{stream['id']}").status_code == 200
    # the one left is the stream's: sweeping again changes nothing
    _sweep(env)
    assert len(list((env.data_dir / "uploads").glob("*.video"))) == 1


def test_the_pass_is_off_when_the_setting_is_zero(tmp_path: Path, make_store: Callable[[], Store]) -> None:
    store = make_store()
    client, backend = make_api(tmp_path, store, unattached_upload_hours=0)
    api = Api(client, store, tmp_path, backend)
    with client:
        api.login()
        upload = api.upload(HERON)
        _sweep(api)
        assert len(_stored(api, upload)) == 1


def test_discarding_an_unattached_upload(env: Api) -> None:
    upload = env.upload(HERON)
    assert env.client.delete(f"/api/v1/uploads/{upload['id']}").status_code == 204
    assert _stored(env, upload) == []
    assert_problem(env.client.delete(f"/api/v1/uploads/{upload['id']}"), 404, "resource.not_found")


def test_an_upload_of_a_stream_cannot_be_discarded(env: Api) -> None:
    stream = env.file_stream(HERON, name="has a file")
    assert_problem(env.client.delete(f"/api/v1/uploads/{stream['upload']['id']}"), 409, "upload.attached")
    assert len(list((env.data_dir / "uploads").glob("*.video"))) == 1


def test_discarding_needs_a_session(env: Api) -> None:
    upload = env.upload(HERON)
    env.client.cookies.clear()
    assert env.client.delete(f"/api/v1/uploads/{upload['id']}").status_code in {401, 403}


def test_the_pass_does_not_fail_at_start_up(env: Api) -> None:
    """The first maintenance run happens before the upload service exists: that must not
    make /readyz say `maintenance: down` (it did, once, until the 30 s retry)."""
    maintenance = env.client.app.state.maintenance  # type: ignore[attr-defined]
    assert maintenance.failed == set()
    body = env.client.get("/readyz").json()
    assert body["checks"]["maintenance"] == "ok", body
