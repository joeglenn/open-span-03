"""llama_chat: decision requests in the split layout (pinned against the golden fixtures),
both readout routes, and the decision backend against the fake llama server."""

import asyncio
import base64
import math

import httpx
import pytest
from prometheus_client import CollectorRegistry

from openspan03.adapters.inference.endpoints import Capabilities, EndpointClient, RetryPolicy
from openspan03.adapters.inference.llama_chat import (
    LOGIT_BIAS,
    OPENAI_LOGPROBS,
    LabelTokens,
    LlamaDecisionBackend,
    LogitBiasRoute,
    OpenAILogprobsRoute,
    ReadoutRoute,
    build_decision_request,
    jpeg_data_url,
    parse_decision_response,
    parse_post_sampling_response,
    parse_timings,
    top_logprobs_for,
)
from openspan03.adapters.inference.prompts import (
    DEFAULT_STATE,
    GENERIC_PROFILE,
    INSTRUCTION,
    QWEN_PROFILE,
    ModelProfile,
    decision_task,
    system_prompt,
)
from openspan03.clock import FakeClock
from openspan03.domain.asks import AskOption, AskSpec
from openspan03.domain.readout import readout_from_logprobs
from openspan03.errors import InferenceProtocolError, InferenceTimeout, InferenceUnavailable
from openspan03.metrics import Metrics
from openspan03.ports.inference import DecisionBackend, DecisionRequest
from tests.contract.fake_llama import KEY, FakeLlama, ScriptedTransport, fixture
from tests.contract.suites.ports import COLOUR, TINY_JPEG, YES_NO

PERSON = AskSpec(
    kind="bool",
    probe="Is there a person in the frame?",
    options=[
        AskOption(label="A", key="yes", description="at least one person is visible"),
        AskOption(label="B", key="no", description="no person is visible"),
    ],
)
CLASSES = AskSpec(
    kind="choice",
    probe="Which object class best describes the main subject?",
    options=[AskOption(label=chr(65 + i), key=f"class_{i}") for i in range(24)],
)
THINKING_OFF = {"chat_template_kwargs": {"enable_thinking": False}}


def recorded(case: str) -> dict[str, object]:
    request: dict[str, object] = fixture(case)["request"]
    return request


def recorded_parts(case: str) -> tuple[str, str, str]:
    """(system, image data URL, task text) of a recorded request."""
    messages = fixture(case)["request"]["messages"]
    return messages[0]["content"], messages[1]["content"][0]["image_url"]["url"], messages[2]["content"]


# --- request layout ----------------------------------------------------------------------------


def test_build_decision_request_reproduces_the_recorded_route_a_request() -> None:
    system, url, task = recorded_parts("route_a_chat_logprobs")
    body = build_decision_request(
        "m", system, [url], task, slot=0, extra={**THINKING_OFF, "top_logprobs": 20}
    )
    assert body.pop("model") == "m"
    assert body == recorded("route_a_chat_logprobs")


def test_split_layout_image_message_then_task_message() -> None:
    # Prefix reuse on hybrid models needs the image in its own user message (phase0-engine H2).
    body = build_decision_request("m", "sys", ["data:a", "data:b"], '{"q":1}', slot=3)
    system, images, task = body["messages"]
    assert system == {"role": "system", "content": "sys"}
    assert images == {
        "role": "user",
        "content": [
            {"type": "image_url", "image_url": {"url": "data:a"}},
            {"type": "image_url", "image_url": {"url": "data:b"}},
        ],
    }
    assert task == {"role": "user", "content": '{"q":1}'}
    assert body["id_slot"] == 3
    with pytest.raises(ValueError, match="image"):
        build_decision_request("m", "sys", [], "{}", slot=0)


def test_jpeg_data_url() -> None:
    assert jpeg_data_url(b"\xff\xd8x") == "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8x").decode()


def test_logit_bias_route_reproduces_the_recorded_route_b_request() -> None:
    system, url, task = recorded_parts("route_b_chat_logit_bias_post_sampling")
    body = LOGIT_BIAS.build(
        model="m",
        system=system,
        image_urls=[url],
        task_json=task,
        slot=0,
        extra=THINKING_OFF,
        labels=["A", "B"],
        label_tokens={"A": 32, "B": 33},
    )
    assert body.pop("model") == "m"
    assert body == recorded("route_b_chat_logit_bias_post_sampling")


