"""Request and response bodies of the HTTP API."""

from __future__ import annotations

from dataclasses import asdict
from datetime import date, datetime
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from openspan03.domain.asks import Alert, AskSpec
from openspan03.domain.frame_side import FRAME_SIDE_STEPS, FrameSideNote
from openspan03.domain.memory import Note
from openspan03.domain.models import (
    ApiToken,
    Ask,
    BeatEvent,
    BeatLocalization,
    Decision,
    Event,
    EventKind,
    Run,
    RunMode,
    StreamKind,
    TrackBox,
    Upload,
)
from openspan03.domain.models import (
    AskBeat as DomainAskBeat,
)
from openspan03.domain.retention import RunTrim
from openspan03.domain.scheduling import LimitedBy
from openspan03.domain.vocabulary import browser_playable, value_of_state
from openspan03.services.answers import AskAnswer
from openspan03.services.auth import MAX_PASSWORD_LENGTH, Principal
from openspan03.services.health_cause import is_healthy
from openspan03.services.monitors import MonitorSchedule
from openspan03.services.stream_runtime import Lifecycle, StreamStatus

Username = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.@-]+$")]
Password = Annotated[str, Field(min_length=1, max_length=MAX_PASSWORD_LENGTH)]
TokenName = Annotated[str, Field(min_length=1, max_length=200)]


# Defaults that are not null go through `default_factory`: the schema then has no "default" key and the
# generated TypeScript types keep the field optional (a "default" makes openapi-typescript require it,
# which would break every client and fixture that builds these objects without it).
def _write_scope() -> Literal["read", "write"]:
    return "write"


def _no_limit() -> LimitedBy:
    return "none"


def _zero() -> float:
    return 0.0


def _false() -> bool:
    return False


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SetupIn(_In):
    code: Annotated[str, Field(min_length=1, max_length=200)]
    username: Username = "admin"
    password: Password


class PasswordChangeIn(_In):
    current_password: Password
    new_password: Password


class AuthStatusOut(BaseModel):
    setup_required: bool


class LoginIn(_In):
    username: Username = "admin"
    password: Password


class MeOut(BaseModel):
    id: str
    username: str
    via: Literal["session", "token"]
    scope: Literal["read", "write"] = Field(
        default_factory=_write_scope,
        description="What the credential may do: a `read` token only reads; "
        "a session and a `write` token do both.",
    )

    @classmethod
    def of(cls, principal: Principal) -> MeOut:
        return cls(
            id=principal.user_id, username=principal.username, via=principal.via, scope=principal.scope
        )


class TokenCreateIn(_In):
    name: TokenName
    expires_in_days: Annotated[int, Field(ge=1, le=3650)] | None = None
    scope: Literal["read", "write"] = Field(
        default_factory=_write_scope,
        description="`write` (the default, as before): the token may do everything an API token may. "
        "`read`: it may only read; every route that changes something answers 403 `token.read_only`.",
    )


class TokenUpdateIn(_In):
    name: TokenName


class TokenOut(BaseModel):
    id: str
    name: str
    prefix: str
    created_at: AwareDatetime
    expires_at: AwareDatetime | None
    last_used_at: AwareDatetime | None
    scope: Literal["read", "write"] = Field(
        default_factory=_write_scope, description="`read` or `write` (see create)."
    )

    @classmethod
    def of(cls, token: ApiToken) -> TokenOut:
        return cls.model_validate(token.model_dump(include=set(cls.model_fields)))


class TokenCreatedOut(TokenOut):
    token: str = Field(description="The token itself. Shown only in this response.")


class HealthOut(BaseModel):
    status: Literal["ok"] = "ok"


class ReadyOut(BaseModel):
    status: Literal["ready", "not_ready"]
    checks: dict[str, Literal["ok", "down"]]


EndpointName = Literal["fast", "deep", "perception", "embed"]


class EndpointStatus(BaseModel):
    name: EndpointName
    configured: bool
    state: Literal["unknown", "ready", "warming", "down"] = "unknown"
    breaker: Literal["closed", "half_open", "open"] | None = Field(
        default=None, description="Circuit breaker of the endpoint; null when not configured."
    )
    model: str | None = Field(default=None, description="Model the server reports, once probed.")
    slots: int | None = Field(default=None, description="Parallel slots of a llama-server.")
    detail: str | None = Field(default=None, description="Why it is warming or down, or a note.")


class PerceptionModelOut(BaseModel):
    """One model of the perception service, as its `/health` described it."""

    id: str = Field(description="`tips` (heatmaps) or the detector's id (`owlv2`, `sam3`, `yoloe`).")
    role: Literal["heatmaps", "boxes", "masks"] = Field(
        description="What it is for: heatmaps and where-answers; boxes and counts; boxes, counts and masks."
    )
    name: str | None = Field(default=None, description="The model's name (never a directory).")
    revision: str | None = Field(default=None, description="The pinned revision, in full.")
    state: Literal["loaded", "not_loaded", "loading", "failed", "unknown"] = Field(
        description="`not_loaded`: it loads when a stream needs it. `unknown`: not reported."
    )
    device: str | None = None
    dtype: str | None = None
    default: bool = Field(default=False, description="The detector asks use unless they pick another.")
    licence: str | None = None


class PerceptionOut(BaseModel):
    """What the optional perception service reports about itself, read by the same probe as
    `endpoints` (no extra request, nothing loaded). Every string is bounded and carries no
    path or address; fields the service does not report are null or empty."""

    configured: bool = Field(description="False: the app runs without a perception service.")
    state: Literal["unknown", "ready", "warming", "down"] = "unknown"
    reported: bool = Field(
        default=False,
        description="False: no reading yet, or the service answered with its status word only "
        "(it gives the details to its key).",
    )
    stale: bool = Field(
        default=False, description="The latest probe got no reading: these details are an earlier one's."
    )
    age_s: float | None = Field(default=None, description="Seconds since the details were read.")
    status: Literal["ready", "idle-unloaded", "loading", "failed"] | None = None
    version: str | None = Field(default=None, description="The service's version, when it reports one.")
    runtime: str | None = Field(default=None, description="The framework the service runs on.")
    idle_unload_seconds: float | None = Field(
        default=None, description="Models are dropped after this long without a request (0: never)."
    )
    gpu_memory_mb: float | None = None
    queue: int | None = None
    models: list[PerceptionModelOut] = Field(default_factory=list, max_length=8)
    problems: list[str] = Field(default_factory=list, max_length=8)
    capabilities: list[str] = Field(
        default_factory=list, max_length=16, description="`heatmap`, `zoom`, `detect`, `detector:<id>`."
    )
    not_installed: list[str] = Field(default_factory=list, max_length=16)


class HighDetailOut(BaseModel):
    """The optional High detail server (a second fast server with more image tokens), listed
    apart from `endpoints`: not configured, or asleep (it unloads its model when idle), is
    normal and is not a problem. Only `configured` with `reachable: false` is one."""

    configured: bool = Field(description="OPENSPAN03_FAST_HD_URL is set.")
    state: Literal["unknown", "ready", "warming", "down"] = "unknown"
    reachable: bool | None = Field(
        default=None, description="Null: not configured or not probed yet. False: configured and down."
    )
    sleeping: bool = Field(default=False, description="Its model is unloaded until the next request.")
    model: str | None = Field(default=None, description="The model name the server reports.")
    image_tokens: int | None = Field(
        default=None, description="Fixed image-token count, when the server reports it (else null)."
    )
    detail: str | None = Field(default=None, description="Why it is warming or down, or a note.")


class StorageEmergencyOut(BaseModel):
    """The emergency pass: oldest frames first when free space falls under the low-water mark."""

    enabled: bool
    last_resort: bool = Field(description="May also delete frames that events or notes use.")
    passes: int
    frames_deleted: int
    bytes_freed: int
    last_resort_frames: int = Field(description="Of `frames_deleted`: frames events or notes used.")
    last_at: AwareDatetime | None = None
    last_result: str | None = Field(default=None, description="One plain sentence about the last pass.")


class StorageAgeOut(BaseModel):
    """The age pass: frames of runs older than their stream's `retention_days`."""

    passes: int
    runs: int
    frames_deleted: int
    bytes_freed: int
    last_at: AwareDatetime | None = None
    last_failure: str | None = Field(
        default=None, description="The last age pass failed: its error (logged too); null after a clean pass."
    )
    last_failure_at: AwareDatetime | None = Field(default=None, description="When that pass failed.")


