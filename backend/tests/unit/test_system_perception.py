"""`GET /system/status` carries what the perception service reports, read by the existing
probe: the endpoint probe is the only caller of /health, a page view asks the service for
nothing, and an old, odd or absent service never breaks the status."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from openspan03.adapters.inference.endpoints import (
    NOT_LOADED,
    EndpointRegistry,
)
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.api.app import create_app
from openspan03.clock import FakeClock
from openspan03.config import Settings
from tests.contract.fake_perception import KEY, FakePerception
from tests.unit.test_api import FAST_HASHER, Env, llama_transport


class Counting(httpx.AsyncBaseTransport):
    """Counts the requests per path, to see what a page view costs the service."""

    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self.inner = inner
        self.paths: list[str] = []
        self.down = False

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.paths.append(request.url.path)
        if self.down:
            raise httpx.ConnectError("refused", request=request)
        return await self.inner.handle_async_request(request)


class QuietClock(FakeClock):
    """The probe loop the app starts sleeps for good: the test probes when it says so."""

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(3600)


def make(tmp_path: Path, *, perception: bool = True, node: FakePerception | None = None) -> Iterator[Any]:
    clock = QuietClock()
    node = node or FakePerception()
    wire = Counting(node.transport())
    key_file = tmp_path / "key"
    key_file.write_text(KEY, encoding="utf-8")
    key_file.chmod(0o600)
    settings = Settings(
        fast_url="http://fast.test:8101",
        perception_url="http://perception.test:8103" if perception else None,
        inference_key_file=key_file,
        data_dir=tmp_path,
    )
    registry = EndpointRegistry.from_settings(
        settings, clock=clock, transports={"fast": llama_transport(), "perception": wire}
    )
    app = create_app(settings, store=InMemoryStore(), password_hasher=FAST_HASHER, registry=registry)
    with TestClient(app) as client:
        Env(client, app.state.store, FakeClock(), tmp_path).do_setup()
        assert client.portal is not None
        client.portal.call(registry.probe_all)
        yield client, registry, node, clock, wire


@pytest.fixture(name="app")
def app_fixture(tmp_path: Path) -> Iterator[Any]:
    yield from make(tmp_path)


def status(client: TestClient) -> dict[str, Any]:
    r = client.get("/api/v1/system/status")
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()["perception"]
    return body


def probe(client: TestClient, registry: EndpointRegistry) -> None:
    assert client.portal is not None
    client.portal.call(registry.probe_all)


def test_the_status_carries_the_services_models_and_what_is_loaded(app: Any) -> None:
    client, _, _, _, _ = app
    p = status(client)
    assert (p["configured"], p["state"], p["reported"], p["stale"], p["age_s"]) == (
        True,
        "ready",
        True,
        False,
        0.0,
    )
    assert p["runtime"] == "PyTorch 2.99.0+test"
    assert [(m["id"], m["role"], m["state"], m["default"]) for m in p["models"]] == [
        ("tips", "heatmaps", "loaded", False),
        ("owlv2", "boxes", "loaded", True),
        ("sam3", "masks", "loaded", False),
    ]
    assert p["models"][0]["revision"] == "0" * 40
    assert p["capabilities"] == ["heatmap", "zoom", "detect", "detector:owlv2", "detector:sam3"]
    assert p["not_installed"] == ["yoloe"]
    assert p["problems"] == []
    assert p["idle_unload_seconds"] == 300.0


def test_a_page_view_asks_the_service_for_nothing(app: Any) -> None:
    client, _, _, clock, wire = app
    before = list(wire.paths)
    for _ in range(5):
        clock.advance(2)
        status(client)
    assert wire.paths == before  # only the periodic probe reads /health
    assert set(wire.paths) == {"/health"}  # and reading it calls nothing that loads a model
    assert status(client)["age_s"] == 10.0


def test_an_idle_service_says_not_loaded_and_the_endpoint_row_uses_the_same_words(app: Any) -> None:
    client, registry, node, _, _ = app
    node.status = "idle-unloaded"
    probe(client, registry)
    assert {m["state"] for m in status(client)["models"]} == {"not_loaded"}
    row = next(
        e for e in client.get("/api/v1/system/status").json()["endpoints"] if e["name"] == "perception"
    )
    assert (row["state"], row["detail"]) == ("ready", NOT_LOADED)


def test_a_detector_that_could_not_be_set_up_is_a_plain_problem(tmp_path: Path) -> None:
    node = FakePerception(sam3=False)
    node.problems = {"yoloe": "yoloe: weights at /data/models/yoloe.pt not found"}
    for client, *_ in make(tmp_path, node=node):
        p = status(client)
    assert p["problems"] == ["sam3: no --sam3-dir given", "yoloe: weights at <path> not found"]
    assert [m["id"] for m in p["models"]] == ["tips", "owlv2"]
    assert "/data" not in str(p)


def test_no_default_detector_and_the_reason(tmp_path: Path) -> None:
    for client, *_ in make(tmp_path, node=FakePerception(detector=False, sam3=False)):
        p = status(client)
    assert [m["id"] for m in p["models"]] == ["tips"]
    assert "owlv2: no --detector-dir given" in p["problems"]


def test_not_configured_says_so(tmp_path: Path) -> None:
    for client, *_ in make(tmp_path, perception=False):
        p = status(client)
    assert p["configured"] is False
    assert (p["state"], p["reported"], p["models"], p["problems"], p["age_s"]) == (
        "unknown",
        False,
        [],
        [],
        None,
    )


def test_down_keeps_the_last_details_with_their_age(app: Any) -> None:
    client, registry, _, clock, wire = app
    wire.down = True
    clock.advance(30)
    probe(client, registry)
    p = status(client)
    assert (p["state"], p["stale"], p["reported"]) == ("down", True, True)
    assert p["age_s"] == 30.0
    assert [m["id"] for m in p["models"]] == ["tips", "owlv2", "sam3"]
    wire.down = False
    probe(client, registry)
    again = status(client)
    assert (again["state"], again["stale"], again["age_s"]) == ("ready", False, 0.0)


def test_down_from_the_start_has_no_details(tmp_path: Path) -> None:
    gen = make(tmp_path)
    client, registry, _, _, wire = next(gen)
    registry.require("perception").report = None
    registry.require("perception").report_at = None
    wire.down = True
    probe(client, registry)
    p = status(client)
    assert (p["state"], p["reported"], p["models"], p["age_s"]) == ("down", False, [], None)
    for _ in gen:
        pass


def test_a_service_that_gives_only_its_status_word_is_not_an_error(tmp_path: Path) -> None:
    """A key the service does not accept: it still answers, with nothing else."""
    gen = make(tmp_path)
    client, registry, node, _, _ = next(gen)
    node.health_key = "another-key"
    probe(client, registry)
    p = status(client)
    assert (p["state"], p["reported"], p["models"], p["status"]) == ("ready", False, [], "ready")
    for _ in gen:
        pass


def test_the_key_and_the_address_are_never_in_the_status(app: Any) -> None:
    client, *_ = app
    text = client.get("/api/v1/system/status").text
    assert KEY not in text
    assert "perception.test" not in text
    assert "Test GPU" in text  # the device name is shown; paths and addresses are not
