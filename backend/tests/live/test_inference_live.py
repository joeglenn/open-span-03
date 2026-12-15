"""Live checks against a real inference node (`./x test-live`).

Skipped unless OPENSPAN03_FAST_URL is set. Other endpoints are checked when their URL
is set (perception: also skipped when nothing listens). The bearer key comes from
OPENSPAN03_INFERENCE_KEY_FILE. Nothing here restarts or reconfigures a server.
"""

from __future__ import annotations

import base64
import json
import math
import os
import secrets
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from openspan03.adapters.inference.deep import LlamaChatClient
from openspan03.adapters.inference.embeddings import LlamaEmbeddingClient
from openspan03.adapters.inference.endpoints import EndpointClient
from openspan03.adapters.inference.llama_chat import LOGIT_BIAS, OPENAI_LOGPROBS, LlamaDecisionBackend
from openspan03.adapters.inference.prompts import profile_for
from openspan03.adapters.perception.client import PerceptionHttpClient
from openspan03.domain.asks import AskOption, AskSpec
from openspan03.errors import InferenceError
from openspan03.ports.inference import ChatMessage, DecisionRequest
from openspan03.ports.perception import HeatmapTarget

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(not os.environ.get("OPENSPAN03_FAST_URL"), reason="OPENSPAN03_FAST_URL not set"),
]
FIXTURE = (
    Path(__file__).resolve().parents[1] / "fixtures" / "llama" / "qwen3.5-2b__route_a_chat_logprobs.json"
)

PERSON = AskSpec(
    kind="bool",
    probe="Is there a person in the frame?",
    options=[
        AskOption(label="A", key="yes", description="at least one person is visible"),
        AskOption(label="B", key="no", description="no person is visible"),
    ],
)
CARTS = AskSpec(
    kind="bool",
    probe="Are there shopping carts in the frame?",
    options=[
        AskOption(label="A", key="yes", description="one or more shopping carts are visible"),
        AskOption(label="B", key="no", description="no shopping cart is visible"),
    ],
)
PLACE = AskSpec(
    kind="choice",
    probe="Where was this photo taken?",
    options=[
        AskOption(label="A", key="parking_lot", description="a parking lot"),
        AskOption(label="B", key="kitchen", description="a kitchen"),
        AskOption(label="C", key="beach", description="a beach"),
        AskOption(label="D", key="office", description="an office"),
    ],
)


def key() -> str | None:
    path = os.environ.get("OPENSPAN03_INFERENCE_KEY_FILE")
    return Path(path).read_text(encoding="utf-8").strip() if path else None


def endpoint(name: str, env: str, timeout_s: float) -> EndpointClient:
    url = os.environ.get(env)
    if not url:
        pytest.skip(f"{env} not set")
    return EndpointClient(name, url, key=key(), timeout_s=timeout_s)


def frame() -> bytes:
    """A real photo (the CC0 fixture frame, or OPENSPAN03_LIVE_IMAGE), with fresh trailing
    bytes so the server's prompt cache cannot already hold it."""
    custom = os.environ.get("OPENSPAN03_LIVE_IMAGE")
    if custom:
        jpeg = Path(custom).read_bytes()
    else:
        request = json.loads(FIXTURE.read_text(encoding="utf-8"))["request"]
        url = request["messages"][1]["content"][0]["image_url"]["url"]
        jpeg = base64.b64decode(url.removeprefix("data:image/jpeg;base64,"))
    return jpeg + secrets.token_bytes(8)  # after the end-of-image marker: same pixels, new bytes


@pytest.fixture
async def fast() -> AsyncIterator[EndpointClient]:
    client = endpoint("fast", "OPENSPAN03_FAST_URL", 30.0)
    yield client
    await client.aclose()


async def model_name(client: EndpointClient) -> str:
    models = await client.get_json("/v1/models")
    name: str = models["data"][0]["id"]
    return name