class StreamStorageOut(BaseModel):
    """One stream's disk use, from the last background refresh (`StorageUsageOut.as_of`)."""

    stream_id: str
    name: str
    retention_days: int | None = Field(description="The stream's retention now; null: it keeps everything.")
    retention_hold_until: AwareDatetime | None = Field(
        default=None,
        description="Its cooling-off after the setting was shortened, as on the stream (a past time: over).",
    )
    frames_bytes: int = Field(description="Its frame files on disk (the recent ring and the kept frames).")
    frame_files: int
    database_bytes: int = Field(
        description="About: its rows of each table times that table's measured average row size."
    )
    total_bytes: int
    per_day_bytes: int | None = Field(
        description="What it added in the last 24 hours (scaled up when it has less history, from an "
        "hour on); null: not measured yet."
    )
    measured_hours: float | None = Field(description="The hours `per_day_bytes` comes from (24 at most).")
    oldest_at: AwareDatetime | None = Field(description="Its oldest kept decision or frame.")


class StorageUsageOut(BaseModel):
    """Disk use per stream, refreshed in the background every 30 minutes (docs/operations.md,
    "Disk use per stream"): the figures are as of `as_of`, not of the request."""

    as_of: AwareDatetime
    took_s: float = Field(description="How long the refresh took.")
    frames_bytes: int = Field(description="The whole frame directory.")
    unattributed_frames_bytes: int = Field(description="Frame files of runs the database no longer has.")
    database_bytes: int = Field(description="The whole database.")
    streams: list[StreamStorageOut] = Field(max_length=1000, description="Largest first.")


class RetentionPassOut(BaseModel):
    """Retention of events, localizations, kept frames and scene notes (each stream's
    `retention_days`) since the app started. While `dry_run` is true (the grace period after an
    upgrade, or OPENSPAN03_RETENTION_DRY_RUN) passes only count what they would remove."""

    passes: int
    dry_run: bool
    dry_run_setting: bool = Field(
        default=False, description="OPENSPAN03_RETENTION_DRY_RUN is on: removal only ever counts."
    )
    cooling_off_hours: float = Field(
        default=24.0,
        description="How long a shortened `retention_days` (or one set where it was empty) only counts "
        "before removal starts (OPENSPAN03_RETENTION_HOLD_HOURS; 0: at once, no undo window).",
    )
    paused_until: AwareDatetime | None = Field(
        default=None,
        description="Removal is paused until this time: the clock jumped forward "
        "(docs/operations.md, Retention).",
    )
    unacked_extra_days: int = Field(
        default=30,
        description="An alert nobody has acknowledged is kept this many days past its stream's retention "
        "(with its event and picture), then removed like the rest (OPENSPAN03_RETENTION_UNACKED_EXTRA_DAYS; "
        "0: no extra time). Streams that keep everything keep every alert.",
    )
    unacked_grace_until: AwareDatetime | None = Field(
        default=None,
        description="Until this time unacknowledged alerts past that limit are only counted, not removed: "
        "the first day of this rule on the database (OPENSPAN03_RETENTION_GRACE_HOURS, once); null after.",
    )
    unacked_would_remove: int = Field(
        default=0,
        description="The last pass: unacknowledged alerts that would have been removed but for "
        "`unacked_grace_until`.",
    )
    grace_until: AwareDatetime | None = None
    failures: int = Field(
        default=0,
        description="What failed in the last finished pass: streams whose retention failed (the others "
        "went on) and month partition drops that failed; 0 after a clean pass. Published when a pass "
        "ends, so a pass under way shows the previous pass's count.",
    )
    plan_failure: str | None = Field(
        default=None,
        description="The last finished pass could not work out where to cut (the plan failed): no "
        "retention ran for any stream and nothing was removed by retention. The error; null when the "
        "plan ran.",
    )
    last_failure: str | None = Field(
        default=None, description="The newest failure since the start: stream and error (kept after it)."
    )
    last_failure_at: AwareDatetime | None = Field(
        default=None, description="When the newest failure happened."
    )
    removed: dict[str, int] = Field(description="Rows per kind removed since the start, and `files`.")
    would_remove: dict[str, int] = Field(description="The last dry pass: rows per kind it would remove.")
    backlog: bool = Field(description="The last pass stopped at its limits: the next one goes on.")
    last_at: AwareDatetime | None = None
    last: list[str] = Field(default_factory=list, max_length=1000, description="One sentence per stream.")


class StorageNoteOut(BaseModel):
    """Why the emergency pass is not (or not fully) helping. `disk_full_other_data`: Open-Span-03's own
    frames are too few to reach the high-water mark, something else fills the disk, nothing is
    deleted; `disk_recent_floor`: the keep-recent floor stops the pass short of its target."""

    code: str
    text: str
    since: AwareDatetime


class StorageOut(BaseModel):
    """The data disk that holds the frames. `level`: `ok`; `low` (free space under
    `warn_free_percent`: act before it is full); `full` (frames are being skipped; each stream
    carries the note `disk_full`); `unknown` before the first reading."""

    level: Literal["ok", "low", "full", "unknown"]
    path: str
    total_bytes: int | None = None
    free_bytes: int | None = None
    free_percent: float | None = None
    warn_free_percent: float
    low_water_percent: float
    high_water_percent: float
    warn_free_bytes: int | None = Field(
        default=None, description="The warning mark in bytes: min(percent of the volume, ceiling)."
    )
    low_water_bytes: int | None = Field(default=None, description="The low-water mark in bytes (same rule).")
    high_water_bytes: int | None = Field(
        default=None, description="The high-water mark in bytes (same rule)."
    )
    keep_recent_hours: float = Field(
        default=24.0, description="The emergency pass never deletes frames younger than this (0: no floor)."
    )
    delete_anyway: bool = Field(
        default=False,
        description="Delete even when Open-Span-03's frames could not reach the high-water mark.",
    )
    note: StorageNoteOut | None = None
    writes_failing: bool
    frames_skipped: int = Field(description="Frames not kept for lack of space since the app started.")
    emergency: StorageEmergencyOut
    age: StorageAgeOut
    usage: StorageUsageOut | None = Field(
        default=None, description="Disk use per stream; null until the first refresh (a minute after start)."
    )
    retention: RetentionPassOut | None = None


class MemoryVectorsOut(BaseModel):
    """Notes that were written without a text vector (the embedding service was away) and
    are embedded later by a background backfill."""

    state: Literal["off", "idle", "working", "waiting_for_embedder", "backing_off", "blocked"]
    reason: str | None = Field(
        default=None,
        description=(
            "Why it is not simply working: `embedder_unavailable`, `embedder_error`, `database_error`, "
            "`unexpected_error`, or `embedder_identity_refused` (state `blocked`: a setting of the "
            "embedding server needs changing; `last_error` says which). Null while it works."
        ),
    )
    embedder: str | None = Field(default=None, description="Model and size the vectors are made with.")
    waiting: int | None = Field(
        default=None, description="Notes still without a vector (null: not known yet)."
    )
    waiting_after_model_change: int | None = Field(
        default=None, description="Of `waiting`: notes that have vectors of an earlier embedding model."
    )
    embedded: int = Field(description="Notes given a vector since the app started.")
    last_error: str | None = None
    last_at: AwareDatetime | None = None


class FrameSizeOut(BaseModel):
    """The picture sizes this install offers (docs/models.md, Picture size)."""

    default: int = Field(description="OPENSPAN03_FRAME_MAX_SIDE: what a stream without its own choice uses.")
    limit: int = Field(description="OPENSPAN03_FRAME_MAX_SIDE_LIMIT: no stream runs above this.")
    steps: list[int] = Field(
        description="The sizes a stream may choose, smallest first (some may be above `limit`)."
    )


class EgressSideOut(BaseModel):
    """What one egress proxy has done since the app started (adapters/sources/egress.py)."""

    connections: int = Field(description="Destinations it connected to (after the URL policy said yes).")
    refused: int = Field(
        description="Requests it refused for any reason (policy, malformed, failed connect)."
    )
    refused_by_policy: int = Field(
        description="Destinations the URL policy refused (answered 451): a camera redirecting or "
        "listing a segment on a refused address shows up here and as reason `blocked` on the stream."
    )
    last_refusal: str = Field(description="Why the last request was refused (empty: none yet).")
    last_refused_host: str = Field(description="The host of the last policy refusal (no path or query).")


class EgressOut(BaseModel):
    cameras: EgressSideOut = Field(description="Camera addresses (the stream URL policy).")
    pages: EgressSideOut = Field(description="Addresses a page link was resolved to (public addresses only).")