def test_logit_bias_route_needs_label_tokens() -> None:
    with pytest.raises(ValueError, match="token"):
        LOGIT_BIAS.build(
            model="m",
            system="s",
            image_urls=["u"],
            task_json="{}",
            slot=0,
            extra={},
            labels=["A"],
            label_tokens=None,
        )


@pytest.mark.parametrize(("n", "top"), [(2, 20), (6, 20), (7, 21), (8, 24), (9, 50), (17, 51), (24, 72)])
def test_top_logprobs_cover_the_options(n: int, top: int) -> None:
    assert top_logprobs_for(n) == top


def test_logprobs_route_asks_for_enough_candidates() -> None:
    body = OPENAI_LOGPROBS.build(
        model="m", system="s", image_urls=["u"], task_json="{}", slot=0, extra={}, labels=list("ABCDEFGHIJ")
    )
    assert body["top_logprobs"] == 50
    assert body["logprobs"] is True
    assert "logit_bias" not in body


# --- parsing -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("case", "top"),
    [("route_a_chat_logprobs", "B"), ("route_a_24_options", '{"'), ("thinking_no_switch", "The")],
)
def test_parse_decision_response_reads_the_first_token_candidates(case: str, top: str) -> None:
    tokens = parse_decision_response(fixture(case)["response"])
    assert max(tokens, key=tokens.__getitem__) == top
    assert all(v <= 0.0 for v in tokens.values())


def test_route_a_fixture_reads_as_a_confident_no() -> None:
    readout = readout_from_logprobs(
        parse_decision_response(fixture("route_a_chat_logprobs")["response"]), ["A", "B"]
    )
    assert readout.top == "B"
    assert readout.covered_mass > 0.98


def test_route_b_fixture_gives_the_same_answer_as_route_a() -> None:
    a = readout_from_logprobs(
        parse_decision_response(fixture("route_a_chat_logprobs")["response"]), ["A", "B"]
    )
    b = readout_from_logprobs(
        parse_post_sampling_response(fixture("route_b_chat_logit_bias_post_sampling")["response"]), ["A", "B"]
    )
    assert b.top == a.top == "B"
    assert b.probs["B"] == pytest.approx(a.probs["B"], abs=1e-3)
    assert isinstance(LOGIT_BIAS, LogitBiasRoute)
    assert LOGIT_BIAS.parse(fixture("route_b_chat_logit_bias_post_sampling")["response"])


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"choices": []},
        {"choices": [{"logprobs": None}]},
        {"choices": [{"logprobs": {"content": []}}]},
        {"choices": [{"logprobs": {"content": [{"top_logprobs": [{"token": "A", "logprob": "x"}]}]}}]},
        fixture("route_b_chat_logit_bias_post_sampling")["response"],  # probs, not logprobs: the other route
    ],
)
def test_parse_decision_response_rejects_other_shapes(body: dict[str, object]) -> None:
    with pytest.raises(InferenceProtocolError, match="first-token logprobs"):
        parse_decision_response(body)


@pytest.mark.parametrize(
    "body",
    [
        {},
        fixture("route_a_chat_logprobs")["response"],
        {"choices": [{"logprobs": {"content": [{"top_probs": [{"token": "A", "prob": 1.5}]}]}}]},
    ],
)
def test_parse_post_sampling_response_rejects_other_shapes(body: dict[str, object]) -> None:
    with pytest.raises(InferenceProtocolError, match="post-sampling"):
        parse_post_sampling_response(body)


def test_zero_probability_candidates_are_skipped() -> None:
    probs = [{"token": "A", "prob": 1.0}, {"token": "B", "prob": 0.0}]
    body = {"choices": [{"logprobs": {"content": [{"top_probs": probs}]}}]}
    assert parse_post_sampling_response(body) == {"A": 0.0}


def test_parse_timings() -> None:
    timings = parse_timings(fixture("route_a_chat_logprobs")["response"])
    assert timings is not None
    assert (timings.prompt_n, timings.cache_n) == (4, 350)
    assert timings.prompt_ms == pytest.approx(11.029)
    assert parse_timings({}) is None
    assert parse_timings({"timings": {"prompt_n": "x"}}) is None


