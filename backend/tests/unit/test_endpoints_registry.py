"""Endpoint registry: configuration, capability probes, health states, breakers (task 2.9)."""

import asyncio
from collections import deque
from pathlib import Path

import httpx
import pytest
from prometheus_client import CollectorRegistry

from openspan03.adapters.inference.breaker import CircuitBreaker
from openspan03.adapters.inference.endpoints import (
    ENDPOINT_NAMES,
    NOT_LOADED,
    Endpoint,
    EndpointClient,
    EndpointKind,
    EndpointName,
    EndpointRegistry,
    EndpointStatusView,
    HighDetailView,
    RetryPolicy,
)
from openspan03.clock import FakeClock
from openspan03.config import Settings
from openspan03.errors import InferenceUnavailable
from openspan03.metrics import BreakerState, EndpointState, Metrics

PROPS = {
    "total_slots": 2,
    "model_path": "/models/fast.gguf",
    "is_sleeping": False,
    "default_generation_settings": {"n_ctx": 8192},
    "modalities": {"vision": True},
}
MODELS = {"data": [{"id": "Qwen3.5-2B-Q4_K_M.gguf"}]}


class Script:
    """Answers /health from a scripted sequence; /props and /v1/models always answer."""

    def __init__(self, *steps: object) -> None:
        self.steps: deque[object] = deque(steps)
        self.last: object = "ok"
        self.paths: list[str] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:  # noqa: PLR0911
        self.paths.append(request.url.path)
        if request.url.path == "/props":
            return httpx.Response(200, json=PROPS)
        if request.url.path == "/v1/models":
            return httpx.Response(200, json=MODELS)
        step = self.steps.popleft() if self.steps else self.last
        self.last = step
        match step:
            case "ok":
                return httpx.Response(200, json={"status": "ok"})
            case "slow":
                await asyncio.sleep(0.3)
                return httpx.Response(200, json={"status": "ok"})
            case "refused":
                raise httpx.ConnectError("refused", request=request)
            case "loading":
                return httpx.Response(503, json={"error": {"code": 503, "message": "Loading model"}})
            case "teapot":
                return httpx.Response(418, text="no")
            case dict():
                return httpx.Response(200, json=step)
        raise AssertionError(step)


def state(e: Endpoint) -> BreakerState:
    return e.breaker.state


def view(reg: EndpointRegistry, name: str) -> EndpointStatusView:
    return next(v for v in reg.status() if v.name == name)


def endpoint(name: EndpointName, script: Script, clock: FakeClock, *, required: bool = False) -> Endpoint:
    client = EndpointClient(
        name,
        f"http://{name}.test",
        clock=clock,
        transport=httpx.MockTransport(script),
        retry=RetryPolicy(attempts=1),
    )
    breaker = CircuitBreaker(name, clock, failure_threshold=2, reset_after_s=30.0)
    kind: EndpointKind = "perception" if name == "perception" else "llama"
    return Endpoint(name=name, kind=kind, required=required, client=client, breaker=breaker)


def registry(clock: FakeClock, *endpoints: Endpoint, metrics: Metrics | None = None) -> EndpointRegistry:
    return EndpointRegistry(list(endpoints), clock=clock, metrics=metrics, probe_timeout_s=0.05)


async def test_healthy_llama_endpoint_is_ready_with_capabilities() -> None:
    clock = FakeClock()
    script = Script("ok")
    reg = registry(clock, endpoint("fast", script, clock, required=True))
    assert await reg.probe("fast") is EndpointState.READY
    fast = reg.get("fast")
    assert fast is not None
    assert fast.capabilities.model == "Qwen3.5-2B-Q4_K_M.gguf"
    assert fast.capabilities.slots == 2
    assert fast.capabilities.ctx == 8192
    assert fast.capabilities.vision is True
    assert fast.capabilities.sleeping is False
    assert fast.capabilities.llama_cpp is True  # /props answered: the logit-bias route is available
    assert script.paths == ["/health", "/props", "/v1/models"]


async def test_slow_health_is_warming() -> None:
    clock = FakeClock()
    reg = registry(clock, endpoint("fast", Script("slow"), clock))
    assert await reg.probe("fast") is EndpointState.WARMING
    status = view(reg, "fast")
    assert status.state == "warming"
    assert status.detail is not None
    assert "slow" in status.detail


async def test_loading_model_is_warming() -> None:
    clock = FakeClock()
    reg = registry(clock, endpoint("deep", Script("loading"), clock))
    assert await reg.probe("deep") is EndpointState.WARMING


