"""The per-stream runtime (plan 2.3, 2.5, 2.11; tasks 2.12, 2.13).

One `StreamRuntime` watches one stream for one run. It is a pipeline of three stages
joined by bounded queues, each stage restarted by a supervisor when it crashes:

    source  --frames-->  prepare  --ready-->  beat  --> event bus (live beats)
                                                    --> PersistenceWriter (batched)

- source: reads frames from the FrameSource, with a stall watchdog. A crash or a stall
  restarts the source (jittered backoff, bounded attempts) at the media time it reached.
- prepare: JPEG decode to grey in the image pool; the frame goes into the frame ring
  (the frame store's I/O runs in the I/O pool).
- beat (per frame = per 200 ms beat): change gate (image pool) -> due asks -> plan_beat
  -> carried answers, or one decision request per context group through the shared
  InferenceScheduler (one frame encode per beat: every ask of the beat sends the same
  image bytes object, on the stream's preferred slot) -> readout -> aggregator ->
  state or transition -> event candidate -> escalation -> Beat on the bus -> rows to
  the writer.

Carried answers (an unchanged frame, an answer younger than max_carry_s) are shown and
stored as carried but do not feed the aggregators, and an ask whose last fresh reading
points away from its state is evaluated again instead of carried: enter and exit streaks
count fresh readings only, so one wrong reading on a static scene cannot turn an ask ON.

Live sources: both queues are latest-wins (a newer frame replaces a waiting one and
the drop is counted), so a live stream never falls behind. A replaced frame is a lost beat
(`miss`, what `limited_by == "model"` rests on) only when an ask was due on it; the schedule
catches up on the next frame, and the stream's time at the model (`model_busy_share`) must
also be at least half the window. Batch (files): queues
block instead, so nothing is dropped and the file is analysed as fast as inference
allows, with media time from the frames.

Lifecycle: idle -> starting -> running, with paused (the fast endpoint is down;
resumes by itself), degraded (an optional endpoint is missing, the database is down,
a stage is restarting) and the terminal stopped / failed. Every state carries a reason
the UI shows.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import hashlib
import logging
import random
from collections import deque
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, Final

import numpy as np
import numpy.typing as npt

from openspan03.clock import Clock, backoff_s
from openspan03.domain.aggregation import BoolAggregator, BoolState
from openspan03.domain.asks import AskSpec, MajorityAggregate
from openspan03.domain.change import ChangeGate, ChangeResult, decode_gray
from openspan03.domain.frame_side import (
    HIGH_DETAIL_IMAGE_TOKENS,
    STANDARD_IMAGE_TOKENS,
    FrameSide,
    exceeds_model_input,
    reference_frame,
    side_in_effect,
)
from openspan03.domain.memory import SceneSample, is_latched, scene_view
from openspan03.domain.models import (
    AskBeat,
    Beat,
    BeatEvent,
    Decision,
    Event,
    EventKind,
    FrameRecord,
    Run,
    RunMode,
)
from openspan03.domain.scheduling import (
    BEAT_MS,
    AskSchedule,
    LatestWinsQueue,
    LimitedBy,
    LimitInputs,
    RateMeter,
    beat_of,
    limiting_factor,
    plan_beat,
)
from openspan03.domain.tracker import (
    ABSTAIN_KEY,
    WAITING,
    Aggregator,
    AskTracker,
    Reading,
    count_key,
    parse_count,
    readout_overrides_detector,
)
from openspan03.errors import (
    InferenceError,
    InferenceProtocolError,
    InferenceRefused,
    InferenceTimeout,
    InferenceUnavailable,
    OpenSpan03Error,
    SourceError,
)
from openspan03.logging import redact
from openspan03.metrics import Metrics
from openspan03.ports.eventbus import EventBus
from openspan03.ports.inference import DecisionBackend, DecisionRequest, DecisionResult
from openspan03.ports.perception import LocalizationClient
from openspan03.ports.repositories import Store
from openspan03.ports.sources import Frame, FrameSource, SourceStatus, SupervisedSource
from openspan03.ports.storage import FrameStore, frame_key
from openspan03.services.escalation import Confirmer, ConfirmRequest
from openspan03.services.executors import Executors
from openspan03.services.health_cause import (
    DEEP_SLOW_DETAIL,
    NO_CAUSE,
    Cause,
    HealthNote,
    notes_for,
    source_detail,
    terminal_cause,
    trim_raw,
)
from openspan03.services.inference_scheduler import BeatSuperseded, InferenceScheduler
from openspan03.services.localization import LocalizationConfig, Localizer, LocJob, LocTarget
from openspan03.services.persistence_writer import PersistenceWriter, WriterConfig
from openspan03.services.storage_health import DISK_FULL

_log = logging.getLogger(__name__)

GrayImage = npt.NDArray[np.uint8]
SourceFactory = Callable[[int], FrameSource]  # media time (ms) to start from -> a new source
Prepare = Callable[[bytes], GrayImage]

FAST: Final = "fast"
HIGH_DETAIL: Final = "fast_hd"  # the optional second fast server (more image tokens)
DEEP_SLOW: Final = "deep_endpoint_slow"  # cause (or note) code: confirmations missed their deadline
FAST_SLOW: Final = "fast_endpoint_slow"  # stage trouble codes of the fast model (docs/operations.md)
FAST_REFUSED: Final = "fast_endpoint_refused"
DEEP: Final = "deep"
EVENTS_TOPIC: Final = "events"  # RunEvent of every stream (webhooks, memory writer)
STATUS_TOPIC: Final = "streams.status"  # StreamStatus of every stream
ASKS_CHANGED: Final = "restarting with the changed asks"  # a stop the same run resumes from at once
# The stop of a graceful app shutdown (a deploy). A live run is not ended by it: the next start
# of the app resumes the same run, as it does after a kill (docs/operations.md).
APP_SHUTDOWN: Final = "app shutting down"


def beat_topic(run_id: str) -> str:
    """Beat messages of one run (the WebSocket /ws/runs/{id} relays these)."""
    return f"run.{run_id}.beats"


def events_topic(run_id: str) -> str:
    return f"run.{run_id}.events"


def status_topic(stream_id: str) -> str:
    return f"stream.{stream_id}.status"


def scene_topic(run_id: str) -> str:
    """A SceneSample per beat (change-gate distance), for the memory note writer."""
    return f"run.{run_id}.scene"


def stable_id(*parts: object) -> str:
    """A deterministic 32-hex id: a replayed beat produces the same event or frame id."""
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:32]


def default_prepare(jpeg: bytes) -> GrayImage:
    """Grey at half size: what the change gate needs (runs in the image pool)."""
    return decode_gray(jpeg, reduce=2)


class Lifecycle(StrEnum):
    IDLE = "idle"
    STARTING = "starting"
    RUNNING = "running"
    PAUSED = "paused"
    DEGRADED = "degraded"
    STOPPED = "stopped"
    FAILED = "failed"


TERMINAL = frozenset({Lifecycle.STOPPED, Lifecycle.FAILED})


@dataclass(frozen=True, slots=True)
class RuntimeAsk:
    id: str
    spec: AskSpec


@dataclass(slots=True)
class RunStats:
    frames: int = 0  # frames the source delivered
    beats: int = 0  # frames processed by the beat stage
    evaluated_beats: int = 0  # beats that sent at least one ask to the model
    answers: int = 0  # ask answers from the model
    carried: int = 0  # ask answers carried forward
    abstained: int = 0  # answers under abstain_below or the profile's covered-mass floor
    dropped_beats: int = 0  # latest wins: frames replaced before they were processed
    failed_beats: int = 0  # beats lost to timeouts, protocol errors, undecodable frames
    events: int = 0
    escalations: int = 0
    confirmed: int = 0
    rejected: int = 0
    unconfirmed: int = 0
    restarts: int = 0  # stage restarts by the supervisor
    reconnects: int = 0  # source restarts (crash or stall)
    prompt_tokens_first: int = 0  # prompt tokens of the first ask of each request
    prompt_tokens_later: int = 0  # prompt tokens of the other asks (prefix reuse)
    requests: int = 0
    later_asks: int = 0
    high_detail_requests: int = 0  # decision requests the high-detail server answered
    high_detail_fallbacks: int = 0  # requests of a high-detail stream sent to the standard server
    last_t_media_ms: int = -1

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RunStats:
        known = {k: int(v) for k, v in data.items() if k in cls.__dataclass_fields__ and isinstance(v, int)}
        return cls(**known)


@dataclass(frozen=True, slots=True)
class StreamStatus:
    """What the UI shows for one stream (also published on the bus when it changes)."""

    stream_id: str
    run_id: str
    mode: RunMode
    state: Lifecycle
    reason: str | None
    stats: Mapping[str, Any]
    demand_hz: float  # answers per second the asks want
    effective_hz: float  # beats evaluated per second (measured)
    answers_hz: float  # answers per second from the model (measured)
    capacity_hz: float | None  # the fast endpoint's measured answers per second (all streams)
    dropped_rows: int = 0  # decisions not persisted (live back-pressure), counted
    source_kind: str | None = None  # the stream's kind: file, rtsp, http, push, demo
    cause: Cause = NO_CAUSE  # `reason` as data: code, detail, raw text, notes (services/health_cause.py)
    detail: str = "standard"  # the stream's image-detail setting: standard or high
    detail_in_effect: str = "standard"  # what the beats use now (high needs the server, and it answering)
    limited_by: LimitedBy = "none"  # what holds the reading rate down (domain/scheduling.limiting_factor)
    source_hz: float = 0.0  # frames the source delivered per second (measured)
    carried_hz: float = 0.0  # readings per second carried forward on unchanged frames (measured)
    frame_side: int | None = None  # the longest side this run's source is set to (None: not known)
    frame_side_in_effect: int | None = None  # what the model gets: that, or the camera's own size if smaller
    frame_side_notes: tuple[str, ...] = ()  # domain/frame_side.FrameSideNote codes


@dataclass(frozen=True, slots=True)
class _Trouble:
    """One stage's trouble: the legacy line, and the same thing as data."""

    text: str
    code: str
    detail: str
    raw: str | None