class SystemStatusOut(BaseModel):
    version: str
    server_time: AwareDatetime | None = Field(
        default=None, description="The server's clock when this was answered."
    )
    endpoints: list[EndpointStatus]
    high_detail: HighDetailOut = Field(
        default_factory=lambda: HighDetailOut(configured=False),
        description="The optional High detail server; never part of the header pill's state.",
    )
    perception: PerceptionOut = Field(
        default_factory=lambda: PerceptionOut(configured=False),
        description="The optional perception service: models, versions, what is loaded, problems.",
    )
    frame_size: FrameSizeOut | None = Field(
        default=None,
        description="The install's picture size default, its cap and the sizes a stream may choose.",
    )
    capacity: CapacityOut | None = Field(default=None, description="Demand against measured capacity.")
    egress: EgressOut | None = Field(
        default=None,
        description="Counts of what the egress proxies refused; null when they are not running.",
    )
    storage: StorageOut | None = Field(
        default=None, description="The data disk; null without a disk frame store."
    )
    memory_vectors: MemoryVectorsOut | None = Field(
        default=None, description="Notes waiting for a text vector; null when memory is not running."
    )


# --- streams and uploads (task 2.14) ---------------------------------------------------------

StreamName = Annotated[str, Field(min_length=1, max_length=200)]
CadencePreset = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")]
RetentionDays = Annotated[int, Field(ge=1, le=36500)]
StreamDetail = Literal["standard", "high"]
_STEPS = ", ".join(map(str, FRAME_SIDE_STEPS))
FRAME_MAX_SIDE_DESCRIPTION = (
    f"Picture size: the longest side, in pixels, the frames are scaled to before a model sees them, "
    f"one of {_STEPS}; null: the install default (`OPENSPAN03_FRAME_MAX_SIDE`, 448 unless changed). "
    "Larger sizes help small or distant things and cost speed, bandwidth and disk. Never enlarges "
    "a smaller picture. Applies from the stream's next start. Any other number is refused with "
    "`stream.frame_size_invalid`. The image-token count (High detail) is a separate choice: tokens set "
    "how much of the picture the model can read, this sets how many pixels it is handed."
)


def _standard_detail() -> StreamDetail:
    """The default of the detail fields, as a factory: the OpenAPI schema then has no `default`
    for them, so the generated TypeScript types keep them optional on the objects the frontend
    builds (a schema default makes openapi-typescript require the property)."""
    return "standard"


def _default_frame_side() -> int:
    """A factory for the same reason as `_standard_detail`: no `default` in the schema."""
    return 448


StreamUri = Annotated[str, Field(min_length=1, max_length=2048)]
LifecycleState = Literal["idle", "starting", "running", "paused", "degraded", "stopped", "failed"]


class StreamCreateIn(_In):
    """A stream. `file`: give the `upload_id` from POST /uploads. `rtsp`/`http`: give `uri`
    (stored encrypted, never returned): a direct stream address, or for `http` a page link
    (a YouTube Live or webcam page, see POST /streams/resolve-check). `push` and `demo`:
    neither."""

    name: StreamName
    kind: StreamKind
    upload_id: Annotated[str, Field(min_length=1, max_length=64)] | None = None
    uri: StreamUri | None = None
    cadence_preset: CadencePreset = "balanced"
    retention_days: RetentionDays | None = None
    detail: StreamDetail = Field(
        default_factory=_standard_detail,
        description="`high` sends the stream's fast-model asks to the High detail server "
        "(more image tokens). Accepted even where none is set up: `detail_in_effect` says.",
    )
    frame_max_side: int | None = Field(default=None, description=FRAME_MAX_SIDE_DESCRIPTION)


class StreamUpdateIn(_In):
    name: StreamName | None = None
    uri: StreamUri | None = None
    cadence_preset: CadencePreset | None = None
    retention_days: RetentionDays | None = None
    detail: StreamDetail | None = Field(
        default=None,
        description="Changes a running stream's image detail from its next beats, without a restart.",
    )
    frame_max_side: int | None = Field(
        default=None,
        description=FRAME_MAX_SIDE_DESCRIPTION + " Send null to go back to the install default.",
    )


class HealthNoteOut(BaseModel):
    """A fact beside the cause, e.g. a model endpoint that is not configured."""

    code: str = Field(
        description="Stable: deep_not_configured, deep_down, perception_not_configured, disk_full, ..."
    )
    text: str
    raw: str | None = Field(default=None, description="Technical detail for a Details disclosure.")


class StreamStatusOut(BaseModel):
    """The stream's engine state (services.stream_runtime.StreamStatus plus `head_ms`).
    `run_id` and `mode` are null for a stream that never had a run; a run that waits for
    its first ask is `idle` with its `run_id`."""

    stream_id: str
    run_id: str | None
    mode: RunMode | None
    state: LifecycleState
    reason: str | None
    stats: dict[str, int] = Field(description="Counters of the run (frames, beats, answers, events, ...).")
    demand_hz: float = Field(description="Answers per second the stream's asks want.")
    effective_hz: float = Field(description="Beats evaluated per second (measured).")
    answers_hz: float = Field(description="Answers per second from the model (measured).")
    capacity_hz: float | None = Field(
        description="Answers per second the fast endpoint delivered over the last 10 s, all streams. "
        "An observed rate, not a ceiling: a slow source or a cadence limit lowers it too. "
        "Read `limited_by` to learn what limits this stream."
    )
    limited_by: LimitedBy = Field(
        default_factory=_no_limit,
        description="What holds this stream's reading rate down: `model` (beats were dropped or failed "
        "because the model did not keep up: the only overload), `source` (frames arrive slower than "
        "the fastest ask needs), `cadence` (it gets the readings its asks ask for), `scene` (the "
        "picture did not change, so readings were carried for up to 2 s instead of asked again), "
        "`none` (not live, still warming up, or nothing explains a shortfall).",
    )
    source_hz: float = Field(
        default_factory=_zero, description="Frames the source delivered per second (measured)."
    )
    carried_hz: float = Field(
        default_factory=_zero,
        description="Readings per second carried forward on unchanged frames (measured).",
    )
    dropped_rows: int
    head_ms: int = Field(description="Media time of the run's newest beat (0 before the first).")
    kept_from_ms: int | None = Field(
        default=None,
        description="Retention removed this run's history up to this media time (inclusive): its "
        "decisions, events, heatmaps and frames start after it. Null: nothing removed. Filled in by "
        "`GET /streams/{id}/status` and the run routes only: always null in stream lists and "
        "WebSocket messages.",
    )
    kept_from: AwareDatetime | None = Field(
        default=None, description="The wall time of `kept_from_ms` (older than the stream's retention)."
    )
    source_kind: StreamKind | None = Field(
        default=None, description="The stream's kind: file, rtsp, http, push or demo (null if unknown)."
    )
    server_time: AwareDatetime | None = Field(
        default=None,
        description="The server's clock when this was answered (REST responses; null in WebSocket "
        "messages and in templates' embedded status). Use it, not your own clock, to judge ages.",
    )
    healthy: bool = Field(
        default_factory=_false,
        description="True when the stream is `running`, or `degraded` only because an optional service "
        "was never set up (reason_code `reduced` or `high_detail_not_configured`, notes "
        "`deep_not_configured`, `perception_not_configured`, `perception_no_detector`, "
        "`high_detail_not_configured`). False for every other state and for a set-up service that is "
        "not answering (`deep_down`, `perception_down`, `perception_unavailable`, `deep_endpoint_slow`, "
        "`high_detail_unavailable`), a source, database or disk problem. A stopped or idle stream is "
        "not `healthy` (read `state`). The state machine is unchanged.",
    )
    followable: bool = Field(
        default=False,
        description="True for an active live run: there is a live head to follow. False for batch runs "
        "and for runs that ended.",
    )
    reason_code: str | None = Field(
        default=None,
        description="`reason` as a short stable code: auth_failed, unreachable, stalled, bad_stream, ended, "
        "blocked, dns_timeout, ffmpeg_missing, fast_endpoint_down, database_down, stage_restarting, "
        "reduced (an optional part is not set up or is down), deep_endpoint_slow, disk_full, failed, "
        "stopped, asks_changed (the run restarts at once with the changed asks), ...; "
        "null while running.",
    )
    detail: str | None = Field(default=None, description="One short sentence for people; no credentials.")
    raw: str | None = Field(
        default=None,
        description="The scrubbed, trimmed text of the underlying error (at most 500 characters): "
        "for a Details disclosure.",
    )
    notes: list[HealthNoteOut] = Field(
        default_factory=list,
        description="Facts that are not the cause, such as an endpoint that is not configured.",
    )
    image_detail: StreamDetail = Field(
        default_factory=_standard_detail,
        description="The stream's image-detail setting (`detail` of the stream; `detail` here is the "
        "sentence of the cause).",
    )
    image_detail_in_effect: StreamDetail = Field(
        default_factory=_standard_detail,
        description="`high` only while the beats really go to the High detail server; `standard` when "
        "the setting is standard, no server is set up, or it is not answering (reason_code "
        "high_detail_not_configured or high_detail_unavailable).",
    )
    frame_side_in_effect: int | None = Field(
        default=None,
        description="The longest side, in pixels, of the frames the models get in this run: the stream's "
        "picture size held to the operator's cap, or the camera's own size when that is smaller "
        "(frames are never enlarged). null for a stream that is not running. For pushed frames the "
        "client chooses the size; this is the largest it can be.",
    )
    frame_side_notes: list[FrameSideNote] = Field(
        default_factory=list,
        description="Why the size differs from, or does not fully reach, what was asked: "
        "`capped_by_operator` (above OPENSPAN03_FRAME_MAX_SIDE_LIMIT), `source_smaller` (the camera's "
        "picture is smaller), `beyond_model_input` (more than half of the pixels are thrown away "
        "by the model server at the image tokens in effect: turn on High detail, or choose a "
        "smaller size).",
    )

    @classmethod
    def of(cls, status: StreamStatus) -> StreamStatusOut:
        stats = _int_stats(status.stats)
        followable = status.mode is RunMode.LIVE and status.state not in (Lifecycle.STOPPED, Lifecycle.FAILED)
        return cls(
            stream_id=status.stream_id,
            run_id=status.run_id,
            mode=status.mode,
            state=status.state.value,
            reason=status.reason,
            stats=stats,
            demand_hz=status.demand_hz,
            effective_hz=status.effective_hz,
            answers_hz=status.answers_hz,
            capacity_hz=status.capacity_hz,
            limited_by=status.limited_by,
            source_hz=round(status.source_hz, 3),
            carried_hz=round(status.carried_hz, 3),
            dropped_rows=status.dropped_rows,
            head_ms=max(0, stats.get("last_t_media_ms", 0)),
            source_kind=_kind(status.source_kind),
            followable=followable,
            healthy=is_healthy(status.state.value, status.cause),
            reason_code=status.cause.code,
            detail=status.cause.detail,
            raw=status.cause.raw,
            notes=[HealthNoteOut(code=n.code, text=n.text, raw=n.raw) for n in status.cause.notes],
            image_detail=_detail(status.detail),
            image_detail_in_effect=_detail(status.detail_in_effect),
            frame_side_in_effect=status.frame_side_in_effect,
            frame_side_notes=_notes(status.frame_side_notes),
        )

    @classmethod
    def of_stored(
        cls,
        stream_id: str,
        run: Run | None,
        source_kind: StreamKind | None = None,
        image_detail: str = "standard",
        image_detail_in_effect: str = "standard",
    ) -> StreamStatusOut:
        """A stream the engine is not running: never ran, waiting for asks, or ended."""
        if run is None:
            return cls(
                stream_id=stream_id, run_id=None, mode=None, state="idle", reason=None, stats={},
                demand_hz=0.0, effective_hz=0.0, answers_hz=0.0, capacity_hz=None, dropped_rows=0, head_ms=0,
                source_kind=source_kind, image_detail=_detail(image_detail),
                image_detail_in_effect=_detail(image_detail_in_effect),
            )  # fmt: skip
        stats = _int_stats(run.stats)
        if run.ended_at is None and not stats.get("frames"):
            state, reason = "idle", "waiting for an enabled ask"
            code, detail = "waiting_for_ask", "Waiting for an enabled ask."
        elif run.ended_at is not None and stats.get("ended_by_restart"):
            state, reason, code = "stopped", "app restarted; not set to keep watching", "restart_not_watching"
            detail = "The app restarted and this stream is not set to keep watching, so its run ended."
        elif run.ended_at is not None:
            state, reason, code, detail = "stopped", "run ended", "ended", "The run ended."
        else:
            state, reason = "stopped", "run interrupted (the app restarted)"
            code, detail = "interrupted", "The run was interrupted when the app restarted."
        return cls(
            stream_id=stream_id, run_id=run.id, mode=run.mode, state=state, reason=reason, stats=stats,
            demand_hz=0.0, effective_hz=0.0, answers_hz=0.0, capacity_hz=None, dropped_rows=0,
            head_ms=max(0, stats.get("last_t_media_ms", 0)), reason_code=code, detail=detail,
            source_kind=source_kind, image_detail=_detail(image_detail),
            image_detail_in_effect=_detail(image_detail_in_effect),
        )  # fmt: skip