async def test_logprobs_route_returns_a_listed_letter_with_high_covered_mass(fast: EndpointClient) -> None:
    name = await model_name(fast)
    backend = LlamaDecisionBackend(fast, model=name, profile=profile_for(name), route=OPENAI_LOGPROBS)
    result = await backend.decide(DecisionRequest(images=[frame()], asks=[CARTS, PERSON]))
    for spec, readout in zip([CARTS, PERSON], result.readouts, strict=True):
        assert readout.top in spec.labels()
        assert readout.covered_mass > 0.9, readout
    assert result.abstained == [False, False]
    summary = [(r.top, round(r.confidence, 3), round(r.covered_mass, 3)) for r in result.readouts]
    print(f"\nlogprobs route ({name}): {summary} prompt_n={result.prompt_tokens} {result.latency_ms:.0f} ms")


async def test_logit_bias_route_agrees_with_the_logprobs_route(fast: EndpointClient) -> None:
    name = await model_name(fast)
    image = frame()
    a = await LlamaDecisionBackend(fast, model=name, profile=profile_for(name), route=OPENAI_LOGPROBS).decide(
        DecisionRequest(images=[image], asks=[PLACE])
    )
    b = await LlamaDecisionBackend(fast, model=name, profile=profile_for(name), route=LOGIT_BIAS).decide(
        DecisionRequest(images=[image], asks=[PLACE])
    )
    assert b.readouts[0].top == a.readouts[0].top
    for label in PLACE.labels():
        assert b.readouts[0].probs[label] == pytest.approx(a.readouts[0].probs[label], abs=0.01)
    print(f"\nlogit-bias vs logprobs: {dict(b.readouts[0].probs)} / {dict(a.readouts[0].probs)}")


async def test_second_ask_on_the_same_frame_reuses_the_image_prefix(fast: EndpointClient) -> None:
    name = await model_name(fast)
    backend = LlamaDecisionBackend(fast, model=name, profile=profile_for(name), route=LOGIT_BIAS)
    result = await backend.decide(DecisionRequest(images=[frame()], asks=[CARTS, PERSON, PLACE]))
    first, *later = result.prompt_tokens
    print(f"\nprompt_n per ask: {result.prompt_tokens}, latency {result.latency_ms:.0f} ms for 3 asks")
    assert all(0 < n < 150 for n in later), result.prompt_tokens
    assert first > max(later)


async def test_deep_json_schema_answer_validates() -> None:
    client = endpoint("deep", "OPENSPAN03_DEEP_URL", 180.0)
    name = await model_name(client)
    chat = LlamaChatClient(client, model=name, profile=profile_for(name), temperature=0.0)
    schema = {
        "type": "object",
        "properties": {"kind": {"enum": ["bool", "count"]}, "probe": {"type": "string", "minLength": 3}},
        "required": ["kind", "probe"],
        "additionalProperties": False,
    }
    answer = await chat.complete(
        [ChatMessage("user", "Turn this into an ask: how many people are at the door?")],
        max_tokens=80,
        json_schema=schema,
    )
    print(f"\ndeep: {answer}")
    assert json.loads(answer)["kind"] in ("bool", "count")
    chunks = [c async for c in chat.stream([ChatMessage("user", "Say: the door is open.")], max_tokens=16)]
    assert "".join(chunks).strip()
    await client.aclose()


async def test_embed_returns_1024_unit_floats() -> None:
    client = endpoint("embed", "OPENSPAN03_EMBED_URL", 30.0)
    embedder = LlamaEmbeddingClient(client, model=await model_name(client))
    (doc,) = await embedder.embed(["A red car is parked at the gate."])
    (query,) = await embedder.embed_query(["which car was at the gate?"])
    assert len(doc) == len(query) == 1024
    assert math.isclose(math.sqrt(sum(x * x for x in doc)), 1.0, abs_tol=1e-3)
    print(f"\nembed: cosine(doc, query) = {sum(a * b for a, b in zip(doc, query, strict=True)):.3f}")
    await client.aclose()


async def test_perception_heatmap_when_the_service_listens() -> None:
    client = endpoint("perception", "OPENSPAN03_PERCEPTION_URL", 30.0)
    perception = PerceptionHttpClient(client)
    try:
        health = await perception.health()
    except InferenceError as exc:
        pytest.skip(f"perception not reachable: {exc}")
    batch = await perception.heatmaps(frame(), [HeatmapTarget(id="carts", target="shopping cart")])
    print(f"\nperception ({health.status}): max={batch.results[0].max:.3f} dark={batch.results[0].dark}")
    assert batch.embedding is not None
    await client.aclose()
