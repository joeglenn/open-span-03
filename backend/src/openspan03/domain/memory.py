"""Memory rules (plan 2.7): what a note is, when one is written, what goes into the
working context, how rollup windows are cut, how search results are fused, what
retention may delete, and what an ask's event history says.

Pure: no I/O, no clock. Callers pass times in.

Levels in `memory_notes.level`:

| level | what | window |
|---|---|---|
| 0 | scene note (1-2 sentences, keyframe) | the moment it describes |
| 1 | 10-minute rollup | 10 minutes, UTC aligned |
| 2 | hourly rollup | 1 hour |
| 3 | daily rollup | 1 day (UTC) |
"""

from __future__ import annotations

import json
import math
import re
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import IntEnum, StrEnum
from typing import TYPE_CHECKING, Annotated, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from openspan03.domain.asks import AskSpec, HysteresisAggregate
from openspan03.domain.model_names import MODEL_NAME
from openspan03.domain.models import Event, EventKind
from openspan03.domain.retention import retention_cutoff

if TYPE_CHECKING:
    from openspan03.domain.change import ChangeConfig, ChangeResult

# --- levels and windows ------------------------------------------------------------------------


class NoteLevel(IntEnum):
    SCENE = 0
    TEN_MINUTES = 1
    HOUR = 2
    DAY = 3


ROLLUP_LEVELS: tuple[NoteLevel, ...] = (NoteLevel.TEN_MINUTES, NoteLevel.HOUR, NoteLevel.DAY)
WINDOW_SECONDS: Mapping[NoteLevel, int] = {
    NoteLevel.TEN_MINUTES: 600,
    NoteLevel.HOUR: 3600,
    NoteLevel.DAY: 86400,
}
_EPOCH = datetime(2000, 1, 1, tzinfo=UTC)  # windows are aligned to UTC midnight


def _span(level: NoteLevel) -> int:
    try:
        return WINDOW_SECONDS[level]
    except KeyError:
        raise ValueError(f"{level!r} is not a rollup level") from None


def window_floor(at: datetime, level: NoteLevel) -> datetime:
    """Start of the rollup window of `level` that holds `at` (UTC aligned)."""
    span = _span(level)
    seconds = math.floor((at - _EPOCH).total_seconds())
    return _EPOCH + timedelta(seconds=seconds - seconds % span)


def window_end(start: datetime, level: NoteLevel) -> datetime:
    return start + timedelta(seconds=_span(level))


# --- embedders ---------------------------------------------------------------------------------

_EMBEDDER_NAME = MODEL_NAME  # one rule for every model name (domain/model_names.py)


@dataclass(frozen=True, slots=True)
class EmbedderId:
    """Which model made a vector, and its size. Vectors of different embedders are never
    compared: the image embedder may be swapped, and a new one starts its own index."""

    name: str
    dim: int

    def __post_init__(self) -> None:
        if self.dim < 1 or self.dim > 16000:
            raise ValueError("embedder dim must be between 1 and 16000")
        if not _EMBEDDER_NAME.fullmatch(self.name):
            raise ValueError("embedder name must be 1-200 letters, digits or ._:/@+-")

    @property
    def key(self) -> str:
        return f"{self.name}#{self.dim}"


@dataclass(frozen=True, slots=True)
class EmbeddedVector:
    embedder: EmbedderId
    values: tuple[float, ...]

    def __post_init__(self) -> None:
        if len(self.values) != self.embedder.dim:
            raise ValueError(f"vector must have {self.embedder.dim} dimensions, got {len(self.values)}")
        if not all(math.isfinite(v) for v in self.values):
            raise ValueError("vector values must be finite")


# --- notes ---------------------------------------------------------------------------------------

MAX_NOTE_CHARS = 300
MAX_ROLLUP_CHARS = 600
MAX_ENTITIES = 12
MAX_ENTITY_CHARS = 60
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


