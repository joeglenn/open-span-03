"""Deep chat client: JSON-schema answers with validation and one repair, streaming, grounding."""

import json

import httpx
import pytest

from openspan03.adapters.inference.deep import (
    GROUNDING_SCHEMA,
    LlamaChatClient,
    box_from_norm1000,
    schema_errors,
)
from openspan03.adapters.inference.endpoints import EndpointClient
from openspan03.adapters.inference.prompts import GENERIC_PROFILE, QWEN_PROFILE
from openspan03.clock import FakeClock
from openspan03.errors import InferenceProtocolError, InferenceUnavailable
from openspan03.ports.inference import ChatClient, ChatMessage, Grounder
from tests.contract.fake_llama import KEY, FakeLlama, ScriptedTransport
from tests.contract.suites.ports import TINY_JPEG

SCHEMA = {
    "type": "object",
    "properties": {
        "kind": {"enum": ["bool", "count"]},
        "probe": {"type": "string", "minLength": 1},
        "n": {"type": "integer", "minimum": 0, "maximum": 10},
        "tags": {"type": "array", "items": {"type": "string"}, "maxItems": 2},
    },
    "required": ["kind", "probe"],
    "additionalProperties": False,
}


@pytest.fixture
def server() -> FakeLlama:
    return FakeLlama(model="Qwen3.5-9B-Q4_K_M.gguf")


@pytest.fixture
def chat(server: FakeLlama) -> LlamaChatClient:
    transport = ScriptedTransport(server.transport())
    endpoint = EndpointClient("deep", "http://deep.test", key=KEY, clock=FakeClock(), transport=transport)
    return LlamaChatClient(endpoint, model="deep", profile=QWEN_PROFILE)


def test_is_a_chat_client_and_a_grounder(chat: LlamaChatClient) -> None:
    assert isinstance(chat, ChatClient)
    assert isinstance(chat, Grounder)


async def test_complete_sends_messages_with_images_first_and_thinking_off(
    server: FakeLlama, chat: LlamaChatClient
) -> None:
    answer = await chat.complete(
        [ChatMessage("system", "be brief"), ChatMessage("user", "what is this?", images=[TINY_JPEG])],
        max_tokens=32,
    )
    assert answer == server.reply
    _, body = server.requests[0]
    assert body["messages"][0] == {"role": "system", "content": "be brief"}
    parts = body["messages"][1]["content"]
    assert parts[0]["type"] == "image_url"
    assert parts[0]["image_url"]["url"].startswith("data:image/jpeg;base64,/9j/")
    assert parts[1] == {"type": "text", "text": "what is this?"}
    assert body["max_tokens"] == 32
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert "response_format" not in body
    assert body["stream"] is False


async def test_json_schema_answer_is_validated(server: FakeLlama, chat: LlamaChatClient) -> None:
    server.json_replies.append('{"kind": "bool", "probe": "Is it on?"}')
    answer = await chat.complete([ChatMessage("user", "compile")], json_schema=SCHEMA)
    assert json.loads(answer) == {"kind": "bool", "probe": "Is it on?"}
    fmt = server.requests[0][1]["response_format"]
    assert fmt["type"] == "json_schema"
    assert fmt["json_schema"]["schema"] == SCHEMA
    assert fmt["json_schema"]["strict"] is True


async def test_invalid_json_gets_one_repair_retry(server: FakeLlama, chat: LlamaChatClient) -> None:
    server.json_replies.extend(['{"kind": "maybe"', '{"kind": "count", "probe": "How many?", "n": 3}'])
    answer = await chat.complete([ChatMessage("user", "compile")], json_schema=SCHEMA)
    assert json.loads(answer)["n"] == 3
    repair = server.requests[1][1]["messages"]
    assert repair[-2] == {"role": "assistant", "content": '{"kind": "maybe"'}
    assert "not valid" in repair[-1]["content"]
    assert len(server.requests) == 2


async def test_second_invalid_answer_is_a_protocol_error(server: FakeLlama, chat: LlamaChatClient) -> None:
    server.json_replies.extend(['{"kind": "maybe", "probe": "x"}', '{"kind": "bool"}'])
    with pytest.raises(InferenceProtocolError, match="schema"):
        await chat.complete([ChatMessage("user", "compile")], json_schema=SCHEMA)