def _notes(codes: tuple[str, ...]) -> list[FrameSideNote]:
    known = ("capped_by_operator", "source_smaller", "beyond_model_input")
    return [c for c in codes if c in known]  # type: ignore[misc]


def _detail(value: str) -> StreamDetail:
    return "high" if value == "high" else "standard"


def _kind(value: str | None) -> StreamKind | None:
    try:
        return StreamKind(value) if value else None
    except ValueError:
        return None


def _int_stats(stats: Any) -> dict[str, int]:  # noqa: ANN401  # a mapping of counters
    return {
        k: int(v) for k, v in dict(stats).items() if isinstance(v, int | float) and not isinstance(v, bool)
    }


class UploadOut(BaseModel):
    id: str
    filename: str = Field(description="The client's file name, for display only (never a path).")
    size: int = Field(description="Bytes.")
    content_type: str = Field(description="MIME type of the container ffprobe found.")
    stream_id: str | None = Field(description="The `file` stream created from it, once there is one.")
    format_name: str = Field(description="Container as ffprobe reports it.")
    video_codec: str | None
    browser_playable: bool | None = Field(
        default=None,
        description="Whether a browser's video element can play it, told from `video_codec`: false for "
        "MPEG-4 part 2 (`mpeg4`) and other legacy codecs (Open-Span-03 still analyses it, only the web "
        "player cannot show it), true for h264, vp8, vp9, av1, null when unknown or it depends on the "
        "browser (hevc). Nothing is transcoded.",
    )
    width: int | None
    height: int | None
    duration_ms: int | None
    created_at: AwareDatetime

    @classmethod
    def of(cls, upload: Upload, content_type: str) -> UploadOut:
        return cls(
            id=upload.id,
            filename=upload.original_name,
            size=upload.size_bytes,
            content_type=content_type,
            stream_id=upload.stream_id,
            format_name=upload.format_name,
            video_codec=upload.video_codec,
            browser_playable=browser_playable(upload.video_codec),
            width=upload.width,
            height=upload.height,
            duration_ms=upload.duration_ms,
            created_at=upload.created_at,
        )


CADENCE_PRESET_NOTE = (
    "The preset is stored but the engine does not apply it: each ask runs at its own cadence_hz."
)


LinkKindOut = Literal["direct", "resolved"]


class LinkFieldsOut(BaseModel):
    """What the app knows about a camera stream's link (memory only, from the last connect).
    The link itself and the video address behind it are never sent."""

    link_kind: LinkKindOut | None = Field(
        default=None,
        description="`direct`: the link is a stream (RTSP, HLS, MJPEG). `resolved`: a page link "
        "looked up by the resolver. null: not known until the stream first connects "
        "(a link whose path does not say what it is).",
    )
    link_title: str | None = Field(default=None, description="The page's title, for a resolved link.")
    link_resolved_at: AwareDatetime | None = Field(
        default=None, description="When the link was last looked up (resolved) or checked (direct)."
    )


class AnswerOut(BaseModel):
    """The current answer of one ask (GET /streams/{id}/answers; also in the `asks` of the stream list
    and in the WebSocket `snapshot`)."""

    ask_id: str
    question: str
    kind: str | None = Field(description="yes/no (`bool`), `count` or `choice`; null: not compiled yet.")
    enabled: bool
    archived: bool
    value: str | None = Field(
        description="The ask's state in one vocabulary: `yes`/`no` for a yes/no ask, the count as text "
        '("3") for a count ask, the option key for a choice ask, null when unknown (docs/api.md).'
    )
    state: str | None = Field(
        description="The stored state: `on`/`off`/`unknown` for yes/no, a count or an option key; "
        "null before any."
    )
    answer: str | None = Field(description="The latest reading's option key; null: it abstained or none yet.")
    confidence: float | None
    no_clear_reading: bool = Field(
        description="True when the latest reading abstained (the model could not tell). `value` then still "
        "holds the debounced state from the earlier readings."
    )
    carried: bool = Field(
        description="The latest row carries an earlier reading (the picture did not change)."
    )
    t_ms: int | None = Field(description="Media time of the latest reading.")
    read_at: AwareDatetime | None = Field(description="Wall time of the latest reading.")
    age_ms: int | None = Field(description="`server_time` minus `read_at`, in milliseconds.")
    since_ms: int | None = Field(
        description="Media time the current state began (the newest stored state change that led to it); "
        "null when none is stored (the baseline state is no event) or the shown state is `unknown`."
    )
    since: AwareDatetime | None = Field(
        description="`since_ms` as wall time (read_at minus the media time between)."
    )
    status: Literal["current", "stale", "run_not_active", "no_readings"] = Field(
        description="`current`: the run is active and the reading is not older than max(5 s, 3 periods "
        "of the ask's cadence). `stale`: active, but older (the ask is off, or the model is behind). "
        "`run_not_active`: the run ended or is not running (the last reading is shown). "
        "`no_readings`: the ask has no reading in the run yet."
    )
    stale_after_ms: int = Field(
        description="The age, in ms, after which a reading of an active run is `stale` for this ask."
    )

    @classmethod
    def of(cls, a: AskAnswer) -> AnswerOut:
        return cls(**asdict(a))


