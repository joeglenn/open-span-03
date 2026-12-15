# ruff: noqa: E501  # the advice sentences are one line each: they are shown as written
"""The test call of Settings > Models: contact one provider and say, in plain words, what works.

`check_provider(role, config)` builds its own short-lived client (no retries, no circuit
breaker, nothing shared with the running app), so a test never changes the state the
streams see. Everything the server answers is untrusted text: it is cut, stripped of
control characters and only ever shown as text.

What each role is checked for:

- every language model role: reachable, key accepted, `/v1/models` readable, which kind of
  server (llama.cpp or another OpenAI-style one, told by `/props`), thinking off honoured;
- `fast` and `fast_hd`: accepts a picture, returns first-token probabilities; the readout
  route a real decision would take is reported (one real decision request on a small
  photograph, through the same backend the streams use);
- `deep`: answers in a JSON schema;
- `embed`: returns a vector, whose size is reported against the one in use now;
- `perception`: its own `/health`, and the detectors it lists.

A failure is a code with one sentence on what to do (`ADVICE`). Timings shown are of one
request and are not a measurement.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Final, Literal

import httpx

from openspan03.adapters.inference.deep import LlamaChatClient
from openspan03.adapters.inference.endpoints import (
    Capabilities,
    EndpointClient,
    EndpointName,
    ProviderConfig,
)
from openspan03.adapters.inference.llama_chat import (
    LOGIT_BIAS,
    OPENAI_LOGPROBS,
    LlamaDecisionBackend,
    RouteChoice,
)
from openspan03.adapters.inference.probe_image import PROBE_EXPECTED, PROBE_JPEG, PROBE_QUESTION
from openspan03.adapters.inference.prompts import profile_for
from openspan03.clock import SystemClock
from openspan03.domain.ask_rules import analyse
from openspan03.errors import (
    InferenceError,
    InferenceProtocolError,
    InferenceTimeout,
    InferenceUnavailable,
)
from openspan03.ports.inference import ChatMessage, DecisionRequest

CheckStatus = Literal["pass", "warn", "fail", "skipped"]
ServerKind = Literal["llama_cpp", "openai_compatible", "perception", "unknown"]

CONNECT_TIMEOUT_S: Final = 4.0
QUICK_TIMEOUT_S: Final = 12.0
SLOW_TIMEOUT_S: Final = 90.0  # a decision or a JSON answer on a CPU-only server
MAX_MODELS: Final = 20
MAX_TEXT: Final = 160

# One sentence per failure code: what to do. The UI shows it under the code.
ADVICE: Final[dict[str, str]] = {
    "embed_size_pinned": (
        "Pick an embedding model whose vectors have the pinned size, or remove OPENSPAN03_EMBED_DIM from the "
        "env file and redeploy so the size is read from the server."
    ),
    "unreachable": (
        "Nothing answered at this address: check the address and port and that the server is running; "
        "from inside a container, localhost is the container itself."
    ),
    "timeout": "The server did not answer in time: it may still be loading its model, so try again in a minute.",
    "tls": "The secure connection failed: use an address with a valid certificate, or http:// on a trusted network.",
    "key_needed": "The server asks for a key: paste the key (API key) it was started with.",
    "key_refused": "The server refused this key: paste the key it was started with, without extra spaces.",
    "not_openai": (
        "Something answered, but not an OpenAI-style server: check the address (no /v1 at the end) "
        "and the port."
    ),
    "no_vision": (
        "This model cannot read pictures: start llama-server with the model's multimodal projector "
        "(--mmproj) or choose a vision model."
    ),
    "image_refused": "The server refused a picture: use a model that reads images and a server built for them.",
    "no_probabilities": (
        "The server did not return first-token probabilities, which decisions need: "
        "use llama.cpp's llama-server."
    ),
    "request_refused": "The server refused the request: its message is shown below; use llama.cpp's llama-server.",
    "bad_answer": "The server answered, but not in a shape the app can read: use llama.cpp's llama-server.",
    "thinking_on": (
        "The model seems to think before it answers, which makes decisions slow or empty: "
        "turn thinking off in the server (llama-server: --reasoning-budget 0)."
    ),
    "no_json_schema": (
        "The server did not follow a JSON schema: asks cannot be compiled with it; "
        "use llama.cpp's llama-server."
    ),
    "no_embeddings": (
        "The server has no embeddings route for this model: start llama-server with --embeddings "
        "and an embedding model."
    ),
    "not_perception": 'This is not the perception service: its /health must answer {"status": ...}.',
    "perception_failed": "The perception service reports a failure: read its own log and guide (docs/perception.md).",
    "perception_loading": "The perception service is still loading its models: test again in a minute.",
    "perception_no_detector": "The perception service has no box detector: heatmaps work, boxes do not (docs/perception.md).",
    "not_configured": "There is no address to test: type one, or save one first.",
    "model_not_listed": (
        "The server does not list this model name: check the name; hosted servers refuse names they do not know."
    ),
}

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def clean_text(value: object, limit: int = MAX_TEXT) -> str:
    """Server text made safe to show: no control characters, one line, cut."""
    text = _CONTROL.sub(" ", str(value)).strip()
    text = re.sub(r"\s{2,}", " ", text)
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


@dataclass(frozen=True, slots=True)
class Check:
    id: str
    status: CheckStatus
    text: str  # plain words; may carry (cleaned) server text


@dataclass(slots=True)
class CheckResult:
    role: EndpointName
    ok: bool = False
    code: str | None = None  # the first failure's code
    advice: str | None = None
    server_kind: ServerKind = "unknown"
    models: list[str] = field(default_factory=list)  # untrusted text
    model_used: str | None = None
    readout_route: str | None = None
    embed_dim: int | None = None
    detectors: list[str] = field(default_factory=list)
    heatmaps: bool | None = None
    checks: list[Check] = field(default_factory=list)

    def add(self, id: str, status: CheckStatus, text: str, *, code: str | None = None) -> None:
        self.checks.append(Check(id, status, text))
        if status == "fail" and self.code is None:
            self.code = code or id
            self.advice = ADVICE.get(self.code)

    def finish(self) -> CheckResult:
        self.ok = self.code is None
        return self


def apply_embed_pin(result: CheckResult, pinned: int | None) -> None:
    """With `OPENSPAN03_EMBED_DIM` set, an embedding server whose vectors are another size cannot be
    used: every embedding would fail on the size. The test call says so (and the save is refused),
    instead of promising that older notes will be embedded again."""
    if pinned is None or result.role != "embed" or not result.ok or result.embed_dim in (None, pinned):
        return
    result.add(
        "size",
        "fail",
        f"Its vectors have {result.embed_dim} numbers, but this install pins the size to {pinned} "
        "(OPENSPAN03_EMBED_DIM), so nothing could be embedded.",
        code="embed_size_pinned",
    )
    result.ok = False


def _failure_code(exc: Exception, *, key_sent: bool) -> str:
    cause = repr(exc.__cause__) if exc.__cause__ is not None else ""
    text = f"{exc} {cause}".lower()
    if isinstance(exc, InferenceTimeout):
        return "timeout"
    if "rejected the key" in text:
        return "key_refused" if key_sent else "key_needed"
    if "ssl" in text or "certificate" in text:
        return "tls"
    if isinstance(exc, InferenceUnavailable):
        return "unreachable"
    return "bad_answer"


def _server_message(exc: Exception) -> str:
    return clean_text(str(exc))


async def _reach(client: EndpointClient, result: CheckResult, *, key_sent: bool) -> dict[str, Any] | None:
    """GET /v1/models: reachable, key accepted, answers JSON. Returns the body or None (and a fail)."""
    try:
        response = await client.get_raw("/v1/models", timeout_s=QUICK_TIMEOUT_S)
    except InferenceError as exc:
        code = _failure_code(exc, key_sent=key_sent)
        result.add("reach", "fail", "Could not reach the server.", code=code)
        return None
    if response.status_code in (401, 403):
        code = "key_refused" if key_sent else "key_needed"
        result.add("reach", "fail", f"The server answered HTTP {response.status_code}.", code=code)
        return None
    if response.status_code != 200:
        result.add(
            "reach",
            "fail",
            f"The server answered HTTP {response.status_code} for /v1/models.",
            code="not_openai",
        )
        return None
    try:
        body = response.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or not isinstance(body.get("data"), list):
        result.add(
            "reach", "fail", "The answer for /v1/models is not an OpenAI-style model list.", code="not_openai"
        )
        return None
    result.add("reach", "pass", "The server answers" + (" and accepted the key." if key_sent else "."))
    return body


async def _kind(client: EndpointClient, models: list[str], result: CheckResult) -> Capabilities:
    props: dict[str, Any] = {}
    try:
        response = await client.get_raw("/props", timeout_s=QUICK_TIMEOUT_S)
        if response.status_code == 200:
            decoded = response.json()
            props = decoded if isinstance(decoded, dict) else {}
    except InferenceError, ValueError:
        props = {}
    llama = "total_slots" in props
    result.server_kind = "llama_cpp" if llama else "openai_compatible"
    modalities = props.get("modalities")
    vision = modalities.get("vision") if isinstance(modalities, dict) else None
    result.add(
        "kind",
        "pass",
        "This is llama.cpp's llama-server (the supported provider)."
        if llama
        else "This is another OpenAI-style server: it may work through the generic route, "
        "but it is untested and unsupported.",
    )
    return Capabilities(
        model=models[0] if models else None,
        slots=props.get("total_slots") if isinstance(props.get("total_slots"), int) else None,
        vision=vision if isinstance(vision, bool) else None,
        llama_cpp=llama,
    )


def _chosen_model(config: ProviderConfig, models: list[str], result: CheckResult) -> str:
    """The model name a request will carry: the admin's, else the server's own (first listed)."""
    name = config.model or (models[0] if models else "")
    result.model_used = name or None
    if config.model and models and config.model not in models and result.server_kind != "llama_cpp":
        result.add(
            "model",
            "warn",
            f"The server does not list the name “{clean_text(config.model, 60)}”.",
            code="model_not_listed",
        )
    return name or "model"


async def _thinking_off(chat_client: EndpointClient, model: str, result: CheckResult) -> None:
    """A one-word question with thinking off: reasoning text in the answer means it was ignored."""
    body = {
        "model": model,
        "messages": [{"role": "user", "content": "Reply with the single word: ok"}],
        "max_tokens": 12,
        "temperature": 0,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    try:
        answer = await chat_client.post_json(
            "/v1/chat/completions", body, timeout_s=SLOW_TIMEOUT_S, retry=False
        )
        message = answer["choices"][0]["message"]
    except (InferenceError, KeyError, IndexError, TypeError) as exc:
        result.add("thinking", "skipped", f"Not checked: {_server_message(exc)}")
        return
    content = message.get("content") if isinstance(message, dict) else None
    reasoning = message.get("reasoning_content") if isinstance(message, dict) else None
    thinks = bool(reasoning) or (isinstance(content, str) and "<think" in content.lower())
    if thinks:
        result.add("thinking", "warn", "The model still thinks before answering.", code="thinking_on")
        result.advice = result.advice or ADVICE["thinking_on"]
    else:
        result.add("thinking", "pass", "Thinking is off.")


def _classify_request_error(exc: InferenceError, *, picture: bool) -> tuple[str, str]:  # noqa: PLR0911
    text = str(exc).lower()
    if picture and any(w in text for w in ("image", "multimodal", "vision", "mmproj", "media")):
        return "image_refused", f"The server refused the picture: {_server_message(exc)}"
    if isinstance(exc, InferenceProtocolError) and ("probabilit" in text or "logprobs" in text):
        return "no_probabilities", "The answer holds no first-token probabilities."
    if "logprob" in text:
        return "no_probabilities", f"The server refused probabilities: {_server_message(exc)}"
    if isinstance(exc, InferenceProtocolError) and "http" not in text:
        return "bad_answer", _server_message(exc)
    if isinstance(exc, InferenceTimeout):
        return "timeout", "The server took too long to answer a picture."
    if isinstance(exc, InferenceUnavailable):
        return "unreachable", _server_message(exc)
    return "request_refused", _server_message(exc)


async def _decision(
    client: EndpointClient, model: str, caps: Capabilities, route: RouteChoice, result: CheckResult
) -> None:
    """One real decision request on the probe photograph, as the streams make it."""
    backend = LlamaDecisionBackend(
        client,
        model=model,
        profile=profile_for(model),
        route=route,
        capabilities=lambda: caps,
        clock=SystemClock(),
    )
    spec = analyse(PROBE_QUESTION).spec
    started = time.monotonic()
    try:
        outcome = await backend.decide(DecisionRequest(images=[PROBE_JPEG], asks=[spec]))
    except InferenceError as exc:
        code, text = _classify_request_error(exc, picture=True)
        result.add("decision", "fail", text, code=code)
        return
    except (KeyError, ValueError, TypeError) as exc:
        result.add("decision", "fail", f"The answer could not be read: {clean_text(exc)}", code="bad_answer")
        return
    seconds = time.monotonic() - started
    used = outcome.routes[0] if outcome.routes else "unknown"
    result.readout_route = used
    readout = outcome.readouts[0]
    result.add("picture", "pass", "The server accepted a picture.")
    result.add(
        "probabilities",
        "pass",
        "It returns first-token probabilities; decisions will read them with the "
        + ("llama.cpp route (logit bias)." if used == "logit-bias" else "generic route (logprobs)."),
    )
    answer = spec.key_for(readout.top)
    verdict = "as a person would" if answer == PROBE_EXPECTED else "not what a person would say"
    result.add(
        "sample",
        "pass" if answer == PROBE_EXPECTED else "warn",
        f"On the sample photo (a dog at a bowl), “{PROBE_QUESTION}” was answered “{clean_text(answer, 20)}” "
        f"({readout.confidence:.0%}): {verdict}. One request took {seconds:.1f} s; that is not a speed "
        "measurement.",
    )


async def _json_schema(client: EndpointClient, model: str, result: CheckResult) -> None:
    chat = LlamaChatClient(client, model=model, profile=profile_for(model), timeout_s=SLOW_TIMEOUT_S)
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {"colour": {"type": "string", "enum": ["red", "green", "blue"]}},
        "required": ["colour"],
        "additionalProperties": False,
    }
    try:
        answer = await chat.complete(
            [ChatMessage("user", "Pick one colour from the list and answer in JSON.")],
            max_tokens=40,
            json_schema=schema,
        )
        value = json.loads(answer)
    except InferenceError as exc:
        text = str(exc).lower()
        code = (
            "no_json_schema"
            if "schema" in text or "http 4" in text
            else _classify_request_error(exc, picture=False)[0]
        )
        result.add("json", "fail", f"No JSON answer: {_server_message(exc)}", code=code)
        return
    except ValueError:
        result.add("json", "fail", "The answer was not JSON.", code="no_json_schema")
        return
    if isinstance(value, dict) and value.get("colour") in schema["properties"]["colour"]["enum"]:
        result.add("json", "pass", "It answers in a JSON schema.")
    else:
        result.add("json", "fail", "The answer ignored the JSON schema.", code="no_json_schema")


async def _embeddings(client: EndpointClient, model: str, result: CheckResult) -> None:
    try:
        body = await client.post_json(
            "/v1/embeddings",
            {"model": model, "input": ["a dog at a bowl"]},
            timeout_s=QUICK_TIMEOUT_S,
            retry=False,
        )
        vector = body["data"][0]["embedding"]
        size = len(vector)
        floats = all(isinstance(x, int | float) for x in vector[:8])
    except InferenceError as exc:
        text = str(exc).lower()
        code = "no_embeddings" if "http 4" in text or "http 5" in text else _failure_code(exc, key_sent=False)
        result.add("embedding", "fail", f"No vector: {_server_message(exc)}", code=code)
        return
    except KeyError, IndexError, TypeError:
        result.add("embedding", "fail", "The answer holds no vector.", code="no_embeddings")
        return
    if size == 0 or not floats:
        result.add("embedding", "fail", "The vector is empty.", code="no_embeddings")
        return
    result.embed_dim = size
    result.add("embedding", "pass", f"It returns vectors of {size} numbers.")


async def _perception(client: EndpointClient, result: CheckResult, *, key_sent: bool) -> None:
    try:
        response = await client.get_raw("/health", timeout_s=QUICK_TIMEOUT_S)
    except InferenceError as exc:
        result.add(
            "reach", "fail", "Could not reach the service.", code=_failure_code(exc, key_sent=key_sent)
        )
        return
    try:
        body = response.json()
    except ValueError:
        body = None
    if response.status_code != 200 or not isinstance(body, dict) or "status" not in body:
        result.add(
            "reach",
            "fail",
            f"The answer for /health (HTTP {response.status_code}) is not the service's.",
            code="not_perception",
        )
        return
    result.server_kind = "perception"
    result.add("reach", "pass", "The service answers.")
    status = body.get("status")
    if status == "failed":
        result.add(
            "health",
            "fail",
            f"It reports a failure: {clean_text(body.get('last_error') or 'no reason given')}",
            code="perception_failed",
        )
        return
    if status == "loading":
        result.add("health", "warn", "It is still loading its models.", code="perception_loading")
    else:
        result.add(
            "health",
            "pass",
            "It is ready"
            + (" (its models load on the first request)." if status == "idle-unloaded" else "."),
        )
    detectors = body.get("detectors")
    if "capabilities" not in body and "detectors" not in body:
        # Without the key /health reports the status only: the key is missing or wrong.
        if key_sent:
            result.add("key", "fail", "The service does not accept this key.", code="key_refused")
        else:
            result.add("key", "fail", "The service wants a key to say more.", code="key_needed")
        return
    names = sorted(str(k) for k in detectors) if isinstance(detectors, Mapping) else []
    result.detectors = [clean_text(n, 40) for n in names][:10]
    result.heatmaps = True
    result.add("heatmaps", "pass", "It makes heatmaps.")
    if names:
        result.add("boxes", "pass", "It finds boxes with: " + ", ".join(result.detectors) + ".")
    else:
        result.add("boxes", "warn", "It has no box detector: heatmaps only.", code="perception_no_detector")


async def check_provider(
    role: EndpointName,
    config: ProviderConfig,
    *,
    readout_route: str = "auto",
    transport: httpx.AsyncBaseTransport | None = None,
) -> CheckResult:
    """Test one role's provider. Never raises for a server's behaviour; the result says."""
    route: RouteChoice = "auto"
    if readout_route == "logit-bias":
        route = LOGIT_BIAS
    elif readout_route == "openai-logprobs":
        route = OPENAI_LOGPROBS
    result = CheckResult(role=role)
    client = EndpointClient(
        f"test-{role}",
        config.url,
        key=config.key,
        timeout_s=QUICK_TIMEOUT_S,
        connect_timeout_s=CONNECT_TIMEOUT_S,
        transport=transport,
    )
    key_sent = config.key is not None
    try:
        if role == "perception":
            await _perception(client, result, key_sent=key_sent)
            return result.finish()
        body = await _reach(client, result, key_sent=key_sent)
        if body is None:
            return result.finish()
        models = [clean_text(m.get("id"), 100) for m in body["data"] if isinstance(m, dict) and m.get("id")][
            :MAX_MODELS
        ]
        result.models = models
        caps = await _kind(client, models, result)
        model = _chosen_model(config, models, result)
        if role in ("fast", "fast_hd"):
            if caps.vision is False:
                result.add(
                    "picture", "fail", "The server says this model cannot read pictures.", code="no_vision"
                )
            else:
                await _decision(client, model, caps, route, result)
            await _thinking_off(client, model, result)
        elif role == "deep":
            await _json_schema(client, model, result)
            await _thinking_off(client, model, result)
        elif role == "embed":
            await _embeddings(client, model, result)
        return result.finish()
    finally:
        await client.aclose()
