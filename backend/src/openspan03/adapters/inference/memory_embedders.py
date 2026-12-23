"""Embedders for memory (ports.memory.TextEmbedder / ImageEmbedder).

The vector size is never a constant here: the text embedder takes it from
configuration or probes the server once per model (one short request), and the image
embedder takes the model name and size from the perception service's /health. Each
vector carries that identity, so a swapped model never meets the old model's vectors.

`WordTextEmbedder` and `CaptionImageEmbedder` are deterministic fakes for tests: a
bag of search words hashed into the vector, and "images" that are caption bytes.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Callable, Sequence

from openspan03.adapters.inference.embeddings import EMBED_PATH, LlamaEmbeddingClient
from openspan03.adapters.inference.endpoints import EndpointClient, EndpointRegistry
from openspan03.domain.memory import EmbeddedVector, EmbedderId, query_terms
from openspan03.domain.model_names import safe_model_name
from openspan03.errors import EmbedSizePinned, InferenceError, InferenceProtocolError
from openspan03.metrics import EndpointState
from openspan03.ports.inference import EmbeddingClient
from openspan03.ports.perception import PerceptionClient

EMBED = "embed"
PROBE_TEXT = "dimension probe"


def _wrap(embedder: EmbedderId, vectors: Sequence[Sequence[float]]) -> list[EmbeddedVector]:
    out: list[EmbeddedVector] = []
    for v in vectors:
        if len(v) != embedder.dim:
            raise InferenceProtocolError(f"{embedder.name}: expected {embedder.dim} dimensions, got {len(v)}")
        out.append(EmbeddedVector(embedder, tuple(float(x) for x in v)))
    return out


class RegistryTextEmbedder:
    """The `embed` endpoint. `dimensions`: the size pinned by configuration (`OPENSPAN03_EMBED_DIM`);
    None takes the size the server returns. The server is probed once per model and provider
    either way: a server whose vectors are not the pinned size would fail every embedding, so
    `EmbedSizePinned` (an `InferenceError`) is raised instead of an identity."""

    def __init__(self, registry: EndpointRegistry, *, dimensions: int | None = None) -> None:
        self._registry = registry
        self._dimensions = dimensions
        self._probed: dict[tuple[str, int], int] = {}  # (model, provider's client) -> dimension
        self._client: tuple[EmbedderId, EmbeddingClient] | None = None
        self._client_of: EndpointClient | None = None  # the provider client `_client` was made for

    async def _probe(self, model: str) -> int:
        endpoint = self._registry.require(EMBED)
        body = await endpoint.client.post_json(EMBED_PATH, {"model": model, "input": [PROBE_TEXT]})
        try:
            return len(body["data"][0]["embedding"])
        except (KeyError, IndexError, TypeError) as exc:
            raise InferenceProtocolError("embed: malformed probe response") from exc

    async def _current(self) -> tuple[EmbedderId, EmbeddingClient] | None:
        endpoint = self._registry.get(EMBED)
        if endpoint is None or endpoint.state is EndpointState.DOWN:
            return None
        model = safe_model_name(endpoint.capabilities.model) or EMBED
        probed_key = (model, id(endpoint.client))  # a new provider is probed again
        dim = self._probed.get(probed_key)
        if dim is None:
            try:
                dim = self._probed[probed_key] = await self._probe(model)
            except InferenceError:
                return None
        if self._dimensions is not None and dim != self._dimensions:
            raise EmbedSizePinned.of(model, dim, self._dimensions)
        embedder = EmbedderId(model, dim)
        if self._client is None or self._client[0] != embedder or self._client_of is not endpoint.client:
            self._client = (embedder, LlamaEmbeddingClient(endpoint.client, model=model, dimensions=dim))
            self._client_of = endpoint.client
        return self._client

    async def identity(self) -> EmbedderId | None:
        current = await self._current()
        return current[0] if current is not None else None

    async def _embed(self, texts: Sequence[str], *, query: bool) -> list[EmbeddedVector]:
        current = await self._current()
        if current is None:
            raise InferenceError("embed endpoint not available")
        embedder, client = current
        vectors = await (client.embed_query(texts) if query else client.embed(texts))
        return _wrap(embedder, vectors)

    async def embed_documents(self, texts: Sequence[str]) -> list[EmbeddedVector]:
        return await self._embed(texts, query=False)

    async def embed_queries(self, texts: Sequence[str]) -> list[EmbeddedVector]:
        return await self._embed(texts, query=True)


class PerceptionImageEmbedder:
    """Keyframe vectors and query texts in the same space, from the perception service."""

    def __init__(self, client: PerceptionClient | Callable[[], PerceptionClient | None]) -> None:
        self._client = client

    def _get(self) -> PerceptionClient | None:
        if isinstance(self._client, PerceptionClient):
            return self._client
        return self._client()

    async def identity(self) -> EmbedderId | None:
        client = self._get()
        if client is None:
            return None
        try:
            health = await client.health()
        except InferenceError:
            return None
        # "failed" still has an identity: the service loads its model again only when a request arrives.
        if not health.embed_dim or not health.model:
            return None
        name = safe_model_name(health.model)
        return EmbedderId(name, health.embed_dim) if name else None

    async def _require(self) -> tuple[EmbedderId, PerceptionClient]:
        client = self._get()
        embedder = await self.identity()
        if client is None or embedder is None:
            raise InferenceError("perception endpoint not available")
        return embedder, client

    async def embed_image(self, jpeg: bytes) -> EmbeddedVector:
        embedder, client = await self._require()
        return _wrap(embedder, [await client.embed_image(jpeg)])[0]

    async def embed_texts(self, texts: Sequence[str]) -> list[EmbeddedVector]:
        embedder, client = await self._require()
        return _wrap(embedder, await client.embed_text(texts, templates="ensemble"))


# --- deterministic fakes ----------------------------------------------------------------------


def word_vector(text: str, dim: int) -> tuple[float, ...]:
    """Unit vector: each search word of `text` adds +-1 to one hashed bucket."""
    values = [0.0] * dim
    for term in query_terms(text) or [text or "empty"]:
        digest = hashlib.sha256(term.encode()).digest()
        values[int.from_bytes(digest[:4], "big") % dim] += 1.0 if digest[4] & 1 else -1.0
    norm = math.sqrt(sum(v * v for v in values))
    if norm == 0.0:  # collisions cancelled out
        values[0], norm = 1.0, 1.0
    return tuple(v / norm for v in values)


class WordTextEmbedder:
    """Fake TextEmbedder; `available = False` acts like a missing embed endpoint."""

    def __init__(self, name: str = "fake-words", dim: int = 256) -> None:
        self.embedder = EmbedderId(name, dim)
        self.available = True
        self.calls = 0

    async def identity(self) -> EmbedderId | None:
        return self.embedder if self.available else None

    async def embed_documents(self, texts: Sequence[str]) -> list[EmbeddedVector]:
        if not self.available:
            raise InferenceError("fake embedder down")
        self.calls += 1
        return [EmbeddedVector(self.embedder, word_vector(t, self.embedder.dim)) for t in texts]

    async def embed_queries(self, texts: Sequence[str]) -> list[EmbeddedVector]:
        return await self.embed_documents(texts)


class CaptionImageEmbedder:
    """Fake ImageEmbedder: an "image" is its caption's UTF-8 bytes."""

    def __init__(self, name: str = "fake-image", dim: int = 256) -> None:
        self.embedder = EmbedderId(name, dim)
        self.available = True
        self.calls = 0

    async def identity(self) -> EmbedderId | None:
        return self.embedder if self.available else None

    async def embed_image(self, jpeg: bytes) -> EmbeddedVector:
        if not self.available:
            raise InferenceError("fake perception down")
        self.calls += 1
        return EmbeddedVector(self.embedder, word_vector(jpeg.decode("utf-8", "replace"), self.embedder.dim))

    async def embed_texts(self, texts: Sequence[str]) -> list[EmbeddedVector]:
        if not self.available:
            raise InferenceError("fake perception down")
        return [EmbeddedVector(self.embedder, word_vector(t, self.embedder.dim)) for t in texts]
