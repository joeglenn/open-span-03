"""The route, memory route and WebSocket tests of tests/unit, run against PostgreSQL.

Keyset paging, the GROUP BY downsampling (mode(), avg, bool_or), the nearest-frame
lookup, the uploads table and the run row written in the background only show their
SQL behaviour here.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from sqlalchemy import text

from openspan03.adapters.persistence.repositories import SqlStore
from openspan03.ports.repositories import Store, UnitOfWork
from tests.unit.api_support import RED_Q, Api
from tests.unit.test_api_answers import *  # noqa: F403
from tests.unit.test_api_asks_polish import *  # noqa: F403
from tests.unit.test_api_memory import *  # noqa: F403
from tests.unit.test_api_routes import *  # noqa: F403  # the same tests, collected again here
from tests.unit.test_api_stream_list import *  # noqa: F403
from tests.unit.test_security_fuzz import *  # noqa: F403  # hostile input against SQL as well
from tests.unit.test_token_scope import *  # noqa: F403
from tests.unit.test_ws_runs import *  # noqa: F403

# These build their own in-memory app (auth, settings variants) or test pure units.
for _name in (
    "test_every_route_needs_auth",
    "test_upload_over_the_cap_is_refused_while_streaming",
    "test_only_the_upload_route_is_exempt_from_the_body_cap",
    "test_upload_framing_is_bounded_and_counted",
    "test_needs_auth_4401",
    "test_memory_routes_need_auth",
    "test_outbox_latest_wins_for_beats_and_keeps_events",
    "test_outbox_is_bounded",
    "test_outbox_get_waits",
    "test_a_send_that_hangs_is_a_slow_consumer",
    "test_replay_beats_carry_order_and_events",
    "make_store_fixture",  # replaced below
):
    del globals()[_name]


@pytest.fixture(name="make_store")
def postgres_store(sql_store: SqlStore) -> Callable[[], Store]:
    """Every app in a test shares the one migrated, emptied database."""
    return lambda: sql_store


def test_an_install_that_stored_an_infinite_cooldown_can_read_and_delete_the_ask(api: Api) -> None:
    """Before such numbers were refused, Infinity was stored as null and every read of it failed."""
    c = api.client
    sid = c.post(
        "/api/v1/streams", json={"name": "cam", "kind": "rtsp", "uri": "rtsp://cam.example/x"}
    ).json()["id"]
    ask = api.add_ask(sid, RED_Q)

    async def poison(uow: UnitOfWork) -> None:
        rule = '{"on": "yes", "min_duration_s": null, "cooldown_s": null}'
        await uow.connection.execute(  # type: ignore[attr-defined]  # the SQL unit of work
            text("UPDATE asks SET spec = jsonb_set(spec, '{alert}', CAST(:rule AS jsonb))"), {"rule": rule}
        )

    api.write(poison)
    for path in ("/monitors", "/streams?include=asks", f"/streams/{sid}/asks", f"/streams/{sid}/answers"):
        assert c.get(f"/api/v1{path}").status_code == 200, path
    read = c.get(f"/api/v1/streams/{sid}/asks/{ask['id']}").json()["spec"]["alert"]
    assert read == {"on": "yes", "min_duration_s": 0.0, "cooldown_s": 60.0}
    assert c.delete(f"/api/v1/streams/{sid}/asks/{ask['id']}").status_code == 204
