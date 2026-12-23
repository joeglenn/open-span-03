"""Integration tests: a real Open-Span-03 backend (`./x mcp int`: Postgres, the API, a fake model that
answers from the pixels, an RTSP feed looping a real clip) and the real MCP server in a subprocess.

Environment: OPENSPAN03_TEST_API (base URL), OPENSPAN03_SETUP_CODE (first-run code) or
OPENSPAN03_TEST_PASSWORD (already set up), OPENSPAN03_TEST_RTSP (host:port of the RTSP feed),
OPENSPAN03_TEST_OUT (a directory: real tool outputs and example outputs are written there for the docs).
"""

import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

PASSWORD = "correct horse battery"
REPO = Path(__file__).resolve().parents[4]
SRC = Path(__file__).resolve().parents[2] / "src"
# The clip rtsp-feed loops when OPENSPAN03_BENCH_DIR is mounted; without it the feed is a test
# pattern on which the fake model's count never moves.
BENCH_CLIP = Path("/bench/general/clips/gen007.mp4")


@pytest.fixture
def real_clip() -> None:
    """Skip a test whose answers must move with the picture when the real clip is not mounted."""
    if not BENCH_CLIP.exists():
        pytest.skip("needs real footage: OPENSPAN03_BENCH_DIR was not mounted (the feed is a test pattern)")


@pytest.fixture(scope="session")
def api_url() -> str:
    url = os.environ.get("OPENSPAN03_TEST_API")
    if not url:
        pytest.fail("OPENSPAN03_TEST_API is not set: run these tests with ./x mcp int")
    return url.rstrip("/")


@pytest.fixture(scope="session")
def password(api_url: str) -> str:
    """Make sure an admin exists (first-run setup with the code) and return its password."""
    existing = os.environ.get("OPENSPAN03_TEST_PASSWORD")
    if existing:
        return existing
    code = os.environ.get("OPENSPAN03_SETUP_CODE")
    with httpx.Client(base_url=api_url + "/api/v1", timeout=30) as c:
        if code and c.get("/auth/status").json().get("setup_required", True):
            r = c.post("/auth/setup", json={"code": code, "password": PASSWORD})
            assert r.status_code == 201, r.text
    return PASSWORD


@pytest.fixture(scope="session")
def token(api_url: str, password: str) -> Iterator[str]:
    preset = os.environ.get("OPENSPAN03_TEST_TOKEN")
    if preset:
        yield preset
        return
    with httpx.Client(base_url=api_url + "/api/v1", timeout=30) as c:
        assert c.post("/auth/login", json={"username": "admin", "password": password}).status_code == 200
        made = c.post("/tokens", json={"name": f"mcp-test-{uuid.uuid4().hex[:6]}"}).json()
        yield str(made["token"])
        c.delete(f"/tokens/{made['id']}")


@pytest.fixture
def token_file(token: str, tmp_path: Path) -> Path:
    path = tmp_path / "api-token"
    path.write_text(token + "\n")
    path.chmod(0o600)
    return path


@pytest.fixture
def rtsp_url() -> str:
    host = os.environ.get("OPENSPAN03_TEST_RTSP")
    if not host:
        pytest.fail("OPENSPAN03_TEST_RTSP is not set: run these tests with ./x mcp int")
    return f"rtsp://viewer:view-secret@{host}/cam"


@pytest.fixture
def out_dir() -> Path | None:
    value = os.environ.get("OPENSPAN03_TEST_OUT")
    if not value:
        return None
    path = Path(value)
    path.mkdir(parents=True, exist_ok=True)
    return path


@pytest.fixture
def streams_to_delete(api_url: str, token: str) -> Iterator[list[str]]:
    """Streams a test made: stopped and deleted afterwards through the API (the MCP server cannot delete)."""
    ids: list[str] = []
    yield ids
    with httpx.Client(
        base_url=api_url + "/api/v1", timeout=30, headers={"Authorization": f"Bearer {token}"}
    ) as c:
        for sid in ids:
            c.patch(f"/streams/{sid}/monitor", json={"enabled": False})
            c.post(f"/streams/{sid}/stop")
            for _ in range(20):
                if c.delete(f"/streams/{sid}").status_code in (204, 404):
                    break
                import time

                time.sleep(0.5)
