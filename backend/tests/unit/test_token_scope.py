"""API token scope: a `read` token may only read, enforced in one place (AuthGate)."""

from __future__ import annotations

import re
from typing import Any

import pytest
from starlette.websockets import WebSocketDisconnect

from openspan03.api.deps import PUBLIC_PATHS, READ_TOKEN_SAFE_POSTS
from tests.unit.api_support import (  # noqa: F401  # fixtures
    Api,
    api_fixture,
    assert_problem,
    make_store_fixture,
)

_METHODS = ("post", "put", "patch", "delete")


def _make_token(api: Api, scope: str | None) -> dict[str, str]:
    body: dict[str, Any] = {"name": f"t-{scope}"}
    if scope is not None:
        body["scope"] = scope
    r = api.client.post("/api/v1/tokens", json=body)
    assert r.status_code == 201, r.text
    assert r.json()["scope"] == (scope or "write")
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_scope_defaults_to_write_and_is_listed(api: Api) -> None:
    _make_token(api, None)
    _make_token(api, "read")
    listed = api.client.get("/api/v1/tokens").json()
    assert [t["scope"] for t in listed] == ["write", "read"]
    assert api.client.post("/api/v1/tokens", json={"name": "x", "scope": "admin"}).status_code == 422


def test_a_read_token_reads_and_a_write_token_writes(api: Api) -> None:
    read, write = _make_token(api, "read"), _make_token(api, "write")
    body = {"name": "from a token", "kind": "rtsp", "uri": "rtsp://cam.example/x"}
    assert api.client.get("/api/v1/streams", headers=read).status_code == 200
    assert api.client.get("/api/v1/system/status", headers=read).status_code == 200
    problem = assert_problem(
        api.client.post("/api/v1/streams", json=body, headers=read), 403, "token.read_only"
    )
    assert "read-only" in problem["detail"]
    assert api.client.post("/api/v1/streams", json=body, headers=write).status_code == 201


def test_me_says_the_scope_of_the_credential(api: Api) -> None:
    read, write = _make_token(api, "read"), _make_token(api, "write")
    assert api.client.get("/api/v1/auth/me", headers=read).json()["scope"] == "read"
    assert api.client.get("/api/v1/auth/me", headers=write).json()["scope"] == "write"
    assert api.client.get("/api/v1/auth/me").json()["scope"] == "write"  # the browser session


def test_a_read_token_cannot_manage_tokens_either(api: Api) -> None:
    read = _make_token(api, "read")
    assert_problem(
        api.client.post("/api/v1/tokens", json={"name": "y"}, headers=read), 403, "token.read_only"
    )


def test_no_mutating_route_of_the_schema_accepts_a_read_token(api: Api) -> None:
    """Every non-GET operation of the OpenAPI schema is refused with `token.read_only`,
    except the listed safe POSTs (they change nothing) and the public paths (no token
    is looked at there)."""
    read = _make_token(api, "read")
    schema = api.client.app.openapi()  # type: ignore[attr-defined]
    refused, passed = [], []
    for path, item in schema["paths"].items():
        for method in _METHODS:
            if method not in item:
                continue
            url = re.sub(r"\{[^}]+\}", "x", path)
            r = api.client.request(method.upper(), url, json={}, headers=read)
            is_read_only = r.status_code == 403 and r.json().get("code") == "token.read_only"
            if url in PUBLIC_PATHS:
                assert not is_read_only, url
            elif url in READ_TOKEN_SAFE_POSTS:
                assert method == "post"
                assert not is_read_only, url
                passed.append(url)
            else:
                assert is_read_only, f"{method.upper()} {path} answered {r.status_code} to a read token"
                refused.append((method, path))
    assert len(refused) >= 25  # the walk really covered the write routes
    assert sorted(passed) == sorted(READ_TOKEN_SAFE_POSTS)  # and every safe route exists


def test_the_safe_list_is_exactly_these_two_posts() -> None:
    assert {"/api/v1/asks/compile", "/api/v1/memory/ask"} == READ_TOKEN_SAFE_POSTS


def test_a_read_token_may_listen_but_not_push_frames(api: Api) -> None:
    read = _make_token(api, "read")
    with (
        pytest.raises(WebSocketDisconnect) as info,
        api.client.websocket_connect("/ws/push/abc", headers=read) as ws,
    ):
        ws.receive_json()
    assert info.value.code == 4403


def test_a_write_token_cannot_change_or_test_providers_but_reads_them(api: Api) -> None:
    write = _make_token(api, "write")
    body = {"url": "http://192.0.2.5:8101"}
    for method, url in (
        ("PUT", "/api/v1/providers/fast"),
        ("DELETE", "/api/v1/providers/fast"),
        ("POST", "/api/v1/providers/fast/test"),
    ):
        assert_problem(api.client.request(method, url, json=body, headers=write), 403, "auth.forbidden")
    assert api.client.get("/api/v1/providers", headers=write).status_code == 200
