"""The deep model's chat client (task 2.8): text, JSON-schema answers, streaming, grounding.

Phase 0 (docs/benchmarks/phase0-deep.md): `response_format` json_schema answers were
always valid, thinking must be off, and grounding boxes come back in 0-1000
normalised coordinates whatever the prompt says. Answers are still validated here;
an invalid one gets one repair request, then InferenceProtocolError.
"""

from __future__ import annotations

import base64
import json
from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Any, cast

from openspan03.adapters.inference.endpoints import EndpointClient
from openspan03.adapters.inference.prompts import ModelProfile
from openspan03.errors import InferenceProtocolError
from openspan03.ports.inference import ChatMessage

CHAT_PATH = "/v1/chat/completions"

REPAIR_PROMPT = (
    "That answer was not valid JSON for the required schema ({error}). Reply with the corrected JSON only."
)


# --- a small JSON Schema checker (the keywords the app's schemas use) --------------------------

_TYPES: dict[str, tuple[type, ...]] = {
    "object": (dict,),
    "array": (list,),
    "string": (str,),
    "number": (int, float),
    "integer": (int,),
    "boolean": (bool,),
    "null": (type(None),),
}


def _is_type(value: object, name: str) -> bool:
    if isinstance(value, bool) and name in ("number", "integer"):
        return False
    return isinstance(value, _TYPES.get(name, ()))


def schema_errors(value: object, schema: Mapping[str, Any], path: str = "$") -> list[str]:
    """Violations of `schema` by `value` (empty when valid).

    Supports type, enum, const, anyOf, properties, required, additionalProperties,
    items, minItems, maxItems, minLength, maxLength, minimum, maximum. Other keywords
    are ignored: the server enforces the schema; this is the safety net.
    """
    expected = schema.get("type")
    if expected is not None:
        names = expected if isinstance(expected, list) else [expected]
        if not any(_is_type(value, n) for n in names):
            return [f"{path}: expected {'/'.join(names)}"]
    errors: list[str] = []
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: {value!r} is not one of {schema['enum']!r}")
    if "const" in schema and value != schema["const"]:
        errors.append(f"{path}: expected {schema['const']!r}")
    if "anyOf" in schema and all(schema_errors(value, s, path) for s in schema["anyOf"]):
        errors.append(f"{path}: matches none of anyOf")
    if isinstance(value, dict):
        errors += _object_errors(value, schema, path)
    elif isinstance(value, list):
        errors += _array_errors(value, schema, path)
    elif isinstance(value, str):
        errors += _bounds(
            len(value), schema, path, keys=("minLength", "maxLength"), words=("shorter than", "longer than")
        )
    elif _is_type(value, "number"):
        errors += _bounds(
            float(cast(float, value)), schema, path, keys=("minimum", "maximum"), words=("below", "above")
        )
    return errors


def _object_errors(value: dict[str, Any], schema: Mapping[str, Any], path: str) -> list[str]:
    props: Mapping[str, Any] = schema.get("properties", {})
    errors = [f"{path}: missing {key!r}" for key in schema.get("required", []) if key not in value]
    extra = schema.get("additionalProperties", True)
    for key, item in value.items():
        if key in props:
            errors += schema_errors(item, props[key], f"{path}.{key}")
        elif extra is False:
            errors.append(f"{path}: unexpected {key!r}")
        elif isinstance(extra, Mapping):
            errors += schema_errors(item, extra, f"{path}.{key}")
    return errors


def _array_errors(value: list[Any], schema: Mapping[str, Any], path: str) -> list[str]:
    errors = _bounds(
        len(value), schema, path, keys=("minItems", "maxItems"), words=("fewer items than", "more than")
    )
    items = schema.get("items")
    if isinstance(items, Mapping):
        for i, item in enumerate(value):
            errors += schema_errors(item, items, f"{path}[{i}]")
    return errors


