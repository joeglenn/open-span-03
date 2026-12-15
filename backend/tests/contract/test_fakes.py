"""Run every port contract suite against the in-memory fakes."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.adapters.inference.fake import FakeChatClient, FakeDecisionBackend, FakeEmbeddingClient
from openspan03.adapters.perception.fake import FakePerceptionClient
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.sources.fake import FakeFrameSource
from openspan03.adapters.storage.fake import InMemoryFrameStore
from openspan03.clock import Clock
from openspan03.ports.eventbus import EventBus
from openspan03.ports.inference import ChatClient, DecisionBackend, EmbeddingClient, Grounder
from openspan03.ports.perception import PerceptionClient
from openspan03.ports.repositories import Store
from openspan03.ports.sources import FrameSource
from openspan03.ports.storage import FrameStore
from tests.contract.suites.ports import (
    ChatClientContract,
    DecisionBackendContract,
    EmbeddingClientContract,
    EventBusContract,
    FrameSourceContract,
    FrameStoreContract,
    GrounderContract,
    PerceptionContract,
)
from tests.contract.suites.repositories import RepositoryContract

# Each fixture is parametrised by implementation name; real adapters join these lists
# (or subclass the suite in tests/integration when they need a service).


class TestFrameSource(FrameSourceContract):
    @pytest.fixture(params=["fake"])
    def make_source(self, request: pytest.FixtureRequest) -> Callable[[int], FrameSource]:
        assert request.param == "fake"
        return FakeFrameSource.of_count


class TestDecisionBackend(DecisionBackendContract):
    @pytest.fixture(params=["fake"])
    def backend(self) -> DecisionBackend:
        return FakeDecisionBackend()


class TestChatClient(ChatClientContract):
    @pytest.fixture(params=["fake"])
    def chat(self) -> ChatClient:
        return FakeChatClient()


class TestGrounder(GrounderContract):
    @pytest.fixture(params=["fake"])
    def grounder(self) -> Grounder:
        return FakeChatClient()


class TestEmbeddingClient(EmbeddingClientContract):
    @pytest.fixture(params=["fake"])
    def embedder(self) -> EmbeddingClient:
        return FakeEmbeddingClient()


class TestPerception(PerceptionContract):
    @pytest.fixture(params=["fake"])
    def perception(self) -> PerceptionClient:
        return FakePerceptionClient(extra=("sam3",))


class TestEventBus(EventBusContract):
    @pytest.fixture(params=["memory"])
    def bus(self) -> EventBus:
        return InMemoryEventBus()


class TestFrameStore(FrameStoreContract):
    @pytest.fixture(params=["fake"])
    def frame_store(self) -> FrameStore:
        return InMemoryFrameStore()

    @pytest.fixture
    def frame_store_with_clock(self) -> Callable[[Clock], FrameStore]:
        return lambda clock: InMemoryFrameStore(clock=clock)


class TestRepositories(RepositoryContract):
    @pytest.fixture(params=["fake"])
    def store(self) -> Store:
        return InMemoryStore()
