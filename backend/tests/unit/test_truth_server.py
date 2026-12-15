"""tests/truth_server.py speaks the app's portable readout route: the real registry,
health monitor and decision backend reach it over HTTP and get the truth of each frame
(it stands in for the fast endpoint in `./x e2e`)."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.api.app import create_app
from openspan03.clock import SystemClock
from openspan03.config import Settings
from tests.runtime_support import red_on
from tests.truth_server import Handler
from tests.unit.api_support import RED_Q, Api, clip_fixture  # noqa: F401  # fixture


@pytest.fixture
def server() -> Iterator[str]:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, name="truth-server", daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()
    thread.join(5)


def test_the_app_watches_a_clip_through_the_truth_server(tmp_path: Path, server: str, clip: Path) -> None:
    settings = Settings(fast_url=server, readout_route="openai-logprobs", data_dir=tmp_path)
    with TestClient(create_app(settings, store=InMemoryStore(), clock=SystemClock())) as client:
        api = Api(client, InMemoryStore(), tmp_path, None)  # type: ignore[arg-type]  # no fake backend here
        api.login()
        deadline = time.monotonic() + 30
        fast: dict[str, object] = {}
        while time.monotonic() < deadline:
            fast = next(
                e for e in client.get("/api/v1/system/status").json()["endpoints"] if e["name"] == "fast"
            )
            if fast["state"] == "ready":
                break
            time.sleep(0.2)
        assert fast["state"] == "ready", fast
        sid = api.file_stream(clip)["id"]
        ask = api.add_ask(sid, RED_Q)
        done = api.wait_done(sid)
        assert (done["reason"], done["head_ms"]) == ("end of media", 3800)
        page = client.get(f"/api/v1/runs/{done['run_id']}/decisions").json()
        series = next(s for s in page["series"] if s["ask_id"] == ask["id"])
        fresh = [
            (t, a)
            for t, a, c in zip(series["t_ms"], series["answer"], series["carried"], strict=True)
            if not c
        ]
        assert fresh
        assert all(a == ("yes" if red_on(t) else "no") for t, a in fresh), fresh
