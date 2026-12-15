"""Embedding client: query instruction prefix, batching, order, validation."""

import math

import httpx
import pytest

from openspan03.adapters.inference.embeddings import QUERY_INSTRUCTION, LlamaEmbeddingClient, query_text
from openspan03.adapters.inference.endpoints import EndpointClient
from openspan03.clock import FakeClock
from openspan03.errors import InferenceProtocolError
from openspan03.ports.inference import EmbeddingClient
from tests.contract.fake_llama import KEY, FakeLlama


@pytest.fixture
def server() -> FakeLlama:
    return FakeLlama(model="Qwen3-Embedding-0.6B-Q8_0.gguf")


def make(server: FakeLlama, **kw: int) -> LlamaEmbeddingClient:
    endpoint = EndpointClient(
        "embed", "http://embed.test", key=KEY, clock=FakeClock(), transport=server.transport()
    )
    return LlamaEmbeddingClient(endpoint, model="embed", batch_size=kw.get("batch_size", 32))


def test_is_an_embedding_client(server: FakeLlama) -> None:
    client = make(server)
    assert isinstance(client, EmbeddingClient)
    assert client.dimensions == 1024


async def test_documents_are_sent_plain_and_queries_with_the_instruction(server: FakeLlama) -> None:
    client = make(server)
    await client.embed(["a red car"])
    await client.embed_query(["which car was red?"])
    assert server.requests[0][1]["input"] == ["a red car"]
    assert server.requests[1][1]["input"] == [f"Instruct: {QUERY_INSTRUCTION}\nQuery: which car was red?"]
    assert query_text("x", "Find it") == "Instruct: Find it\nQuery: x"


async def test_batches_and_keeps_order(server: FakeLlama) -> None:
    client = make(server, batch_size=2)
    texts = ["a", "b", "c", "d", "e"]
    vectors = await client.embed(texts)
    assert [len(body["input"]) for _, body in server.requests] == [2, 2, 1]
    singles = [(await client.embed([t]))[0] for t in texts]
    assert vectors == singles
    assert all(math.isclose(math.sqrt(sum(x * x for x in v)), 1.0, abs_tol=1e-6) for v in vectors)


async def test_empty_input_sends_nothing(server: FakeLlama) -> None:
    assert await make(server).embed([]) == []
    assert server.requests == []


async def test_wrong_dimension_is_a_protocol_error(server: FakeLlama) -> None:
    server.embed_dim = 8
    with pytest.raises(InferenceProtocolError, match="1024"):
        await make(server).embed(["x"])


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"data": [{"index": 0}]},
        {"data": [{"index": 0, "embedding": [0.0] * 1024}]},  # zero vector
        {"data": [{"index": 5, "embedding": [1.0] * 1024}]},
        {"data": []},
    ],
)
async def test_malformed_answers(body: dict[str, object]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body)

    endpoint = EndpointClient(
        "embed", "http://embed.test", transport=httpx.MockTransport(handler), clock=FakeClock()
    )
    with pytest.raises(InferenceProtocolError):
        await LlamaEmbeddingClient(endpoint, model="embed").embed(["x"])


def test_validation() -> None:
    endpoint = EndpointClient("embed", "http://embed.test")
    with pytest.raises(ValueError, match="batch_size"):
        LlamaEmbeddingClient(endpoint, model="embed", batch_size=0)
    with pytest.raises(ValueError, match="dimensions"):
        LlamaEmbeddingClient(endpoint, model="embed", dimensions=0)
