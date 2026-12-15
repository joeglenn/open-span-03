"""Security review (task 8.3): the secret parts of a stream address (password, query token) and the
webhook secret never leave through the API: not in JSON bodies, status texts, WebSocket
messages, metrics or the problem documents of failed requests."""

from __future__ import annotations

import json
import time
from typing import Any

import pytest

from tests.unit.api_support import RED_Q, Api, receive_json
from tests.unit.test_api_live import live  # noqa: F401  # fixture

PASSWORD = "S3cretPw99xyz"
TOKEN = "Tok3nValue77abc"
URI = f"rtsp://admin:{PASSWORD}@camera.example.test:554/live/ch1?auth={TOKEN}"


def dump(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value)


def test_stream_secrets_stay_out_of_every_response(live: Api) -> None:  # noqa: F811
    c = live.client
    created = c.post("/api/v1/streams", json={"name": "porch", "kind": "rtsp", "uri": URI})
    assert created.status_code == 201, created.text
    sid = created.json()["id"]
    live.add_ask(sid, RED_Q)
    seen: list[tuple[str, str]] = [("create", created.text)]
    run = c.post(f"/api/v1/streams/{sid}/start")
    seen.append(("start", run.text))
    with c.websocket_connect(f"/ws/runs/{run.json()['run_id']}") as ws:
        # the name does not resolve: the source degrades with a reason; read what the socket says
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            message = receive_json(ws)
            seen.append(("ws", dump(message)))
            if message.get("type") == "status" and message.get("state") in {"degraded", "failed"}:
                break
    for path in (
        "/api/v1/streams",
        f"/api/v1/streams/{sid}",
        f"/api/v1/streams/{sid}/status",
        f"/api/v1/streams/{sid}/runs",
        f"/api/v1/runs/{run.json()['run_id']}",
        f"/api/v1/streams/{sid}/asks",
        "/api/v1/system/status",
        "/api/v1/events",
        "/api/v1/monitors",
        "/metrics",
        f"/api/v1/streams/{sid}/media",  # not a file stream: a problem document
    ):
        seen.append((path, c.get(path).text))
    patched = c.patch(f"/api/v1/streams/{sid}", json={"name": "porch 2"})
    seen.append(("patch", patched.text))
    # a refused address is quoted in the problem: without its secret parts
    bad = c.post(
        "/api/v1/streams",
        json={"name": "x", "kind": "rtsp", "uri": f"rtsp://u:{PASSWORD}@169.254.169.254/x?auth={TOKEN}"},
    )
    seen.append(("refused", bad.text))
    checked = c.post(
        "/api/v1/streams/resolve-check", json={"uri": f"http://u:{PASSWORD}@169.254.169.254/x?a={TOKEN}"}
    )
    seen.append(("resolve-check", checked.text))
    leaks = [(where, secret) for where, text in seen for secret in (PASSWORD, TOKEN) if secret in text]
    assert not leaks, leaks


def test_a_webhook_secret_is_shown_once_and_its_url_without_query(live: Api) -> None:  # noqa: F811
    c = live.client
    made = c.post(
        "/api/v1/webhooks", json={"name": "ops", "url": f"https://hooks.example.com/in?key={TOKEN}"}
    )
    assert made.status_code == 201, made.text
    secret = made.json()["secret"]
    hid = made.json()["id"]
    texts = [
        c.get("/api/v1/webhooks").text,
        c.get(f"/api/v1/webhooks/{hid}").text,
        c.get(f"/api/v1/webhooks/{hid}/deliveries").text,
        c.get("/api/v1/dead-letters").text,
        c.patch(f"/api/v1/webhooks/{hid}", json={"name": "ops2"}).text,
        c.post(f"/api/v1/webhooks/{hid}/test").text,
        c.get("/api/v1/system/status").text,
    ]
    for text in texts:
        assert secret not in text
        assert TOKEN not in text


@pytest.mark.parametrize("path", ["/api/v1/streams/nope", "/api/v1/runs/nope", "/nope"])
def test_errors_carry_no_traceback_or_internal_path(live: Api, path: str) -> None:  # noqa: F811
    text = live.client.get(path).text
    assert "Traceback" not in text
    assert "/src/" not in text
    assert "site-packages" not in text