class Note(BaseModel):
    """A `memory_notes` row with its wall-clock span (kept in `memory_note_meta`)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    stream_id: str
    run_id: str | None = None
    level: NoteLevel = NoteLevel.SCENE
    text: Annotated[str, Field(min_length=1, max_length=2000)]
    entities: list[str] = Field(default_factory=list)
    start_ms: Annotated[int, Field(ge=0)] = 0  # media time within the run (scene notes)
    end_ms: Annotated[int, Field(ge=0)] = 0
    wall_start: AwareDatetime  # what the note describes: a moment, or a rollup window
    wall_end: AwareDatetime
    keyframe_id: str | None = None
    trigger: str | None = None  # scene notes: event, scene_change, periodic; rollups: model, fallback
    sources: Annotated[int, Field(ge=0)] = 0  # rollups: notes summarised
    created_at: AwareDatetime

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.end_ms < self.start_ms:
            raise ValueError("end_ms must not be before start_ms")
        if self.wall_end < self.wall_start:
            raise ValueError("wall_end must not be before wall_start")
        return self


@dataclass(frozen=True, slots=True)
class NoteDraft:
    text: str
    entities: list[str]
    nothing_new: bool = False  # the model says the frame shows nothing new since the last note


def first_sentences(text: str, n: int = 2) -> str:
    parts = [p.strip() for p in _SENTENCE_END.split(" ".join(text.split())) if p.strip()]
    return " ".join(parts[:n])


def shorten(text: str, limit: int) -> str:
    """At most `limit` characters; cut text ends with an ellipsis."""
    if len(text) <= limit:
        return text
    if limit < 2:
        return text[:limit]
    return text[: limit - 1].rstrip() + "…"


def clean_entities(values: Iterable[object]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        if not isinstance(value, str):
            continue
        entity = " ".join(value.split())[:MAX_ENTITY_CHARS]
        if entity and entity.lower() not in seen:
            seen.add(entity.lower())
            out.append(entity)
        if len(out) == MAX_ENTITIES:
            break
    return out


def parse_note_draft(value: object, *, max_chars: int = MAX_NOTE_CHARS, sentences: int = 2) -> NoteDraft:
    """The deep model's `{text, entities, nothing_new}` answer, trimmed to 1-2 sentences. A rollup answer
    and an older recorded note answer have no `nothing_new`: false."""
    if not isinstance(value, dict):
        raise ValueError("note answer must be a JSON object")
    text = value.get("text")
    entities = value.get("entities", [])
    if not isinstance(text, str) or not text.strip():
        raise ValueError("note answer needs a non-empty text")
    if not isinstance(entities, list):
        raise ValueError("note answer entities must be a list")
    nothing_new = value.get("nothing_new", False)
    if not isinstance(nothing_new, bool):
        raise ValueError("note answer nothing_new must be true or false")
    return NoteDraft(
        shorten(first_sentences(text, sentences), max_chars), clean_entities(entities), nothing_new
    )


# --- triggers ------------------------------------------------------------------------------------


class TriggerReason(StrEnum):
    EVENT = "event"
    SCENE = "scene_change"
    PERIODIC = "periodic"


_PRIORITY = {TriggerReason.PERIODIC: 0, TriggerReason.SCENE: 1, TriggerReason.EVENT: 2}


@dataclass(frozen=True, slots=True)
class TriggerConfig:
    scene_distance: float = 2.0  # change-gate distance (1.0 = the gate's own change threshold)
    scene_beats: int = 3  # ... sustained this many beats in a row
    periodic_s: float = 60.0  # media seconds between notes while something keeps changing
    min_gap_s: float = 5.0  # debounce: media seconds between two notes of a stream
    # An event whose onset is this close to the frame of the last event note is already described by it
    # (two asks that turned on in one beat, confirmed one after the other): no second note.
    event_window_s: float = 0.5
    max_per_window: int = 6  # rate cap: at most this many notes of a stream ...
    window_s: float = 60.0  # ... per this many wall-clock seconds
    heartbeat_s: float = 900.0  # media seconds: a note at least this often when nothing changed (0 = off)

    def __post_init__(self) -> None:
        if self.scene_beats < 1:
            raise ValueError("scene_beats must be >= 1")
        if self.max_per_window < 1:
            raise ValueError("max_per_window must be >= 1")
        smallest = min(
            self.scene_distance,
            self.periodic_s,
            self.min_gap_s,
            self.event_window_s,
            self.window_s,
            self.heartbeat_s,
        )
        if smallest < 0:
            raise ValueError("distances and intervals must not be negative")


@dataclass(frozen=True, slots=True)
class Trigger:
    reason: TriggerReason
    t_ms: int  # media time of the frame the note describes
    event_id: str | None = None  # the first of the events this note stands for
    event_ids: tuple[str, ...] = ()  # all of them: events that wait together make one note


@dataclass(frozen=True, slots=True)
class SceneSample:
    """Bus message per beat on `run.{run_id}.scene` (services.stream_runtime.scene_topic):
    how far the frame is from the last evaluated one, for the note writer."""

    t_ms: int
    wall_time: datetime
    distance: float  # change-gate distance; 1.0 = the gate's change threshold, inf = first frame
    changed: bool


def change_distance(mad: float, hamming: int, *, mad_threshold: float, hash_threshold: int) -> float:
    """The change gate's two measures as one number: the larger of each measure over its
    threshold (so 1.0 is "just changed" by the gate's own rule)."""
    parts = [
        mad / mad_threshold if mad_threshold > 0 else (math.inf if mad > 0 else 0.0),
        hamming / hash_threshold if hash_threshold > 0 else (math.inf if hamming > 0 else 0.0),
    ]
    return max(parts)


def scene_view(change: ChangeResult, config: ChangeConfig) -> tuple[float, bool]:
    """(distance, changed) of a beat for the note trigger. The scene measure leaves out a
    whole-frame brightness step (a camera's auto exposure): the model is still asked again
    (the gate's own `changed`), but the scene did not change, so neither a `scene_change` note nor
    the periodic note that follows a change is due. Without this a still night camera wrote one
    note a minute from its exposure steps alone."""
    mad = change.mad if change.mad_scene is None else change.mad_scene
    distance = change_distance(
        mad, change.hamming, mad_threshold=config.mad_threshold, hash_threshold=config.hash_threshold
    )
    return distance, change.changed and distance >= 1.0


class NoteTrigger:
    """Decides when a stream gets a note: on a standing event, on a scene change (the
    change-gate distance at or over `scene_distance` for `scene_beats` beats in a row),
    or every `periodic_s` media seconds when something changed since the last note. A
    static scene triggers only every `heartbeat_s` (the first frame is the baseline, not a
    change). Triggers inside the debounce gap or over the rate
    cap wait (the strongest one is kept, others are coalesced and counted)."""

    def __init__(self, config: TriggerConfig | None = None) -> None:
        self.config = config or TriggerConfig()
        self._pending: Trigger | None = None
        self._streak = 0
        self._dirty = False
        self._start_ms: int | None = None
        self._last_ms: int | None = None
        self._last_event_ms: int | None = None  # the frame of the newest event note
        self._fired: deque[float] = deque()
        self.coalesced = 0
        self.capped = 0

    def _offer(self, trigger: Trigger) -> None:
        current = self._pending
        if current is None:
            self._pending = trigger
            return
        self.coalesced += 1
        if current.reason is TriggerReason.EVENT and trigger.reason is TriggerReason.EVENT:
            ids = (*current.event_ids, *trigger.event_ids)
            self._pending = Trigger(TriggerReason.EVENT, trigger.t_ms, ids[0], ids)
            return
        if _PRIORITY[trigger.reason] >= _PRIORITY[current.reason]:
            self._pending = trigger

    def _seen(self, t_ms: int) -> None:
        if self._start_ms is None:
            self._start_ms = t_ms

    def on_event(self, t_ms: int, event_id: str) -> bool:
        """Offer an event. True: its id is now in a pending trigger and will come back in the
        `event_ids` of the trigger `poll` returns. False: no note will carry it (the last event
        note's frame shows this onset already), so the caller may forget the event."""
        self._seen(t_ms)
        last = self._last_event_ms
        if last is not None and t_ms <= last + self.config.event_window_s * 1000:
            self.coalesced += 1  # the last event note's frame shows this onset already
            return False
        self._dirty = True
        self._offer(Trigger(TriggerReason.EVENT, t_ms, event_id, (event_id,)))
        return True

    def on_state_change(self) -> None:
        self._dirty = True

    def on_scene(self, t_ms: int, distance: float, *, changed: bool) -> None:
        self._seen(t_ms)
        if changed and math.isfinite(distance):  # the first frame (inf) is the baseline, not a change
            self._dirty = True
        if math.isfinite(distance) and distance >= self.config.scene_distance:
            self._streak += 1
            if self._streak == self.config.scene_beats:
                self._offer(Trigger(TriggerReason.SCENE, t_ms))
        else:
            self._streak = 0

    def poll(self, t_ms: int, now_s: float) -> Trigger | None:
        """The trigger to act on now (media time `t_ms`, wall clock `now_s`), if any."""
        self._seen(t_ms)
        cfg = self.config
        reference = self._last_ms if self._last_ms is not None else self._start_ms
        if (
            self._pending is None
            and self._dirty
            and reference is not None
            and t_ms - reference >= cfg.periodic_s * 1000
        ):
            self._pending = Trigger(TriggerReason.PERIODIC, t_ms)
        elif (
            self._pending is None
            and cfg.heartbeat_s > 0
            and reference is not None
            and t_ms - reference >= cfg.heartbeat_s * 1000
        ):
            self._pending = Trigger(TriggerReason.PERIODIC, t_ms)  # nothing changed: a sign of life
        pending = self._pending
        if pending is None:
            return None
        if self._last_ms is not None and t_ms - self._last_ms < cfg.min_gap_s * 1000:
            return None
        while self._fired and now_s - self._fired[0] >= cfg.window_s:
            self._fired.popleft()
        if len(self._fired) >= cfg.max_per_window:
            self.capped += 1
            return None
        self._fired.append(now_s)
        self._pending = None
        self._dirty = False  # the streak is kept: one scene note per run of changing beats
        self._last_ms = t_ms
        if pending.reason is TriggerReason.EVENT:
            self._last_event_ms = pending.t_ms
            return pending
        return Trigger(pending.reason, t_ms)


# --- working context -----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ContextConfig:
    max_tokens: int = 120
    chars_per_token: float = 3.0  # conservative: English runs near 4 per token; bytes are counted
    min_line_chars: int = 24

    def __post_init__(self) -> None:
        if self.chars_per_token <= 0:
            raise ValueError("chars_per_token must be positive")
        if self.max_tokens < 1:
            raise ValueError("max_tokens must be >= 1")


def estimate_tokens(text: str, chars_per_token: float = 3.0) -> int:
    """Upper estimate of the tokens in `text` (UTF-8 bytes / chars_per_token)."""
    return math.ceil(len(text.encode("utf-8")) / chars_per_token)


def context_payload(lines: Sequence[str]) -> str:
    """What the working context adds to the system message (adapters.inference.prompts)."""
    return json.dumps({"notes": list(lines)}, ensure_ascii=False, separators=(",", ":"))


def build_working_context(
    *,
    rollup: str | None,
    notes: Sequence[str],
    states: Sequence[tuple[str, str]],
    config: ContextConfig | None = None,
) -> tuple[str, ...]:
    """Latest rollup sentence, the last two notes and the current states, within the
    token budget. Lines are shortened (longest first) and then dropped (older note,
    rollup, newer note, states) until the JSON the prompt carries fits."""
    cfg = config or ContextConfig()
    parts: dict[str, str] = {}
    if rollup:
        parts["rollup"] = "Earlier: " + first_sentences(rollup, 1)
    recent = [n for n in notes if n.strip()][-2:]
    if len(recent) == 2:
        parts["older"] = "Note: " + " ".join(recent[0].split())
    if recent:
        parts["newer"] = "Note: " + " ".join(recent[-1].split())
    if states:
        parts["states"] = "Now: " + "; ".join(
            f"{json.dumps(' '.join(q.split()), ensure_ascii=False)} = {s}" for q, s in states
        )
    order = ["rollup", "older", "newer", "states"]
    drop_order = ["older", "rollup", "newer", "states"]

    def lines() -> tuple[str, ...]:
        return tuple(parts[k] for k in order if k in parts)

    def fits() -> bool:
        return not parts or estimate_tokens(context_payload(lines()), cfg.chars_per_token) <= cfg.max_tokens

    while not fits():
        budget_bytes = int(cfg.max_tokens * cfg.chars_per_token)
        over = len(context_payload(lines()).encode("utf-8")) - budget_bytes
        key = max(parts, key=lambda k: (len(parts[k]), -order.index(k)))
        if len(parts[key]) > cfg.min_line_chars:
            parts[key] = shorten(parts[key], max(cfg.min_line_chars, len(parts[key]) - max(over, 1)))
            continue
        parts.pop(next(k for k in drop_order if k in parts))
    return lines()


# --- rollups -----------------------------------------------------------------------------------


def fallback_rollup(texts: Sequence[str], *, max_chars: int = MAX_ROLLUP_CHARS) -> str:
    """Summary without a model: the notes' sentences in order, each once, cut to size."""
    seen: set[str] = set()
    sentences: list[str] = []
    for text in texts:
        for sentence in _SENTENCE_END.split(" ".join(text.split())):
            s = sentence.strip()
            if s and s.lower() not in seen:
                seen.add(s.lower())
                sentences.append(s)
    return shorten(" ".join(sentences), max_chars)


# --- fusion --------------------------------------------------------------------------------------

STOPWORDS = frozenset(
    re.findall(
        r"[a-z]+",
        "a about after all an and any are as at be been before but by can could did do does during for "
        "from had has have how i if in into is it its me my no not of on or our over saw see seen so "
        "some than that the their them then there these they this those to under up was we were what "
        "when where which while who why will with would you",
    )
)
_WORD = re.compile(r"[a-z0-9]+")


def _stem(word: str) -> str:
    for suffix in ("ing", "ed", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)]
    return word


