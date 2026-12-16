"""Domain records and the WebSocket beat message (plan 2.9, 2.10).

Answers and probabilities are keyed by option key (see AskSpec.keyed_probs), never
by the letter the model answered with.
"""

from __future__ import annotations

import math
import uuid
from array import array
from enum import StrEnum
from typing import Annotated, Any, Literal, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)

from openspan03.domain.asks import AskSpec

Probability = Annotated[float, Field(ge=0.0, le=1.0)]
NonNegativeMs = Annotated[int, Field(ge=0)]
# x0, y0, x1, y1 as fractions of the frame size
Box = tuple[Probability, Probability, Probability, Probability]

PROBS_SUM_TOLERANCE = 1e-3


def _check_probs(probs: dict[str, float]) -> dict[str, float]:
    if probs and not math.isclose(sum(probs.values()), 1.0, abs_tol=PROBS_SUM_TOLERANCE):
        raise ValueError("probs must sum to 1")
    return probs


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class EventKind(StrEnum):
    STATE_CHANGE = "state_change"
    ALERT = "alert"


class Decision(_Frozen):
    """One evaluated (or carried) answer of one ask at one beat: a `decisions` row."""

    run_id: str
    ask_id: str
    t_media_ms: NonNegativeMs
    wall_time: AwareDatetime
    answer: str | None  # option key; None when the beat abstained
    confidence: Probability
    probs: dict[str, Probability]
    state: str | None  # aggregated state after this beat
    latency_ms: Annotated[float, Field(ge=0.0)]
    carried: bool = False
    # Diagnostics of a fresh reading (None when carried or unknown): the share of the
    # model's probability on the listed labels, and the readout route it was read on.
    covered_mass: Probability | None = None
    readout_route: str | None = None
    # What drove `state` of a count ask: "detector" (the perception service's fresh count) or
    # "vlm" (the language model's readout). None for other kinds of ask and for old rows.
    state_source: str | None = None

    @field_validator("probs")
    @classmethod
    def _sum_to_one(cls, probs: dict[str, float]) -> dict[str, float]:
        return _check_probs(probs)


class Event(_Frozen):
    """A state change or an alert: an `events` row."""

    id: str
    run_id: str
    ask_id: str | None  # None: an event that belongs to no ask
    kind: EventKind
    from_state: str | None = None
    to_state: str | None = None
    start_ms: NonNegativeMs
    end_ms: NonNegativeMs | None = None
    confirmed: bool | None = None  # None: not checked by the deep model
    frame_id: str | None = None
    acknowledged: bool = False

    @model_validator(mode="after")
    def _check_span(self) -> Self:
        if self.end_ms is not None and self.end_ms < self.start_ms:
            raise ValueError("end_ms must not be before start_ms")
        return self


class AskBeat(_Frozen):
    ask_id: str
    answer: str | None
    confidence: Probability
    state: str | None
    carried: bool = False
    probs: dict[str, Probability] = Field(default_factory=dict)

    @field_validator("probs")
    @classmethod
    def _sum_to_one(cls, probs: dict[str, float]) -> dict[str, float]:
        return _check_probs(probs)


def _ordered(boxes: list[Box]) -> list[Box]:
    for x0, y0, x1, y1 in boxes:
        if x1 < x0 or y1 < y0:
            raise ValueError("box must be (x0, y0, x1, y1) with x0 <= x1 and y0 <= y1")
    return boxes


class TrackBox(_Frozen):
    """One tracked instance: `id` is stable while the tracker follows the object (per run
    and ask; never reused), `score` the detector score of its last match."""

    id: Annotated[int, Field(ge=1)]
    box: Box
    score: Probability

    @field_validator("box")
    @classmethod
    def _check_box(cls, box: Box) -> Box:
        return _ordered([box])[0]


LocSource = Literal["detector", "heatmap"]


class BeatLocalization(_Frozen):
    """Where an ask's target is. `boxes` are the boxes to draw (the tracked instances when
    a detector ran, else heatmap components); `tracks` the same instances with their
    track ids; `count` the detector's instance count (None without a detector);
    `t_ms` the frame the boxes were computed on (localization runs beside the decision
    loop and can lag the beat by a frame or two); a 1 x 1 zero grid means no heatmap."""

    ask_id: str
    w: Annotated[int, Field(ge=1)]
    h: Annotated[int, Field(ge=1)]
    grid: str  # base64 of zlib-compressed uint8, row-major w x h
    boxes: list[Box] = Field(default_factory=list)
    tracks: list[TrackBox] = Field(default_factory=list)
    count: Annotated[int, Field(ge=0)] | None = None
    t_ms: NonNegativeMs | None = None
    source: LocSource | None = None

    @field_validator("boxes")
    @classmethod
    def _check_boxes(cls, boxes: list[Box]) -> list[Box]:
        return _ordered(boxes)

    @model_serializer(mode="wrap")
    def _omit_unset_extensions(self, handler: SerializerFunctionWrapHandler) -> dict[str, object]:
        # tracks, count, t_ms and source came after the plan 2.10 beat: left out at their
        # defaults so heatmap-only beats keep the exact plan shape.
        data: dict[str, object] = handler(self)
        for name in ("tracks", "count", "t_ms", "source"):
            if name in data and data[name] in (None, []):
                del data[name]
        return data