@dataclass(frozen=True, slots=True)
class RunEvent:
    """Bus message on EVENTS_TOPIC and events_topic(run_id): an event that stands."""

    stream_id: str
    event: Event


@dataclass(frozen=True, slots=True)
class RuntimeConfig:
    max_carry_s: float = 2.0  # carry answers on unchanged frames for at most this long
    live_deadline_s: float = 3.0  # a live beat that has not got its turn on the model by then is skipped
    # A live beat that has its turn is not cut off at the deadline (the model has spent the time by
    # then and the answer is the newest it can get); it is only after this long. None: twice the
    # deadline.
    live_run_s: float | None = None
    batch_queue: int = 8  # frames waiting between stages in batch mode
    stall_s: float = 10.0  # no frame for this long: the source is restarted
    restart_on_end: bool = False  # a live source that ends is reconnected (cameras)
    max_restarts: int = 5  # per stage, without a healthy period in between
    healthy_after_s: float = 30.0  # a stage that ran this long starts counting afresh
    # A stage's "restarting (n/5)" note leaves the problem list once the restarted stage has run this
    # long and handled work again (the restart count stays in the run's stats).
    restart_note_clear_s: float = 10.0
    # Live: a fast-model beat that misses its deadline this many times in a row marks the stream
    # (`fast_endpoint_slow`); the next answer clears it.
    slow_after_misses: int = 2
    # Live: a deep-model confirmation not answered this long after the change (queue wait included)
    # stands unconfirmed. The change, its event row, its alert and webhook wait at most this long.
    confirm_deadline_s: float = 6.0
    # `deep_endpoint_slow` stays on the stream for this long after the last missed confirmation,
    # unless a confirmation is answered first.
    deep_note_ttl_s: float = 60.0
    backoff_base_s: float = 0.5
    backoff_max_s: float = 10.0
    pause_poll_s: float = 0.5  # how often a paused stream checks the fast endpoint
    # A high-detail stream whose server failed uses the standard one and tries the
    # high-detail server again after this long, doubling up to the maximum.
    high_detail_backoff_s: float = 1.0
    high_detail_backoff_max_s: float = 30.0
    batch_retries: int = 3  # batch mode: tries per frame on timeouts before skipping it
    reject_cooldown_s: float = 5.0  # after a rejected change, the same change is held back
    max_pending_escalations: int = 4  # live: confirmations waiting per stream; beyond, unconfirmed
    context_refresh_s: float = 10.0  # working context changes at most this often
    max_gap_beats: int = 25  # beats skipped at once (live drops) still checked for due asks
    strip_frames: int = 3  # `strip` context without window_s: earlier frames sent with the current one
    strip_span_ms: int = 2000
    window_frames: int = 6  # window asks: frames in the strip (evenly spaced, current one included)
    stats_every_s: float = 1.0  # run stats go to the writer this often
    writer: WriterConfig = field(default_factory=WriterConfig)
    localization: LocalizationConfig = field(default_factory=LocalizationConfig)


def _never_problems(specs: Sequence[AskSpec]) -> list[str]:
    return []


@dataclass(slots=True)
class HighDetail:
    """The optional high-detail fast server, as the runtimes of high-detail streams use it."""

    backend: DecisionBackend
    present: Callable[[], bool] = lambda: True  # False: no provider saved or configured now
    usable: Callable[[], bool] = lambda: True  # False: known down (the health monitor)
    capacity: Callable[[], float | None] = lambda: None  # its measured answers per second
    slots: Callable[[], int] = lambda: 1


@dataclass(slots=True)
class RuntimeDeps:
    scheduler: InferenceScheduler
    backend: DecisionBackend
    bus: EventBus
    frame_store: FrameStore
    executors: Executors
    clock: Clock
    store: Store | None = None  # None: nothing is persisted (live preview)
    confirmer: Confirmer | None = None  # None: no deep model, events stay unconfirmed
    metrics: Metrics | None = None
    fast_ready: Callable[[], bool] = lambda: True
    # Reasons the stream runs degraded given its asks (optional endpoints missing).
    optional_problems: Callable[[Sequence[AskSpec]], list[str]] = _never_problems
    # The same problems as notes with codes; None: made from `optional_problems`' lines.
    optional_notes: Callable[[Sequence[AskSpec]], Sequence[HealthNote]] | None = None
    capacity: Callable[[], float | None] = lambda: None
    prepare: Prepare = default_prepare
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    rng: random.Random = field(default_factory=random.Random)
    # Boxes, tracks and counts for asks with a target (services/localization.py); None: off.
    perception: Callable[[], LocalizationClient | None] | None = None
    # None: this install has no high-detail server; streams set to high use the standard one.
    high_detail: HighDetail | None = None
    # (stream id) -> (alerts and changes held in memory for the database, lost beyond the cap)
    alerts_held: Callable[[str], tuple[int, int]] = lambda stream_id: (0, 0)
    # (stream id, run id) -> the memory note writer's counters (`notes_*`), shown in the run's stats
    note_stats: Callable[[str, str], Mapping[str, int]] = lambda stream_id, run_id: {}


@dataclass(frozen=True, slots=True)
class AskPriming:
    """Where an ask that (re)joins a running stream starts (StreamManager loads it)."""

    state: str | None = None  # its last stored or standing state in this run
    open_event: Event | None = None  # its last event, if it has no end yet


@dataclass(frozen=True, slots=True)
class ResumeState:
    """Where a crashed or stopped run continues (StreamManager.resume loads it)."""

    run: Run
    last: Mapping[str, Decision]  # latest stored decision per ask
    open_events: Mapping[str, Event]  # per ask: its last event, if it has no end yet

    def head_ms(self) -> int:
        """How far the run got: its latest stored decision of any ask, or its stats."""
        latest = max((d.t_media_ms for d in self.last.values()), default=0)
        stats_head = self.run.stats.get("last_t_media_ms", 0)
        return max(latest, stats_head if isinstance(stats_head, int) else 0, 0)

    def start_ms(self, ask_ids: Collection[str]) -> int:
        """Replay from the oldest last stored decision of the asks being resumed (rows
        that exist are skipped by the writer; aggregation skips beats an ask already
        stored). An ask without a stored decision starts at the run's head, and asks not
        being resumed (disabled, deleted) do not pull the start back."""
        head = self.head_ms()
        return min((self.last[a].t_media_ms if a in self.last else head for a in ask_ids), default=head)


class StageFailed(OpenSpan03Error):
    """A pipeline stage kept crashing; the run failed."""

    status = 500
    code = "stream.failed"
    title = "The stream failed"
    expose = True


class SourceStalled(SourceError):
    """The source stopped delivering frames (the stall watchdog fired)."""

    status = 504
    code = "stream.source_stalled"
    title = "Video source stalled"


@dataclass(frozen=True, slots=True)
class _Prepared:
    frame: Frame
    gray: GrayImage
    key: str


@dataclass(slots=True)
class _Escalation:
    """A deep-model check running in the background (live mode)."""

    ask_id: str
    reason: str  # "transition" or "low_confidence"
    state: str
    item: _Prepared
    task: asyncio.Task[bool | None]
    event: Event | None = None  # transition: the provisional event
    before: Any = None  # transition: the aggregator before the change (for a rollback)


class _End:
    """End of the media: passed down the queues once."""


_END: Final = _End()


def _fits(spec: AskSpec, state: str | None) -> bool:
    """A stored state can prime an ask with this spec (choice states must be options)."""
    if state is None:
        return False
    if isinstance(spec.aggregate, MajorityAggregate):
        return state in {o.key for o in spec.options}
    return True


def _beat_event(event: Event, *, pending: bool) -> BeatEvent:
    return BeatEvent(
        id=event.id,
        ask_id=event.ask_id,
        kind=event.kind,
        to=event.to_state,
        t_ms=event.start_ms,
        pending=pending,
        confirmed=None if pending else event.confirmed,
    )


def _count_option(spec: AskSpec, n: int) -> str:
    """The count ask's option key for `n` instances: its own key when there is one, else
    the highest count option at or below `n` (a "4 or more" option takes 7)."""
    numeric = sorted((c, o.key) for o in spec.options if (c := parse_count(o.key)) is not None)
    if not numeric:
        return count_key(n)
    below = [key for c, key in numeric if c <= n]
    return below[-1] if below else numeric[0][1]


class _AskState(AskTracker):
    """The tracker plus what the runtime keeps per ask: events, holds, resume, escalation."""

    def __init__(self, ask: RuntimeAsk) -> None:
        super().__init__(ask.id, ask.spec)
        self.low_streak = 0
        self.open_event: Event | None = None
        self.hold_until_ms = -1  # after a rejection: the same change is held back until then
        self.held_state: str | None = None
        self.skip_until_ms = -1  # resume: beats up to here are already stored
        self.since_ms: int | None = None  # joined a running stream at this media time

    def window_ms(self) -> int | None:
        """The strip a window ask looks at (None: not a window ask)."""
        if self.spec.window_s is None or self.spec.context != "strip":
            return None
        return int(self.spec.window_s * 1000)


