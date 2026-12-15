"""Port contract suites against the llama adapters, talking to the fake llama server
(golden fixtures replayed in-process over httpx.ASGITransport)."""

from __future__ import annotations

import pytest

from openspan03.adapters.inference.deep import LlamaChatClient
from openspan03.adapters.inference.embeddings import LlamaEmbeddingClient
from openspan03.adapters.inference.endpoints import EndpointClient
from openspan03.adapters.inference.llama_chat import LOGIT_BIAS, LlamaDecisionBackend
from openspan03.adapters.inference.prompts import QWEN_PROFILE
from openspan03.clock import FakeClock
from openspan03.ports.inference import ChatClient, DecisionBackend, EmbeddingClient, Grounder
from tests.contract.fake_llama import KEY, FakeLlama
from tests.contract.suites.ports import (
    ChatClientContract,
    DecisionBackendContract,
    EmbeddingClientContract,
    GrounderContract,
)


def endpoint(name: str, server: FakeLlama) -> EndpointClient:
    return EndpointClient(
        name, f"http://{name}.test", key=KEY, clock=FakeClock(), transport=server.transport()
    )


class TestLlamaDecisionBackend(DecisionBackendContract):
    @pytest.fixture(params=["route_a_chat_logprobs", "route_a_24_options", "logit-bias"])
    def backend(self, request: pytest.FixtureRequest) -> DecisionBackend:
        server = FakeLlama()
        if request.param == "logit-bias":
            return LlamaDecisionBackend(
                endpoint("fast", server), model="fast", profile=QWEN_PROFILE, route=LOGIT_BIAS
            )
        server.decision_case = request.param
        return LlamaDecisionBackend(endpoint("fast", server), model="fast", profile=QWEN_PROFILE)


class TestLlamaChatClient(ChatClientContract):
    @pytest.fixture
    def chat(self) -> ChatClient:
        return LlamaChatClient(endpoint("deep", FakeLlama()), model="deep", profile=QWEN_PROFILE)


class TestLlamaGrounder(GrounderContract):
    @pytest.fixture
    def grounder(self) -> Grounder:
        server = FakeLlama()
        server.json_replies.append('{"bbox_2d": [120, 80, 640, 900], "label": "person"}')
        return LlamaChatClient(endpoint("fast", server), model="fast", profile=QWEN_PROFILE)


class TestLlamaEmbeddingClient(EmbeddingClientContract):
    @pytest.fixture
    def embedder(self) -> EmbeddingClient:
        return LlamaEmbeddingClient(endpoint("embed", FakeLlama()), model="embed")
