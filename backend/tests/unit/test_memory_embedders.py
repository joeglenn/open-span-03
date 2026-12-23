"""Memory embedders: identity (name + probed or configured size), degraded endpoints."""

from __future__ import annotations

import pytest

from openspan03.adapters.inference.breaker import CircuitBreaker
from openspan03.adapters.inference.endpoints import Capabilities, Endpoint, EndpointClient, EndpointRegistry
from openspan03.adapters.inference.memory_embedders import (
    CaptionImageEmbedder,
    PerceptionImageEmbedder,
    RegistryTextEmbedder,
    WordTextEmbedder,
    word_vector,
)
from openspan03.adapters.perception.fake import FakePerceptionClient
from openspan03.clock import FakeClock
from openspan03.domain.memory import EmbedderId
from openspan03.errors import InferenceError
from openspan03.metrics import EndpointState
from openspan03.ports.memory import ImageEmbedder, TextEmbedder
from tests.contract.fake_llama import KEY, FakeLlama


def embed_registry(
    server: FakeLlama, *, model: str | None = "qwen3-embedding"
) -> tuple[EndpointRegistry, Endpoint]:
    clock = FakeClock()
    client = EndpointClient("embed", "http://embed.test", key=KEY, clock=clock, transport=server.transport())
    endpoint = Endpoint(
        name="embed", kind="llama", required=False, client=client, breaker=CircuitBreaker("embed", clock)
    )
    endpoint.capabilities = Capabilities(model=model)
    return EndpointRegistry([endpoint], clock=clock), endpoint


async def test_text_embedder_probes_the_size_once_per_model() -> None:
    server = FakeLlama(model="qwen3-embedding", embed_dim=768)
    registry, endpoint = embed_registry(server)
    embedder = RegistryTextEmbedder(registry)
    assert isinstance(embedder, TextEmbedder)
    assert await embedder.identity() == EmbedderId("qwen3-embedding", 768)
    docs = await embedder.embed_documents(["a red van"])
    queries = await embedder.embed_queries(["which van?"])
    assert docs[0].embedder == queries[0].embedder == EmbedderId("qwen3-embedding", 768)
    assert len(docs[0].values) == 768
    probes = [r for r in server.requests if r[1].get("input") == ["dimension probe"]]
    assert len(probes) == 1
    endpoint.capabilities = Capabilities(model="other-model")  # swapped on the server: new identity
    assert await embedder.identity() == EmbedderId("other-model", 768)
    assert len([r for r in server.requests if r[1].get("input") == ["dimension probe"]]) == 2


async def test_text_embedder_size_from_configuration() -> None:
    server = FakeLlama(model="e", embed_dim=1024)
    registry, _ = embed_registry(server, model=None)
    embedder = RegistryTextEmbedder(registry, dimensions=1024)
    assert await embedder.identity() == EmbedderId("embed", 1024)
    # the server is asked once, to check that its vectors are the pinned size (tests/unit/test_embed_pin.py)
    assert [r[1].get("input") for r in server.requests] == [["dimension probe"]]


async def test_text_embedder_down_or_absent() -> None:
    server = FakeLlama(model="e", embed_dim=8)
    registry, endpoint = embed_registry(server)
    endpoint.state = EndpointState.DOWN
    embedder = RegistryTextEmbedder(registry)
    assert await embedder.identity() is None
    with pytest.raises(InferenceError):
        await embedder.embed_documents(["x"])
    assert await RegistryTextEmbedder(EndpointRegistry([], clock=FakeClock())).identity() is None


async def test_image_embedder_identity_from_health() -> None:
    perception = FakePerceptionClient(dimensions=16)
    embedder = PerceptionImageEmbedder(perception)
    assert isinstance(embedder, ImageEmbedder)
    assert await embedder.identity() == EmbedderId("fake", 16)
    image = await embedder.embed_image(b"jpeg")
    texts = await embedder.embed_texts(["a van"])
    assert image.embedder == texts[0].embedder
    assert len(image.values) == 16
    perception.status = "failed"  # a failed load is tried again only when a request arrives
    assert (await embedder.embed_image(b"jpeg")).embedder == EmbedderId("fake", 16)
    absent = PerceptionImageEmbedder(lambda: None)
    assert await absent.identity() is None
    with pytest.raises(InferenceError):
        await absent.embed_image(b"jpeg")
    assert await PerceptionImageEmbedder(lambda: perception).identity() == EmbedderId("fake", 16)


async def test_fakes_follow_their_availability() -> None:
    text, image = WordTextEmbedder(dim=8), CaptionImageEmbedder(dim=8)
    text.available = image.available = False
    assert await text.identity() is None
    assert await image.identity() is None
    for call in (text.embed_documents(["x"]), image.embed_image(b"x"), image.embed_texts(["x"])):
        with pytest.raises(InferenceError):
            await call
    assert word_vector("", 4) != (0.0, 0.0, 0.0, 0.0)


async def test_a_path_reported_as_the_model_id_gives_a_usable_identity() -> None:
    """llama-server without --alias reports its model file's path; memory used to refuse it."""
    from openspan03.adapters.inference.endpoints import EndpointRegistry as Registry  # noqa: PLC0415

    server = FakeLlama(model="/home/someone/models/open-span-03/node/embed.gguf", embed_dim=32)
    registry, endpoint = embed_registry(server, model=None)
    assert isinstance(registry, Registry)
    await registry.probe("embed")
    assert endpoint.capabilities.model == "embed.gguf"  # no directory in what the status shows
    embedder = RegistryTextEmbedder(registry)
    assert await embedder.identity() == EmbedderId("embed.gguf", 32)
    assert len((await embedder.embed_documents(["a red van"]))[0].values) == 32


async def test_the_node_is_told_once_to_set_an_alias(caplog: pytest.LogCaptureFixture) -> None:
    server = FakeLlama(model="/models/embed.gguf", embed_dim=8)
    registry, _ = embed_registry(server, model=None)
    with caplog.at_level("INFO"):
        for _ in range(3):
            await registry.probe("embed")
    lines = [r.getMessage() for r in caplog.records if "alias" in r.getMessage()]
    assert len(lines) == 1
    assert "--alias" in lines[0]
