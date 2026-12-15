"""Ask compiler service (plan 2.4, task 2.11): question -> AskSpec, never failing.

1. The heuristic rules (openspan03.domain.ask_rules) give a runnable spec from the wording.
2. The deep model refines it with schema-constrained JSON (thinking off), optionally
   looking at a sample frame to propose concrete options for choice asks.
3. The fixed rules are applied again on top of the model's output (window and latch
   polarity always come from the rules; the kind too, unless the rules are unsure of it,
   see ask_rules.KIND_OVERRIDE_BELOW: then the schema lets the model pick bool, choice or
   count), then Pydantic validation and clamps.
4. On timeout, an unavailable endpoint, invalid JSON or any other failure, the heuristic
   spec is returned, so adding an ask never fails.

Deep results are kept in an LRU cache with a TTL, keyed by (normalised question, model
id, frame hash or none). Concurrent compiles of the same key share one model call.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import threading
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, Protocol, runtime_checkable

from openspan03.clock import Clock
from openspan03.domain.ask_rules import (
    ABSTAIN_BELOW_RANGE,
    KIND_OVERRIDE_BELOW,
    MAX_DESCRIPTION_CHARS,
    MAX_PROBE_CHARS,
    MAX_TARGET_CHARS,
    OVERRIDABLE_KINDS,
    Analysis,
    analyse,
    normalise_question,
    preview_line,
    refine,
)
from openspan03.domain.asks import MAX_CADENCE_HZ, MAX_OPTIONS, MIN_CADENCE_HZ, AskSpec
from openspan03.errors import InferenceTimeout
from openspan03.services.inference_scheduler import InferenceScheduler

__all__ = [
    "COMPILE_SYSTEM_PROMPT",
    "AskCompiler",
    "CompileResult",
    "JsonChat",
    "compile_schema",
    "preview_line",
]

_log = logging.getLogger(__name__)

DEFAULT_TIMEOUT_S = 20.0  # Phase 0: p95 9.5 s for a choice spec with a frame
DEFAULT_CACHE_SIZE = 256
DEFAULT_CACHE_TTL_S = 3600.0
DEFAULT_MAX_CONCURRENT = 2  # deep compiles at once; more get the heuristic spec at once
COMPILE_STREAM = "ask-compiler"  # the scheduler's stream name for compiles

COMPILE_SYSTEM_PROMPT = """\
You refine a plain-English question about a live video stream for a small vision model \
that checks the stream frame by frame. The app has already decided the kind of answer; \
do not change it unless the message says you may. Reply with the JSON object only.