async def test_refused_connection_is_down_and_opens_the_breaker() -> None:
    clock = FakeClock()
    fast = endpoint("fast", Script("refused"), clock)
    reg = registry(clock, fast)
    assert await reg.probe("fast") is EndpointState.DOWN
    assert state(fast) is BreakerState.OPEN
    with pytest.raises(InferenceUnavailable, match="circuit open"):
        await fast.client.get_json("/v1/models")


async def test_unexpected_status_is_down() -> None:
    clock = FakeClock()
    reg = registry(clock, endpoint("embed", Script("teapot"), clock))
    assert await reg.probe("embed") is EndpointState.DOWN


async def test_recovery_closes_the_breaker() -> None:
    clock = FakeClock()
    metrics = Metrics(CollectorRegistry())
    fast = endpoint("fast", Script("refused", "slow", "ok"), clock)
    reg = registry(clock, fast, metrics=metrics)
    assert await reg.probe("fast") is EndpointState.DOWN
    assert state(fast) is BreakerState.OPEN
    assert metrics.registry.get_sample_value("openspan03_breaker_state", {"endpoint": "fast"}) == 2
    assert await reg.probe("fast") is EndpointState.WARMING
    assert state(fast) is BreakerState.OPEN  # still not answering in time
    assert await reg.probe("fast") is EndpointState.READY
    assert state(fast) is BreakerState.CLOSED
    assert metrics.registry.get_sample_value("openspan03_breaker_state", {"endpoint": "fast"}) == 0
    assert (
        metrics.registry.get_sample_value("openspan03_endpoint_state", {"endpoint": "fast", "state": "ready"})
        == 1
    )
    assert await fast.client.get_json("/v1/models") == MODELS


async def test_failing_requests_open_the_breaker_between_probes() -> None:
    clock = FakeClock()
    fast = endpoint("fast", Script("ok"), clock)

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    fast.client = EndpointClient(
        "fast",
        "http://fast.test",
        clock=clock,
        transport=httpx.MockTransport(refuse),
        retry=RetryPolicy(attempts=1),
        breaker=fast.breaker,
    )
    for _ in range(2):
        with pytest.raises(InferenceUnavailable, match="cannot reach"):
            await fast.client.post_json("/v1/embeddings", {})
    with pytest.raises(InferenceUnavailable, match="circuit open"):
        await fast.client.post_json("/v1/embeddings", {})


@pytest.mark.parametrize(
    ("status", "state"),
    [
        ("ready", EndpointState.READY),
        ("idle-unloaded", EndpointState.READY),  # the next request loads it again
        ("loading", EndpointState.WARMING),
        ("failed", EndpointState.DOWN),
    ],
)
async def test_perception_health_states(status: str, state: EndpointState) -> None:
    clock = FakeClock()
    body = {"status": status, "model": "google/tipsv2-b14", "grid": 32, "embed_dim": 768}
    if status == "failed":
        body["last_error"] = "weights missing"
    reg = registry(clock, endpoint("perception", Script(body), clock))
    assert await reg.probe("perception") is state
    row = view(reg, "perception")
    assert row.configured
    if status == "failed":
        assert row.detail == "weights missing"
    if status == "idle-unloaded":
        assert row.detail == NOT_LOADED
        assert row.capabilities is not None
        assert row.capabilities.model == "google/tipsv2-b14"


class FailingLoad:
    """A perception service whose model load failed: /health says so, detection still works, and each
    heatmap request tries the load again (perception/service.py)."""

    def __init__(self) -> None:
        self.memory_free = False
        self.loads = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            status = "ready" if self.memory_free and self.loads else "failed"
            return httpx.Response(200, json={"status": status, "last_error": "OutOfMemoryError"})
        if request.url.path == "/v1/detect":
            return httpx.Response(200, json={})
        self.loads += 1
        if self.memory_free:
            return httpx.Response(200, json={})
        return httpx.Response(503, json={"error": {"code": "model_unavailable", "message": "no memory"}})


def failing_perception(service: FailingLoad, clock: FakeClock) -> Endpoint:
    perception = endpoint("perception", Script(), clock)
    perception.client = EndpointClient(
        "perception",
        "http://perception.test",
        clock=clock,
        transport=httpx.MockTransport(service),
        retry=RetryPolicy(attempts=1),
        breaker=perception.breaker,
    )
    return perception