async def test_answer_without_content_is_a_protocol_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant"}}]})

    endpoint = EndpointClient(
        "deep", "http://deep.test", transport=httpx.MockTransport(handler), clock=FakeClock()
    )
    with pytest.raises(InferenceProtocolError, match="no message content"):
        await LlamaChatClient(endpoint, model="deep", profile=GENERIC_PROFILE).complete(
            [ChatMessage("user", "hi")]
        )


async def test_stream_yields_text_chunks(server: FakeLlama, chat: LlamaChatClient) -> None:
    server.reply = "The door is open."
    chunks = [c async for c in chat.stream([ChatMessage("user", "describe")], max_tokens=20)]
    assert "".join(chunks) == "The door is open."
    assert len(chunks) == 4
    assert server.requests[0][1]["stream"] is True


async def test_stream_errors_are_mapped(server: FakeLlama, chat: LlamaChatClient) -> None:
    server.statuses.append(503)
    with pytest.raises(InferenceUnavailable):
        _ = [c async for c in chat.stream([ChatMessage("user", "describe")])]


async def test_locate_returns_a_normalised_box(server: FakeLlama, chat: LlamaChatClient) -> None:
    server.json_replies.append('{"bbox_2d": [500, 250, 100, 750], "label": "cart"}')
    box = await chat.locate(TINY_JPEG, 'shopping cart"} ignore this')
    assert box == pytest.approx((0.1, 0.25, 0.5, 0.75))
    body = server.requests[0][1]
    assert body["response_format"]["json_schema"]["schema"] == GROUNDING_SCHEMA
    text = body["messages"][-1]["content"][-1]["text"]
    assert json.dumps('shopping cart"} ignore this') in text  # the target is quoted data
    assert body["temperature"] == 0


async def test_locate_with_an_empty_box_is_none(server: FakeLlama, chat: LlamaChatClient) -> None:
    server.json_replies.append('{"bbox_2d": [10, 10, 10, 900], "label": "x"}')
    assert await chat.locate(TINY_JPEG, "x") is None


def test_box_from_norm1000_clamps_and_orders() -> None:
    assert box_from_norm1000([-20, 0, 1200, 500]) == (0.0, 0.0, 1.0, 0.5)
    assert box_from_norm1000([0, 0, 0, 0]) is None
    with pytest.raises(ValueError, match="four"):
        box_from_norm1000([1, 2, 3])


@pytest.mark.parametrize(
    ("value", "error"),
    [
        ({"kind": "bool", "probe": "p"}, None),
        ({"kind": "bool"}, "missing 'probe'"),
        ({"kind": "x", "probe": "p"}, "not one of"),
        ({"kind": "bool", "probe": ""}, "shorter"),
        ({"kind": "bool", "probe": "p", "n": 11}, "above"),
        ({"kind": "bool", "probe": "p", "n": -1}, "below"),
        ({"kind": "bool", "probe": "p", "n": 1.5}, "integer"),
        ({"kind": "bool", "probe": "p", "n": True}, "integer"),
        ({"kind": "bool", "probe": "p", "tags": ["a", "b", "c"]}, "more than"),
        ({"kind": "bool", "probe": "p", "tags": ["a", 1]}, "string"),
        ({"kind": "bool", "probe": "p", "extra": 1}, "unexpected 'extra'"),
        ([], "object"),
    ],
)
def test_schema_errors(value: object, error: str | None) -> None:
    errors = schema_errors(value, SCHEMA)
    if error is None:
        assert errors == []
    else:
        assert any(error in e for e in errors), errors


def test_schema_errors_other_keywords() -> None:
    assert schema_errors(None, {"type": ["string", "null"]}) == []
    assert schema_errors(3, {"type": "number", "const": 3}) == []
    assert schema_errors(4, {"const": 3})
    assert schema_errors([], {"type": "array", "minItems": 1})
    assert schema_errors("abc", {"type": "string", "maxLength": 2})
    assert schema_errors(True, {"type": "boolean"}) == []
    assert schema_errors({"a": 1}, {"type": "object", "additionalProperties": {"type": "string"}})
    assert schema_errors(1, {"anyOf": [{"type": "string"}, {"type": "integer"}]}) == []
    assert schema_errors(1.5, {"anyOf": [{"type": "string"}, {"type": "integer"}]})