def test_routes_are_readout_routes() -> None:
    for route in (OPENAI_LOGPROBS, LOGIT_BIAS):
        assert isinstance(route, ReadoutRoute)
        assert route.path == "/v1/chat/completions"
    assert (OPENAI_LOGPROBS.name, LOGIT_BIAS.name) == ("openai-logprobs", "logit-bias")
    assert (OPENAI_LOGPROBS.needs_label_tokens, LOGIT_BIAS.needs_label_tokens) == (False, True)
    assert isinstance(OPENAI_LOGPROBS, OpenAILogprobsRoute)


# --- the backend -------------------------------------------------------------------------------


@pytest.fixture
def server() -> FakeLlama:
    return FakeLlama()


@pytest.fixture
def transport(server: FakeLlama) -> ScriptedTransport:
    return ScriptedTransport(server.transport())


def make_backend(
    transport: httpx.AsyncBaseTransport,
    *,
    profile: ModelProfile = QWEN_PROFILE,
    metrics: Metrics | None = None,
    clock: FakeClock | None = None,
    slots: int = 1,
    retry: RetryPolicy | None = None,
    route: ReadoutRoute | None = OPENAI_LOGPROBS,
    capabilities: Capabilities | None = None,
) -> LlamaDecisionBackend:
    clock = clock or FakeClock()
    endpoint = EndpointClient(
        "fast", "http://fast.test", key=KEY, clock=clock, transport=transport, retry=retry
    )
    return LlamaDecisionBackend(
        endpoint,
        model="fast",
        profile=profile,
        metrics=metrics,
        clock=clock,
        slots=slots,
        route=route or "auto",
        capabilities=lambda: capabilities,
    )


async def test_backend_satisfies_the_port(transport: ScriptedTransport) -> None:
    assert isinstance(make_backend(transport), DecisionBackend)


async def test_one_request_per_ask_with_a_byte_identical_prefix(
    server: FakeLlama, transport: ScriptedTransport
) -> None:
    backend = make_backend(transport)
    result = await backend.decide(
        DecisionRequest(
            images=[TINY_JPEG],
            asks=[PERSON, CLASSES],
            states=["door open", DEFAULT_STATE],
            context=["a note"],
        )
    )
    assert len(server.requests) == 2
    first, second = (body for _, body in server.requests)
    assert first["messages"][0]["content"] == system_prompt(["a note"])
    assert first["messages"][2]["content"] == decision_task(PERSON, state="door open")
    assert second["messages"][2]["content"] == decision_task(CLASSES)
    assert first["chat_template_kwargs"] == {"enable_thinking": False}
    assert (first["top_logprobs"], second["top_logprobs"]) == (20, 72)
    # System message and image message identical for every ask of the beat.
    assert first["messages"][:2] == second["messages"][:2]
    assert first["messages"][1]["content"][0]["image_url"]["url"] == jpeg_data_url(TINY_JPEG)
    assert first["id_slot"] == second["id_slot"] == 0
    assert result.model == "fast"
    assert result.readouts[0].top == "B"


async def test_pair_context_sends_every_frame_in_the_image_message(
    server: FakeLlama, transport: ScriptedTransport
) -> None:
    await make_backend(transport).decide(DecisionRequest(images=[b"\xff\xd8old", TINY_JPEG], asks=[PERSON]))
    urls = [p["image_url"]["url"] for p in server.requests[0][1]["messages"][1]["content"]]
    assert urls == [jpeg_data_url(b"\xff\xd8old"), jpeg_data_url(TINY_JPEG)]


async def test_auto_route_uses_logit_bias_on_llama_cpp(
    server: FakeLlama, transport: ScriptedTransport
) -> None:
    backend = make_backend(transport, route=None, capabilities=Capabilities(llama_cpp=True))
    result = await backend.decide(DecisionRequest(images=[TINY_JPEG], asks=[PERSON, PERSON]))
    paths = [p for p, _ in server.requests]
    assert paths == [
        "/tokenize",
        "/tokenize",
        "/v1/chat/completions",
        "/v1/chat/completions",
    ]  # tokens cached
    body = server.requests[2][1]
    assert body["logit_bias"] == {"32": 100, "33": 100}
    assert body["post_sampling_probs"] is True
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert result.readouts[0].top == "B"
    assert result.readouts[0].covered_mass == pytest.approx(1.0)