def query_terms(text: str) -> list[str]:
    """Search words of `text`: lower case, no stop words, light suffix stemming, each once."""
    out: list[str] = []
    for word in _WORD.findall(text.lower()):
        if word in STOPWORDS:
            continue
        stem = _stem(word)
        if stem not in out:
            out.append(stem)
    return out


def term_coverage(query: str, text: str) -> float:
    """Share of the query's search words that occur in `text` (0 when it has none)."""
    wanted = query_terms(query)
    if not wanted:
        return 0.0
    have = set(query_terms(text))
    return sum(1 for w in wanted if w in have) / len(wanted)


RRF_K = 60


@dataclass(frozen=True, slots=True)
class Fused:
    id: str
    score: float
    ranks: dict[str, int] = field(default_factory=dict)  # source -> 1-based rank


def rrf_fuse(
    rankings: Mapping[str, Sequence[str]],
    *,
    k: int = RRF_K,
    weights: Mapping[str, float] | None = None,
) -> list[Fused]:
    """Reciprocal rank fusion: score = sum of weight / (k + rank). Ties: best single
    rank first, then id, so the order never depends on dict or set order."""
    scores: dict[str, float] = {}
    ranks: dict[str, dict[str, int]] = {}
    for source, ids in rankings.items():
        weight = (weights or {}).get(source, 1.0)
        seen: set[str] = set()
        for rank, item in enumerate(ids, start=1):
            if item in seen:
                continue
            seen.add(item)
            scores[item] = scores.get(item, 0.0) + weight / (k + rank)
            ranks.setdefault(item, {})[source] = rank
    ordered = sorted(scores, key=lambda i: (-round(scores[i], 12), min(ranks[i].values()), i))
    return [Fused(i, scores[i], ranks[i]) for i in ordered]


