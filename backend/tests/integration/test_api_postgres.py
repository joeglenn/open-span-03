"""The API tests of tests/unit/test_api.py, run against PostgreSQL.

The SQL unit of work (commit, then a new transaction), the session touch and the
constraints behind setup and tokens only show up here.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from openspan03.adapters.persistence.repositories import SqlStore
from openspan03.ports.repositories import Store
from tests.unit.test_api import *  # noqa: F403  # the same tests, collected again here

# These build an in-memory store on purpose (a dead database, settings variants): one run is enough.
for _name in (
    "test_readyz_is_503_while_the_database_is_down",
    "test_database_down_inside_the_gate_is_503",
    "test_startup_survives_a_dead_database",
    "test_setup_code_is_written_even_when_partitions_fail",
    "test_trusted_origins_setting",
    "test_secure_cookie_uses_the_host_prefix",
    "test_create_app_from_environment",
    "test_body_limit_refuses_a_content_length_that_is_not_a_number",
    "test_auth_service_owns_its_fallback_pool_and_runs_file_io_there",
    "make_store",  # replaced below
):
    del globals()[_name]


@pytest.fixture(name="make_store")
def postgres_store(sql_store: SqlStore) -> Callable[[], Store]:
    """Every app in a test shares the one migrated, emptied database."""
    return lambda: sql_store
