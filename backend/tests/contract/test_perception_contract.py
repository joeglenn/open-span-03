"""The perception contract against the HTTP client talking to the fake perception service."""

from __future__ import annotations

import pytest

from openspan03.adapters.inference.endpoints import EndpointClient
from openspan03.adapters.perception.client import PerceptionHttpClient
from openspan03.clock import FakeClock
from openspan03.ports.perception import PerceptionClient
from tests.contract.fake_perception import KEY, FakePerception
from tests.contract.suites.ports import PerceptionContract


class TestPerceptionHttpClient(PerceptionContract):
    @pytest.fixture
    def perception(self) -> PerceptionClient:
        server = FakePerception()
        endpoint = EndpointClient(
            "perception", "http://perception.test", key=KEY, clock=FakeClock(), transport=server.transport()
        )
        return PerceptionHttpClient(endpoint)
