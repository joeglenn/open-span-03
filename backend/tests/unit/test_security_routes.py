# ruff: noqa: PT018
"""Security review (task 8.3): every route of the OpenAPI schema refuses a request without credentials.

The route list is generated from the app's own schema, so a route added later is covered
without touching this file: it must either need a session or token, or be named in
PUBLIC (with the reason). WebSockets are not in OpenAPI; they are read from the router.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from starlette.websockets import WebSocketDisconnect

from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.api.deps import PUBLIC_PATHS, WS_CLOSE_UNAUTHORIZED
from tests.unit.api_support import Api, api_fixture, make_api, make_store_fixture  # noqa: F401  # fixtures

# The routes that answer without credentials, and why. Nothing else may.
PUBLIC = {
    "/healthz": "liveness probe",
    "/readyz": "readiness probe",
    "/api/v1/auth/status": "tells the sign-in page whether setup is still needed",
    "/api/v1/auth/setup": "first-run setup, needs the setup code",
    "/api/v1/auth/login": "sign-in, rate limited",
}


def _operations(schema: dict[str, Any]) -> list[tuple[str, str]]:
    return [
        (method.upper(), re.sub(r"\{[^}]+\}", "x", path))
        for path, item in schema["paths"].items()
        for method in item
        if method in {"get", "post", "put", "patch", "delete", "head", "options"}
    ]


def _websocket_paths(routes: Any) -> list[str]:
    """Paths of the WebSocket routes, looking into the routers the app includes."""
    found: list[str] = []
    for route in routes:
        inner = getattr(route, "original_router", None)
        if inner is not None:
            found += _websocket_paths(inner.routes)
        elif getattr(route, "methods", None) is None and hasattr(route, "path"):
            found.append(route.path)
    return found


def test_the_public_list_in_the_gate_matches_the_documented_one() -> None:
    assert set(PUBLIC) == set(PUBLIC_PATHS)


def test_every_openapi_route_refuses_a_request_without_credentials(tmp_path: Path) -> None:
    client, _ = make_api(tmp_path, InMemoryStore())
    with client:
        operations = _operations(client.app.openapi())  # type: ignore[attr-defined]
        assert len(operations) > 60  # the schema was really read
        open_routes = []
        for method, path in operations:
            if path in PUBLIC:
                continue
            r = client.request(method, path)
            if r.status_code != 401:
                open_routes.append((method, path, r.status_code))
        assert not open_routes, f"routes that answered without credentials: {open_routes}"


def test_the_interactive_docs_and_unknown_paths_need_credentials_too(tmp_path: Path) -> None:
    client, _ = make_api(tmp_path, InMemoryStore())
    with client:
        for path in ("/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect", "/nonexistent", "/api/v1/"):
            assert client.get(path).status_code == 401, path


def test_every_openapi_route_refuses_a_wrong_token_and_a_wrong_cookie(tmp_path: Path) -> None:
    client, _ = make_api(tmp_path, InMemoryStore())
    with client:
        operations = [(m, p) for m, p in _operations(client.app.openapi()) if p not in PUBLIC]  # type: ignore[attr-defined]
        for headers, cookies in (
            ({"Authorization": "Bearer osp_notatoken"}, {}),
            ({"Authorization": "Basic YWRtaW46YWRtaW4="}, {}),
            ({}, {"openspan03_session": "forged", "__Host-openspan03_session": "forged"}),
        ):
            client.cookies.clear()
            for k, v in cookies.items():
                client.cookies.set(k, v)
            bad = [
                (m, p, r.status_code)
                for m, p in operations
                if (r := client.request(m, p, headers=headers)).status_code != 401
            ]
            assert not bad, bad


def test_every_websocket_refuses_a_connection_without_credentials(tmp_path: Path) -> None:
    client, _ = make_api(tmp_path, InMemoryStore())
    with client:
        sockets = [p for p in _websocket_paths(client.app.routes) if p.startswith("/ws/")]  # type: ignore[attr-defined]
        assert len(sockets) >= 4
        for path in sockets:
            with client.websocket_connect(re.sub(r"\{[^}]+\}", "x", path)) as ws:
                with pytest.raises(WebSocketDisconnect) as closed:
                    ws.receive_json()
                assert closed.value.code == WS_CLOSE_UNAUTHORIZED, path


# --- token scopes (second review) -------------------------------------------------------------
# A read token reads; a write token does everything but manage credentials; only a browser
# session manages tokens and the password. Checked over every route and WebSocket of the app.

CREDENTIAL_ROUTES = ("/api/v1/tokens", "/api/v1/auth/password")


def _tokens(api: Api) -> tuple[dict[str, str], dict[str, str]]:
    made = {
        scope: api.client.post("/api/v1/tokens", json={"name": scope, "scope": scope}).json()["token"]
        for scope in ("read", "write")
    }
    return (
        {"Authorization": f"Bearer {made['read']}"},
        {"Authorization": f"Bearer {made['write']}"},
    )


def _is_read_only_refusal(r: Any) -> bool:
    return bool(r.status_code == 403 and r.json().get("code") == "token.read_only")


def test_a_read_token_is_never_refused_as_read_only_on_a_get_and_a_write_token_never(api: Api) -> None:
    read, write = _tokens(api)
    schema = api.client.app.openapi()  # type: ignore[attr-defined]
    gets = [re.sub(r"\{[^}]+\}", "x", p) for p, item in schema["paths"].items() if "get" in item]
    assert len(gets) > 30
    for path in gets:
        for headers in (read, write):
            r = api.client.get(path, headers=headers)
            assert not _is_read_only_refusal(r), path
            assert r.status_code != 401, path


def test_a_write_token_is_never_refused_as_read_only_anywhere(api: Api) -> None:
    _, write = _tokens(api)
    schema = api.client.app.openapi()  # type: ignore[attr-defined]
    for method, path in _operations(schema):
        if path in PUBLIC:
            continue
        r = api.client.request(method, path, json={}, headers=write)
        assert not _is_read_only_refusal(r), (method, path)
        assert r.status_code != 401, (method, path)


def test_no_token_manages_credentials_and_a_session_does(api: Api) -> None:
    """Token routes and the password change are a browser session's: neither scope of token
    can mint a token, list the others, or change the password (so a read token cannot become a
    write token, and a leaked token cannot lock the admin out)."""
    read, write = _tokens(api)
    schema = api.client.app.openapi()  # type: ignore[attr-defined]
    covered = 0
    for method, path in _operations(schema):
        if not path.startswith(CREDENTIAL_ROUTES):
            continue
        covered += 1
        for headers in (read, write):
            r = api.client.request(method, path, json={"name": "n", "scope": "write"}, headers=headers)
            assert r.status_code == 403, (method, path, r.status_code, r.text)
    assert covered >= 6
    before = api.client.get("/api/v1/tokens").json()
    assert len(before) == 2  # the two made above; nothing was added by the attempts


def test_no_token_saves_resets_or_tests_a_provider_and_a_session_does(api: Api) -> None:
    """Saving a provider sends every frame to the address the caller names, and the test call
    contacts it (a probe of the LAN and loopback): a browser session's, never a token's. Reading
    stays open to both scopes, without keys."""
    read, write = _tokens(api)
    schema = api.client.app.openapi()  # type: ignore[attr-defined]
    changing = [(m, p) for m, p in _operations(schema) if p.startswith("/api/v1/providers") and m != "GET"]
    assert len(changing) == 3, changing  # PUT, DELETE and the test call: the walk really found them
    body = {"url": "http://192.0.2.5:8101", "key": "k-secret", "model": "m"}
    for method, path in changing:
        r = api.client.request(method, path, json=body, headers=write)
        assert r.status_code == 403 and r.json()["code"] == "auth.forbidden", (method, path, r.text)
        assert "providers" in r.json()["detail"], r.text
        assert _is_read_only_refusal(api.client.request(method, path, json=body, headers=read)), (
            method,
            path,
        )
    for headers in (read, write):
        listed = api.client.get("/api/v1/providers", headers=headers)
        assert listed.status_code == 200 and "k-secret" not in listed.text
        assert all(not p["configured"] or p["source"] != "saved" for p in listed.json()["providers"])
    # the session still can, and what the tokens tried left nothing behind
    assert api.client.put("/api/v1/providers/fast", json=body).status_code == 200
    assert api.client.post("/api/v1/providers/fast/test", json={}).status_code != 403
    assert api.client.delete("/api/v1/providers/fast").status_code == 200


def test_a_read_token_leaves_no_trace_in_the_data_through_its_three_posts(api: Api) -> None:
    """compile and memory/ask are allowed to a read token: they must change nothing stored."""
    read, _ = _tokens(api)
    stream = api.client.post(
        "/api/v1/streams", json={"name": "c", "kind": "rtsp", "uri": "rtsp://cam.example/x"}
    ).json()["id"]

    async def snapshot(uow: Any) -> tuple[int, ...]:
        return (
            len(await uow.streams.list_all()),
            len(await uow.asks.list_for_stream(stream)),
            len(await uow.webhooks.list_all()),
            len(await uow.audit.list_recent(limit=1000)),
            len(await uow.runs.list_for_stream(stream)),
        )

    before = api.read(snapshot)
    api.client.post("/api/v1/asks/compile", json={"question": "Is there a person?"}, headers=read)
    api.client.post("/api/v1/memory/ask", json={"question": "what happened?"}, headers=read)
    assert api.read(snapshot) == before


def test_a_read_token_is_refused_the_link_check(api: Api) -> None:
    """resolve-check makes the server fetch an address the caller names: a write action."""
    read, write = _tokens(api)
    r = api.client.post("/api/v1/streams/resolve-check", json={"uri": "http://192.0.2.1/x"}, headers=read)
    assert _is_read_only_refusal(r)
    r = api.client.post("/api/v1/streams/resolve-check", json={"uri": "http://192.0.2.1/x"}, headers=write)
    assert not _is_read_only_refusal(r)


WS_READS = ("/ws/ping", "/ws/runs/x", "/ws/preview/x")


def _ws_code(api: Api, path: str, headers: dict[str, str]) -> int | None:
    """The close code a WebSocket gets when it is refused or ends at once; None: stays open."""
    with api.client.websocket_connect(path, headers=headers) as ws:
        try:
            ws.send_text("x")
            ws.receive_text()
        except WebSocketDisconnect as closed:
            return closed.code
    return None


def test_websockets_by_scope(api: Api) -> None:
    read, write = _tokens(api)
    for path in WS_READS:
        for headers in (read, write):
            assert _ws_code(api, path, headers) not in (WS_CLOSE_UNAUTHORIZED, 4403), path
    # frames in are a write: a read token is closed 4403 and a write token is let through
    # (it then finds no such stream: 4404)
    assert _ws_code(api, "/ws/push/x", read) == 4403
    assert _ws_code(api, "/ws/push/x", write) == 4404
    # every WebSocket path of the app is one of the above (a new one must be put in a list)
    known = {re.sub(r"\{[^}]+\}", "x", p) for p in _websocket_paths(api.client.app.routes)}  # type: ignore[attr-defined]
    assert {p for p in known if p.startswith("/ws/")} == {*WS_READS, "/ws/push/x"}
