"""deploy/check-memory-vectors.py (run by deploy/smoke.sh with a token) fails unless the notes
get their vectors."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[3] / "deploy"
CHECK = DEPLOY / "check-memory-vectors.py"


def run_check(status: dict[str, object] | int, *, bearer: str | None = "t") -> tuple[int, str]:
    seen: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen.append(self.headers.get("Authorization", ""))
            body = json.dumps(status if isinstance(status, dict) else {}).encode()
            self.send_response(status if isinstance(status, int) else 200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    env = {k: v for k, v in os.environ.items() if k != "OPENSPAN03_SMOKE_TOKEN"}
    if bearer is not None:
        env["OPENSPAN03_SMOKE_TOKEN"] = bearer
    try:
        result = subprocess.run(  # noqa: S603
            [sys.executable, str(CHECK), f"http://127.0.0.1:{server.server_port}"],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    finally:
        server.shutdown()
    if bearer is not None and isinstance(status, dict):
        assert seen == [f"Bearer {bearer}"]
    return result.returncode, (result.stdout + result.stderr).strip()


def vectors(state: str, **more: object) -> dict[str, object]:
    return {"memory_vectors": {"state": state, "waiting": 0, "reason": None, "last_error": None, **more}}


@pytest.mark.parametrize("state", ["idle", "working", "off"])
def test_healthy_states_pass(state: str) -> None:
    code, line = run_check(vectors(state))
    assert code == 0, line
    assert state in line


def test_a_blocked_backfill_fails_with_its_reason_and_what_to_set() -> None:
    code, line = run_check(
        vectors(
            "blocked",
            reason="embedder_identity_refused",
            last_error="Start the embedding server with --alias",
        )
    )
    assert code == 1
    for part in ("blocked", "embedder_identity_refused", "--alias"):
        assert part in line


@pytest.mark.parametrize("state", ["backing_off", "waiting_for_embedder"])
def test_a_failing_or_absent_embedder_fails(state: str) -> None:
    assert run_check(vectors(state, waiting=3, reason="embedder_error"))[0] == 1


def test_a_status_without_the_block_passes_and_an_unreadable_one_does_not() -> None:
    assert run_check({"version": "x"})[0] == 0
    assert run_check(500)[0] == 2
    assert run_check(vectors("idle"), bearer=None)[0] == 2


def test_smoke_runs_it_only_with_a_token() -> None:
    text = (DEPLOY / "smoke.sh").read_text()
    assert 'if [ -n "${OPENSPAN03_SMOKE_TOKEN:-}" ]' in text
    assert "check-memory-vectors.py" in text
