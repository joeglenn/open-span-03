"""Inference ports: the decision backend (fast model), the deep chat model, embeddings.

Adapters raise InferenceUnavailable, InferenceTimeout or InferenceProtocolError
(openspan03.errors) and never leak transport exceptions.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

from openspan03.domain.asks import AskSpec
from openspan03.domain.heatmap import BoxXYXY
from openspan03.domain.readout import Readout


@dataclass(frozen=True, slots=True)
class DecisionRequest:
    """Ask every spec about the same image(s); images are JPEG, oldest first, last = current.

    `states` (one per ask, or empty for the default) fill the task's `state` field;
    `context` is the stream's working context (notes) for the system message. Both
    are data for the model, never instructions. Keep `context` unchanged between
    refreshes so the server can reuse the cached prompt prefix. `slot` is a preferred
    server slot (slot affinity: one stream keeps its prefix on one slot); backends
    without slots ignore it.
    """

    images: Sequence[bytes]
    asks: Sequence[AskSpec]
    states: Sequence[str] = ()
    context: Sequence[str] = ()
    slot: int | None = None


@dataclass(frozen=True, slots=True)
class DecisionResult:
    readouts: list[Readout]  # one per ask, same order as the request
    latency_ms: float
    model: str
    # Per ask: the model put too little probability on the listed letters to trust
    # the readout (covered mass under the model profile's minimum).
    abstained: list[bool] = field(default_factory=list)
    # Per ask: prompt tokens the server evaluated (timings.prompt_n); -1 when unknown.
    prompt_tokens: list[int] = field(default_factory=list)
    # Per ask: the readout route the answer was read on ("logprobs", "logit_bias").
    routes: list[str] = field(default_factory=list)


@runtime_checkable
class DecisionBackend(Protocol):
    """Strategy for reading option probabilities from the fast model (plan 2.3)."""

    async def decide(self, request: DecisionRequest) -> DecisionResult: ...


@dataclass(frozen=True, slots=True)
class ChatMessage:
    role: Literal["system", "user", "assistant"]
    text: str
    images: Sequence[bytes] = field(default_factory=tuple)  # JPEG


@runtime_checkable
class ChatClient(Protocol):
    """The deep model: compiling asks, notes, checks, questions about the past."""

    async def complete(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int = 512,
        json_schema: dict[str, Any] | None = None,
    ) -> str:
        """The full answer. With json_schema the answer is JSON valid against it."""
        ...

    def stream(self, messages: Sequence[ChatMessage], *, max_tokens: int = 512) -> AsyncIterator[str]:
        """The answer as text chunks, in order; joined they equal complete()'s answer."""
        ...


@runtime_checkable
class Grounder(Protocol):
    """A VLM asked for one box around a named target (event boxes, plan 2.6)."""

    async def locate(self, image: bytes, target: str) -> BoxXYXY | None:
        """(x0, y0, x1, y1) as fractions of the frame, or None when no usable box came back."""
        ...


@runtime_checkable
class EmbeddingClient(Protocol):
    @property
    def dimensions(self) -> int: ...

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """One unit-length vector of `dimensions` floats per document text, same order."""
        ...

    async def embed_query(self, texts: Sequence[str]) -> list[list[float]]:
        """Like embed(), for search queries (the model's query instruction is added)."""
        ...