def _bounds(
    size: float, schema: Mapping[str, Any], path: str, *, keys: tuple[str, str], words: tuple[str, str]
) -> list[str]:
    low_key, high_key = keys
    low, high = words
    errors: list[str] = []
    if low_key in schema and size < schema[low_key]:
        errors.append(f"{path}: {low} {schema[low_key]}")
    if high_key in schema and size > schema[high_key]:
        errors.append(f"{path}: {high} {schema[high_key]}")
    return errors


def _wire_message(message: ChatMessage) -> dict[str, Any]:
    if not message.images:
        return {"role": message.role, "content": message.text}
    parts: list[dict[str, Any]] = [
        {
            "type": "image_url",
            "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(i).decode("ascii")},
        }
        for i in message.images
    ]
    parts.append({"type": "text", "text": message.text})
    return {"role": message.role, "content": parts}


def _content(body: Mapping[str, Any]) -> str:
    try:
        content = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise InferenceProtocolError("chat response has no message content") from exc
    if not isinstance(content, str):
        raise InferenceProtocolError("chat response has no message content")
    return content


class LlamaChatClient:
    """ChatClient over a llama-server chat route (deep or fast model)."""

    def __init__(
        self,
        endpoint: EndpointClient,
        *,
        model: str,
        profile: ModelProfile,
        temperature: float = 0.2,
        timeout_s: float | None = None,
    ) -> None:
        self._endpoint = endpoint
        self._model = model
        self._profile = profile
        self._temperature = temperature
        self._timeout_s = timeout_s

    def _body(
        self, messages: Sequence[dict[str, Any]], *, max_tokens: int, temperature: float
    ) -> dict[str, Any]:
        return {
            "model": self._model,
            "messages": list(messages),
            "max_tokens": max_tokens,
            "temperature": temperature,
            "cache_prompt": True,
            "stream": False,
            **self._profile.chat_extra(),
        }

    async def complete(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int = 512,
        json_schema: dict[str, Any] | None = None,
    ) -> str:
        return await self._complete(
            [_wire_message(m) for m in messages], max_tokens, json_schema, self._temperature
        )

    async def _complete(
        self,
        wire: list[dict[str, Any]],
        max_tokens: int,
        json_schema: dict[str, Any] | None,
        temperature: float,
    ) -> str:
        body = self._body(wire, max_tokens=max_tokens, temperature=temperature)
        if json_schema is None:
            return _content(await self._endpoint.post_json(CHAT_PATH, body, timeout_s=self._timeout_s))
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "answer", "schema": json_schema, "strict": True},
        }
        answer = _content(await self._endpoint.post_json(CHAT_PATH, body, timeout_s=self._timeout_s))
        problem = self._json_problem(answer, json_schema)
        if problem is None:
            return answer
        body["messages"] = [
            *wire,
            {"role": "assistant", "content": answer},
            {"role": "user", "content": REPAIR_PROMPT.format(error=problem)},
        ]
        repaired = _content(await self._endpoint.post_json(CHAT_PATH, body, timeout_s=self._timeout_s))
        problem = self._json_problem(repaired, json_schema)
        if problem is not None:
            raise InferenceProtocolError(
                f"{self._endpoint.name}: answer does not match the schema: {problem}"
            )
        return repaired

    @staticmethod
    def _json_problem(answer: str, schema: Mapping[str, Any]) -> str | None:
        try:
            value = json.loads(answer)
        except json.JSONDecodeError as exc:
            return f"invalid JSON: {exc.msg}"
        errors = schema_errors(value, schema)
        return "; ".join(errors[:5]) if errors else None

    async def stream(self, messages: Sequence[ChatMessage], *, max_tokens: int = 512) -> AsyncIterator[str]:
        body = self._body(
            [_wire_message(m) for m in messages], max_tokens=max_tokens, temperature=self._temperature
        )
        body["stream"] = True
        async for event in self._endpoint.stream_sse(CHAT_PATH, body, timeout_s=self._timeout_s):
            choices = event.get("choices") or []
            delta = choices[0].get("delta", {}) if choices and isinstance(choices[0], dict) else {}
            text = delta.get("content") if isinstance(delta, dict) else None
            if isinstance(text, str) and text:
                yield text