class AnswersOut(BaseModel):
    stream_id: str
    run_id: str | None = Field(
        description="The active run, else the newest one; null if the stream never ran."
    )
    run_state: LifecycleState = Field(description="The stream's state (idle when it never ran).")
    server_time: AwareDatetime = Field(description="The server's clock when the answers were read.")
    answers: list[AnswerOut] = Field(
        description="One per ask, in ask order; archived asks only with include_archived."
    )


class StreamOut(LinkFieldsOut):
    """A stream. Its URI is never sent, not even masked: `has_uri` says whether it has one.
    The video of a `file` stream is GET /streams/{id}/media."""

    id: str
    name: str
    kind: StreamKind
    has_uri: bool
    cadence_preset: str
    cadence_preset_applied: bool = Field(
        default=False,
        description="False: the preset is only stored; the engine does not change ask cadences with it.",
    )
    cadence_preset_note: str = CADENCE_PRESET_NOTE
    retention_days: int | None
    retention_hold_until: AwareDatetime | None = Field(
        default=None,
        description="The cooling-off after `retention_days` was shortened (or set where it was empty): "
        "until this time nothing more is removed than `retention_held_days` allows (null: nothing), and "
        "what the new setting would remove is only counted and logged; changing the setting back to "
        "`retention_held_days` or more (or clearing it) before then cancels it. Null: none. A time in "
        "the past: the cooling-off is over (docs/operations.md, Retention).",
    )
    retention_held_days: int | None = Field(
        default=None,
        description="The setting removal keeps using during the cooling-off (null: everything kept).",
    )
    schedule: dict[str, Any] | None
    created_at: AwareDatetime
    upload: UploadOut | None = Field(description="The uploaded file of a `file` stream.")
    detail: StreamDetail = Field(
        default_factory=_standard_detail,
        description="Image detail: `standard` (the default fast server) or `high` (the High detail server, "
        "more image tokens, slower).",
    )
    detail_in_effect: StreamDetail = Field(
        default_factory=_standard_detail,
        description="What the setting means on this install: `high` only when a High detail server is "
        'configured. Show `detail: high` with `detail_in_effect: standard` as "High detail (not '
        "available: using standard)\". A running stream's live state is `image_detail_in_effect` of "
        "its status.",
    )
    frame_max_side: int | None = Field(
        default=None,
        description="The stream's own picture size (one of " + _STEPS + "), or null: the install default.",
    )
    frame_side_in_effect: int = Field(
        default_factory=_default_frame_side,
        description="The longest side a start of this stream would use: its `frame_max_side` (or the "
        "install default) held to the operator's cap. A running stream's own value is `frame_side_in_effect` "
        "of its status (a change applies from the next start).",
    )
    frame_side_notes: list[FrameSideNote] = Field(
        default_factory=list,
        description="`capped_by_operator` when the choice is above OPENSPAN03_FRAME_MAX_SIDE_LIMIT; "
        "`beyond_model_input` when, at standard detail, a 16:9 frame of this size loses more than half "
        "of its pixels in the model server (High detail reads more).",
    )
    status: StreamStatusOut | None = Field(
        default=None, description="Only in `GET /streams?include=status`: the stream's status."
    )
    asks: list[AnswerOut] | None = Field(
        default=None,
        description="Only in `GET /streams?include=asks`: the stream's asks (archived ones left out) with "
        "their current answer, as GET /streams/{id}/answers gives them.",
    )


class ResolveCheckIn(_In):
    uri: StreamUri = Field(
        description="A direct stream address or a page link (YouTube Live, a webcam page)."
    )


class LinkProblemOut(BaseModel):
    code: str = Field(
        description="Stable: resolver_missing, resolver_failed, resolver_timeout, resolver_busy, "
        "resolver_rate_limited, unsupported_link, site_not_allowed, feed_ended, feed_scheduled, "
        "feed_not_live, feed_private, feed_removed, feed_geo_blocked, feed_login_required, "
        "no_live_format, blocked, unreachable."
    )
    detail: str = Field(description="One sentence for people.")
    raw: str | None = Field(default=None, description="Scrubbed resolver text (at most 500 characters).")
    retry_after_s: float | None = None


class ResolveCheckOut(BaseModel):
    """What a link is, without storing anything. The video address is not part of it."""

    ok: bool = Field(description="True when the link can be watched now.")
    link_kind: LinkKindOut | None
    title: str | None
    live: bool | None = Field(description="True for a live feed, null when it cannot be told (direct links).")
    width: int | None
    height: int | None
    extractor: str | None = Field(description="The site the resolver used (e.g. Youtube).")
    resolved_at: AwareDatetime | None
    problem: LinkProblemOut | None = Field(description="Why the link cannot be watched, coded.")


class WebcamTermsOut(BaseModel):
    statement: str = Field(description="The sentence that matters for watching the feed, as written.")
    url: str | None = Field(
        default=None, description="The page the statement is on (optional for local entries)."
    )
    gist: str | None = Field(default=None, description="English gist of a statement in another language.")
    note: str | None = Field(default=None, description="What to know, e.g. personal use only.")


class WebcamAskOut(BaseModel):
    question: str
    spec: AskSpec = Field(description="Compiled with the heuristic compiler and checked by hand.")


class WebcamOut(BaseModel):
    """A public webcam of the starter list: a pointer to the owner's feed, not footage."""

    id: str
    title: str
    place: str
    category: str = Field(description="street, harbour, skyline, weather, wildlife, space, landscape, ...")
    shows: str = Field(description="What the camera shows, as seen on the day it was checked.")
    link: str = Field(description="Paste it as the stream's uri (kind http).")
    link_kind: Literal["direct", "resolved"] = Field(
        description="`direct`: an HLS stream, no resolver needed. `resolved`: a page (YouTube Live) "
        "that needs the optional resolver."
    )
    source_page: str | None = Field(default=None, description="The owner's page for this camera.")
    owner: str | None = None
    terms: WebcamTermsOut | None = Field(
        default=None, description="Always present on shipped entries; optional on local ones."
    )
    terms_status: Literal["permits", "unclear", "restricts"] = Field(
        description="What the owner's terms say about watching it this way: `permits` (open viewing or "
        "embedding is stated), `unclear` (no statement found), `restricts` (the terms limit automated "
        "access). Used to filter the list before a public release."
    )
    checked_on: date | None = Field(default=None, description="The day the owner's page and terms were read.")
    asks: list[WebcamAskOut]
    caveat: str | None = Field(default=None, description="Something to know about this feed or its terms.")
    timezone: str | None = Field(default=None, description="The camera's time zone (IANA name), when known.")
    source: Literal["shipped", "local"] = Field(
        default="shipped",
        description="`local`: added on this install (`<data dir>/webcams.d`); the UI says "
        "'added on this install'.",
    )
    note: str | None = Field(
        default=None, description="E.g. that a local entry replaced a shipped one of the same id."
    )


class WebcamProblemOut(BaseModel):
    """What is wrong with one local list file (`entry` null) or one entry of it."""

    file: str
    entry: int | None = Field(default=None, description="Zero-based index in the file's `cams`.")
    id: str | None = None
    error: str


class StartIn(_In):
    mode: RunMode = Field(
        default=RunMode.BATCH,
        description="`batch`: a file as fast as inference allows, nothing dropped; "
        "`live`: in real time, latest frame wins.",
    )


# --- asks --------------------------------------------------------------------------------------

Question = Annotated[str, Field(min_length=1, max_length=500)]


class AskCreateIn(_In):
    question: Question
    spec: AskSpec | None = Field(
        default=None,
        description="A compiled spec (from POST /asks/compile, possibly edited). Without one the "
        "question is compiled now. Validated and clamped like every spec.",
    )
    enabled: bool = True
    position: Annotated[int, Field(ge=0, le=10_000)] | None = Field(
        default=None, description="Order on the stream; default: after the last ask."
    )
    alert: Alert | None = Field(
        default=None,
        description="An alert rule for the ask (`on`, `min_duration_s`, `cooldown_s`; docs/alerts.md): the "
        "same as compiling, editing `spec.alert` and posting the spec, in one step. It replaces "
        "`spec.alert` when both are given. `on` must be one of the option keys.",
    )