async def test_a_failed_model_load_is_tried_again_after_the_open_period() -> None:
    """The service loads its model again only when a request arrives, so probes that read "failed"
    every second must not keep the breaker open."""
    clock = FakeClock()
    service = FailingLoad()
    perception = failing_perception(service, clock)
    reg = registry(clock, perception)
    for _ in range(2):
        with pytest.raises(InferenceUnavailable, match="no memory"):
            await perception.client.post_json("/v1/heatmap", {})
    assert state(perception) is BreakerState.OPEN
    service.memory_free, service.loads = True, 0
    for _ in range(30):  # the breaker of these tests stays open for 30 s
        assert await reg.probe("perception") is EndpointState.DOWN
        clock.advance(1.0)
    await perception.client.post_json("/v1/heatmap", {})  # the trial loads the model
    assert await reg.probe("perception") is EndpointState.READY
    assert state(perception) is BreakerState.CLOSED


async def test_a_failed_model_load_is_shown_while_the_detectors_answer() -> None:
    clock = FakeClock()
    perception = failing_perception(FailingLoad(), clock)
    reg = registry(clock, perception)
    await perception.client.post_json("/v1/detect", {})
    assert await reg.probe("perception") is EndpointState.DOWN
    assert view(reg, "perception").detail == "OutOfMemoryError"
    await perception.client.post_json("/v1/detect", {})  # and detection goes on


@pytest.mark.parametrize("status", ["dancing", ["ready"], {"a": 1}, 7, None])
async def test_perception_with_garbage_health_is_down(status: object) -> None:
    clock = FakeClock()
    reg = registry(clock, endpoint("perception", Script({"status": status}), clock))
    assert await reg.probe("perception") is EndpointState.DOWN


async def test_sleeping_llama_server_is_ready() -> None:
    clock = FakeClock()
    props_sleeping = {**PROPS, "is_sleeping": True}

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/props":
            return httpx.Response(200, json=props_sleeping)
        return httpx.Response(200, json={"status": "ok"} if request.url.path == "/health" else MODELS)

    client = EndpointClient("deep", "http://deep.test", clock=clock, transport=httpx.MockTransport(handler))
    ep = Endpoint(
        name="deep", kind="llama", required=False, client=client, breaker=CircuitBreaker("deep", clock)
    )
    reg = registry(clock, ep)
    assert await reg.probe("deep") is EndpointState.READY
    assert ep.capabilities.sleeping is True
    assert view(reg, "deep").detail == "sleeping"


async def test_status_lists_every_endpoint_with_unconfigured_ones_unknown() -> None:
    clock = FakeClock()
    reg = registry(clock, endpoint("fast", Script("ok"), clock, required=True))
    views = {v.name: v for v in reg.status()}
    assert list(views) == list(ENDPOINT_NAMES)
    assert views["fast"].configured is True
    assert views["fast"].state == "unknown"  # not probed yet
    assert views["deep"].configured is False
    assert views["deep"].state == "unknown"
    await reg.probe_all()
    assert reg.status()[0].state == "ready"
    assert reg.status()[0].breaker == "closed"
    assert reg.status()[0].as_dict()["state"] == "ready"


async def test_periodic_probing_is_driven_by_the_clock() -> None:
    clock = FakeClock()
    script = Script("refused", "refused", "ok", "ok")
    reg = EndpointRegistry(
        [endpoint("fast", script, clock)],
        clock=clock,
        probe_timeout_s=0.05,
        interval_s=5.0,
        retry_interval_s=1.0,
    )
    await reg.run(rounds=4)
    # Two rounds while down (1 s apart), then ready: 5 s apart.
    assert clock.monotonic() == pytest.approx(1.0 + 1.0 + 5.0 + 5.0)
    assert reg.state("fast") is EndpointState.READY


async def test_require_and_get() -> None:
    clock = FakeClock()
    reg = registry(clock, endpoint("fast", Script("ok"), clock, required=True))
    assert reg.get("deep") is None
    with pytest.raises(InferenceUnavailable, match="deep"):
        reg.require("deep")
    assert reg.require("fast").name == "fast"
    with pytest.raises(KeyError):
        await reg.probe("deep")
    assert reg.state("deep") is None
    await reg.aclose()


def test_from_settings(tmp_path: Path) -> None:
    key = tmp_path / "key"
    key.write_text("secret\n", encoding="utf-8")
    settings = Settings(
        fast_url="http://fast.test:8101", embed_url="http://embed.test:8104", inference_key_file=key
    )
    reg = EndpointRegistry.from_settings(settings, clock=FakeClock())
    assert [e.name for e in reg.endpoints] == ["fast", "embed"]
    fast = reg.require("fast")
    assert fast.required is True
    assert fast.kind == "llama"
    assert fast.client.base_url == "http://fast.test:8101"
    assert reg.require("embed").required is False


