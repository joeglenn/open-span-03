"""Security review (task 8.3): hostile values in every path parameter, query parameter and request
body of every route of the OpenAPI schema never produce a server error, a stack trace or a file
from outside the data directory.

Generated from the app's own schema, like test_security_routes.py, so a route added later is
covered at once. An answer of 500 is a bug (an unhandled input), and for the caller of an
authenticated route it is also a way to fill the logs and tie up workers.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import quote

import pytest

from tests.unit.api_support import Api, api_fixture, make_store_fixture  # noqa: F401  # fixtures

HOSTILE_STRINGS = [
    "../../../../etc/passwd",
    "..%2f..%2f..%2fetc%2fpasswd",
    "%2e%2e/%2e%2e/secret.key",
    "a" * 5000,
    "\u0000",
    "' OR 1=1 --",
    "1; DROP TABLE streams;--",
    "{{7*7}}${7*7}",
    "<script>alert(1)</script>",
    "-1",
    "99999999999999999999999",
    "NaN",
    "😀" * 40,
]
HOSTILE_BODIES: list[Any] = [
    {},
    [],
    "text",
    None,
    {"name": "x" * 100_000},
    {"question": "q" * 100_000},
    {"uri": "file:///etc/passwd", "kind": "http", "name": "n"},
    {"spec": {"probe": "p", "options": []}},
    {"url": "http://169.254.169.254/", "name": "n"},
    {"__proto__": {"admin": True}, "constructor": 1},
]
SKIP = {("POST", "/api/v1/auth/logout"), ("POST", "/api/v1/auth/password")}  # would end this test's session


def _operations(schema: dict[str, Any]) -> list[tuple[str, str, list[dict[str, Any]]]]:
    out = []
    for path, item in schema["paths"].items():
        for method, op in item.items():
            if method in {"get", "post", "put", "patch", "delete"}:
                out.append((method.upper(), path, op.get("parameters", [])))
    return out


def _fill(path: str, value: str) -> str:
    out = path
    while "{" in out:
        start, end = out.index("{"), out.index("}")
        out = out[:start] + quote(value, safe="%") + out[end + 1 :]
    return out


def _check(method: str, path: str, r: Any) -> None:
    text = r.text
    assert r.status_code < 500, f"{method} {path}: {r.status_code} {text[:300]}"
    assert "Traceback" not in text, (method, path)
    assert "root:x:" not in text, (method, path)
    assert "-----BEGIN" not in text, (method, path)


def test_hostile_path_and_query_values_never_cause_a_server_error(api: Api) -> None:
    operations = _operations(api.client.app.openapi())  # type: ignore[attr-defined]
    assert len(operations) > 60
    for method, path, params in operations:
        if (method, path) in SKIP or path.startswith("/ws"):
            continue
        query_names = [p["name"] for p in params if p["in"] == "query"]
        for value in HOSTILE_STRINGS:
            url = _fill(path, value)
            query = dict.fromkeys(query_names, value)
            r = api.client.request(method, url, params=query)
            _check(method, f"{url[:80]} {list(query)}", r)


@pytest.mark.parametrize("body_index", range(len(HOSTILE_BODIES)))
def test_hostile_bodies_never_cause_a_server_error(api: Api, body_index: int) -> None:
    body = HOSTILE_BODIES[body_index]
    for method, path, _ in _operations(api.client.app.openapi()):  # type: ignore[attr-defined]
        if method == "GET" or (method, path) in SKIP or path.endswith("/uploads"):
            continue
        url = _fill(path, "nope")
        r = api.client.request(
            method, url, content=json.dumps(body), headers={"Content-Type": "application/json"}
        )
        _check(method, url, r)
        r = api.client.request(
            method, url, content=b"\xff\xfe{not json", headers={"Content-Type": "application/json"}
        )
        _check(method, url, r)