class BeatEvent(_Frozen):
    id: str
    ask_id: str | None
    kind: EventKind
    to: str | None
    t_ms: NonNegativeMs
    # Live escalation: the event is shown at once with `pending` true while the deep model
    # checks it; a later beat repeats the id with `pending` false and the verdict
    # (`confirmed` false: rejected, take it back; true: confirmed; null: not checked).
    pending: bool = False
    confirmed: bool | None = None

    @model_serializer(mode="wrap")
    def _omit_unset_verdict(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """An event without escalation news looks as it always did on the wire."""
        data: dict[str, Any] = handler(self)
        if not self.pending:
            data.pop("pending", None)
        if self.confirmed is None:
            data.pop("confirmed", None)
        return data


class Beat(_Frozen):
    """WebSocket message sent once per beat on /ws/runs/{id}."""

    type: Literal["beat"] = "beat"
    t_ms: NonNegativeMs
    effective_hz: Annotated[float, Field(ge=0.0)]
    asks: list[AskBeat] = Field(default_factory=list)
    loc: list[BeatLocalization] = Field(default_factory=list)
    events: list[BeatEvent] = Field(default_factory=list)


# --- Persistent records (plan 2.9) -------------------------------------------------------
# One frozen model per row type. Repositories (openspan03.ports.repositories) store and
# return these; the database schema lives in openspan03.adapters.persistence.tables.

NOTE_EMBEDDING_DIM = 1024  # memory note embeddings (embed endpoint); fixed for the vector index
MAX_NOTE_LEVEL = 3

Name = Annotated[str, Field(min_length=1, max_length=200)]


def float32(values: list[float] | None) -> list[float] | None:
    """Round to float32, the precision embeddings are stored at (pgvector `vector`)."""
    if values is None:
        return None
    return list(array("f", values))


def new_id() -> str:
    """A new record id: time-ordered UUIDv7 as 32 hex digits."""
    return uuid.uuid7().hex


class StreamKind(StrEnum):
    FILE = "file"
    RTSP = "rtsp"
    HTTP = "http"
    PUSH = "push"
    DEMO = "demo"


class Stream(_Frozen):
    id: str
    name: Name
    kind: StreamKind
    # Plaintext here, encrypted at rest; None for push streams. Kept out of repr() because
    # it can hold the camera password.
    uri: str | None = Field(default=None, repr=False)
    cadence_preset: str = "balanced"
    retention_days: Annotated[int, Field(ge=1)] | None = None  # None: keep forever
    # A cooling-off after the setting was shortened (domain.retention.next_hold): until
    # `retention_hold_until` removal keeps working with `retention_held_days` (None: everything kept)
    # and only counts what the new setting would remove.
    retention_held_days: int | None = None
    retention_hold_until: AwareDatetime | None = None
    schedule: dict[str, Any] | None = None
    # "high": the stream's fast-model asks go to the high-detail server (more image
    # tokens) when the install has one; "standard" is the default fast server.
    detail: Literal["standard", "high"] = "standard"
    # The longest side, in pixels, the frames of this stream are scaled to before a model sees
    # them (domain/frame_side.FRAME_SIDE_STEPS); None: the install default. Applies from the
    # next start of the stream.
    frame_max_side: Annotated[int, Field(ge=16, le=8192)] | None = None
    created_at: AwareDatetime


class Ask(_Frozen):
    id: str
    stream_id: str
    question: Annotated[str, Field(min_length=1, max_length=500)]
    spec: AskSpec | None = None  # None until compiled
    enabled: bool = True
    position: Annotated[int, Field(ge=0)] = 0
    created_at: AwareDatetime
    archived_at: AwareDatetime | None = None  # soft remove: off, hidden from lists, history kept


class RunMode(StrEnum):
    LIVE = "live"
    BATCH = "batch"


class Run(_Frozen):
    """One continuous watching session of a stream."""

    id: str
    stream_id: str
    mode: RunMode
    models: dict[str, str] = Field(default_factory=dict)  # role -> model name
    started_at: AwareDatetime
    ended_at: AwareDatetime | None = None
    stats: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check_span(self) -> Self:
        if self.ended_at is not None and self.ended_at < self.started_at:
            raise ValueError("ended_at must not be before started_at")
        return self


class FrameRecord(_Frozen):
    """A kept frame: the image is in the frame store under `path`."""

    id: str
    run_id: str
    t_media_ms: NonNegativeMs
    wall_time: AwareDatetime
    path: Annotated[str, Field(min_length=1)]
    phash: Annotated[str, Field(pattern=r"^[0-9a-f]{16}$")] | None = None  # 64-bit perceptual hash
    embedding: list[float] | None = None

    @field_validator("embedding")
    @classmethod
    def _float32(cls, value: list[float] | None) -> list[float] | None:
        return float32(value)


class DecisionBucket(_Frozen):
    """Decisions of one ask in one time bucket, summarised for a zoomed-out ribbon.

    `answer` and `state` are the most frequent non-null values (ties: the largest, so
    "yes" over "no" and "on" over "off"); `state` is "on" when any decision in the bucket
    is on; `answer` is None when most decisions in the bucket abstained.
    """

    ask_id: str
    start_ms: NonNegativeMs  # bucket start: range start + index * bucket size
    first_ms: NonNegativeMs  # first and last decision in the bucket
    last_ms: NonNegativeMs
    answer: str | None
    state: str | None
    confidence: Probability  # mean over the bucket
    carried: bool  # any decision carried
    abstained: bool  # any decision abstained
    count: Annotated[int, Field(ge=1)]


class Upload(_Frozen):
    """An uploaded video: stored in the data dir under a random name (never the client's).
    `stream_id` is set when a `file` stream is created from it (POST /streams)."""

    id: str
    stream_id: str | None = None
    original_name: Annotated[str, Field(min_length=1, max_length=255)]
    stored_name: Annotated[str, Field(pattern=r"^[0-9a-f]{32}\.video$")]
    size_bytes: Annotated[int, Field(ge=0)]
    format_name: Annotated[str, Field(min_length=1, max_length=200)]  # what ffprobe found
    video_codec: str | None = None
    width: Annotated[int, Field(ge=1)] | None = None
    height: Annotated[int, Field(ge=1)] | None = None
    duration_ms: NonNegativeMs | None = None
    created_at: AwareDatetime


class Localization(_Frozen):
    model_config = ConfigDict(frozen=True, extra="forbid", ser_json_bytes="base64", val_json_bytes="base64")

    id: str
    run_id: str
    ask_id: str
    t_media_ms: NonNegativeMs
    w: Annotated[int, Field(ge=1)]
    h: Annotated[int, Field(ge=1)]
    grid: bytes  # uint8, row-major w x h
    boxes: list[Box] = Field(default_factory=list)
    tracks: list[TrackBox] = Field(default_factory=list)
    count: Annotated[int, Field(ge=0)] | None = None  # detector instance count

    @model_validator(mode="after")
    def _check_grid(self) -> Self:
        if len(self.grid) != self.w * self.h:
            raise ValueError("grid must hold w * h bytes")
        return self


class MemoryNote(_Frozen):
    id: str
    stream_id: str
    run_id: str | None = None
    start_ms: NonNegativeMs
    end_ms: NonNegativeMs
    level: Annotated[int, Field(ge=0, le=MAX_NOTE_LEVEL)] = 0
    text: Annotated[str, Field(min_length=1)]
    entities: list[str] = Field(default_factory=list)
    embedding: list[float] | None = None
    keyframe_id: str | None = None
    created_at: AwareDatetime

    @field_validator("embedding")
    @classmethod
    def _float32(cls, value: list[float] | None) -> list[float] | None:
        return float32(value)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.end_ms < self.start_ms:
            raise ValueError("end_ms must not be before start_ms")
        if self.embedding is not None and len(self.embedding) != NOTE_EMBEDDING_DIM:
            raise ValueError(f"embedding must have {NOTE_EMBEDDING_DIM} dimensions")
        return self


class User(_Frozen):
    id: str
    username: Annotated[str, Field(min_length=1, max_length=64)]
    password_hash: str
    is_admin: bool = True
    created_at: AwareDatetime


class Session(_Frozen):
    """Server-side login session; `id` is the SHA-256 of the cookie value, never the value."""

    id: str
    user_id: str
    created_at: AwareDatetime
    expires_at: AwareDatetime
    last_seen_at: AwareDatetime
    ip: str | None = None


class ApiToken(_Frozen):
    """API token; only its SHA-256 is stored. `prefix` identifies it in lists."""

    id: str
    user_id: str
    name: Name
    token_hash: str
    prefix: str
    created_at: AwareDatetime
    expires_at: AwareDatetime | None = None
    last_used_at: AwareDatetime | None = None
    scope: Literal["read", "write"] = "write"  # read: refused on every route that changes something


class Webhook(_Frozen):
    id: str
    name: Name
    url: str
    secret: str = Field(repr=False)  # HMAC key; encrypted at rest, never in repr()
    events: list[str] = Field(default_factory=list)  # event kinds; empty: all
    enabled: bool = True
    created_at: AwareDatetime


class OutboxStatus(StrEnum):
    PENDING = "pending"
    DELIVERED = "delivered"
    FAILED = "failed"  # gave up after the last retry


class OutboxItem(_Frozen):
    id: str
    webhook_id: str
    payload: dict[str, Any]
    status: OutboxStatus = OutboxStatus.PENDING
    attempts: Annotated[int, Field(ge=0)] = 0
    next_attempt_at: AwareDatetime
    last_error: str | None = None
    created_at: AwareDatetime
    delivered_at: AwareDatetime | None = None


class AuditEntry(_Frozen):
    """A security-relevant action (login, logout, token created, ...)."""

    id: str
    at: AwareDatetime
    action: Annotated[str, Field(min_length=1, max_length=100)]
    actor_user_id: str | None = None
    ip: str | None = None
    detail: dict[str, Any] = Field(default_factory=dict)