# --- retention ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RetentionPolicy:
    note_days: int = 30  # scene notes; older ones live on only inside rollups
    rollup_grace_s: float = 120.0  # a window is rolled up this long after it ends (late notes)

    def __post_init__(self) -> None:
        if self.note_days < 1:
            raise ValueError("note_days must be >= 1")
        if self.rollup_grace_s < 0:
            raise ValueError("rollup_grace_s must not be negative")


def decision_cutoff(retention_days: int | None, now: datetime) -> datetime | None:
    """Decisions before this go; None: the stream keeps them forever (domain.retention)."""
    return retention_cutoff(retention_days, now)


def droppable_partitions(
    partitions: Sequence[tuple[str, datetime, datetime]], cutoffs: Sequence[datetime | None]
) -> list[str]:
    """Monthly partitions ([lower, upper)) every stream lets go of: dropping one is
    cheap, but only when no stream keeps rows in it (no stream keeps forever)."""
    if not cutoffs or any(c is None for c in cutoffs):
        return []
    oldest = min(c for c in cutoffs if c is not None)
    return [name for name, _lower, upper in partitions if upper <= oldest]


# --- event history (task 4.8) --------------------------------------------------------------------


def is_latched(spec: AskSpec) -> bool:
    return isinstance(spec.aggregate, HysteresisAggregate) and spec.aggregate.latch


def history_state(spec: AskSpec, ask_id: str, events: Iterable[Event]) -> str | None:
    """The state an ask's stored events imply. A latched ask ("has X happened?") is ON
    once any standing event turned it on; any other ask takes its last standing state.
    Events the deep model rejected (confirmed false) do not count. `events` are oldest
    first (runs in start order, then media time): media time restarts with each run."""
    standing = [
        e
        for e in events
        if e.ask_id == ask_id and e.kind is EventKind.STATE_CHANGE and e.confirmed is not False and e.to_state
    ]
    if is_latched(spec):
        return "on" if any(e.to_state == "on" for e in standing) else None
    return standing[-1].to_state if standing else None
