"""EndpointClient: timeouts, retries, error mapping (against the fake llama server)."""

import random

import httpx
import pytest

from openspan03.adapters.inference.endpoints import EndpointClient, RetryPolicy
from openspan03.clock import FakeClock
from openspan03.errors import InferenceProtocolError, InferenceTimeout, InferenceUnavailable
from tests.contract.fake_llama import KEY, FakeLlama, ScriptedTransport


@pytest.fixture
def server() -> FakeLlama:
    return FakeLlama()


@pytest.fixture
def transport(server: FakeLlama) -> ScriptedTransport:
    return ScriptedTransport(server.transport())


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


def client(
    transport: httpx.AsyncBaseTransport, clock: FakeClock, retry: RetryPolicy | None = None
) -> EndpointClient:
    return EndpointClient(
        "fast",
        "http://inference.test/",
        key=KEY,
        clock=clock,
        transport=transport,
        rng=random.Random(1),  # noqa: S311
        retry=retry,
    )


async def test_bearer_key_is_sent_and_json_returned(transport: ScriptedTransport, clock: FakeClock) -> None:
    c = client(transport, clock)
    assert c.base_url == "http://inference.test"
    body = await c.get_json("/v1/models")
    assert body["data"][0]["id"].endswith("Qwen3.5-2B-Q4_K_M.gguf")  # a real server reports the file path
    await c.aclose()


async def test_wrong_key_is_unavailable_not_retried(transport: ScriptedTransport, clock: FakeClock) -> None:
    c = EndpointClient("fast", "http://inference.test", key="wrong", clock=clock, transport=transport)
    with pytest.raises(InferenceUnavailable, match="rejected the key"):
        await c.post_json("/v1/embeddings", {"input": ["x"]})
    assert transport.calls == 1


async def test_refused_connection_is_retried_with_backoff(
    transport: ScriptedTransport, clock: FakeClock
) -> None:
    transport.failures.extend([httpx.ConnectError, httpx.ConnectError])
    c = client(transport, clock, retry=RetryPolicy(attempts=3, base_s=0.1, max_s=1.0))
    body = await c.post_json("/v1/embeddings", {"input": ["x"]})
    assert body["data"]
    assert transport.calls == 3
    # Two jittered waits: 0.05-0.1 s, then 0.1-0.2 s.
    assert 0.15 <= clock.monotonic() <= 0.3


async def test_refused_connection_after_all_attempts_is_unavailable(
    transport: ScriptedTransport, clock: FakeClock
) -> None:
    transport.failures.extend([httpx.ConnectError] * 3)
    c = client(transport, clock, retry=RetryPolicy(attempts=3))
    with pytest.raises(InferenceUnavailable, match="cannot reach") as info:
        await c.post_json("/v1/embeddings", {"input": ["x"]})
    assert isinstance(info.value.__cause__, httpx.ConnectError)
    assert transport.calls == 3


async def test_connect_timeout_is_retried(transport: ScriptedTransport, clock: FakeClock) -> None:
    transport.failures.append(httpx.ConnectTimeout)
    c = client(transport, clock)
    assert await c.post_json("/v1/embeddings", {"input": ["x"]})
    assert transport.calls == 2


async def test_loading_503_is_retried(
    server: FakeLlama, transport: ScriptedTransport, clock: FakeClock
) -> None:
    server.statuses.extend([503])
    c = client(transport, clock)
    assert await c.post_json("/v1/embeddings", {"input": ["x"]})
    assert transport.calls == 2


async def test_persistent_503_is_unavailable(
    server: FakeLlama, transport: ScriptedTransport, clock: FakeClock
) -> None:
    server.statuses.extend([503, 503, 503])
    c = client(transport, clock)
    with pytest.raises(InferenceUnavailable, match=r"HTTP 503.*Loading model"):
        await c.post_json("/v1/embeddings", {"input": ["x"]})


async def test_no_retry_when_not_idempotent(
    server: FakeLlama, transport: ScriptedTransport, clock: FakeClock
) -> None:
    server.statuses.extend([503])
    c = client(transport, clock)
    with pytest.raises(InferenceUnavailable):
        await c.post_json("/v1/embeddings", {"input": ["x"]}, retry=False)
    assert transport.calls == 1


async def test_read_timeout_is_a_timeout_and_not_retried(
    transport: ScriptedTransport, clock: FakeClock
) -> None:
    transport.failures.append(httpx.ReadTimeout)
    c = client(transport, clock)
    with pytest.raises(InferenceTimeout):
        await c.post_json("/v1/embeddings", {"input": ["x"]})
    assert transport.calls == 1