def test_from_settings_perception(tmp_path: Path) -> None:
    settings = Settings(fast_url="http://fast.test:8101", perception_url="http://p.test:8103")
    reg = EndpointRegistry.from_settings(settings, clock=FakeClock())
    assert reg.require("perception").kind == "perception"


# --- the optional high-detail server (fast_hd) ---------------------------------------------------


def hd_endpoint(script: Script, clock: FakeClock) -> Endpoint:
    return endpoint("fast_hd", script, clock)


def test_fast_hd_is_registered_only_when_configured(tmp_path: Path) -> None:
    settings = Settings(fast_url="http://fast.test:8101")
    reg = EndpointRegistry.from_settings(settings, clock=FakeClock())
    assert reg.get("fast_hd") is None
    assert reg.high_detail_status().configured is False
    with_hd = Settings(fast_url="http://fast.test:8101", fast_hd_url="http://fast.test:8105")
    reg = EndpointRegistry.from_settings(with_hd, clock=FakeClock())
    hd = reg.require("fast_hd")
    assert (hd.kind, hd.required, hd.client.base_url) == ("llama", False, "http://fast.test:8105")


def test_fast_hd_reuses_the_inference_key(tmp_path: Path) -> None:
    key = tmp_path / "key"
    key.write_text("the-key\n", encoding="utf-8")
    settings = Settings(
        fast_url="http://fast.test:8101", fast_hd_url="http://fast.test:8105", inference_key_file=key
    )
    reg = EndpointRegistry.from_settings(settings, clock=FakeClock())
    assert reg.require("fast_hd").client._http.headers["Authorization"] == "Bearer the-key"
    assert reg.require("fast").client._http.headers["Authorization"] == "Bearer the-key"


async def test_a_missing_fast_hd_adds_nothing_to_the_endpoint_rows() -> None:
    clock = FakeClock()
    reg = registry(clock, endpoint("fast", Script("ok"), clock, required=True))
    assert [v.name for v in reg.status()] == list(ENDPOINT_NAMES)
    assert reg.high_detail_status() == HighDetailView(configured=False)


async def test_fast_hd_is_never_a_row_of_the_status_even_when_down() -> None:
    clock = FakeClock()
    reg = registry(
        clock,
        endpoint("fast", Script("ok"), clock, required=True),
        hd_endpoint(Script("refused"), clock),
    )
    await reg.probe_all()
    assert [v.name for v in reg.status()] == list(ENDPOINT_NAMES)  # the header pill reads these
    assert all(v.state != "down" for v in reg.status() if v.configured)
    hd = reg.high_detail_status()
    assert (hd.configured, hd.state, hd.reachable) == (True, "down", False)
    assert hd.detail is not None
    assert "cannot reach" in hd.detail


async def test_fast_hd_asleep_is_ready_and_reachable() -> None:
    clock = FakeClock()
    props = {**PROPS, "is_sleeping": True, "total_slots": 1}
    models = {"data": [{"id": "decision-4b-hd"}]}

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/props":
            return httpx.Response(200, json=props)
        if request.url.path == "/v1/models":
            return httpx.Response(200, json=models)
        return httpx.Response(200, json={"status": "ok"})

    client = EndpointClient("fast_hd", "http://hd.test", clock=clock, transport=httpx.MockTransport(handler))
    ep = Endpoint(
        name="fast_hd", kind="llama", required=False, client=client, breaker=CircuitBreaker("fast_hd", clock)
    )
    reg = registry(clock, ep)
    assert reg.high_detail_status() == HighDetailView(configured=True, state="unknown", reachable=None)
    await reg.probe_all()
    hd = reg.high_detail_status()
    assert (hd.state, hd.reachable, hd.sleeping, hd.model) == ("ready", True, True, "decision-4b-hd")
    assert hd.detail == "sleeping"


async def test_fast_hd_loading_is_reachable_warming() -> None:
    clock = FakeClock()
    reg = registry(clock, hd_endpoint(Script("loading"), clock))
    await reg.probe_all()
    hd = reg.high_detail_status()
    assert (hd.state, hd.reachable) == ("warming", True)


async def test_probing_does_not_speed_up_for_a_down_fast_hd() -> None:
    """Everything else ready: the round is the slow interval whatever fast_hd's state."""
    clock = FakeClock()
    reg = EndpointRegistry(
        [endpoint("fast", Script("ok"), clock), hd_endpoint(Script("refused"), clock)],
        clock=clock,
        probe_timeout_s=0.05,
        interval_s=5.0,
        retry_interval_s=1.0,
    )
    await reg.run(rounds=3)
    assert clock.monotonic() == pytest.approx(15.0)  # three rounds, each followed by 5 s
