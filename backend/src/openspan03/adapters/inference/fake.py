"""Inference fakes: scripted decisions, canned chat answers, hash embeddings."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Sequence
from typing import Any

from openspan03.adapters.perception.fake import hash_unit_vector
from openspan03.domain.asks import AskSpec
from openspan03.domain.heatmap import BoxXYXY
from openspan03.domain.models import NOTE_EMBEDDING_DIM
from openspan03.domain.readout import Readout, readout_from_logprobs
from openspan03.ports.inference import ChatMessage, DecisionRequest, DecisionResult

# Given the ask, return first-token logprobs ({label: logprob}).
Script = Callable[[AskSpec], dict[str, float]]


def _first_label_likely(spec: AskSpec) -> dict[str, float]:
    labels = spec.labels()
    return {label: (-0.1 if i == 0 else -3.0) for i, label in enumerate(labels)}


class FakeDecisionBackend:
    """Answers every ask from a script; by default the first option is most likely."""

    def __init__(self, script: Script | None = None, *, latency_ms: float = 1.0, model: str = "fake") -> None:
        self._script = script or _first_label_likely
        self._latency_ms = latency_ms
        self._model = model
        self.min_covered_mass = 0.5
        self.requests: list[DecisionRequest] = []

    async def decide(self, request: DecisionRequest) -> DecisionResult:
        self.requests.append(request)
        readouts: list[Readout] = [
            readout_from_logprobs(self._script(spec), spec.labels()) for spec in request.asks
        ]
        return DecisionResult(
            readouts=readouts,
            latency_ms=self._latency_ms,
            model=self._model,
            abstained=[r.covered_mass < self.min_covered_mass for r in readouts],
            prompt_tokens=[-1] * len(readouts),
        )


class FakeChatClient:
    """Replies with `reply` (or, with a JSON schema, `json_reply`), streamed word by word.

    As a Grounder it returns `box` for every target.
    """

    def __init__(
        self,
        reply: str = "Hello from the fake model.",
        json_reply: str = "{}",
        box: BoxXYXY | None = (0.25, 0.25, 0.75, 0.75),
    ) -> None:
        self.reply = reply
        self.json_reply = json_reply
        self.box = box
        self.calls: list[Sequence[ChatMessage]] = []
        self.located: list[str] = []

    async def complete(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int = 512,
        json_schema: dict[str, Any] | None = None,
    ) -> str:
        self.calls.append(messages)
        return self.json_reply if json_schema is not None else self.reply

    async def stream(self, messages: Sequence[ChatMessage], *, max_tokens: int = 512) -> AsyncIterator[str]:
        self.calls.append(messages)
        words = self.reply.split(" ")
        for i, word in enumerate(words):
            yield word if i == len(words) - 1 else word + " "

    async def locate(self, image: bytes, target: str) -> BoxXYXY | None:
        self.located.append(target)
        return self.box


class FakeEmbeddingClient:
    def __init__(self, dimensions: int = NOTE_EMBEDDING_DIM) -> None:
        self._dimensions = dimensions

    @property
    def dimensions(self) -> int:
        return self._dimensions

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [hash_unit_vector(t.encode(), self._dimensions) for t in texts]

    async def embed_query(self, texts: Sequence[str]) -> list[list[float]]:
        return await self.embed([f"query: {t}" for t in texts])