class StreamRuntime:
    def __init__(  # noqa: PLR0915 - one assignment per piece of runtime state
        self,
        *,
        stream_id: str,
        run: Run,
        asks: Sequence[RuntimeAsk],
        source_factory: SourceFactory,
        deps: RuntimeDeps,
        config: RuntimeConfig | None = None,
        slot: int | None = None,
        resume: ResumeState | None = None,
        history: Mapping[str, str] | None = None,
        source_kind: str | None = None,
        detail: str = "standard",
        frame_side: FrameSide | None = None,
    ) -> None:
        if not asks:
            raise ValueError("a stream runtime needs at least one ask")
        self._detail = detail
        self._frame_side = frame_side  # what the source was built with (fixed for the run)
        self._frame_seen: tuple[int, int] | None = None  # width, height of the newest source frame
        self._hd_trouble: _Trouble | None = None  # why a high-detail stream uses the standard server
        self._hd_retry_at: float | None = None  # clock.monotonic() before which the standard one is used
        self._hd_failures = 0
        self.stream_id = stream_id
        self.source_kind = source_kind
        self.config = config or RuntimeConfig()
        self.live = run.mode is RunMode.LIVE
        self._deps = deps
        self._source_factory = source_factory
        self._slot = slot
        self._asks: dict[str, _AskState] = {a.id: _AskState(a) for a in asks}
        self._schedule = AskSchedule()
        self._schedule_started = False
        self._gate = ChangeGate()
        self.stats = RunStats()
        self._run = run
        self._next_media_ms = 0
        # Dropped beats are counted per process: the queues start at 0 and the scheduler's count
        # may belong to an earlier runtime of this stream. The run's stored total is the base,
        # this runtime's own drops are added to it, and the metric gets only this runtime's.
        self._drops_base = 0
        self._sched_drops_at_start = deps.scheduler.dropped.get(stream_id, 0)
        self._queue_drops_counted = 0
        if resume is not None:
            self._resume_from(resume)
        if history:
            self._prime_from_history(history, resume)
        size = 1 if self.live else self.config.batch_queue
        self._frames_q: LatestWinsQueue[Frame | _End] = LatestWinsQueue(live=self.live, maxsize=size)
        self._ready_q: LatestWinsQueue[_Prepared | _End] = LatestWinsQueue(live=self.live, maxsize=size)
        self._writer = (
            PersistenceWriter(
                deps.store,
                self._run,
                live=self.live,
                config=self.config.writer,
                on_health=self._on_db_health,
                metrics=deps.metrics,
                sleep=deps.sleep,
                rng=deps.rng,
            )
            if deps.store is not None
            else None
        )
        self._beat_meter = RateMeter(deps.clock)
        self._answer_meter = RateMeter(deps.clock)
        self._frame_meter = RateMeter(deps.clock)  # frames the source delivered
        self._carry_meter = RateMeter(deps.clock)  # readings carried on unchanged frames
        # Due asks the model made wait or lose: a beat failed or was superseded in the scheduler, or
        # frames were replaced while a request was out and an ask was due on one of them. A frame
        # replaced with nothing due on it is not a loss (the schedule catches up on the next one).
        self._miss_meter = RateMeter(deps.clock)
        self._busy_meter = RateMeter(deps.clock)  # milliseconds this stream waited on the model
        self._misses_seen = 0
        self._queue_drops_seen = 0  # queue drops already weighed against the schedule
        self._late_due = 0  # asks due on beats whose frame was skipped, found by the last `_due`
        self._state = Lifecycle.IDLE
        self._reason: str | None = None
        self._paused: str | None = None
        self._db_down: str | None = None
        self._stage_trouble: dict[str, _Trouble] = {}
        # Batch runs look one frame ahead so the last frame is known before it is processed: an ask
        # change after that point cannot be applied any more (swap_blocker says so; the manager
        # restarts the run with the new asks instead of losing the change).
        self._held: _Prepared | _End | None = None
        self._final = False
        self._stage_started: dict[str, float] = {}  # monotonic time each stage's current attempt began
        self._fast_misses = 0  # live beats in a row that missed the fast model's deadline
        self._fast_refusals = 0  # beats in a row the fast model's server refused (HTTP 4xx)
        self._deep_trouble: _Trouble | None = None  # confirmations not answered in time
        self._deep_trouble_at = 0.0
        self._cause: Cause = NO_CAUSE
        self._processed_any = False
        self._task: asyncio.Task[None] | None = None
        self._abort = False
        self._stop_reason = "stopped"
        self._last_beat: int | None = None
        self._prev_eval_jpeg: bytes | None = None
        self._recent: deque[tuple[int, bytes]] = deque()
        self._latest: tuple[int, bytes, datetime] | None = None  # the newest beat's frame (GET /frame)
        windows = [w for a in self._asks.values() if (w := a.window_ms()) is not None]
        self._window_span_ms = max(windows, default=0)
        # Window strips keep a sparse history: a few frames per strip slot are enough.
        self._window_step_ms = min(windows, default=0) // max(1, 2 * self.config.window_frames)
        self._window_history: deque[tuple[int, bytes]] = deque()
        self._first_t: int | None = None
        self._context: tuple[str, ...] = ()
        self._pending_context: tuple[str, ...] | None = None
        self._context_at: float | None = None
        self._stats_at: float | None = None
        self._source: FrameSource | None = None
        self._source_starts = 0
        self._pending_asks: tuple[list[RuntimeAsk], dict[str, AskPriming]] | None = None
        self._escalations: list[_Escalation] = []  # live: oldest first
        self._settled: list[BeatEvent] = []  # verdicts applied, for the next beat's message
        self._confirm_slot = asyncio.Semaphore(1)  # one deep-model check at a time per stream
        self._stopping = False
        self._localizer = (
            Localizer(
                deps.perception,
                run_id=self._run.id,
                executors=deps.executors,
                clock=deps.clock,
                store=deps.store,
                config=self.config.localization,
            )
            if deps.perception is not None and any(a.spec.target for a in self._asks.values())
            else None
        )

    def _resume_from(self, resume: ResumeState) -> None:
        self._run = resume.run
        self.stats = RunStats.from_dict(resume.run.stats)
        self._drops_base = self.stats.dropped_beats
        self._next_media_ms = resume.start_ms(list(self._asks))
        for ask_id, decision in resume.last.items():
            state = self._asks.get(ask_id)
            if state is not None:
                state.skip_until_ms = decision.t_media_ms
                state.prime(decision.state)
        for ask_id, event in resume.open_events.items():
            if ask_id in self._asks:
                self._asks[ask_id].open_event = event

    def _prime_from_history(self, history: Mapping[str, str], resume: ResumeState | None) -> None:
        """Task 4.8: states the stored events imply (services.memory.event_history). A
        latched ask that fired stays ON; other asks take it only without a stored decision
        state (one stored while stale, "unknown", says nothing)."""
        for ask_id, state in history.items():
            ask = self._asks.get(ask_id)
            if ask is None:
                continue
            if (
                (is_latched(ask.spec) and state == BoolState.ON.value)
                or resume is None
                or (stored := resume.last.get(ask_id)) is None
                or stored.state in (None, BoolState.UNKNOWN.value)  # stored while stale
            ):
                ask.prime(state)

    # --- public API ----------------------------------------------------------------------------

    @property
    def run(self) -> Run:
        return self._run

    @property
    def run_id(self) -> str:
        return self._run.id

    @property
    def ask_ids(self) -> list[str]:
        """The asks this runtime evaluates (a swap applies at the next beat)."""
        pending = self._pending_asks
        return [a.id for a in pending[0]] if pending is not None else list(self._asks)

    @property
    def state(self) -> Lifecycle:
        return self._state

    @property
    def reason(self) -> str | None:
        return self._reason

    @property
    def done(self) -> bool:
        return self._task is not None and self._task.done()

    def demand_hz(self) -> float:
        return float(sum(min(5.0, max(0.2, a.spec.cadence_hz)) for a in self._asks.values()))

    @property
    def localizer(self) -> Localizer | None:
        return self._localizer

    def _stats_dict(self) -> dict[str, Any]:
        stats = self.stats.as_dict()
        if self._localizer is not None:
            stats |= self._localizer.stats.as_dict()
        stats |= self._deps.note_stats(self.stream_id, self._run.id)
        return stats

    def _hd(self) -> HighDetail | None:
        """The high-detail server while a provider for it exists (it can be added or removed
        while the app runs), else None."""
        hd = self._deps.high_detail
        return hd if hd is not None and hd.present() else None

    @property
    def detail(self) -> str:
        """The stream's setting: `standard` or `high`."""
        return self._detail

    @property
    def detail_in_effect(self) -> str:
        """`high` only while the beats really go to the high-detail server."""
        high = self._detail == "high" and self._hd() is not None and self._hd_trouble is None
        return "high" if high else "standard"

    def set_detail(self, detail: str) -> None:
        """Change the setting of a running stream: from the next request on, nothing else
        restarts or resets (asks, states, events, the source)."""
        if detail == self._detail:
            return
        self._detail = detail
        self._hd_trouble, self._hd_retry_at, self._hd_failures = None, None, 0
        self._refresh_state()
        self._publish_status()

    def frame_side_report(self) -> tuple[int | None, int | None, tuple[str, ...]]:
        """(configured side, side in effect, note codes) of this run's frames. In effect is the
        configured side or, when the camera's picture is smaller, the picture's own size."""
        fs = self._frame_side
        if fs is None:
            return None, None, ()
        seen = self._frame_seen
        in_effect = side_in_effect(fs.side, seen)
        notes: list[str] = list(fs.notes)
        if in_effect < fs.side:
            notes.append("source_smaller")
        width, height = seen if seen is not None else reference_frame(in_effect)
        tokens = HIGH_DETAIL_IMAGE_TOKENS if self.detail_in_effect == "high" else STANDARD_IMAGE_TOKENS
        if exceeds_model_input(width, height, tokens):
            notes.append("beyond_model_input")
        return fs.side, in_effect, tuple(notes)

    def _publish_status(self) -> None:
        status = self.status()
        self._deps.bus.publish(status_topic(self.stream_id), status)
        self._deps.bus.publish(STATUS_TOPIC, status)

    def _capacity_hz(self) -> float | None:
        """Measured answers per second of the server this stream's beats go to."""
        hd = self._hd()
        if hd is not None and self.detail_in_effect == "high":
            return hd.capacity()
        return self._deps.capacity()

    def latest_frame(self) -> tuple[int, bytes, datetime] | None:
        """(media time, JPEG, wall time) of the newest frame a beat analysed, as the pipeline holds
        it: nothing is decoded or copied. None before the first beat."""
        return self._latest

    def model_busy_share(self) -> float:
        """Share of the recent window this stream's beats were out at the model (0..1)."""
        return min(1.0, self._busy_meter.rate() / 1000.0)

    def limited_by(self) -> LimitedBy:
        """What holds this stream's reading rate down (see `limiting_factor`). A server that refuses
        every beat answers at once: that is neither overload (`model`) nor a slow source, so it says
        `none` and the stream's cause says why."""
        shown = self._stage_trouble.get("fast")
        if shown is not None and shown.code == FAST_REFUSED:
            return "none"
        return limiting_factor(
            LimitInputs(
                live=self.live,
                age_s=self._answer_meter.elapsed(),
                demand_hz=self.demand_hz(),
                max_cadence_hz=max(
                    (min(5.0, max(0.2, a.spec.cadence_hz)) for a in self._asks.values()), default=0.0
                ),
                source_hz=self._frame_meter.rate(),
                answers_hz=self._answer_meter.rate(),
                carried_hz=self._carry_meter.rate(),
                miss_hz=self._miss_meter.rate(),
                busy_share=self.model_busy_share(),
            )
        )

    def status(self) -> StreamStatus:
        side, in_effect, side_notes = self.frame_side_report()
        return StreamStatus(
            stream_id=self.stream_id,
            run_id=self._run.id,
            mode=self._run.mode,
            state=self._state,
            reason=self._reason,
            stats=self._stats_dict(),
            demand_hz=self.demand_hz(),
            effective_hz=self._beat_meter.rate(),
            answers_hz=self._answer_meter.rate(),
            capacity_hz=self._capacity_hz(),
            dropped_rows=self._writer.stats.dropped_rows if self._writer is not None else 0,
            cause=self._cause,
            source_kind=self.source_kind,
            detail=self._detail,
            detail_in_effect=self.detail_in_effect,
            limited_by=self.limited_by(),
            source_hz=self._frame_meter.rate(),
            carried_hz=self._carry_meter.rate(),
            frame_side=side,
            frame_side_in_effect=in_effect,
            frame_side_notes=side_notes,
        )

    def swap_blocker(self, asks: Sequence[RuntimeAsk]) -> str | None:
        """Why `asks` cannot be swapped into this runtime (None: they can)."""
        if self._task is None or self._task.done() or self._state in TERMINAL:
            return "the stream is not running"
        if self._final:
            return "the last frame is being processed"
        if not asks:
            return "no asks"
        if self._localizer is None and self._deps.perception is not None and any(a.spec.target for a in asks):
            return "the first ask with a target needs the localizer"
        return None

    def swap_asks(self, asks: Sequence[RuntimeAsk], primed: Mapping[str, AskPriming] | None = None) -> None:
        """Run `asks` from the next beat on, without stopping the source (an ask edit).

        Unchanged asks keep everything; an edited ask keeps its state (same kind), its
        open event and its rejection hold, and is evaluated again at once; new or
        re-enabled asks start from `primed`; removed asks stop. Check swap_blocker first."""
        reason = self.swap_blocker(asks)
        if reason is not None:
            raise ValueError(f"cannot swap the asks: {reason}")
        self._pending_asks = (list(asks), dict(primed or {}))

    def _apply_pending_asks(self, t_ms: int) -> None:
        if self._pending_asks is None:
            return
        asks, primed = self._pending_asks
        self._pending_asks = None
        beat = beat_of(t_ms)
        new: dict[str, _AskState] = {}
        for ask in asks:
            old = self._asks.get(ask.id)
            if old is not None and old.spec == ask.spec:
                new[ask.id] = old
                continue
            state = _AskState(ask)
            if old is not None:
                if old.spec.kind == ask.spec.kind and _fits(ask.spec, old.core_state()):
                    state.prime(old.core_state())
                state.established = old.established or state.established
                state.open_event = old.open_event
                state.held_state, state.hold_until_ms = old.held_state, old.hold_until_ms
            elif ask.id in primed:
                priming = primed[ask.id]
                if _fits(ask.spec, priming.state):
                    state.prime(priming.state)
                state.open_event = priming.open_event
            state.since_ms = t_ms
            new[ask.id] = state
            if self._schedule_started:
                self._schedule.set(ask.id, ask.spec.cadence_hz, start_beat=beat)
        for gone in set(self._asks) - set(new):
            self._schedule.remove(gone)
        self._asks = new
        windows = [w for a in self._asks.values() if (w := a.window_ms()) is not None]
        self._window_span_ms = max(windows, default=0)
        self._window_step_ms = min(windows, default=0) // max(1, 2 * self.config.window_frames)
        _log.info("stream %s: asks changed at %d ms (%d asks)", self.stream_id, t_ms, len(new))

    def update_context(self, notes: Sequence[str]) -> None:
        """New working context for the system message (applied at most every context_refresh_s)."""
        self._pending_context = tuple(notes)

    async def start(self) -> None:
        if self._task is not None:
            raise RuntimeError("a stream runtime starts once")
        self._set_state(Lifecycle.STARTING, "opening the source")
        self._task = asyncio.create_task(self._main(), name=f"openspan03-stream-{self.stream_id}")

    async def stop(self, reason: str = "stopped") -> StreamStatus:
        """Stop and flush what is buffered; idempotent (a second stop waits for the first)."""
        if not self._stopping:
            self._stopping = True
            self._stop_reason = reason
            if self._task is not None and not self._task.done():
                self._task.cancel()
        return await self.wait()

    async def kill(self) -> None:
        """Stop at once without flushing, as a crash would (tests and chaos only)."""
        self._abort = True
        if self._task is not None and not self._task.done() and not self._stopping:
            self._stopping = True
            self._task.cancel()
        await self.wait()

    async def wait(self) -> StreamStatus:
        """Until the run ends (end of media, stop or failure)."""
        if self._task is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.shield(self._task)
        return self.status()

    # --- lifecycle -----------------------------------------------------------------------------

    def _set_state(self, state: Lifecycle, reason: str | None, cause: Cause | None = None) -> None:
        if self._state in TERMINAL:
            return
        cause = cause if cause is not None else self._plain_cause(state, reason)
        if (state, reason, cause) == (self._state, self._reason, self._cause):
            return
        self._state, self._reason, self._cause = state, reason, cause
        _log.info("stream %s: %s%s", self.stream_id, state.value, f" ({reason})" if reason else "")
        self._publish_status()

    @staticmethod
    def _plain_cause(state: Lifecycle, reason: str | None) -> Cause:
        """The cause of a state whose reason is a fixed phrase of the runtime."""
        if state in TERMINAL:
            return terminal_cause(state is Lifecycle.FAILED, reason)
        if state is Lifecycle.PAUSED:
            return Cause(
                "fast_endpoint_down",
                "The decision model is not answering; answers resume by themselves.",
                trim_raw(reason),
            )
        if state is Lifecycle.STARTING:
            code = "waiting_first_frame" if reason and "first frame" in reason else "opening_source"
            return Cause(code, (reason or "Starting").capitalize() + ".")
        return NO_CAUSE

    def _degraded_cause(self, problems: Sequence[str]) -> Cause:
        """Main cause first (a source or stage trouble, the database), the optional-endpoint
        problems as notes."""
        specs = [a.spec for a in self._asks.values()]
        deps = self._deps
        endpoint_notes = (
            tuple(deps.optional_notes(specs))
            if deps.optional_notes is not None
            else notes_for(deps.optional_problems(specs))
        )
        extra = notes_for([self._localizer.problem]) if self._localizer and self._localizer.problem else ()
        deep = self._deep_trouble
        slow = (HealthNote(deep.code, deep.detail),) if deep is not None else ()
        notes = tuple({n.code: n for n in (*endpoint_notes, *extra, *slow)}.values())
        hd = self._hd_problem()
        troubles = self._stage_trouble
        main = troubles.get("source") or next(iter(troubles.values()), None)
        if main is not None:
            if hd is not None:  # the high-detail fallback is a fact beside the cause
                notes = (*notes, HealthNote(hd.code, hd.detail))
            return Cause(main.code, main.detail, main.raw, notes)
        if self._db_down is not None:
            if hd is not None:
                notes = (*notes, HealthNote(hd.code, hd.detail))
            return Cause(
                "database_down",
                "The database is not accepting writes; the run keeps going and retries. "
                + self._held_sentence(),
                trim_raw(self._db_down),
                notes,
            )
        # The data disk, then the high-detail fallback, then slow deep confirmations: each says what
        # happened. `reduced` stays for what it says: an optional part is missing or down.
        disk = next((n for n in notes if n.code == DISK_FULL), None)
        if disk is not None:
            rest = tuple(n for n in notes if n is not disk)
            return Cause(disk.code, disk.text, disk.raw, rest)
        if hd is not None:
            return Cause(hd.code, hd.detail, hd.raw, notes)
        if deep is not None:
            return Cause(deep.code, deep.detail, deep.raw, tuple(n for n in notes if n.code != deep.code))
        return Cause("reduced", "Running with fewer features than the asks want.", None, notes)

    def _held_sentence(self) -> str:
        held, lost = self._deps.alerts_held(self.stream_id)
        text = (
            f"{held} alert(s) and state change(s) are held in memory and written when it returns; "
            "a restart of the app loses them."
        )
        if lost:
            text += f" {lost} were lost because the hold is full."
        return text

    def _hd_problem(self) -> _Trouble | None:
        """Why this stream's high-detail setting is not in effect (None: it is, or it is off)."""
        if self._detail != "high":
            return None
        if self._hd() is None:
            return _Trouble(
                "high detail not configured: using the standard model",
                "high_detail_not_configured",
                "High detail is not set up on this install; the standard model is used.",
                None,
            )
        return self._hd_trouble

    def _refresh_state(self) -> None:
        if self._state in TERMINAL or self._state is Lifecycle.IDLE:
            return
        if self._paused is not None:
            self._set_state(Lifecycle.PAUSED, self._paused)
            return
        self._expire_deep_trouble()
        problems = [t.text for t in self._stage_trouble.values()]
        if self._db_down is not None:
            problems.append(self._db_down)
        if self._deep_trouble is not None:
            problems.append(self._deep_trouble.text)
        problems += self._deps.optional_problems([a.spec for a in self._asks.values()])
        if (hd := self._hd_problem()) is not None:
            problems.append(hd.text)
        if (
            self._localizer is not None
            and self._localizer.problem
            and self._localizer.problem not in problems
        ):
            problems.append(self._localizer.problem)
        if problems:
            self._set_state(Lifecycle.DEGRADED, "; ".join(problems), self._degraded_cause(problems))
        elif not self._processed_any:
            self._set_state(Lifecycle.STARTING, "waiting for the first frame")
        else:
            self._set_state(Lifecycle.RUNNING, None)

    def _on_db_health(self, reason: str | None) -> None:
        self._db_down = reason
        self._refresh_state()

    async def _main(self) -> None:
        if self._writer is not None:
            self._writer.start()
        if self._localizer is not None:
            self._localizer.start()
        final = (Lifecycle.STOPPED, self._stop_reason)
        try:
            try:
                async with asyncio.TaskGroup() as group:
                    for name, body in (
                        ("source", self._source_stage),
                        ("prepare", self._prepare_stage),
                        ("beat", self._beat_stage),
                    ):
                        group.create_task(
                            self._supervise(name, body), name=f"openspan03-{name}-{self.stream_id}"
                        )
                final = (Lifecycle.STOPPED, "end of media")
            except* StageFailed as group_error:
                failure = str(group_error.exceptions[0])
                final = (Lifecycle.FAILED, failure)
        except asyncio.CancelledError:
            final = (Lifecycle.STOPPED, self._stop_reason)
        finally:
            try:
                await self._finish(cancelled=final[1] == self._stop_reason and self._stopping)
            finally:
                self._set_state(*final)

    async def _finish(self, *, cancelled: bool) -> None:
        await self._end_escalations(cancel=cancelled or self._abort)
        if self._localizer is not None:
            await self._localizer.close()
        if self._writer is None:
            return
        if self._abort:
            await self._writer.abort()
            return
        interrupted = self._stopping and self._stop_reason == APP_SHUTDOWN and self._run.mode is RunMode.LIVE
        await self._writer.set_run(self._run_snapshot(ended=not interrupted))
        await self._writer.close()

    def _run_snapshot(self, *, ended: bool = False) -> Run:
        update: dict[str, Any] = {"stats": self._stats_dict()}
        if ended:
            update["ended_at"] = self._deps.clock.now()
        self._run = self._run.model_copy(update=update)
        return self._run

    async def _supervise(self, name: str, body: Callable[[], Awaitable[None]]) -> None:
        attempts = 0
        clock = self._deps.clock
        while True:
            started = clock.monotonic()
            self._stage_started[name] = started
            try:
                await body()
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if clock.monotonic() - started >= self.config.healthy_after_s:
                    attempts = 0
                attempts += 1
                self.stats.restarts += 1
                what = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
                if attempts > self.config.max_restarts:
                    _log.error("stream %s: %s stage failed: %s", self.stream_id, name, what)
                    raise StageFailed(
                        f"{name} failed after {self.config.max_restarts} restarts: {what}"
                    ) from exc
                delay = min(self.config.backoff_max_s, self.config.backoff_base_s * 2 ** (attempts - 1))
                delay *= 0.5 + self._deps.rng.random() / 2
                _log.warning(
                    "stream %s: %s stage crashed (%s); restart %d in %.1f s",
                    self.stream_id,
                    name,
                    what,
                    attempts,
                    delay,
                )
                code = exc.reason if isinstance(exc, SourceError) else f"{name}_restarting"
                self._stage_trouble[name] = _Trouble(
                    redact(f"{name} restarting ({attempts}/{self.config.max_restarts}): {what}"),
                    code,
                    source_detail(code)
                    if isinstance(exc, SourceError)
                    else f"The {name} stage crashed and is restarting.",
                    trim_raw(what),
                )
                self._refresh_state()
                await self._deps.sleep(delay)

    # --- stage 1: source -------------------------------------------------------------------

    async def _source_stage(self) -> None:
        resume_ms = self._next_media_ms
        if self._source_starts:
            self.stats.reconnects += 1
        self._source_starts += 1
        source = self._source_factory(resume_ms)
        self._source = source
        stall_s = self._watch_source(source)
        frames = source.frames().__aiter__()
        try:
            while True:
                try:
                    async with asyncio.timeout(stall_s):
                        frame = await anext(frames)
                except StopAsyncIteration:
                    if self.config.restart_on_end:
                        raise SourceError("the source ended", reason="ended") from None
                    break
                except TimeoutError:
                    raise SourceStalled(f"no frame for {self.config.stall_s:g} s", reason="stalled") from None
                if frame.t_media_ms < resume_ms:
                    continue
                self._next_media_ms = frame.t_media_ms + BEAT_MS
                self.stats.frames += 1
                self._frame_seen = (frame.width, frame.height)
                self._frame_meter.record()
                if self._stage_trouble.pop("source", None) is not None:
                    self._refresh_state()
                await self._frames_q.put(frame)
                self._count_drops()
        except Exception:
            if self._deps.metrics is not None:
                self._deps.metrics.source_reconnects.labels(stream=self.stream_id).inc()
            raise
        finally:
            closer = getattr(frames, "aclose", None)
            if closer is not None:
                with contextlib.suppress(Exception):
                    await closer()
            with contextlib.suppress(Exception):
                await source.close()
            self._source = None
        await self._put_end(self._frames_q)

    def _watch_source(self, source: FrameSource) -> float | None:
        """Self-supervised sources (cameras, push; Phase 5) reconnect and watch for stalls
        themselves: their trouble shows as `degraded` and the runtime's watchdog stays out."""
        if not isinstance(source, SupervisedSource):
            return self.config.stall_s

        def on_status(status: SourceStatus) -> None:
            if status.state in ("degraded", "failed"):
                detail = f": {status.detail}" if status.detail else ""
                self._stage_trouble["source"] = _Trouble(
                    redact(f"source {status.reason}{detail}")[:300],
                    status.reason or "unreachable",
                    source_detail(status.reason),
                    trim_raw(status.detail),
                )
            elif status.state == "running":
                self._stage_trouble.pop("source", None)
            self._refresh_state()

        source.set_status_listener(on_status)
        return None if getattr(source, "supervises_stalls", False) else self.config.stall_s

    async def _put_end(self, queue: LatestWinsQueue[Any]) -> None:
        # A live queue drops what waits: let the last frame through before the end mark.
        while queue.live and len(queue):
            await asyncio.sleep(0.005)
        await queue.put(_END)

    def _count_drops(self) -> None:
        queues = self._frames_q.dropped + self._ready_q.dropped
        sched = max(0, self._deps.scheduler.dropped.get(self.stream_id, 0) - self._sched_drops_at_start)
        # The scheduler counts its own drops in the metric; the runtime adds the queues'. A counter
        # only goes up, so the amount is never negative.
        if queues > self._queue_drops_counted:
            if self._deps.metrics is not None:
                self._deps.metrics.dropped_beats.labels(stream=self.stream_id).inc(
                    queues - self._queue_drops_counted
                )
            self._queue_drops_counted = queues
        self.stats.dropped_beats = self._drops_base + queues + sched
        if sched > self._misses_seen:  # a queued request replaced by a newer beat: a real loss
            self._miss_meter.record(sched - self._misses_seen)
            self._misses_seen = sched

    # --- stage 2: prepare --------------------------------------------------------------------

    async def _prepare_stage(self) -> None:
        executors = self._deps.executors
        while True:
            item = await self._frames_q.get()
            if isinstance(item, _End):
                await self._put_end(self._ready_q)
                return
            try:
                gray = await executors.run_image(self._deps.prepare, item.jpeg)
            except ValueError:
                self.stats.failed_beats += 1  # not a decodable JPEG
                continue
            key = await self._deps.frame_store.put(self._run.id, item.t_media_ms, item.jpeg)
            await self._ready_q.put(_Prepared(item, gray, key))
            self._count_drops()
            self._stage_progress("prepare")

    # --- stage 3: beat -----------------------------------------------------------------------

    async def _beat_stage(self) -> None:
        while True:
            item = self._held if self._held is not None else await self._next_ready()
            self._held = None
            if isinstance(item, _End):
                return
            if not self.live:
                self._held = await self._ready_q.get()
                self._final = isinstance(self._held, _End)
            await self._beat(item)
            self._stage_progress("beat")

    async def _next_ready(self) -> _Prepared | _End:
        """The next frame; a verdict of the deep model that comes first is applied at once."""
        if not self._escalations:
            return await self._ready_q.get()
        getter = asyncio.create_task(self._ready_q.get())
        try:
            while self._escalations and not getter.done():
                await asyncio.wait({getter, self._escalations[0].task}, return_when=asyncio.FIRST_COMPLETED)
                if not getter.done():
                    await self._settle_escalations(self.stats.last_t_media_ms)
            return await getter
        finally:
            getter.cancel()

    def _stage_progress(self, name: str) -> None:
        """A stage handled work again: its restart note goes once the restarted stage has run
        for `restart_note_clear_s` (a stage that crashes again at once keeps it)."""
        trouble = self._stage_trouble.get(name)
        if trouble is None or not trouble.code.endswith("_restarting"):
            return
        started = self._stage_started.get(name)
        if started is None or self._deps.clock.monotonic() - started < self.config.restart_note_clear_s:
            return
        del self._stage_trouble[name]
        self._refresh_state()

    def _weigh_queue_drops(self) -> None:
        """Frames replaced since the last beat count as lost beats only when an ask was due on one
        of them (the model had not finished the beat before; the ask now answers late)."""
        dropped = self._frames_q.dropped + self._ready_q.dropped
        new, self._queue_drops_seen = dropped - self._queue_drops_seen, dropped
        if new > 0 and self._late_due > 0:
            self._miss_meter.record(self._late_due)

    def _due(self, beat: int) -> list[str]:
        if not self._schedule_started:
            for ask in self._asks.values():
                self._schedule.set(ask.id, ask.spec.cadence_hz, start_beat=beat)
            self._schedule_started = True
        prev = self._last_beat
        first = beat if prev is None or beat - prev > self.config.max_gap_beats else prev + 1
        due: dict[str, None] = {}
        late = 0  # asks that fell due on a beat whose frame never reached this stage
        for b in range(first, beat + 1):
            for ask_id in self._schedule.due(b):
                due[ask_id] = None
                late += b < beat
        self._late_due = late
        if prev is not None and beat - prev > self.config.max_gap_beats:
            due = dict.fromkeys(self._asks)  # a long gap: everything is due now
            self._late_due = len(due)
        return [a for a in due if self._asks[a].skip_until_ms < beat * BEAT_MS]

    async def _beat(self, item: _Prepared) -> None:
        frame = item.frame
        t_ms = frame.t_media_ms
        beat = beat_of(t_ms)
        started = self._deps.clock.monotonic()
        self._apply_pending_asks(t_ms)
        await self._settle_escalations(t_ms)
        self._remember(frame)
        due = [a for a in self._due(beat) if not self._waiting(self._asks[a], t_ms)]
        self._last_beat = beat
        self._weigh_queue_drops()
        change: ChangeResult = await self._deps.executors.run_image(self._gate.compare, item.gray)
        self._publish_scene(frame, change)
        plan = plan_beat(
            beat=beat,
            due=due,
            changed=change.changed,
            last_eval_ms={  # an unsettled ask has no carry-able answer: it is asked again
                a.id: a.last_eval_ms
                for a in self._asks.values()
                if a.last_eval_ms is not None and not a.unsettled()
            },
            now_ms=t_ms,
            max_carry_s=self.config.max_carry_s,
        )
        answers: dict[str, Reading | None] = {}
        latency: dict[str, float] = {}
        if plan.evaluate:
            evaluated = await self._evaluate(item, plan.evaluate, beat)
            if evaluated is None:
                self.stats.failed_beats += 1
                self._miss_meter.record()
                self._count_drops()
                return
            answers.update(evaluated)
            elapsed_ms = (self._deps.clock.monotonic() - started) * 1000.0
            latency = dict.fromkeys(evaluated, elapsed_ms)
            await self._deps.executors.run_image(self._gate.mark_evaluated, item.gray)
            self._prev_eval_jpeg = frame.jpeg
            self.stats.evaluated_beats += 1
            self._beat_meter.record()
        self.stats.beats += 1
        self.stats.last_t_media_ms = t_ms
        self._processed_any = True
        if self._paused is not None:
            self._paused = None
        if self._localizer is not None:
            self._localizer.note_beat(t_ms)  # the allowed age of a result follows the beat gap
        decisions, beat_events = await self._aggregate(item, plan.evaluate, plan.carry, answers, latency)
        beat_events = [*self._settled, *beat_events]
        self._settled = []
        self._localize(item, change.changed)
        self._publish_beat(t_ms, beat_events)
        if self._writer is not None:
            await self._writer.add_decisions(decisions)
            await self._maybe_write_stats()
        self._count_drops()
        if self._deps.metrics is not None:
            self._deps.metrics.stage_latency.labels(stage="beat").observe(
                self._deps.clock.monotonic() - started
            )
            self._deps.metrics.effective_hz.labels(stream=self.stream_id).set(self._beat_meter.rate())
        self._refresh_state()

    async def _aggregate(
        self,
        item: _Prepared,
        evaluate: Sequence[str],
        carry: Sequence[str],
        answers: Mapping[str, Reading | None],
        latency: Mapping[str, float],
    ) -> tuple[list[Decision], list[BeatEvent]]:
        """Answers -> aggregators -> events and escalation; the beat's decision rows."""
        frame = item.frame
        t_ms = frame.t_media_ms
        decisions: list[Decision] = []
        beat_events: list[BeatEvent] = []
        for ask in self._asks.values():
            ask.tick(t_ms)  # time passes for every ask, evaluated or not
        for ask_id in (*evaluate, *carry):
            ask = self._asks[ask_id]
            carried = ask_id in carry
            answer = ask.last if carried else answers.get(ask_id)
            if carried:
                self.stats.carried += 1
                self._carry_meter.record()
            else:
                ask.last = answer
                ask.last_eval_ms = t_ms
            # Carried beats do not feed the aggregator: enter/exit streaks count fresh
            # readings only (a carried answer repeats one reading; see _AskState.unsettled).
            detector = self._detector_count(ask, t_ms)
            if detector is not None and readout_overrides_detector(ask.spec, answer, detector):
                detector = None  # a crowd: the readout says "more than ten", the count is lower
            before = copy.deepcopy(ask.agg)
            if detector is not None or not carried:
                change_ = ask.feed(t_ms, detector or answer)
            else:
                ask.carry(t_ms)
                change_ = None
            if change_ is not None:
                shown = await self._on_change(ask, change_, item, before)
                if shown is not None:
                    event, pending = shown
                    beat_events.append(_beat_event(event, pending=pending))
            if not carried:
                await self._check_low_confidence(ask, answer, item)
            decisions.append(
                Decision(
                    run_id=self._run.id,
                    ask_id=ask_id,
                    t_media_ms=t_ms,
                    wall_time=frame.wall_time,
                    answer=answer.answer if answer else None,
                    confidence=answer.confidence if answer else 0.0,
                    probs=answer.probs if answer else {},
                    state=ask.state(),
                    latency_ms=latency.get(ask_id, 0.0),
                    carried=carried,
                    covered_mass=answer.covered_mass if answer and not carried else None,
                    readout_route=answer.route if answer and not carried else None,
                    state_source=(None if ask.spec.kind != "count" else "detector" if detector else "vlm"),
                )
            )
        return decisions, beat_events

    # --- localization (services/localization.py) -------------------------------------------

    def _wants_loc(self, ask: _AskState, t_ms: int) -> bool:
        """Asks with a target and a positive state; count asks always (0 is an answer)."""
        if not ask.spec.target or self._waiting(ask, t_ms):
            return False
        if ask.spec.kind == "count":
            return True
        state = ask.state()
        if isinstance(ask.agg, BoolAggregator):
            return state == BoolState.ON.value
        return state is not None and state != ABSTAIN_KEY

    def _localize(self, item: _Prepared, changed: bool) -> None:
        if self._localizer is None:
            return
        t_ms = item.frame.t_media_ms
        targets = []
        for ask in self._asks.values():
            if not self._wants_loc(ask, t_ms):
                continue
            opts = ask.spec.localize
            assert ask.spec.target is not None  # noqa: S101 - _wants_loc checks
            targets.append(
                LocTarget(
                    ask_id=ask.id,
                    target=ask.spec.target,
                    detect_hz=opts.detect_hz if opts else None,
                    heatmap=opts.heatmap if opts else True,
                    small=opts.small if opts else False,
                    count=ask.spec.kind == "count",
                )
            )
        if targets:
            self._localizer.submit(
                LocJob(t_ms=t_ms, jpeg=item.frame.jpeg, changed=changed, targets=tuple(targets))
            )

    def _detector_count(self, ask: _AskState, t_ms: int) -> Reading | None:
        """A count ask's fresh detector count as the aggregator's input (None: use the VLM)."""
        if self._localizer is None or ask.spec.kind != "count" or not ask.spec.target:
            return None
        source = ask.spec.localize.count_source if ask.spec.localize else None
        n = self._localizer.count_for(ask.id, t_ms, source, target=ask.spec.target)
        if n is None:
            return None
        key = _count_option(ask.spec, n)
        return Reading(answer=key, confidence=1.0, probs={key: 1.0})

    def _remember(self, frame: Frame) -> None:
        t = frame.t_media_ms
        if self._first_t is None:
            self._first_t = t
        self._recent.append((t, frame.jpeg))
        self._latest = (t, frame.jpeg, frame.wall_time)
        while self._recent and self._recent[0][0] < t - self.config.strip_span_ms:
            self._recent.popleft()
        if self._window_span_ms:
            history = self._window_history
            if not history or t - history[-1][0] >= self._window_step_ms:
                history.append((t, frame.jpeg))
            while history and history[0][0] < t - self._window_span_ms:
                history.popleft()

    def _waiting(self, ask: _AskState, t_ms: int) -> bool:
        """A window ask waits until the stream has run for its whole window."""
        window = ask.window_ms()
        if window is None:
            return False
        if self._first_t is None:
            return True
        since = self._first_t if ask.since_ms is None else max(self._first_t, ask.since_ms)
        return t_ms - since < window

    def _publish_scene(self, frame: Frame, change: ChangeResult) -> None:
        cfg = self._gate.config
        distance, changed = scene_view(change, cfg)
        sample = SceneSample(frame.t_media_ms, frame.wall_time, distance, changed)
        self._deps.bus.publish(scene_topic(self._run.id), sample)

    def _publish_beat(self, t_ms: int, events: list[BeatEvent]) -> None:
        asks = [
            AskBeat(
                ask_id=a.id,
                answer=a.last.answer if a.last else None,
                confidence=a.last.confidence if a.last else 0.0,
                state=WAITING if self._waiting(a, t_ms) else a.state(),
                carried=a.last_eval_ms != t_ms,
                probs=a.last.probs if a.last else {},
            )
            for a in self._asks.values()
        ]
        loc = []
        if self._localizer is not None:
            for a in self._asks.values():
                found = (
                    self._localizer.beat_loc(a.id, t_ms, a.spec.target) if self._wants_loc(a, t_ms) else None
                )
                if found is not None:
                    loc.append(found)
        message = Beat(t_ms=t_ms, effective_hz=self._beat_meter.rate(), asks=asks, loc=loc, events=events)
        self._deps.bus.publish(beat_topic(self._run.id), message)

    async def _maybe_write_stats(self) -> None:
        now = self._deps.clock.monotonic()
        if self._writer is not None and (
            self._stats_at is None or now - self._stats_at >= self.config.stats_every_s
        ):
            self._stats_at = now
            await self._writer.set_run(self._run_snapshot())

    # --- decisions -----------------------------------------------------------------------------

    def _context_now(self) -> tuple[str, ...]:
        pending = self._pending_context
        if pending is not None and pending != self._context:
            now = self._deps.clock.monotonic()
            if self._context_at is None or now - self._context_at >= self.config.context_refresh_s:
                self._context, self._context_at = pending, now
                self._pending_context = None
        return self._context

    def _images_for(self, policy: str, jpeg: bytes, t_ms: int, window_ms: int | None = None) -> list[bytes]:
        if window_ms is not None:  # oldest first, evenly spaced over the window, then the current frame
            in_window = [j for t, j in self._window_history if t_ms - window_ms <= t < t_ms]
            slots = self.config.window_frames - 1
            if len(in_window) > slots:
                spacing = len(in_window) / slots
                in_window = [in_window[int(i * spacing)] for i in range(slots)]
            return [*in_window, jpeg]
        if policy == "pair" and self._prev_eval_jpeg is not None and self._prev_eval_jpeg is not jpeg:
            return [self._prev_eval_jpeg, jpeg]
        if policy == "strip":
            earlier = [j for t, j in self._recent if t < t_ms]
            if earlier:
                step = max(1, len(earlier) // self.config.strip_frames)
                picked = earlier[::-1][::step][: self.config.strip_frames][::-1]
                return [*picked, jpeg]
        return [jpeg]

    async def _evaluate(
        self, item: _Prepared, ask_ids: Sequence[str], beat: int
    ) -> dict[str, Reading | None] | None:
        """Ask the model; None when the beat is lost (live: skipped; batch: after retries)."""
        groups: dict[tuple[str, int | None], list[str]] = {}
        for ask_id in ask_ids:
            ask = self._asks[ask_id]
            groups.setdefault((ask.spec.context, ask.window_ms()), []).append(ask_id)
        out: dict[str, Reading | None] = {}
        context = self._context_now()
        # The single-frame group first: its first ask pays for the image, the rest reuse it.
        for (policy, window_ms), ids in sorted(groups.items(), key=lambda kv: kv[0][0] != "frame"):
            request = DecisionRequest(
                images=self._images_for(policy, item.frame.jpeg, item.frame.t_media_ms, window_ms),
                asks=[self._asks[i].spec for i in ids],
                context=context,
                slot=self._slot,
            )
            result = await self._decide(request, beat, len(ids))
            if result is None:
                return None
            self._count_prompt_tokens(result)
            for i, ask_id in enumerate(ids):
                out[ask_id] = self._answer(self._asks[ask_id].spec, result, i)
        return out

    def _count_prompt_tokens(self, result: DecisionResult) -> None:
        tokens = [n for n in result.prompt_tokens if n >= 0]
        if not tokens:
            return
        self.stats.requests += 1
        self.stats.prompt_tokens_first += tokens[0]
        self.stats.prompt_tokens_later += sum(tokens[1:])
        self.stats.later_asks += len(tokens) - 1

    def _answer(self, spec: AskSpec, result: DecisionResult, i: int) -> Reading:
        readout = result.readouts[i]
        probs = spec.keyed_probs(readout)
        unreadable = result.abstained[i] if i < len(result.abstained) else False
        abstained = unreadable or readout.confidence < spec.abstain_below
        self.stats.answers += 1
        self._answer_meter.record()
        key: str | None = spec.key_for(readout.top)
        route = result.routes[i] if i < len(result.routes) else None
        if abstained or key == ABSTAIN_KEY:  # "cannot tell" is an abstention too
            self.stats.abstained += 1
            key = None
        return Reading(
            answer=key,
            confidence=readout.confidence,
            probs=probs,
            covered_mass=min(1.0, max(0.0, readout.covered_mass)),
            route=route,
            readable=not unreadable,
        )

    def _use_high_detail(self) -> bool:
        """Whether this request goes to the high-detail server: the stream asks for it, the
        install has one, it is not known to be down, and its retry time has come."""
        hd = self._hd()
        if self._detail != "high" or hd is None:
            return False
        if not hd.usable():  # the health monitor probes it and tells when it is back
            self._hd_set_trouble("the high-detail endpoint is down", backoff=False)
            return False
        retry_at = self._hd_retry_at
        return retry_at is None or self._deps.clock.monotonic() >= retry_at

    def _hd_set_trouble(self, raw: str, *, backoff: bool) -> None:
        if backoff:
            self._hd_failures += 1
            delay = backoff_s(
                self.config.high_detail_backoff_s,
                self.config.high_detail_backoff_max_s,
                self._hd_failures - 1,
            )
            self._hd_retry_at = self._deps.clock.monotonic() + delay
        text = "high detail unavailable: using the standard model for now"
        trouble = _Trouble(
            text,
            "high_detail_unavailable",
            "The high-detail server is not answering; the standard model is used meanwhile.",
            trim_raw(raw),
        )
        if trouble != self._hd_trouble:
            self._hd_trouble = trouble
            self._refresh_state()  # publishes the status: degraded with the note

    def _hd_clear_trouble(self) -> None:
        self._hd_failures, self._hd_retry_at = 0, None
        if self._hd_trouble is not None:
            self._hd_trouble = None
            self._refresh_state()

    async def _decide_high(
        self, request: DecisionRequest, beat: int, n: int
    ) -> tuple[bool, DecisionResult | None]:
        """One request on the high-detail server: (answered or beat lost, result). A server
        that does not answer is not an error of the stream: (False, None) sends the request to
        the standard server, and the high-detail one is tried again after a backoff."""
        hd = self._hd()
        if hd is None:  # only reached with a configured server
            return False, None
        try:
            result: DecisionResult = await self._deps.scheduler.submit(
                lambda: hd.backend.decide(request),
                stream=self.stream_id,
                endpoint=HIGH_DETAIL,
                live=self.live,
                beat=beat,
                deadline_s=self.config.live_deadline_s if self.live else None,
                run_limit_s=self._live_run_limit(),
                answers=n,
            )
        except BeatSuperseded:
            return True, None
        except (InferenceUnavailable, InferenceTimeout, InferenceProtocolError) as exc:
            _log.warning("stream %s: beat %d: high detail: %s", self.stream_id, beat, exc)
            self._hd_set_trouble(str(exc), backoff=True)
            return False, None
        self.stats.high_detail_requests += 1
        self._hd_clear_trouble()
        return True, result

    def _live_run_limit(self) -> float | None:
        """How long a live beat may run once it has its turn (None for a batch call: no limit
        beyond the endpoint's own timeouts)."""
        if not self.live:
            return None
        return (
            self.config.live_run_s if self.config.live_run_s is not None else 2 * self.config.live_deadline_s
        )

    async def _decide(self, request: DecisionRequest, beat: int, n: int) -> DecisionResult | None:
        started = self._deps.clock.monotonic()
        try:
            return await self._decide_timed(request, beat, n)
        finally:
            self._busy_meter.record(round((self._deps.clock.monotonic() - started) * 1000.0))

    async def _decide_timed(self, request: DecisionRequest, beat: int, n: int) -> DecisionResult | None:
        if self._use_high_detail():
            answered, result = await self._decide_high(request, beat, n)
            if answered:
                return result
        if self._detail == "high":
            self.stats.high_detail_fallbacks += 1
        return await self._decide_standard(request, beat, n)

    async def _decide_standard(self, request: DecisionRequest, beat: int, n: int) -> DecisionResult | None:
        tries = 0
        while True:
            await self._wait_for_fast()
            try:
                result: DecisionResult = await self._deps.scheduler.submit(
                    lambda: self._deps.backend.decide(request),
                    stream=self.stream_id,
                    endpoint=FAST,
                    live=self.live,
                    beat=beat,
                    deadline_s=self.config.live_deadline_s if self.live else None,
                    run_limit_s=self._live_run_limit(),
                    answers=n,
                )
            except BeatSuperseded:
                return None
            except InferenceUnavailable as exc:
                self._paused = f"fast endpoint unavailable: {exc}"
                self._refresh_state()
                await self._deps.sleep(self.config.pause_poll_s)
                if self.live:
                    return None
                continue  # batch: the same frame again once the endpoint is back
            except (InferenceTimeout, InferenceProtocolError) as exc:
                tries += 1
                _log.warning("stream %s: beat %d: %s", self.stream_id, beat, exc)
                if isinstance(exc, InferenceTimeout):
                    self._fast_refusals = 0
                    self._fast_missed(str(exc))
                elif isinstance(exc, InferenceRefused):
                    self._fast_misses = 0
                    self._fast_refused(str(exc))
                if self.live or tries >= self.config.batch_retries:
                    return None
                continue
            self._fast_misses = self._fast_refusals = 0
            if self._paused is not None:
                self._paused = None
                self._refresh_state()
            if self._stage_trouble.pop("fast", None) is not None:
                self._refresh_state()
            return result

    def _fast_missed(self, raw: str) -> None:
        """A beat missed the fast model's deadline: a few in a row mark the stream, with the
        deadline as the time that was waited (the answer never came, so it cannot be longer known)."""
        self._fast_misses += 1
        shown = self._stage_trouble.get("fast")
        if self._fast_misses < self.config.slow_after_misses or (
            shown is not None and shown.code == FAST_SLOW
        ):
            return
        waited = self.config.live_deadline_s
        self._stage_trouble["fast"] = _Trouble(
            "fast endpoint slow: no answer within the deadline for the last beats",
            FAST_SLOW,
            f"The decision model did not answer within {waited:g} s for {self._fast_misses} beats in a row; "
            "those beats are skipped, and it clears when an answer arrives in time.",
            trim_raw(raw),
        )
        self._refresh_state()

    def _fast_refused(self, raw: str) -> None:
        """The fast model's server answered a beat with an HTTP 4xx of its own (restarted without
        its image projector, switched to a text-only model, a model name it rejects): asking again
        gets the same answer, so a few in a row mark the stream, with the server's cleaned,
        length-capped message, until one beat is answered."""
        self._fast_refusals += 1
        shown = self._stage_trouble.get("fast")
        if self._fast_refusals < self.config.slow_after_misses or (
            shown is not None and shown.code == FAST_REFUSED
        ):
            return
        self._stage_trouble["fast"] = _Trouble(
            "fast endpoint refused: the decision model's server rejects every request",
            FAST_REFUSED,
            f"The decision model's server refused {self._fast_refusals} beats in a row, so nothing is read. "
            "Check the fast model under Settings > Models (it must accept pictures, and the model name must "
            "be one the server knows); it clears when a beat is answered.",
            trim_raw(raw),
        )
        self._refresh_state()

    async def _wait_for_fast(self) -> None:
        if self._deps.fast_ready():
            return
        self._paused = "fast endpoint down: waiting for it to come back"
        self._refresh_state()
        while not self._deps.fast_ready():
            await self._settle_escalations(self.stats.last_t_media_ms)
            await self._deps.sleep(self.config.pause_poll_s)
        self._paused = None
        self._refresh_state()

    # --- events and escalation -----------------------------------------------------------------

    async def _on_change(
        self, ask: _AskState, change: tuple[str | None, str], item: _Prepared, before: Aggregator
    ) -> tuple[Event, bool] | None:
        """A state change: an event, unless it is the baseline, held back or rejected.
        `before` is the aggregator as it was before this beat (for a rollback). Returns
        the event and whether it is pending (live: the deep model checks it meanwhile)."""
        previous, current = change
        t_ms = item.frame.t_media_ms
        if ask.is_baseline(previous):
            ask.established = True
            return None
        if current == ask.held_state and t_ms < ask.hold_until_ms:
            ask.agg = before  # the deep model rejected this change a moment ago
            return None
        onset = ask.onset(current, t_ms)
        event = Event(
            id=stable_id("event", self._run.id, ask.id, onset, current),
            run_id=self._run.id,
            ask_id=ask.id,
            kind=EventKind.STATE_CHANGE,
            from_state=previous,
            to_state=current,
            start_ms=onset,
            frame_id=stable_id("frame", self._run.id, onset),
        )
        if ask.spec.escalate.on_transition and self._deps.confirmer is not None:
            if self.live:  # confirmed in the background: the beat goes on (review M2)
                ask.established = True
                if self._escalate(ask, current, item, "transition", event=event, before=before):
                    return event, True
                self.stats.escalations += 1
                self.stats.unconfirmed += 1  # too many waiting: it stands unconfirmed
            else:
                verdict = await self._confirm(ask.spec, current, item, "transition")
                event = event.model_copy(update={"confirmed": verdict})
                if verdict is False:
                    ask.agg = before
                    await self._reject(ask, event, current, t_ms)
                    return None
        ask.established = True
        return await self._stand(ask, event, item), False

    async def _reject(self, ask: _AskState, event: Event, state: str, t_ms: int) -> None:
        """Hold the change back for the cooldown; keep it as confirmed=false (its own id)."""
        ask.held_state, ask.hold_until_ms = state, t_ms + int(self.config.reject_cooldown_s * 1000)
        if self._writer is not None:
            rejected_id = stable_id("rejected", self._run.id, ask.id, event.start_ms, state)
            await self._writer.add_event(
                event.model_copy(update={"id": rejected_id, "frame_id": None, "confirmed": False})
            )

    async def _stand(self, ask: _AskState, event: Event, item: _Prepared) -> Event:
        """An event that stands: its frame kept, the previous one closed, stored, published."""
        frame_id = await self._keep_frame(event.start_ms, item)
        event = event.model_copy(update={"frame_id": frame_id})
        if ask.open_event is not None and self._writer is not None:
            closed = ask.open_event.model_copy(
                update={"end_ms": max(event.start_ms, ask.open_event.start_ms)}
            )
            await self._writer.add_event(closed)
        ask.open_event = event
        self.stats.events += 1
        if self._writer is not None:
            await self._writer.add_event(event)
        message = RunEvent(stream_id=self.stream_id, event=event)
        self._deps.bus.publish(events_topic(self._run.id), message)
        self._deps.bus.publish(EVENTS_TOPIC, message)
        return event

    async def _keep_frame(self, t_ms: int, item: _Prepared) -> str:
        """Pin the frame at t_ms (else the current one) and store it; its frame id."""
        key = frame_key(self._run.id, t_ms)
        pinned = await self._deps.frame_store.pin(key)
        if not pinned:  # the onset frame is gone from the ring: keep the current one
            key = item.key
            t_ms = item.frame.t_media_ms
            await self._deps.frame_store.pin(key)
        frame_id = stable_id("frame", self._run.id, t_ms)
        if self._writer is not None:
            await self._writer.add_frame(
                FrameRecord(
                    id=frame_id,
                    run_id=self._run.id,
                    t_media_ms=t_ms,
                    wall_time=item.frame.wall_time,
                    path=key,
                )
            )
        return frame_id

    # --- live escalation in the background (review M2) -------------------------------------

    def _escalate(
        self,
        ask: _AskState,
        state: str,
        item: _Prepared,
        reason: str,
        *,
        event: Event | None = None,
        before: Aggregator | None = None,
    ) -> bool:
        """Start a background check; False when too many are waiting already."""
        if len(self._escalations) >= self.config.max_pending_escalations:
            return False
        task = asyncio.create_task(
            self._confirm_queued(ask.spec, state, item, reason),
            name=f"openspan03-escalation-{self.stream_id}",
        )
        self._escalations.append(_Escalation(ask.id, reason, state, item, task, event, before))
        return True

    async def _confirm_queued(self, spec: AskSpec, state: str, item: _Prepared, reason: str) -> bool | None:
        """One check at a time per stream, in order, with ONE deadline counted from the change
        (queue wait included): a hung deep model delays nothing by more than that."""
        started = False
        try:
            async with asyncio.timeout(self.config.confirm_deadline_s):
                async with self._confirm_slot:
                    started = True
                    return await self._confirm(spec, state, item, reason)
        except TimeoutError:
            limit = self.config.confirm_deadline_s
            _log.info("stream %s: escalation not answered in %g s", self.stream_id, limit)
            if not started:
                self.stats.escalations += 1
            self.stats.unconfirmed += 1
            self._deep_missed(f"no answer within {limit:g} s")
            return None

    def _deep_missed(self, raw: str) -> None:
        trouble = _Trouble(
            "deep endpoint slow: changes are not confirmed",
            DEEP_SLOW,
            DEEP_SLOW_DETAIL,
            trim_raw(raw),
        )
        self._deep_trouble_at = self._deps.clock.monotonic()
        if trouble != self._deep_trouble:
            self._deep_trouble = trouble
            self._refresh_state()

    def _deep_answered(self) -> None:
        if self._deep_trouble is not None:
            self._deep_trouble = None
            self._refresh_state()

    def _expire_deep_trouble(self) -> None:
        if (
            self._deep_trouble is not None
            and self._deps.clock.monotonic() - self._deep_trouble_at >= self.config.deep_note_ttl_s
        ):
            self._deep_trouble = None

    async def _settle_escalations(self, t_ms: int) -> None:
        """Apply the verdicts that arrived, oldest first."""
        while self._escalations and self._escalations[0].task.done():
            esc = self._escalations.pop(0)
            verdict = None if esc.task.cancelled() or esc.task.exception() else esc.task.result()
            try:
                update = await self._apply_verdict(esc, verdict, t_ms)
            except asyncio.CancelledError:
                self._escalations.insert(0, esc)  # a stop: `_end_escalations` applies it
                raise
            if update is not None:
                self._settled.append(update)

    async def _apply_verdict(self, esc: _Escalation, verdict: bool | None, t_ms: int) -> BeatEvent | None:
        ask = self._asks.get(esc.ask_id)
        if esc.event is None:  # a low-confidence check
            if verdict is False and ask is not None and ask.core_state() == esc.state:
                ask.agg.reset()  # neither model trusts the state any more: unknown until it settles
            return None
        event = esc.event.model_copy(update={"confirmed": verdict})
        if verdict is False:
            if ask is not None:
                if ask.core_state() == esc.state and esc.before is not None:
                    ask.agg = esc.before  # roll the provisional change back
                await self._reject(ask, event, esc.state, t_ms)
            return _beat_event(event, pending=False)
        if ask is None:  # the ask was removed meanwhile: keep the record
            if self._writer is not None:
                await self._writer.add_event(event)
            return _beat_event(event, pending=False)
        return _beat_event(await self._stand(ask, event, esc.item), pending=False)

    async def _end_escalations(self, *, cancel: bool) -> None:
        """Stop or end: cancel the checks still running (stop) or wait for them (end of
        media), then apply what came back; a cancelled check leaves its event unconfirmed."""
        if not self._escalations:
            return
        tasks = [e.task for e in self._escalations]
        if cancel:
            for task in tasks:
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self._abort:
            self._escalations.clear()
            return
        for esc in self._escalations:
            if esc.task.cancelled():
                self.stats.unconfirmed += 1
        await self._settle_escalations(self.stats.last_t_media_ms)

    async def _confirm(self, spec: AskSpec, state: str, item: _Prepared, reason: str) -> bool | None:
        confirmer = self._deps.confirmer
        assert confirmer is not None  # noqa: S101  # callers check
        self.stats.escalations += 1
        request = ConfirmRequest(image=item.frame.jpeg, spec=spec, state=state, reason=reason)
        try:
            verdict = await self._deps.scheduler.submit(
                lambda: confirmer.confirm(request),
                stream=self.stream_id,
                endpoint=DEEP,
                live=self.live,
                deadline_s=self.config.live_deadline_s * 2 if self.live else None,
                kind="confirmation",
            )
        except (InferenceError, BeatSuperseded) as exc:
            _log.info("stream %s: escalation not answered: %s", self.stream_id, exc)
            verdict = None
            if isinstance(exc, InferenceTimeout):
                self._deep_missed(str(exc))
        if verdict is True:
            self.stats.confirmed += 1
        elif verdict is False:
            self.stats.rejected += 1
        else:
            self.stats.unconfirmed += 1
        if verdict is not None:
            self._deep_answered()
        return verdict

    async def _check_low_confidence(self, ask: _AskState, answer: Reading | None, item: _Prepared) -> None:
        if answer is not None and answer.answer is not None:
            ask.low_streak = 0
            return
        ask.low_streak += 1
        if ask.low_streak < ask.spec.escalate.low_confidence_streak or self._deps.confirmer is None:
            return
        ask.low_streak = 0
        state = ask.state()
        if state is None or state == BoolState.UNKNOWN.value:
            return
        if self.live:  # in the background, as transitions are (review M2)
            if not self._escalate(ask, state, item, "low_confidence"):
                self.stats.escalations += 1
                self.stats.unconfirmed += 1
            return
        if await self._confirm(ask.spec, state, item, "low_confidence") is False:
            ask.agg.reset()  # neither model trusts the state any more: unknown until it settles