async def test_auto_route_falls_back_to_logprobs_elsewhere(
    server: FakeLlama, transport: ScriptedTransport
) -> None:
    await make_backend(transport, route=None, capabilities=Capabilities(llama_cpp=False)).decide(
        DecisionRequest(images=[TINY_JPEG], asks=[PERSON])
    )
    await make_backend(transport, route=None, capabilities=None).decide(
        DecisionRequest(images=[TINY_JPEG], asks=[PERSON])
    )
    assert [p for p, _ in server.requests] == ["/v1/chat/completions"] * 2
    assert all("logit_bias" not in b for _, b in server.requests)


async def test_labels_that_are_not_single_tokens_fall_back_to_logprobs(
    server: FakeLlama, transport: ScriptedTransport
) -> None:
    server.multi_token_labels = {"B"}
    await make_backend(transport, route=LOGIT_BIAS).decide(DecisionRequest(images=[TINY_JPEG], asks=[PERSON]))
    chat = [b for p, b in server.requests if p == "/v1/chat/completions"]
    assert "logit_bias" not in chat[0]
    assert chat[0]["top_logprobs"] == 20


async def test_label_tokens_are_looked_up_once(server: FakeLlama, transport: ScriptedTransport) -> None:
    endpoint = EndpointClient("fast", "http://fast.test", key=KEY, transport=transport)
    tokens = LabelTokens(endpoint)
    assert await tokens.ids(["A", "B"]) == {"A": 32, "B": 33}
    assert await tokens.ids(["B", "C"]) == {"B": 33, "C": 34}
    assert [b["content"] for p, b in server.requests if p == "/tokenize"] == ["A", "B", "C"]


async def test_low_covered_mass_is_an_abstention(server: FakeLlama, transport: ScriptedTransport) -> None:
    server.decision_cases.extend(["route_a_chat_logprobs", "thinking_no_switch"])
    result = await make_backend(transport).decide(DecisionRequest(images=[TINY_JPEG], asks=[PERSON, PERSON]))
    assert result.abstained == [False, True]
    assert result.readouts[1].covered_mass < 0.01


async def test_calibration_temperature_is_applied_per_kind(transport: ScriptedTransport) -> None:
    plain = await make_backend(transport, profile=GENERIC_PROFILE).decide(
        DecisionRequest(images=[TINY_JPEG], asks=[PERSON])
    )
    hot = ModelProfile(family="x", temperatures={"bool": 3.0})
    flattened = await make_backend(transport, profile=hot).decide(
        DecisionRequest(images=[TINY_JPEG], asks=[PERSON])
    )
    assert flattened.readouts[0].top == plain.readouts[0].top == "B"
    assert flattened.readouts[0].confidence < plain.readouts[0].confidence


async def test_every_profile_switches_thinking_off(server: FakeLlama, transport: ScriptedTransport) -> None:
    await make_backend(transport, profile=GENERIC_PROFILE).decide(
        DecisionRequest(images=[TINY_JPEG], asks=[PERSON])
    )
    assert server.requests[0][1]["chat_template_kwargs"] == {"enable_thinking": False}


async def test_timings_go_to_the_result_and_metrics(server: FakeLlama, transport: ScriptedTransport) -> None:
    server.prompt_n.extend([308, 72])
    metrics = Metrics(CollectorRegistry())
    backend = make_backend(transport, metrics=metrics)
    result = await backend.decide(DecisionRequest(images=[TINY_JPEG], asks=[PERSON, YES_NO]))
    assert result.prompt_tokens == [308, 72]
    assert len(result.routes) == 2  # the readout route per ask is reported (review: stored per decision)
    assert result.routes == [backend.current_route().name] * 2
    reg = metrics.registry
    assert reg.get_sample_value("openspan03_llama_prompt_tokens_sum", {"endpoint": "fast"}) == 380
    assert reg.get_sample_value("openspan03_llama_prompt_tokens_count", {"endpoint": "fast"}) == 2
    assert reg.get_sample_value("openspan03_stage_latency_seconds_count", {"stage": "decide"}) == 2
    make_backend(transport, metrics=metrics)  # a second backend on the same registry reuses the instruments