async def test_total_timeout_per_request(
    server: FakeLlama, transport: ScriptedTransport, clock: FakeClock
) -> None:
    server.delay_s = 0.5
    c = client(transport, clock)
    with pytest.raises(InferenceTimeout, match=r"within 0\.05 s"):
        await c.post_json("/v1/embeddings", {"input": ["x"]}, timeout_s=0.05)


async def test_broken_connection_mid_request_is_unavailable(
    transport: ScriptedTransport, clock: FakeClock
) -> None:
    transport.failures.append(httpx.RemoteProtocolError)
    c = client(transport, clock)
    with pytest.raises(InferenceUnavailable, match="RemoteProtocolError"):
        await c.post_json("/v1/embeddings", {"input": ["x"]})
    assert transport.calls == 1


async def test_client_errors_are_protocol_errors(transport: ScriptedTransport, clock: FakeClock) -> None:
    c = client(transport, clock)
    with pytest.raises(InferenceProtocolError, match="HTTP 404"):
        await c.post_json("/v1/nothing-here", {})
    with pytest.raises(InferenceProtocolError, match="HTTP 405"):
        await c.get_json("/v1/embeddings")


async def test_non_json_answer_is_a_protocol_error(clock: FakeClock) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>proxy page</html>")

    c = client(httpx.MockTransport(handler), clock)
    with pytest.raises(InferenceProtocolError, match="did not answer JSON"):
        await c.get_json("/v1/models")


async def test_plain_text_errors_are_reported(clock: FakeClock) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    c = client(httpx.MockTransport(handler), clock, retry=RetryPolicy(attempts=1))
    with pytest.raises(InferenceUnavailable, match=r"HTTP 500.*boom"):
        await c.get_json("/x")


async def test_stream_sse_yields_events_until_done(
    server: FakeLlama, transport: ScriptedTransport, clock: FakeClock
) -> None:
    server.reply = "one two three"
    c = client(transport, clock)
    events = [e async for e in c.stream_sse("/v1/chat/completions", {"stream": True, "messages": []})]
    text = "".join(e["choices"][0]["delta"].get("content") or "" for e in events)
    assert text == "one two three"


async def test_stream_sse_errors_are_mapped(
    server: FakeLlama, transport: ScriptedTransport, clock: FakeClock
) -> None:
    c = client(transport, clock)
    server.statuses.append(503)
    with pytest.raises(InferenceUnavailable, match="503"):
        _ = [e async for e in c.stream_sse("/v1/chat/completions", {"stream": True})]
    transport.failures.append(httpx.ConnectError)
    with pytest.raises(InferenceUnavailable):
        _ = [e async for e in c.stream_sse("/v1/chat/completions", {"stream": True})]
    transport.failures.append(httpx.ReadTimeout)
    with pytest.raises(InferenceTimeout):
        _ = [e async for e in c.stream_sse("/v1/chat/completions", {"stream": True})]


async def test_stream_sse_rejects_garbage(clock: FakeClock) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=": comment\n\ndata: not json\n\n")

    c = client(httpx.MockTransport(handler), clock)
    with pytest.raises(InferenceProtocolError, match="invalid stream event"):
        _ = [e async for e in c.stream_sse("/s", {})]

    def handler_list(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="data: [1]\n\n")

    c = client(httpx.MockTransport(handler_list), clock)
    with pytest.raises(InferenceProtocolError):
        _ = [e async for e in c.stream_sse("/s", {})]


async def test_get_raw_maps_transport_failures(
    server: FakeLlama, transport: ScriptedTransport, clock: FakeClock
) -> None:
    c = client(transport, clock)
    assert (await c.get_raw("/health", timeout_s=1.0)).status_code == 200
    transport.failures.append(httpx.ConnectError)
    with pytest.raises(InferenceUnavailable):
        await c.get_raw("/health", timeout_s=1.0)
    transport.failures.append(httpx.ReadTimeout)
    with pytest.raises(InferenceTimeout):
        await c.get_raw("/health", timeout_s=1.0)
    server.health_delay_s = 0.5
    with pytest.raises(InferenceTimeout, match="within"):
        await c.get_raw("/health", timeout_s=0.05)


def test_retry_policy_validation() -> None:
    with pytest.raises(ValueError, match="attempts"):
        RetryPolicy(attempts=0)
    with pytest.raises(ValueError, match="base_s"):
        RetryPolicy(base_s=2.0, max_s=1.0)
    with pytest.raises(ValueError, match="timeout_s"):
        EndpointClient("x", "http://h", timeout_s=0)
    rng = random.Random(0)  # noqa: S311
    delays = [RetryPolicy(base_s=0.1, max_s=0.3).delay(n, rng) for n in range(5)]
    assert all(d <= 0.3 for d in delays)
    assert delays[0] >= 0.05
