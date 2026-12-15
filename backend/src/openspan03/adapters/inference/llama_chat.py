"""Decisions from the fast model over llama-server's chat route (plan 2.3, 8.3; task 2.8).

Request layout (phase0-engine H2): system message, then the frame(s) in their own user
message, then the decision task in a second user message. On hybrid models such as
Qwen3.5 the server reuses a cached prompt only up to saved checkpoints, and one sits at
the start of the last user message: with this layout every ask after the first on the
same frame evaluates only its task (~70 tokens instead of ~300). Reuse also needs a
byte-identical system message and identical image bytes, so the data URLs are built
once per beat and shared by its asks.

How the option probabilities are read is a `ReadoutRoute` strategy (H1; the routes
agree to 0.0002):
- `LogitBiasRoute` (primary on llama.cpp): `logit_bias` +100 on the option-letter
  tokens, `top_k` = options, `post_sampling_probs`: every option comes back by
  construction. Needs the letters' token ids (`/tokenize`).
- `OpenAILogprobsRoute` (portable fallback): `logprobs` + `top_logprobs` large enough
  for the options; covered mass under the profile minimum is an abstention.
"""

from __future__ import annotations

import asyncio
import base64
import math
import weakref
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Executor
from dataclasses import dataclass
from typing import Any, Literal, Protocol, runtime_checkable

from prometheus_client import CollectorRegistry, Counter, Histogram

from openspan03.adapters.inference.endpoints import Capabilities, EndpointClient
from openspan03.adapters.inference.prompts import DEFAULT_STATE, ModelProfile, decision_task, system_prompt
from openspan03.clock import Clock, SystemClock
from openspan03.domain.readout import Readout, readout_from_logprobs
from openspan03.errors import InferenceProtocolError
from openspan03.metrics import LATENCY_BUCKETS, Metrics
from openspan03.ports.inference import DecisionRequest, DecisionResult

CHAT_PATH = "/v1/chat/completions"
LOGIT_BIAS_VALUE = 100


def jpeg_data_url(jpeg: bytes) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")