async def test_abstentions_are_counted(server: FakeLlama, transport: ScriptedTransport) -> None:
    server.decision_case = "thinking_no_switch"
    metrics = Metrics(CollectorRegistry())
    await make_backend(transport, metrics=metrics).decide(DecisionRequest(images=[TINY_JPEG], asks=[PERSON]))
    assert (
        metrics.registry.get_sample_value("openspan03_decision_abstentions_total", {"endpoint": "fast"}) == 1
    )


async def test_missing_timings_are_reported_as_unknown() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = fixture("route_a_chat_logprobs")["response"]
        del body["timings"]
        return httpx.Response(200, json=body)

    result = await make_backend(httpx.MockTransport(handler)).decide(
        DecisionRequest(images=[TINY_JPEG], asks=[PERSON])
    )
    assert result.prompt_tokens == [-1]


async def test_no_asks(transport: ScriptedTransport) -> None:
    result = await make_backend(transport).decide(DecisionRequest(images=[TINY_JPEG], asks=[]))
    assert (result.readouts, result.abstained, result.latency_ms) == ([], [], 0.0)


async def test_errors_are_mapped(server: FakeLlama, transport: ScriptedTransport) -> None:
    backend = make_backend(transport, retry=RetryPolicy(attempts=2))
    transport.failures.extend([httpx.ConnectError, httpx.ConnectError])
    with pytest.raises(InferenceUnavailable):
        await backend.decide(DecisionRequest(images=[TINY_JPEG], asks=[PERSON]))
    transport.failures.append(httpx.ReadTimeout)
    with pytest.raises(InferenceTimeout):
        await backend.decide(DecisionRequest(images=[TINY_JPEG], asks=[PERSON]))
    server.decision_case = "route_b_chat_logit_bias_post_sampling"
    with pytest.raises(InferenceProtocolError):
        await backend.decide(DecisionRequest(images=[TINY_JPEG], asks=[PERSON]))


async def test_transient_503_is_retried_transparently(
    server: FakeLlama, transport: ScriptedTransport
) -> None:
    server.statuses.append(503)
    result = await make_backend(transport).decide(DecisionRequest(images=[TINY_JPEG], asks=[PERSON]))
    assert result.readouts[0].top == "B"


async def test_slots_are_handed_out_one_beat_at_a_time(
    server: FakeLlama, transport: ScriptedTransport
) -> None:
    server.delay_s = 0.02
    backend = make_backend(transport, slots=2)
    await asyncio.gather(
        *(backend.decide(DecisionRequest(images=[TINY_JPEG], asks=[PERSON])) for _ in range(4))
    )
    assert sorted({body["id_slot"] for _, body in server.requests}) == [0, 1]
    with pytest.raises(ValueError, match="slots"):
        make_backend(transport, slots=0)


async def test_preferred_slot_gives_a_stream_its_own_slot(
    server: FakeLlama, transport: ScriptedTransport
) -> None:
    """Slot affinity: every beat of a stream goes to the slot it asked for (modulo slots),
    and two beats for one slot run one after the other."""
    server.delay_s = 0.01
    backend = make_backend(transport, slots=2)
    await asyncio.gather(
        *(
            backend.decide(DecisionRequest(images=[TINY_JPEG], asks=[PERSON, PERSON], slot=3))
            for _ in range(3)
        )
    )
    assert {body["id_slot"] for _, body in server.requests} == {1}
    assert len(server.requests) == 6


async def test_request_validation(transport: ScriptedTransport) -> None:
    with pytest.raises(ValueError, match="image"):
        await make_backend(transport).decide(DecisionRequest(images=[], asks=[PERSON]))
    with pytest.raises(ValueError, match="states"):
        await make_backend(transport).decide(
            DecisionRequest(images=[TINY_JPEG], asks=[PERSON], states=["a", "b"])
        )


def test_instruction_is_the_system_prefix() -> None:
    assert system_prompt([]).startswith(INSTRUCTION)
    assert math.isfinite(QWEN_PROFILE.min_covered_mass)
    assert COLOUR.labels() == ["A", "B", "C"]
