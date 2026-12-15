"""The events feed's page size is bounded by the route (the repository takes the limit)."""

from __future__ import annotations

from tests.unit.api_support import Api, api_fixture, assert_problem, make_store_fixture  # noqa: F401


def test_limit_is_enforced(api: Api) -> None:
    c = api.client
    assert c.get("/api/v1/events", params={"limit": 200}).status_code == 200
    assert_problem(c.get("/api/v1/events", params={"limit": 201}), 422, "request.invalid")
    assert_problem(c.get("/api/v1/events", params={"limit": 0}), 422, "request.invalid")
    assert_problem(c.get("/api/v1/events", params={"cursor": "not-a-cursor"}), 422, "request.invalid")