def build_decision_request(  # noqa: PLR0917 - plan 8.3 signature, image URLs instead of bytes
    model: str,
    system: str,
    image_urls: Sequence[str],
    task_json: str,
    slot: int,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Plan 8.3 with the split layout: [system][user: images][user: task]."""
    if not image_urls:
        raise ValueError("a decision needs at least one image")
    body: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": [{"type": "image_url", "image_url": {"url": u}} for u in image_urls]},
            {"role": "user", "content": task_json},
        ],
        "max_tokens": 1,
        "temperature": 0,
        "logprobs": True,
        "top_logprobs": 20,
        "cache_prompt": True,
        "id_slot": slot,
    }
    body.update(
        extra or {}
    )  # profile extras ({"chat_template_kwargs": {"enable_thinking": False}}), route fields
    return body


def parse_decision_response(body: Mapping[str, Any]) -> dict[str, float]:
    """First-token candidates as {token_text: logprob}. Feed into readout_from_logprobs."""
    try:
        first = body["choices"][0]["logprobs"]["content"][0]
        return {item["token"]: float(item["logprob"]) for item in first["top_logprobs"]}
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise InferenceProtocolError("decision response has no first-token logprobs") from exc


def parse_post_sampling_response(body: Mapping[str, Any]) -> dict[str, float]:
    """llama.cpp's `post_sampling_probs` answer as {token_text: logprob} (zero probabilities dropped)."""
    try:
        first = body["choices"][0]["logprobs"]["content"][0]
        probs = {item["token"]: float(item["prob"]) for item in first["top_probs"]}
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise InferenceProtocolError("decision response has no post-sampling probabilities") from exc
    if any(not 0.0 <= p <= 1.0 for p in probs.values()):
        raise InferenceProtocolError("decision response has post-sampling probabilities outside [0, 1]")
    return {token: math.log(p) for token, p in probs.items() if p > 0.0}


def top_logprobs_for(n_options: int) -> int:
    """Candidates to request on the logprobs route: other tokens ({", The, lowercase
    letters) take places in the list, so 24 returned only 13-23 of 24 letters (H1)."""
    wanted = max(20, 3 * n_options)
    return max(wanted, 50) if n_options > 8 else wanted


# --- timings -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Timings:
    """llama-server's `timings` block: what the prompt cost."""

    prompt_n: int  # tokens evaluated (small when the cached prefix was reused)
    prompt_ms: float
    cache_n: int  # tokens taken from the cache


def parse_timings(body: Mapping[str, Any]) -> Timings | None:
    raw = body.get("timings")
    if not isinstance(raw, Mapping):
        return None
    try:
        return Timings(
            prompt_n=int(raw["prompt_n"]),
            prompt_ms=float(raw.get("prompt_ms", 0.0)),
            cache_n=int(raw.get("cache_n", 0)),
        )
    except KeyError, TypeError, ValueError:
        return None


# --- readout routes ----------------------------------------------------------------------------


@runtime_checkable
class ReadoutRoute(Protocol):
    """How one decision request is built and its first-token candidates are read."""

    @property
    def name(self) -> str: ...

    @property
    def path(self) -> str: ...

    @property
    def needs_label_tokens(self) -> bool: ...

    def build(
        self,
        *,
        model: str,
        system: str,
        image_urls: Sequence[str],
        task_json: str,
        slot: int,
        extra: Mapping[str, Any],
        labels: Sequence[str],
        label_tokens: Mapping[str, int] | None = None,
    ) -> dict[str, Any]: ...

    def parse(self, body: Mapping[str, Any]) -> dict[str, float]:
        """{token_text: logprob} of the first generated token."""
        ...


class OpenAILogprobsRoute:
    """`logprobs` + `top_logprobs` on the chat route (any OpenAI-style server)."""

    name = "openai-logprobs"
    path = CHAT_PATH
    needs_label_tokens = False

    def build(
        self,
        *,
        model: str,
        system: str,
        image_urls: Sequence[str],
        task_json: str,
        slot: int,
        extra: Mapping[str, Any],
        labels: Sequence[str],
        label_tokens: Mapping[str, int] | None = None,
    ) -> dict[str, Any]:
        fields = {**extra, "top_logprobs": top_logprobs_for(len(labels))}
        return build_decision_request(model, system, image_urls, task_json, slot, fields)

    def parse(self, body: Mapping[str, Any]) -> dict[str, float]:
        return parse_decision_response(body)


class LogitBiasRoute:
    """llama.cpp sampler fields on the chat route: the options are the only candidates."""

    name = "logit-bias"
    path = CHAT_PATH
    needs_label_tokens = True

    def build(
        self,
        *,
        model: str,
        system: str,
        image_urls: Sequence[str],
        task_json: str,
        slot: int,
        extra: Mapping[str, Any],
        labels: Sequence[str],
        label_tokens: Mapping[str, int] | None = None,
    ) -> dict[str, Any]:
        if label_tokens is None or any(label not in label_tokens for label in labels):
            raise ValueError("the logit-bias route needs a token id for every option label")
        n = len(labels)
        fields = {
            **extra,
            "logit_bias": {str(label_tokens[label]): LOGIT_BIAS_VALUE for label in labels},
            "top_k": n,
            "n_probs": n,
            "top_logprobs": n,
            "post_sampling_probs": True,
            "temperature": 1.0,
            "top_p": 1.0,
            "min_p": 0.0,
            "typical_p": 1.0,
        }
        return build_decision_request(model, system, image_urls, task_json, slot, fields)

    def parse(self, body: Mapping[str, Any]) -> dict[str, float]:
        return parse_post_sampling_response(body)


OPENAI_LOGPROBS = OpenAILogprobsRoute()
LOGIT_BIAS = LogitBiasRoute()


class LabelTokens:
    """Token ids of option letters on one server, from llama.cpp's `/tokenize` (cached).

    `ids()` returns None when a label is not a single token or the server has no
    `/tokenize`: the caller then uses the logprobs route.
    """

    def __init__(self, endpoint: EndpointClient) -> None:
        self._endpoint = endpoint
        self._ids: dict[str, int | None] = {}
        self._unsupported = False

    async def ids(self, labels: Sequence[str]) -> dict[str, int] | None:
        if self._unsupported:
            return None
        for label in labels:
            if label in self._ids:
                continue
            try:
                answer = await self._endpoint.post_json("/tokenize", {"content": label, "add_special": False})
            except InferenceProtocolError:
                self._unsupported = True
                return None
            tokens = answer.get("tokens")
            single = isinstance(tokens, list) and len(tokens) == 1 and isinstance(tokens[0], int)
            self._ids[label] = tokens[0] if single and isinstance(tokens, list) else None
        found = {label: self._ids[label] for label in labels}
        if any(v is None for v in found.values()):
            return None
        return {label: v for label, v in found.items() if v is not None}


# --- metrics -----------------------------------------------------------------------------------

_TOKEN_BUCKETS = (1, 4, 16, 64, 128, 256, 512, 1024, 2048, 4096, 8192)


@dataclass(frozen=True, slots=True)
class _Instruments:
    prompt_tokens: Histogram
    prompt_seconds: Histogram
    abstentions: Counter


_INSTRUMENTS: weakref.WeakKeyDictionary[CollectorRegistry, _Instruments] = weakref.WeakKeyDictionary()


def _instruments(registry: CollectorRegistry) -> _Instruments:
    found = _INSTRUMENTS.get(registry)
    if found is None:
        found = _Instruments(
            prompt_tokens=Histogram(
                "openspan03_llama_prompt_tokens",
                "Prompt tokens the server evaluated per decision (timings.prompt_n).",
                ["endpoint"],
                buckets=_TOKEN_BUCKETS,
                registry=registry,
            ),
            prompt_seconds=Histogram(
                "openspan03_llama_prompt_seconds",
                "Prompt processing time per decision (timings.prompt_ms).",
                ["endpoint"],
                buckets=LATENCY_BUCKETS,
                registry=registry,
            ),
            abstentions=Counter(
                "openspan03_decision_abstentions",
                "Decisions whose covered mass was under the model profile's minimum.",
                ["endpoint"],
                registry=registry,
            ),
        )
        _INSTRUMENTS[registry] = found
    return found


# --- the backend -------------------------------------------------------------------------------

RouteChoice = ReadoutRoute | Literal["auto"]


class LlamaDecisionBackend:
    """DecisionBackend over a llama-server (or any OpenAI-style server).

    The asks of one request go one after another on one server slot: the first pays
    for the image, the others reuse the cached prefix. `slots` should match the
    server's parallel slots (-np). `route="auto"` picks the logit-bias route when the
    endpoint's capability probe found llama.cpp, else the logprobs route.
    """

    def __init__(
        self,
        endpoint: EndpointClient,
        *,
        model: str,
        profile: ModelProfile,
        route: RouteChoice = "auto",
        capabilities: Callable[[], Capabilities | None] | None = None,
        slots: int = 1,
        metrics: Metrics | None = None,
        clock: Clock | None = None,
        executor: Executor | None = None,
    ) -> None:
        if slots < 1:
            raise ValueError("slots must be >= 1")
        self._endpoint = endpoint
        self._model = model
        self._profile = profile
        self._route = route
        self._capabilities = capabilities or (lambda: None)
        self._clock = clock or SystemClock()
        self._metrics = metrics
        self._instruments = _instruments(metrics.registry) if metrics is not None else None
        self._label_tokens = LabelTokens(endpoint)
        self._tokens_model: str | None = None
        self._slots = [asyncio.Lock() for _ in range(slots)]
        self._next_slot = 0
        self._executor = executor  # base64 of the frames (the app's image pool)

    def current_route(self) -> ReadoutRoute:
        if self._route != "auto":
            return self._route
        caps = self._capabilities()
        if caps is not None and caps.model != self._tokens_model:
            self._label_tokens = LabelTokens(self._endpoint)  # another model: other token ids
            self._tokens_model = caps.model
        return LOGIT_BIAS if caps is not None and caps.llama_cpp else OPENAI_LOGPROBS

    async def decide(self, request: DecisionRequest) -> DecisionResult:
        if not request.images:
            raise ValueError("a decision needs at least one image")
        if request.states and len(request.states) != len(request.asks):
            raise ValueError("states must be empty or hold one state per ask")
        if not request.asks:
            return DecisionResult(readouts=[], latency_ms=0.0, model=self._model)
        started = self._clock.monotonic()
        system = system_prompt(request.context)
        # Encoded once per beat: every ask sends the very same bytes (cache key).
        images = list(request.images)
        image_urls = await asyncio.get_running_loop().run_in_executor(
            self._executor, lambda: [jpeg_data_url(i) for i in images]
        )
        route = self.current_route()
        readouts: list[Readout] = []
        abstained: list[bool] = []
        prompt_tokens: list[int] = []
        routes: list[str] = []
        slot = self._pick_slot(request.slot)
        async with self._slots[slot]:
            for i, spec in enumerate(request.asks):
                ask_started = self._clock.monotonic()
                labels = spec.labels()
                ask_route, tokens = route, None
                if route.needs_label_tokens:
                    tokens = await self._label_tokens.ids(labels)
                    if tokens is None:
                        ask_route = OPENAI_LOGPROBS
                body = ask_route.build(
                    model=self._model,
                    system=system,
                    image_urls=image_urls,
                    task_json=decision_task(
                        spec, state=request.states[i] if request.states else DEFAULT_STATE
                    ),
                    slot=slot,
                    extra=self._profile.chat_extra(),
                    labels=labels,
                    label_tokens=tokens,
                )
                answer = await self._endpoint.post_json(ask_route.path, body)
                readout = readout_from_logprobs(
                    ask_route.parse(answer), labels, temperature=self._profile.temperature(spec.kind)
                )
                low = readout.covered_mass < self._profile.min_covered_mass
                timings = parse_timings(answer)
                readouts.append(readout)
                abstained.append(low)
                prompt_tokens.append(timings.prompt_n if timings is not None else -1)
                routes.append(ask_route.name)
                self._observe(self._clock.monotonic() - ask_started, timings, low)
        return DecisionResult(
            readouts=readouts,
            latency_ms=(self._clock.monotonic() - started) * 1000.0,
            model=self._model,
            abstained=abstained,
            prompt_tokens=prompt_tokens,
            routes=routes,
        )

    def _pick_slot(self, preferred: int | None) -> int:
        """The preferred slot (modulo the slot count), else a free one, else the next in turn."""
        n = len(self._slots)
        if preferred is not None:
            return preferred % n
        for i in range(n):
            slot = (self._next_slot + i) % n
            if not self._slots[slot].locked():
                self._next_slot = slot + 1
                return slot
        slot = self._next_slot % n
        self._next_slot = slot + 1
        return slot

    def _observe(self, seconds: float, timings: Timings | None, abstained: bool) -> None:
        if self._metrics is None or self._instruments is None:
            return
        self._metrics.stage_latency.labels(stage="decide").observe(seconds)
        name = self._endpoint.name
        if timings is not None:
            self._instruments.prompt_tokens.labels(endpoint=name).observe(timings.prompt_n)
            self._instruments.prompt_seconds.labels(endpoint=name).observe(timings.prompt_ms / 1000.0)
        if abstained:
            self._instruments.abstentions.labels(endpoint=name).inc()