class AskUpdateIn(_In):
    question: Question | None = None
    spec: AskSpec | None = None
    enabled: bool | None = None
    position: Annotated[int, Field(ge=0, le=10_000)] | None = None
    alert: Alert | None = Field(
        default=None,
        description="Set the alert rule of the ask's spec (applied after `spec` when both are sent). "
        "An explicit `null` removes the rule.",
    )
    archived: bool | None = Field(
        default=None,
        description="`true`: archive the ask (soft remove: it is switched off, hidden from the default "
        "lists, and its readings, events and alerts stay). `false`: bring it back (it stays off "
        "until `enabled` is set). `DELETE` is the hard delete and erases the history.",
    )


class AskOut(BaseModel):
    id: str
    stream_id: str
    question: str
    spec: AskSpec | None
    preview: str | None = Field(description="One line describing the spec (kind, cadence, target).")
    enabled: bool
    position: int
    created_at: AwareDatetime
    archived: bool = Field(
        default_factory=_false, description="Archived (soft removed): off and hidden from lists."
    )
    archived_at: AwareDatetime | None = Field(default=None, description="When it was archived.")

    @classmethod
    def of(cls, ask: Ask, preview: str | None) -> AskOut:
        return cls(
            id=ask.id,
            stream_id=ask.stream_id,
            question=ask.question,
            spec=ask.spec,
            preview=preview,
            enabled=ask.enabled,
            position=ask.position,
            created_at=ask.created_at,
            archived=ask.archived_at is not None,
            archived_at=ask.archived_at,
        )


class CompileIn(_In):
    question: Question
    stream_id: str | None = Field(
        default=None, description="Look at a recent frame of this stream to propose choice options."
    )


class CompileOut(BaseModel):
    spec: AskSpec
    preview: str
    source: Literal["heuristic", "deep"]
    warnings: list[str]


# --- runs and timeline -------------------------------------------------------------------------


class RunOut(BaseModel):
    id: str
    stream_id: str
    mode: RunMode
    models: dict[str, str]
    started_at: AwareDatetime
    ended_at: AwareDatetime | None
    stats: dict[str, Any]
    active: bool = Field(description="The engine is running this run now.")
    followable: bool = Field(
        description="True only for an active live run (a live head exists to follow); false for batch "
        "runs and runs that ended. Use it instead of deriving it from mode and active."
    )
    source_kind: StreamKind | None = Field(
        description="The stream's kind: file, rtsp, http, push or demo (null if the stream is gone)."
    )
    kept_from_ms: int | None = Field(
        default=None,
        description="Retention (the stream's `retention_days`) removed this run's history up to this "
        "media time (inclusive), also while the run is live: its decisions, events, heatmaps and "
        "frames start after it. Null: nothing removed.",
    )
    kept_from: AwareDatetime | None = Field(
        default=None, description="The wall time of `kept_from_ms` (older than the stream's retention)."
    )

    @classmethod
    def of(
        cls, run: Run, *, active: bool, source_kind: StreamKind | None = None, trim: RunTrim | None = None
    ) -> RunOut:
        return cls(
            **run.model_dump(),
            active=active,
            followable=active and run.mode is RunMode.LIVE,
            source_kind=source_kind,
            kept_from_ms=trim.trimmed_to_ms if trim else None,
            kept_from=trim.trimmed_to_at if trim else None,
        )


class DecisionSeries(BaseModel):
    """One ask's decisions as parallel arrays (one entry per beat, or per bucket when
    downsampled: majority answer and state, mean confidence, any carried, any abstained)."""

    ask_id: str
    t_ms: list[int] = Field(description="Beat time, or bucket start when downsampled.")
    answer: list[str | None] = Field(
        description="Option key; null when it abstained (all abstained, in a bucket)."
    )
    confidence: list[float]
    carried: list[bool]
    abstained: list[bool]
    state: list[str | None]
    count: list[int] = Field(description="Decisions behind each point (1 when not downsampled).")


class DecisionPage(BaseModel):
    """Decisions in [from_ms, to_ms), columnar. `step_ms` 0: every stored beat; > 0: the
    range held more beats than `max_points`, so they are summarised in buckets of `step_ms`."""

    run_id: str
    from_ms: int
    to_ms: int
    step_ms: int
    series: list[DecisionSeries]


class DecisionOut(BaseModel):
    ask_id: str
    t_ms: int = Field(description="Media time of the beat.")
    wall_time: AwareDatetime
    answer: str | None = Field(description="Option key; null when the beat abstained.")
    confidence: float
    probs: dict[str, float]
    state: str | None
    carried: bool
    latency_ms: float
    value: str | None = Field(
        default=None, description="`state` in one vocabulary (on -> yes, off -> no; docs/api.md)."
    )
    age_ms: int | None = Field(
        default=None,
        description="Server time minus `wall_time` when the row was read (null where the server "
        "did not say).",
    )
    covered_mass: float | None = Field(
        default=None, description="Probability mass on the ask's options; null for carried beats."
    )
    readout_route: str | None = Field(
        default=None, description="How the answer was read from the model; null for carried beats."
    )
    state_source: str | None = Field(
        default=None,
        description="Count asks: what drove `state`, `detector` (the perception service's count) or "
        "`vlm` (the language model's readout, which wins when it says more than ten and the detector "
        "counted fewer); null for other asks and for older rows.",
    )

    @classmethod
    def of(cls, d: Decision, now: datetime | None = None) -> DecisionOut:
        return cls(
            value=value_of_state(d.state),
            age_ms=None if now is None else max(0, round((now - d.wall_time).total_seconds() * 1000)),
            ask_id=d.ask_id,
            t_ms=d.t_media_ms,
            wall_time=d.wall_time,
            answer=d.answer,
            confidence=d.confidence,
            probs=d.probs,
            state=d.state,
            carried=d.carried,
            latency_ms=d.latency_ms,
            covered_mass=d.covered_mass,
            readout_route=d.readout_route,
            state_source=d.state_source,
        )


class DecisionRowPage(BaseModel):
    """Exact decision rows (with probabilities and latency), keyset-paged."""

    run_id: str
    items: list[DecisionOut]
    next_cursor: str | None = Field(description="Pass as `cursor` for the next page; null on the last.")
    server_time: AwareDatetime | None = Field(
        default=None, description="The server's clock when the rows were read (`age_ms` counts to it)."
    )


class EventOut(BaseModel):
    """The domain Event, plus `frame_url` (GET /frames/{frame_id}.jpg)."""

    id: str
    run_id: str
    ask_id: str | None
    kind: EventKind
    from_state: str | None
    to_state: str | None
    from_value: str | None = Field(default=None, description="`from_state` in one vocabulary (on -> yes).")
    to_value: str | None = Field(
        default=None,
        description="`to_state` in one vocabulary (on -> yes, off -> no; an alert's is its option key).",
    )
    start_ms: int
    end_ms: int | None
    confirmed: bool | None = Field(
        description="Checked by the deep model: true, false, or null (not checked)."
    )
    frame_id: str | None
    frame_url: str | None = Field(description="The event's kept frame, if any.")
    acknowledged: bool

    @classmethod
    def of(cls, e: Event) -> EventOut:
        url = f"/api/v1/frames/{e.frame_id}.jpg" if e.frame_id else None
        return cls(
            **e.model_dump(),
            frame_url=url,
            from_value=value_of_state(e.from_state),
            to_value=value_of_state(e.to_state),
        )


class LocalizationOut(BaseModel):
    id: str
    ask_id: str
    t_ms: int
    w: int
    h: int
    grid: str = Field(description="base64 of zlib-compressed uint8, row-major w x h (as in beats).")
    boxes: list[tuple[float, float, float, float]] = Field(description="x0, y0, x1, y1 as fractions.")
    tracks: list[TrackBox] = Field(
        default_factory=list, description="Tracked instances (stable ids per run and ask), as in beats."
    )
    count: int | None = Field(default=None, description="The detector's instance count; null without one.")


class LocalizationPage(BaseModel):
    items: list[LocalizationOut]
    next_cursor: str | None


# --- templates (filled in a later phase) ------------------------------------------------------


class TemplateAskOut(BaseModel):
    question: str
    spec: AskSpec | None


class TemplateOut(BaseModel):
    id: str
    name: str
    description: str
    category: str
    cadence_preset: str
    asks: list[TemplateAskOut]


# --- WebSocket /ws/runs/{id} messages (documented here; not HTTP responses) ------------------


class AskBeat(DomainAskBeat):
    """An ask's entry in a beat, plus `value`: the `state` in one vocabulary (on -> yes, off -> no)."""

    value: str | None = None


class WsBeat(BaseModel):
    """One processed frame (plan 2.10, domain Beat). Replayed beats have `effective_hz` 0."""

    type: Literal["beat"] = "beat"
    t_ms: int
    effective_hz: float
    asks: list[AskBeat]
    loc: list[BeatLocalization]
    events: list[BeatEvent]