Fields:
- probe: one question the small model can answer from a single frame. Present tense, \
ends with "?", at most 200 characters.
- target: the noun phrase for the thing to look for (used for heatmaps and boxes), 1 to 6 \
words, or "" when the question is about the whole scene.
- cadence_hz: how often to check, 0.2 to 5. Fast events (falls, collisions, someone \
entering) 2-5; slow states (doors, lights, counts of parked things) 0.5-1.
- abstain_below: 0.4 to 0.7, the confidence under which the answer is "cannot tell".
- options (choice questions only): 2 to 12 concrete, mutually exclusive answers that cover \
what is likely. key is a short snake_case identifier; description is one short sentence \
saying what the frame shows for that answer. Do not add "other" or "cannot tell": the app \
adds them.
- kind (only when the message says you may change it): "bool" for a yes/no question, \
"choice" for one of several answers (then give options), "count" for how many.
"""


@runtime_checkable
class JsonChat(Protocol):
    """The narrow slice of the deep chat client the compiler needs.

    complete_json sends one request with `response_format` json_schema and thinking off,
    and returns the parsed object. It raises an openspan03.errors.InferenceError subclass
    (or anything else) on failure; the compiler falls back in every case.
    """

    @property
    def model_id(self) -> str: ...

    async def complete_json(
        self,
        system: str,
        user_text: str,
        schema: Mapping[str, Any],
        *,
        image_jpeg: bytes | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
    ) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class CompileResult:
    spec: AskSpec
    source: Literal["heuristic", "deep"]
    warnings: tuple[str, ...] = ()


def compile_schema(kind: str, *, kind_open: bool = False) -> dict[str, Any]:
    """JSON schema for the model's answer. Letters are never asked for: the app assigns
    them. Options are asked for choice asks only; the rules fix the others' options.
    With `kind_open` (the rules are unsure of the kind) the model also gives a kind, and
    options are optional (used when it picks choice)."""
    low, high = ABSTAIN_BELOW_RANGE
    properties: dict[str, Any] = {
        "probe": {"type": "string", "minLength": 5, "maxLength": MAX_PROBE_CHARS},
        "target": {"type": "string", "maxLength": MAX_TARGET_CHARS},
        "cadence_hz": {"type": "number", "minimum": MIN_CADENCE_HZ, "maximum": MAX_CADENCE_HZ},
        "abstain_below": {"type": "number", "minimum": low, "maximum": high},
    }
    if kind_open:
        properties["kind"] = {"type": "string", "enum": list(OVERRIDABLE_KINDS)}
    if kind == "choice" or kind_open:
        properties["options"] = {
            "type": "array",
            "minItems": 0 if kind_open else 2,
            "maxItems": MAX_OPTIONS - 2,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["key", "description"],
                "properties": {
                    "key": {"type": "string", "pattern": "^[a-z0-9_]{1,32}$"},
                    "description": {"type": "string", "minLength": 2, "maxLength": MAX_DESCRIPTION_CHARS},
                },
            },
        }
    return {
        "type": "object",
        "additionalProperties": False,
        "required": [p for p in properties if not (kind_open and p == "options")],
        "properties": properties,
    }


_KIND_TEXT = {
    "bool": "bool (yes or no)",
    "count": "count (how many)",
    "choice": "choice (one of several options)",
    "window": "window (judged from a strip of recent frames)",
}


def kind_open(analysis: Analysis) -> bool:
    """The rules are unsure of the kind: the model may pick bool, choice or count."""
    spec = analysis.spec
    return (
        analysis.kind_confidence < KIND_OVERRIDE_BELOW
        and spec.kind in OVERRIDABLE_KINDS
        and spec.latch is None
    )


def _user_text(analysis: Analysis, *, with_frame: bool) -> str:
    spec = analysis.spec
    kind_line = (
        f"Kind (suggested; the wording is ambiguous, you may change it to bool, choice or count): "
        f"{_KIND_TEXT[spec.kind]}"
        if kind_open(analysis)
        else f"Kind (fixed): {_KIND_TEXT[spec.kind]}"
    )
    lines = [
        f"Question: {analysis.question}",
        kind_line,
        f"Draft probe: {spec.probe}",
        f"Draft target: {spec.target or ''}",
    ]
    if spec.kind == "choice":
        lines.append(
            "Propose options that fit what this stream could show over time, judging from the sample frame."
            if with_frame
            else "Propose options from the wording."
        )
    return "\n".join(lines)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


_Key = tuple[str, str, str | None]


@dataclass(slots=True)
class _Entry:
    result: CompileResult
    expires_at: float


class AskCompiler:
    def __init__(
        self,
        chat: JsonChat | None,
        *,
        clock: Clock,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        cache_size: int = DEFAULT_CACHE_SIZE,
        cache_ttl_s: float = DEFAULT_CACHE_TTL_S,
        scheduler: InferenceScheduler | None = None,
        max_concurrent: int = DEFAULT_MAX_CONCURRENT,
        chat_source: Callable[[], JsonChat | None] | None = None,
    ) -> None:
        if timeout_s <= 0 or cache_size < 1 or cache_ttl_s <= 0:
            raise ValueError("timeout_s and cache_ttl_s must be positive and cache_size at least 1")
        self._fixed_chat = chat
        self._chat_source = chat_source  # when set: asked on every compile (providers change live)
        self._clock = clock
        self._timeout_s = timeout_s
        self._cache_size = cache_size
        self._cache_ttl_s = cache_ttl_s
        self._cache: OrderedDict[_Key, _Entry] = OrderedDict()
        self._cache_lock = threading.Lock()  # the cache may also be read from worker threads
        self._inflight: dict[_Key, asyncio.Task[CompileResult]] = {}
        self._scheduler = scheduler  # deep calls queue behind live escalations (review M3)
        self._max_concurrent = max(1, max_concurrent)
        self._busy = 0

    async def compile(self, question: str, sample_frame: bytes | None = None) -> CompileResult:
        """A spec for `question`. Never raises (except cancellation of the caller)."""
        analysis = analyse(question)
        chat = self._chat_source() if self._chat_source is not None else self._fixed_chat
        if chat is None:
            return self._heuristic(analysis, "no deep model configured")
        frame = sample_frame if sample_frame and analysis.spec.kind == "choice" else None
        frame_hash = await asyncio.to_thread(_sha256, frame) if frame is not None else None
        key: _Key = (normalise_question(question), chat.model_id, frame_hash)
        cached = self._cache_get(key)
        if cached is not None:
            return cached
        task = self._inflight.get(key)
        if task is None:
            task = asyncio.create_task(self._deep(chat, question, analysis, frame, key))
            self._inflight[key] = task
            task.add_done_callback(lambda _t: self._inflight.pop(key, None))
        # shield: a caller that gives up does not cancel the call the others wait for
        return await asyncio.shield(task)

    async def _deep(
        self, chat: JsonChat, question: str, analysis: Analysis, frame: bytes | None, key: _Key
    ) -> CompileResult:
        if self._busy >= self._max_concurrent:  # the route's cap: the deep slot is for the streams
            return self._heuristic(analysis, "deep model busy with other compiles")

        def call() -> Awaitable[dict[str, Any]]:
            return chat.complete_json(
                COMPILE_SYSTEM_PROMPT,
                _user_text(analysis, with_frame=frame is not None),
                compile_schema(analysis.spec.kind, kind_open=kind_open(analysis)),
                image_jpeg=frame,
                timeout_s=self._timeout_s,
            )

        self._busy += 1
        try:
            async with asyncio.timeout(self._timeout_s):  # queueing counts against the timeout
                if self._scheduler is not None:  # batch class: live escalations go first
                    proposal = await self._scheduler.submit(
                        call, stream=COMPILE_STREAM, endpoint="deep", live=False, deadline_s=self._timeout_s
                    )
                else:
                    proposal = await call()
            refined = refine(question, proposal)
        except Exception as exc:  # any failure falls back: adding an ask never fails
            reason = "timeout" if isinstance(exc, TimeoutError | InferenceTimeout) else type(exc).__name__
            _log.warning("ask compile: deep model not used (%s); using the heuristic spec", reason)
            return self._heuristic(analysis, f"deep model not used ({reason})")
        finally:
            self._busy -= 1
        result = CompileResult(spec=refined.spec, source="deep", warnings=refined.warnings)
        self._cache_put(key, result)
        return result

    @staticmethod
    def _heuristic(analysis: Analysis, why: str) -> CompileResult:
        warnings = (*analysis.warnings, f"{why}; the spec comes from the wording alone")
        return CompileResult(spec=analysis.spec, source="heuristic", warnings=warnings)

    def _cache_get(self, key: _Key) -> CompileResult | None:
        now = self._clock.monotonic()
        with self._cache_lock:
            entry = self._cache.get(key)
            if entry is None:
                return None
            if entry.expires_at <= now:
                del self._cache[key]
                return None
            self._cache.move_to_end(key)
            return entry.result

    def _cache_put(self, key: _Key, result: CompileResult) -> None:
        expires_at = self._clock.monotonic() + self._cache_ttl_s
        with self._cache_lock:
            self._cache[key] = _Entry(result, expires_at)
            self._cache.move_to_end(key)
            while len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)
