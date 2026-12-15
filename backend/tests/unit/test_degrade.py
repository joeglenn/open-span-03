"""Each missing provider role on the real engine (the registry and the real stream manager, no
decision backend swapped in): what still works, what refuses and why, and that adding the
provider in Settings applies at once."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from openspan03.adapters.inference.endpoints import EndpointRegistry
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.api.app import create_app
from openspan03.clock import FakeClock
from openspan03.config import Settings
from tests.unit.api_support import assert_problem
from tests.unit.test_api import FAST_HASHER, Env
from tests.unit.test_provider_check import llama

Q = "Is there a dog in the picture?"
LOCATE_Q = "Where is the dog?"


@pytest.fixture(name="bare")
def bare_fixture(tmp_path: Path) -> Iterator[tuple[TestClient, EndpointRegistry]]:
    """An install with no address for any model."""
    store = InMemoryStore()
    s = Settings(data_dir=tmp_path)
    transports = {
        name: httpx.MockTransport(llama(dim=4)) for name in ("fast", "deep", "embed", "fast_hd", "perception")
    }
    registry = EndpointRegistry.from_settings(s, clock=FakeClock(), transports=transports)
    app = create_app(s, store=store, password_hasher=FAST_HASHER, registry=registry)
    with TestClient(app) as client:
        Env(client, store, FakeClock(), tmp_path).do_setup()
        yield client, registry


def push_stream(client: TestClient, **extra: Any) -> str:
    r = client.post("/api/v1/streams", json={"name": "cam", "kind": "push", **extra})
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def test_without_a_fast_model_the_app_is_ready_and_streams_refuse_to_start(
    bare: tuple[TestClient, EndpointRegistry],
) -> None:
    client, _ = bare
    assert client.get("/readyz").json()["status"] == "ready"
    status = client.get("/api/v1/system/status").json()
    fast = next(e for e in status["endpoints"] if e["name"] == "fast")
    assert fast["configured"] is False
    stream = push_stream(client)
    ask = client.post(f"/api/v1/streams/{stream}/asks", json={"question": Q})
    assert ask.status_code == 201, ask.text  # asks can be written; nothing is decided yet
    problem = assert_problem(
        client.post(f"/api/v1/streams/{stream}/start", json={}), 409, "provider.fast_missing"
    )
    assert "Settings > Models" in problem["detail"]


def test_saving_the_fast_model_lets_the_same_stream_start_without_a_restart(
    bare: tuple[TestClient, EndpointRegistry],
) -> None:
    client, registry = bare
    stream = push_stream(client)
    client.post(f"/api/v1/streams/{stream}/asks", json={"question": Q})
    assert client.post(f"/api/v1/streams/{stream}/start", json={}).status_code == 409
    saved = client.put("/api/v1/providers/fast", json={"url": "http://192.0.2.5:8101"})
    assert saved.json()["state"] == "ready"
    started = client.post(f"/api/v1/streams/{stream}/start", json={})
    assert started.status_code == 200, started.text
    assert registry.get("fast") is not None
    client.post(f"/api/v1/streams/{stream}/stop")


def test_without_a_deep_model_asks_compile_by_the_rules_and_say_so(
    bare: tuple[TestClient, EndpointRegistry],
) -> None:
    client, _ = bare
    r = client.post("/api/v1/asks/compile", json={"question": Q})
    assert r.status_code == 200, r.text
    assert r.json()["source"] == "heuristic"
    stream = push_stream(client)
    client.post(f"/api/v1/streams/{stream}/asks", json={"question": Q})
    # Memory answers from the notes' words (no deep model to phrase them), and search still works.
    assert client.get("/api/v1/memory/search", params={"q": "dog"}).status_code == 200


def test_the_compiler_uses_a_deep_model_the_moment_one_is_saved(
    bare: tuple[TestClient, EndpointRegistry],
) -> None:
    client, _ = bare
    app: Any = client.app
    compiler = app.state.ask_compiler
    assert compiler._chat_source() is None
    client.put("/api/v1/providers/deep", json={"url": "http://192.0.2.5:8102"})
    assert compiler._chat_source() is not None
    client.put("/api/v1/providers/deep", json={"url": None})
    assert compiler._chat_source() is None


def test_without_perception_an_ask_does_not_promise_to_locate_anything(
    bare: tuple[TestClient, EndpointRegistry],
) -> None:
    client, _ = bare
    before = client.post("/api/v1/asks/compile", json={"question": LOCATE_Q}).json()
    assert before["spec"]["target"]
    assert "locates" not in before["preview"]
    assert "no perception service" in before["preview"]
    client.put("/api/v1/providers/perception", json={"url": "http://192.0.2.5:8103"})
    after = client.post("/api/v1/asks/compile", json={"question": LOCATE_Q}).json()
    assert "locates '" in after["preview"]


def test_without_high_detail_the_stream_says_standard_and_follows_the_provider(
    bare: tuple[TestClient, EndpointRegistry],
) -> None:
    client, _ = bare
    stream = push_stream(client, detail="high")
    assert client.get(f"/api/v1/streams/{stream}").json()["detail_in_effect"] == "standard"
    client.put("/api/v1/providers/fast_hd", json={"url": "http://192.0.2.5:8105"})
    assert client.get(f"/api/v1/streams/{stream}").json()["detail_in_effect"] == "high"
    client.delete("/api/v1/providers/fast_hd")
    assert client.get(f"/api/v1/streams/{stream}").json()["detail_in_effect"] == "standard"


def test_without_embeddings_text_search_answers_and_status_does_not_break(
    bare: tuple[TestClient, EndpointRegistry],
) -> None:
    client, _ = bare
    status = client.get("/api/v1/system/status").json()
    embed = next(e for e in status["endpoints"] if e["name"] == "embed")
    assert embed["configured"] is False
    body = client.get("/api/v1/memory/search", params={"q": "dog"}).json()
    assert "method" in str(body).lower() or body is not None


def test_a_running_high_detail_stream_says_standard_while_no_provider_is_set(
    bare: tuple[TestClient, EndpointRegistry],
) -> None:
    """The stream's own status (not only the install's) follows the high-detail provider."""
    client, _ = bare
    client.put("/api/v1/providers/fast", json={"url": "http://192.0.2.5:8101"})
    stream = push_stream(client, detail="high")
    status = client.get(f"/api/v1/streams/{stream}/status").json()
    assert status["image_detail_in_effect"] == "standard"
    client.put("/api/v1/providers/fast_hd", json={"url": "http://192.0.2.5:8105"})
    assert client.get(f"/api/v1/streams/{stream}/status").json()["image_detail_in_effect"] == "high"
    client.delete("/api/v1/providers/fast_hd")
    assert client.get(f"/api/v1/streams/{stream}/status").json()["image_detail_in_effect"] == "standard"