class WsStatus(StreamStatusOut):
    """The stream's status, flat: first on connect, then whenever it changes."""

    type: Literal["status"] = "status"


class WsSnapshot(BaseModel):
    """Sent once, right after the first `status`, when the socket is opened with `?snapshot=1`:
    every ask's current answer (the same as GET /streams/{id}/answers), before any beat."""

    type: Literal["snapshot"] = "snapshot"
    run_id: str
    server_time: AwareDatetime
    answers: list[AnswerOut]


WS_MESSAGES: tuple[type[BaseModel], ...] = (WsBeat, WsStatus, WsSnapshot)


# --- memory (docs/memory.md) -------------------------------------------------------------------


class MemoryNoteOut(BaseModel):
    """A scene note (level 0) or a rollup (1: 10 minutes, 2: hourly, 3: daily)."""

    id: str
    stream_id: str
    run_id: str | None
    level: int = Field(ge=0, le=3)
    text: str
    entities: list[str]
    start_ms: int = Field(description="Media time within the run (scene notes).")
    end_ms: int
    wall_start: AwareDatetime = Field(description="What the note describes: a moment, or a rollup window.")
    wall_end: AwareDatetime
    keyframe_url: str | None = Field(description="The note's pinned keyframe (GET /frames/{id}.jpg).")
    trigger: str | None = Field(
        description="Scene notes: event, scene_change, periodic; rollups: model, fallback."
    )
    sources: int = Field(description="Rollups: how many notes they summarise.")
    created_at: AwareDatetime

    @classmethod
    def of(cls, n: Note) -> MemoryNoteOut:
        url = f"/api/v1/frames/{n.keyframe_id}.jpg" if n.keyframe_id else None
        data = n.model_dump(exclude={"keyframe_id", "level"})
        return cls(**data, level=int(n.level), keyframe_url=url)


class MemoryHitOut(BaseModel):
    note: MemoryNoteOut
    score: float = Field(description="Fused reciprocal-rank score; higher is better.")
    ranks: dict[str, int] = Field(description="Rank per source that found it: text, vector, image.")
    evidence: bool = Field(description="Above the evidence thresholds (what /memory/ask may cite).")
    text_coverage: float
    vector_distance: float | None
    image_distance: float | None


class MemorySkippedOut(BaseModel):
    """A search source that did not take part: `vector` (note text vectors, the embedding
    service) or `image` (keyframe pictures, the perception service)."""

    source: Literal["vector", "image"]
    code: Literal["not_configured", "unavailable", "timeout", "failed"]
    detail: str | None = Field(default=None, description="The error text, for `timeout` and `failed`.")


def _semantic() -> Literal["semantic", "text"]:
    return "semantic"


def _no_skips() -> list[MemorySkippedOut]:
    return []


class MemorySearchOut(BaseModel):
    """`method` says what answered: `semantic` when a vector source (note text vectors or
    keyframe pictures) took part, `text` when only the full-text index did (the fallback:
    it finds the query's words, not their meaning). `note` is then a plain sentence saying
    why. Both fields are optional for clients (older answers had neither)."""

    query: str
    items: list[MemoryHitOut]
    method: Literal["semantic", "text"] = Field(default_factory=_semantic)
    note: str | None = Field(default=None, description="Plain sentence when a vector source was missing.")
    skipped: list[MemorySkippedOut] = Field(default_factory=_no_skips)
    next_cursor: str | None = Field(
        default=None,
        description="Pass as `cursor` (with the same query and filters) for the next `limit` hits; null "
        "on the last page. A search looks at the best 100 candidates of each source, so paging "
        "ends after a few hundred hits at most.",
    )


class MemoryAskIn(_In):
    question: Annotated[str, Field(min_length=1, max_length=500)]
    stream_ids: Annotated[list[Annotated[str, Field(min_length=1, max_length=64)]], Field(max_length=50)] = []
    since: AwareDatetime | None = None
    until: AwareDatetime | None = None
    levels: Annotated[list[Annotated[int, Field(ge=0, le=3)]], Field(max_length=4)] = []


class MemoryCitationOut(BaseModel):
    n: int = Field(description="The number the answer cites, as [n].")
    note_id: str
    stream_id: str
    run_id: str | None
    level: int
    wall_start: AwareDatetime
    wall_end: AwareDatetime
    start_ms: int
    end_ms: int
    keyframe_url: str | None
    text: str
    keyframe_sent: bool = Field(description="The deep model saw this note's keyframe.")


class MemoryCitationsEvent(BaseModel):
    """First server-sent event of POST /memory/ask (`event: citations`)."""

    mode: Literal["model", "extractive"] = Field(
        description="model: the deep model answers; extractive: the evidence itself (no deep model)."
    )
    citations: list[MemoryCitationOut]


class MemoryChunkEvent(BaseModel):
    """`event: chunk`, any number, in order; joined they are the answer."""

    text: str


class MemoryDoneEvent(BaseModel):
    """`event: done`, last (`chars`: length of the whole answer)."""

    chars: int


MEMORY_EVENTS: tuple[type[BaseModel], ...] = (MemoryCitationsEvent, MemoryChunkEvent, MemoryDoneEvent)


# --- system capacity (task 5.6) ----------------------------------------------------------------


class EndpointCapacity(BaseModel):
    name: str
    capacity_hz: float | None = Field(description="Measured answers per second (last 10 s); null: none yet.")
    demand_hz: float | None = Field(
        description="Answers per second the running streams ask of it (fast only)."
    )


class StreamShare(BaseModel):
    stream_id: str
    name: str | None
    state: LifecycleState
    demand_hz: float = Field(description="Answers per second the stream's asks want.")
    answers_hz: float = Field(description="Answers per second it gets (measured).")
    effective_hz: float = Field(description="Beats evaluated per second (measured).")
    limited_by: LimitedBy = Field(
        default_factory=_no_limit, description="See `limited_by` of the stream's status."
    )
    source_hz: float = Field(
        default_factory=_zero, description="Frames the source delivered per second (measured)."
    )
    carried_hz: float = Field(
        default_factory=_zero, description="Readings per second carried on unchanged frames."
    )
    overloaded: bool = Field(
        default=False,
        description="True when the models cannot keep up with this stream (`limited_by: model`).",
    )
    share: float = Field(description="Its part of all streams' measured answers (0..1).")


class BackgroundOut(BaseModel):
    """What the deep model did over the last minute: its work shares the graphics card with the
    cameras' model, so while it runs their readings take longer."""

    deep_busy_share: float | None = Field(
        description="Share of the last minute (or of the time since the app started, when shorter) in which "
        "a deep call was running, 0..1. Null when no deep model is set up."
    )
    confirmations_per_min: float = Field(
        description="State changes sent to the deep model to confirm, per minute (a camera's own work)."
    )
    notes_per_min: float = Field(description="Memory notes the deep model wrote, per minute.")
    other_per_min: float = Field(
        description="Other deep calls per minute: answers from memory and ask compiles."
    )
    note: str | None = Field(
        description="One sentence for the System page, set only while a camera is limited by the model "
        "and the deep model was busy for a quarter of the minute or more."
    )


class CapacityOut(BaseModel):
    """Demand against measured capacity of the fast endpoint, and each running stream's share."""

    demand_hz: float = Field(description="Readings per second the running streams' asks want (fast server).")
    capacity_hz: float | None = Field(
        description="Readings per second the fast endpoint delivered over the last 10 s: what it did, not "
        "what it could do. Do not compare it with `demand_hz` to find an overload; use `overloaded`."
    )
    overloaded: bool = Field(
        default_factory=_false,
        description="True when at least one running stream lost beats because the models did not keep "
        "up (`limited_by: model`). A slow source, a cadence limit or a still picture never set it.",
    )
    endpoints: list[EndpointCapacity]
    streams: list[StreamShare]
    background: BackgroundOut | None = Field(
        default=None,
        description="The deep model's work beside the cameras (null before the app has a scheduler).",
    )


# --- webhooks, deliveries, events feed (task 5.5) ------------------------------------------------

WebhookEventName = Literal["alert"]
WebhookUrl = Annotated[str, Field(min_length=1, max_length=2048)]
BreakerName = Literal["closed", "half_open", "open"]


class WebhookCreateIn(_In):
    name: StreamName
    url: WebhookUrl = Field(
        description="http(s) URL; loopback, link-local and metadata addresses are refused."
    )
    events: list[WebhookEventName] = Field(default_factory=list, description="Event types; empty: all.")
    enabled: bool = True


class WebhookUpdateIn(_In):
    name: StreamName | None = None
    url: WebhookUrl | None = None
    events: list[WebhookEventName] | None = None
    enabled: bool | None = None
    rotate_secret: bool = Field(default=False, description="Make a new secret; the response shows it once.")


