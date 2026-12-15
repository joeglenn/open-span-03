"""The unattached-upload tests of tests/unit, run against PostgreSQL (the SQL that finds them)."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from openspan03.adapters.persistence.repositories import SqlStore
from openspan03.ports.repositories import Store
from tests.unit.test_uploads_unattached import *  # noqa: F403  # the same tests, collected again here


@pytest.fixture(name="make_store")
def postgres_store(sql_store: SqlStore) -> Callable[[], Store]:
    """Every app in a test shares the one migrated, emptied database."""
    return lambda: sql_store
