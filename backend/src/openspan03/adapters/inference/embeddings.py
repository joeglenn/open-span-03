"""Embedding client for a llama-server started with --embedding (task 2.8).

Qwen3-Embedding wants an instruction prefix on queries only (Phase 0: top-1 14/20 ->
17/20 with it); documents (notes) are embedded plain. The server returns unit
vectors already; they are normalised again so a different server cannot break
cosine search.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

from openspan03.adapters.inference.endpoints import EndpointClient
from openspan03.domain.models import NOTE_EMBEDDING_DIM
from openspan03.errors import InferenceProtocolError

EMBED_PATH = "/v1/embeddings"
QUERY_INSTRUCTION = "Given a question about what a camera saw, retrieve the scene note that answers it"


def query_text(query: str, instruction: str = QUERY_INSTRUCTION) -> str:
    return f"Instruct: {instruction}\nQuery: {query}"


class LlamaEmbeddingClient:
    def __init__(
        self,
        endpoint: EndpointClient,
        *,
        model: str,
        dimensions: int = NOTE_EMBEDDING_DIM,
        batch_size: int = 32,
        instruction: str = QUERY_INSTRUCTION,
    ) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be >= 1")
        if dimensions < 1:
            raise ValueError("dimensions must be >= 1")
        self._endpoint = endpoint
        self._model = model
        self._dimensions = dimensions
        self._batch_size = batch_size
        self._instruction = instruction

    @property
    def dimensions(self) -> int:
        return self._dimensions

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            vectors += await self._batch(list(texts[start : start + self._batch_size]))
        return vectors

    async def embed_query(self, texts: Sequence[str]) -> list[list[float]]:
        return await self.embed([query_text(t, self._instruction) for t in texts])

    async def _batch(self, texts: list[str]) -> list[list[float]]:
        body = await self._endpoint.post_json(EMBED_PATH, {"model": self._model, "input": texts})
        try:
            items: list[Any] = sorted(body["data"], key=lambda d: int(d["index"]))
            if [int(d["index"]) for d in items] != list(range(len(texts))):
                raise InferenceProtocolError("embedding response does not hold one vector per text")
            vectors = [[float(x) for x in d["embedding"]] for d in items]
        except (KeyError, TypeError, ValueError) as exc:
            raise InferenceProtocolError("malformed embedding response") from exc
        out: list[list[float]] = []
        for vector in vectors:
            if len(vector) != self._dimensions:
                raise InferenceProtocolError(f"expected {self._dimensions} dimensions, got {len(vector)}")
            norm = math.sqrt(sum(x * x for x in vector))
            if norm == 0.0 or not math.isfinite(norm):
                raise InferenceProtocolError("embedding is a zero or non-finite vector")
            out.append([x / norm for x in vector])
        return out