class WebhookOut(BaseModel):
    """A webhook. The secret is never returned (only when made: WebhookSecretOut)."""

    id: str
    name: str
    url: str = Field(description="The URL without user, password, query or fragment.")
    events: list[str]
    enabled: bool
    created_at: AwareDatetime
    breaker: BreakerName = Field(description="Circuit breaker of the webhook's deliveries.")


class WebhookSecretOut(WebhookOut):
    secret: str = Field(description="HMAC-SHA256 key of the signatures. Shown only in this response.")


class DeliveryResultOut(BaseModel):
    ok: bool
    status: int | None = Field(description="HTTP status; null when no answer came.")
    error: str | None
    latency_ms: float
    permanent: bool = Field(description="Retrying cannot help (4xx, URL refused).")


class DeliveryOut(BaseModel):
    """One outbox item: an alert on its way to one webhook."""

    id: str = Field(description="Also the X-OpenSpan03-Delivery header.")
    webhook_id: str
    status: Literal["pending", "delivered", "failed"]
    attempts: int
    next_attempt_at: AwareDatetime
    last_error: str | None
    created_at: AwareDatetime
    delivered_at: AwareDatetime | None
    event: str = Field(description="Payload type (alert).")
    alert_id: str | None
    payload: dict[str, Any]


class DeliveryPage(BaseModel):
    items: list[DeliveryOut]
    next_cursor: str | None


class RequeueOut(BaseModel):
    requeued: int


class EventFeedItemOut(EventOut):
    stream_id: str
    stream_name: str | None
    question: str | None = Field(description="The ask's question (null for a deleted ask).")
    at: AwareDatetime = Field(description="Run start plus the event's media time (wall clock for live runs).")


class EventFeedPage(BaseModel):
    items: list[EventFeedItemOut]
    next_cursor: str | None


# --- monitors (task 5.4) ---------------------------------------------------------------------------


class MonitorUpdateIn(_In):
    enabled: bool | None = None
    schedule: MonitorSchedule | None = None
    cadence_preset: CadencePreset | None = None
    retention_days: RetentionDays | None = Field(default=None, description="null: keep forever.")
    frame_max_side: int | None = Field(
        default=None, description=FRAME_MAX_SIDE_DESCRIPTION + " Send null to go back to the install default."
    )


class MonitorHealthOut(BaseModel):
    state: str = Field(
        description="off, scheduled (outside its windows), waiting (starting, backing off, no asks), "
        "stopped (by the user), or the stream's state (starting, running, degraded, paused, ...)."
    )
    reason: str | None = Field(
        description="Short stable code of the main cause, null when there is none: auth_failed, "
        "unreachable, stalled, bad_stream, ended, blocked, ffmpeg_missing, fast_endpoint_down, "
        "database_down, stage_restarting, reduced, deep_endpoint_slow, disk_full, failed, stopped, "
        "outside_schedule, stopped_by_user, "
        "no_asks, restarting, starting, ...",
    )
    detail: str | None = Field(description="One short sentence for people; no credentials, no ffmpeg dump.")
    raw: str | None = Field(
        description="The scrubbed, trimmed text of the underlying error (at most 500 characters)."
    )
    notes: list[HealthNoteOut] = Field(
        description="Facts that are not the cause: perception or deep model not configured, ..."
    )
    in_schedule: bool
    next_change: AwareDatetime | None = Field(description="When the schedule next opens or closes.")
    run_id: str | None
    last_frame_age_s: float | None = Field(description="Seconds since the newest analysis frame.")
    reconnects: int = Field(description="Source restarts by the stream runtime in this run.")
    source_outages: int = Field(description="Times this run's source went degraded (camera down, stalled).")
    restarts: int = Field(description="Runs the monitor started or resumed since the app started.")
    effective_hz: float
    demand_hz: float
    retry_in_s: float | None = Field(description="Seconds until the next start attempt after a failure.")


class MonitorOut(LinkFieldsOut):
    stream_id: str
    name: str
    kind: StreamKind
    enabled: bool
    schedule: MonitorSchedule
    cadence_preset: str
    cadence_preset_applied: bool = Field(
        default=False,
        description="False: the preset is only stored; the engine does not change ask cadences with it.",
    )
    cadence_preset_note: str = CADENCE_PRESET_NOTE
    retention_days: int | None
    retention_hold_until: AwareDatetime | None = Field(
        default=None,
        description="The cooling-off after `retention_days` was shortened (or set where it was empty): "
        "until this time nothing more is removed than `retention_held_days` allows (null: nothing), and "
        "what the new setting would remove is only counted and logged; changing the setting back to "
        "`retention_held_days` or more (or clearing it) before then cancels it. Null: none. A time in "
        "the past: the cooling-off is over (docs/operations.md, Retention).",
    )
    retention_held_days: int | None = Field(
        default=None,
        description="The setting removal keeps using during the cooling-off (null: everything kept).",
    )
    frame_max_side: int | None = Field(
        default=None, description="The camera's own picture size, or null: the install default."
    )
    frame_side_in_effect: int = Field(
        default_factory=_default_frame_side,
        description="What a start of this camera would use (the choice held to the operator's cap).",
    )
    health: MonitorHealthOut


# --- WebSocket /ws/push/{stream} and /ws/preview/{run} messages (documented here) ------------------


class PushLimitsOut(BaseModel):
    max_bytes: int
    max_fps: float
    burst: int
    max_width: int
    max_height: int
    idle_timeout_s: float = Field(description="The run stops after this long without an accepted frame.")


class WsPushReady(BaseModel):
    """First message on /ws/push/{stream}: the limits, and whether a run takes the frames."""

    type: Literal["ready"] = "ready"
    stream_id: str
    watching: bool
    limits: PushLimitsOut


class WsPushAck(BaseModel):
    """A frame was accepted (`seq`: the frame's number on this connection, from 0)."""

    type: Literal["ack"] = "ack"
    seq: int


class WsPushRejected(BaseModel):
    """A frame was refused or replaced: not_watching, closed, too_large, too_fast, not_jpeg,
    bad_dimensions, superseded (a newer frame arrived before it was checked), not_binary."""

    type: Literal["rejected"] = "rejected"
    seq: int | None
    reason: str
    detail: str | None


WS_PUSH_MESSAGES: tuple[type[BaseModel], ...] = (WsPushReady, WsPushAck, WsPushRejected)

# --- templates: gallery, runs and clip fetches (task 7.2; docs/demos.md) -------------------------


class TemplateExpectOut(BaseModel):
    """What accuracy to expect for an ask, from measured benchmark cells only."""

    measured: bool = Field(description="False: no benchmark cell covers this ask; nothing is promised.")
    cell: str | None = Field(description="The benchmark cell, e.g. `wildlife choice`.")
    accuracy: dict[str, float] = Field(description="Accuracy in % per measured run (model@image tokens).")
    n: int | None = Field(description="Labels in the cell.")
    note: str


class TemplateAskDetailOut(TemplateAskOut):
    expect: TemplateExpectOut


class TemplateClipSourceOut(BaseModel):
    title: str
    page_url: str
    author: str
    license: str
    license_url: str
    license_quote: str = Field(description="The licence line as read on the source page.")
    checked: str = Field(description="Date the licence was read (YYYY-MM-DD).")
    changes: str = Field(description="What was changed (re-encoding, trimming), if anything.")


class TemplateClipOut(BaseModel):
    file: str
    origin: Literal["download", "generated"] = Field(
        description="`generated`: recorded locally with `generate`, never downloaded."
    )
    codec: str
    width: int
    height: int
    duration_s: float
    download_bytes: int
    generate: str | None
    sources: list[TemplateClipSourceOut]


class TemplateFetchOut(BaseModel):
    template_id: str
    state: Literal["idle", "queued", "downloading", "building", "done", "failed"]
    bytes_done: int
    bytes_total: int
    error: str | None


class TemplateDetailOut(TemplateOut):
    """A template of the gallery with its clip, its licence and whether the clip is here."""

    asks: list[TemplateAskDetailOut]  # type: ignore[assignment]  # narrows TemplateOut.asks
    clip: TemplateClipOut | None = Field(description="null: the template ships without a clip.")
    clip_available: bool = Field(description="The clip is on this server (fetched or recorded).")
    fetch: TemplateFetchOut


class TemplateRunIn(_In):
    mode: RunMode = Field(default=RunMode.BATCH, description="`batch` or `live` (real time).")
    new_stream: bool = Field(
        default=False,
        description="false: reuse the template's stream from an earlier run (its asks as they are now); "
        "true: a new stream with the template's asks.",
    )


class TemplateRunOut(BaseModel):
    template_id: str
    stream_id: str
    run_id: str
    mode: RunMode
    reused_stream: bool
    already_running: bool = Field(description="The stream was running: no new run was started.")
    status: StreamStatusOut | None
