# ruff: noqa: PT018
"""`OPENSPAN03_EMBED_DIM` pins the embedding vector size. A provider switched (live) to a model with
another size used to fail every embedding for ever with a size mismatch, while the test call said
older notes would be re-embedded. Now: the identity says so, the vector backfill is `blocked` with a
reason that names the pin, the test call reports the pinned size, and the save is refused."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from openspan03.adapters.inference.endpoints import EndpointRegistry
from openspan03.adapters.inference.memory_embedders import RegistryTextEmbedder
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.api.app import create_app
from openspan03.clock import FakeClock
from openspan03.config import Settings
from openspan03.errors import InferenceError
from openspan03.services.memory_backfill import BackfillConfig, VectorBackfill
from tests.contract.fake_llama import KEY, FakeLlama
from tests.unit.api_support import assert_problem
from tests.unit.test_api import FAST_HASHER, Env
from tests.unit.test_memory_backfill import written_without_vectors
from tests.unit.test_memory_embedders import embed_registry
from tests.unit.test_providers import install_fake_dns, llama_everywhere

PIN = 1024


async def test_a_768_wide_server_against_a_pin_of_1024_is_refused_by_name() -> None:
    server = FakeLlama(model="qwen3-embedding", embed_dim=768)
    registry, _ = embed_registry(server)
    embedder = RegistryTextEmbedder(registry, dimensions=PIN)
    with pytest.raises(InferenceError) as info:
        await embedder.identity()
    text = str(info.value)
    assert "OPENSPAN03_EMBED_DIM" in text and "768" in text and str(PIN) in text, text
    with pytest.raises(InferenceError, match="OPENSPAN03_EMBED_DIM"):
        await embedder.embed_documents(["a red van"])  # never a vector of the wrong size


async def test_a_server_of_the_pinned_size_is_fine_and_probed_once() -> None:
    server = FakeLlama(model="qwen3-embedding", embed_dim=PIN)
    registry, _ = embed_registry(server)
    embedder = RegistryTextEmbedder(registry, dimensions=PIN)
    assert (await embedder.identity()) is not None
    assert (await embedder.embed_documents(["a"]))[0].embedder.dim == PIN
    assert len([r for r in server.requests if r[1].get("input") == ["dimension probe"]]) == 1


async def test_the_vector_backfill_is_blocked_and_names_the_pin() -> None:
    repo, _ = await written_without_vectors(4)
    server = FakeLlama(model="qwen3-embedding", embed_dim=768)
    registry, _ = embed_registry(server)
    job = VectorBackfill(repo, RegistryTextEmbedder(registry, dimensions=PIN), FakeClock(), BackfillConfig())
    assert await job.step() == 30.0  # a setting problem waits the longest backoff
    status = job.status()
    assert status.state == "blocked" and status.reason == "embedder_identity_refused", status
    assert status.last_error is not None
    assert (
        "OPENSPAN03_EMBED_DIM" in status.last_error
        and "768" in status.last_error
        and str(PIN) in status.last_error
    )


# --- the providers routes ---------------------------------------------------------------------


@pytest.fixture(name="pinned")
def pinned_fixture(tmp_path: Path) -> Iterator[TestClient]:
    store = InMemoryStore()
    settings = Settings(data_dir=tmp_path, fast_url="http://192.0.2.5:8101", embed_dim=PIN)
    transports = llama_everywhere()
    transports["embed"] = FakeLlama(model="small-embedder", embed_dim=768).transport()
    registry = EndpointRegistry.from_settings(settings, clock=FakeClock(), transports=transports)
    app = create_app(settings, store=store, password_hasher=FAST_HASHER, registry=registry)
    with TestClient(app) as client:
        Env(client, store, FakeClock(), tmp_path).do_setup()
        install_fake_dns(client)
        yield client


def test_the_test_call_reports_the_pinned_size_and_does_not_promise_a_re_embed(pinned: TestClient) -> None:
    r = pinned.post("/api/v1/providers/embed/test", json={"url": "http://192.0.2.7:8104", "key": KEY})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is False and body["code"] == "embed_size_pinned", body
    assert body["embed_dim"] == 768
    sizes = [c for c in body["checks"] if c["id"] == "size"]
    assert sizes and sizes[0]["status"] == "fail"
    assert (
        "OPENSPAN03_EMBED_DIM" in sizes[0]["text"]
        and "768" in sizes[0]["text"]
        and str(PIN) in sizes[0]["text"]
    )
    assert body["embedder_change"] is None  # "older notes will be re-embedded" would be untrue


def test_saving_a_model_of_another_size_is_refused_with_a_plain_reason(pinned: TestClient) -> None:
    r = pinned.put(
        "/api/v1/providers/embed",
        json={"url": "http://192.0.2.7:8104", "key": KEY, "model": "small-embedder"},
    )
    problem = assert_problem(r, 422, "request.invalid")
    assert "OPENSPAN03_EMBED_DIM" in problem["detail"] and "768" in problem["detail"]
    providers: Any = {p["role"]: p for p in pinned.get("/api/v1/providers").json()["providers"]}
    assert providers["embed"]["source"] == "none"  # nothing was saved
