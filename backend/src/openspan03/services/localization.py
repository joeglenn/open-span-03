"""Localization beside the decision loop (plan 2.6, task 3.4, extended with instances).

Per stream, one `Localizer` takes the beats' frames for the asks that have a `target`
and a positive state and turns them into boxes with stable track ids, an instance
count and (optionally) a heatmap grid, which the runtime publishes in the beat's `loc`
and which are persisted in `localizations`.

- Never blocks the decision loop: `submit` is synchronous and keeps only the newest
  frame (latest wins); a frame replaced before it was looked at is counted as skipped, and
  passes its "changed" on to the frame that replaces it.
  One worker task per stream does the work.
- Cadence: the detector runs per ask at `detect_hz` (default 2 Hz of media time;
  `Localize.detect_hz` per ask, 5 = every frame); the heatmap, when on, at the same
  cadence. The tracker steps on every frame the worker processes: with detections when
  the detector ran, else predict-only, so the boxes move between detections.
- Change gate: a frame the change gate called unchanged reuses the last result (no
  perception call, no tracker step), except when a call for that scene failed (it is made again
  after `retry_after_s`), and for a count ask whose last detection is as old
  as a count may be to drive the state (`count_max_age_s`, scaled like the other ages): the
  gate misses small things (a person at a door covers a few pixels of its thumbnail), and a
  reused count would otherwise stand for the first frame of the scene for ever.
- Degraded: when the perception endpoint has no detector the heatmap's components are
  the boxes (no tracks, no count); when the endpoint is down nothing is localized and
  calls are retried after `retry_after_s`. The reason is reported for the stream status.
- Counts (count asks with a target): the detector count is published next to the VLM
  answer; `count_for` gives the runtime the latest fresh detector count, which drives
  the ask's state when the count source is "detector" (the default) and a detector is
  available. The VLM readout stays in the decision rows, so both are stored.
- Second detector (SAM 3, when the endpoint offers it; `LocalizationConfig`): the
  default detector (OWLv2) stays the per-beat box source. Count asks get their count
  from the second detector at a slower cadence (`count_hz`, media time) in a separate
  worker with its own latest-wins slot, so a slow call never holds up boxes or beats;
  a result older than the newest one is dropped, and an old one stops driving the state
  (`count_max_age_second_s`). `confirm()` asks the second detector whether a target is
  in a given frame (bounded by `confirm_timeout_s`) for the engine to call before an
  alert-bearing state change. `box_detector` makes it the only detector. When the second
  detector is not offered, slow or failing, everything falls back to the default one
  and the reason is in `second_problem`.
- Persistence: one `localizations` row per ask and computed frame (not for
  predict-only steps), written in batches by the worker; the buffer is bounded and drops
  the oldest rows when the database cannot keep up (counted).

Threads: grid decode/encode, component boxes and tracker steps run in the app's image
pool; network calls are async; the JPEG downscale happens in the perception client's
executor.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Literal

import numpy as np

from openspan03.clock import Clock
from openspan03.domain.heatmap import beat_grid, component_boxes
from openspan03.domain.models import BeatLocalization, Localization, LocSource, TrackBox
from openspan03.domain.tracks import Detection, Tracker, TrackerConfig, TrackOut
from openspan03.errors import InferenceError
from openspan03.ports.perception import (
    DetectTarget,
    HeatmapTarget,
    LocalizationClient,
    PerceptionHealth,
    TargetDetections,
    TargetHeatmap,
)
from openspan03.ports.repositories import Store
from openspan03.services.executors import Executors

_log = logging.getLogger(__name__)

CountSource = Literal["detector", "vlm"]
EMPTY_GRID = beat_grid(np.zeros((1, 1), np.float32))  # "no heatmap": a 1 x 1 zero grid
Grid = tuple[int, int, str, bytes]  # w, h, wire form, raw uint8 cells
NO_GRID: Grid = (1, 1, EMPTY_GRID, b"\x00")


@dataclass(frozen=True, slots=True)
class LocalizationConfig:
    detect_hz: float = 2.0  # per ask target, media time; 5 or more: every frame
    count_source: CountSource = "detector"  # what drives a count ask's state
    count_max_age_s: float = 2.0  # an older detector count no longer drives the state
    show_max_age_s: float = 2.0  # a beat shows a localization at most this old (floor, see below)
    # A beat shows the result of the PREVIOUS beat's frame (a frame is located after its beat
    # is sent), so the result is about one beat gap old when used. With slow beats the three
    # ages above scale with the stream's recent beat gap: max(floor, max_age_gap_factor x gap),
    # never above max_age_cap_s: a box is never drawn more than that long after its frame.
    max_age_gap_factor: float = 1.5
    max_age_cap_s: float = 8.0
    health_every_s: float = 30.0  # how often the endpoint's capabilities are re-read
    retry_after_s: float = 5.0  # after the endpoint failed, wait this long
    flush_rows: int = 50
    flush_interval_s: float = 1.0
    max_buffer: int = 2000  # rows waiting for the database; the oldest are dropped beyond
    tracker: TrackerConfig | None = None  # None: thresholds from the detector's health
    # Second detector (docs/perception.md, "Two detectors"). Ids as the endpoint names them.
    box_detector: str | None = None  # per-beat boxes: None = the endpoint's default (OWLv2);
    #                                   "sam3" = SAM 3 is the only detector
    count_detector: str | None = "sam3"  # count asks; None = the box detector's count
    count_hz: float = 0.5  # second-detector counts per ask target (media time)
    count_max_age_second_s: float = 6.0  # an older second-detector count no longer drives
    confirm_detector: str | None = "sam3"  # confirm(); None = off (confirm says "unknown")
    confirm_timeout_s: float = 4.0  # confirm() gives up after this and says "unknown"

    def __post_init__(self) -> None:
        if self.detect_hz <= 0 or self.flush_rows < 1 or self.max_buffer < self.flush_rows:
            raise ValueError("detect_hz must be positive and 1 <= flush_rows <= max_buffer")
        if self.count_hz <= 0 or self.confirm_timeout_s <= 0 or self.count_max_age_second_s <= 0:
            raise ValueError("count_hz, count_max_age_second_s and confirm_timeout_s must be positive")
        if self.max_age_gap_factor < 1.0 or self.max_age_cap_s < max(
            self.show_max_age_s, self.count_max_age_s, self.count_max_age_second_s
        ):
            raise ValueError("max_age_gap_factor must be >= 1 and max_age_cap_s at least every max age")


_IRREGULAR_PLURALS = {
    "people": "person",
    "men": "man",
    "women": "woman",
    "children": "child",
    "feet": "foot",
    "teeth": "tooth",
    "geese": "goose",
    "mice": "mouse",
}
_PREPOSITIONS = frozenset({"in", "on", "at", "with", "of", "near", "by", "from", "wearing", "holding"})


def _singular_word(word: str) -> str:
    low = word.lower()
    if low in _IRREGULAR_PLURALS:
        return _IRREGULAR_PLURALS[low]
    if len(low) <= 3 or low.endswith(("ss", "us", "is", "ous")):
        return word  # glass, bus, tennis, a short word
    if low.endswith("ies"):
        return word[:-3] + "y"
    if low.endswith(("ses", "xes", "zes", "ches", "shes")):
        return word[:-2]
    if low.endswith("s"):
        return word[:-1]
    return word


def singular_phrase(target: str) -> str:
    """The head noun of a target phrase in the singular: "birds" -> "bird", "people" -> "person",
    "people in white coats" -> "person in white coats". A phrase that is already singular
    (or not a plural this simple rule knows) is returned as it is. The detector scores one
    instance of a thing higher than a plural phrase, and a track needs the count threshold."""
    words = target.split()
    if not words:
        return target
    stops = (i - 1 for i, w in enumerate(words) if i > 0 and w.lower() in _PREPOSITIONS)
    head = next(stops, len(words) - 1)
    words[head] = _singular_word(words[head])
    return " ".join(words)


@dataclass(frozen=True, slots=True)
class LocTarget:
    """One ask to localize in this frame."""

    ask_id: str
    target: str
    detect_hz: float | None = None  # None: the config's
    heatmap: bool = True
    small: bool = False
    count: bool = False  # a count ask (also learnt from the first count_for call)


def _detector_target(t: LocTarget) -> str:
    return singular_phrase(t.target) if t.count else t.target


@dataclass(frozen=True, slots=True)
class LocJob:
    t_ms: int
    jpeg: bytes
    changed: bool  # the change gate's verdict for this frame
    targets: tuple[LocTarget, ...]


@dataclass(slots=True)
class LocStats:
    submitted: int = 0
    processed: int = 0
    skipped: int = 0  # replaced by a newer frame before the worker took them
    cache_hits: int = 0  # unchanged frames answered from the last result
    detect_calls: int = 0
    heatmap_calls: int = 0
    failures: int = 0
    rows_written: int = 0
    rows_dropped: int = 0
    second_calls: int = 0  # second-detector count calls
    second_failures: int = 0
    second_stale: int = 0  # results dropped because a newer one was already in
    second_skipped: int = 0  # count jobs replaced before the count worker took them
    confirm_calls: int = 0
    confirm_unknown: int = 0  # confirm() could not check (off, not offered, down, timeout)

    def as_dict(self) -> dict[str, int]:
        return {f"loc_{k}": getattr(self, k) for k in self.__dataclass_fields__}


@dataclass(slots=True)
class _AskTrack:
    tracker: Tracker
    last_detect_ms: int | None = None
    last_heat_ms: int | None = None
    grid: Grid = NO_GRID
    heat_boxes: list[tuple[float, float, float, float]] = field(default_factory=list)
    count: int | None = None
    count_ms: int | None = None
    loc: BeatLocalization | None = None
    missed: bool = False  # `loc` is not all of the newest scene: a call for it failed or is paused
    counted: bool = False  # a count ask
    target: str | None = None  # the phrase this state belongs to (an edit to it resets the state)
    job_count: bool | None = None  # whether the last job said "count ask" (True -> False resets)
    second_count: int | None = None  # the second detector's latest count
    second_count_ms: int | None = None  # the frame it holds for (moved on by reused frames)
    second_frame_ms: int | None = None  # the frame the second detector actually counted
    last_second_ms: int | None = None  # media time of the last second-detector call


@dataclass(frozen=True, slots=True)
class Confirmation:
    """The second detector's verdict on one target in one frame."""

    present: bool | None  # None: could not check (see `reason`); the caller decides as before
    detector: str | None = None
    presence: float | None = None  # the detector's own P(target in frame)
    max_score: float | None = None
    boxes: tuple[tuple[float, float, float, float], ...] = ()
    reason: str = ""


def _loc_id(run_id: str, ask_id: str, t_ms: int) -> str:
    return hashlib.sha256(f"loc|{run_id}|{ask_id}|{t_ms}".encode()).hexdigest()[:32]


def _decode_heat(h: TargetHeatmap) -> tuple[Grid, list[tuple[float, float, float, float]]]:
    """Grid on the wire, its raw cells and its component boxes (CPU: the image pool)."""
    grid = np.asarray(h.grid.values, dtype=np.float32).reshape(h.grid.h, h.grid.w)
    boxes = [] if h.dark else [b.box for b in component_boxes(grid)]
    raw = np.rint(np.clip(grid, 0.0, 1.0) * 255.0).astype(np.uint8).tobytes()
    return (h.grid.w, h.grid.h, beat_grid(grid), raw), boxes


def _step(tracker: Tracker, t_s: float, dets: TargetDetections | None) -> list[TrackOut]:
    """One tracker step (CPU: runs in the image pool)."""
    detections = None if dets is None else [Detection(box=b.box, score=b.score) for b in dets.boxes]
    return tracker.step(t_s, detections)


class Localizer:
    """Localization for one run. `client()` gives the perception endpoint or None."""

    def __init__(
        self,
        client: Callable[[], LocalizationClient | None],
        *,
        run_id: str,
        executors: Executors,
        clock: Clock,
        store: Store | None = None,
        config: LocalizationConfig | None = None,
    ) -> None:
        self._client = client
        self.run_id = run_id
        self._executors = executors
        self._clock = clock
        self._store = store
        self.config = config or LocalizationConfig()
        self.stats = LocStats()
        self.problem: str | None = None
        self._pending: LocJob | None = None
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._asks: dict[str, _AskTrack] = {}
        self._last_beat_ms: int | None = None
        self._gap_ms: float | None = None  # recent gap between beats (media time)
        self._last_gap_ms: float | None = None
        self._has_detector: bool | None = None  # None: not known yet
        self._tracker_cfg = self.config.tracker or TrackerConfig()
        self._health_at: float | None = None
        self._retry_at: float | None = None
        self._heat_retry_at = 0.0  # heatmaps alone wait this long; boxes go on
        self._rows: deque[Localization] = deque()
        self._flushed_at = clock.monotonic()
        self._closing = False
        self.processed_event = asyncio.Event()  # set after every processed job (tests)
        self._health: PerceptionHealth | None = None
        self.second_problem: str | None = None  # why counts/confirmations use the default
        self._second_retry_at: float | None = None
        self._count_pending: tuple[LocJob, tuple[LocTarget, ...]] | None = None
        self._count_wake = asyncio.Event()
        self._count_task: asyncio.Task[None] | None = None
        self.counted_event = asyncio.Event()  # set after every second-detector count (tests)
        self._confirm_gate = asyncio.Semaphore(1)  # one confirmation in flight per run

    # --- runtime side ------------------------------------------------------------------

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name=f"openspan03-localize-{self.run_id}")
        if self._count_task is None:
            self._count_task = asyncio.create_task(self._count_run(), name=f"openspan03-count-{self.run_id}")

    async def close(self) -> None:
        """Stop the workers and write what is buffered."""
        self._closing = True
        for task in (self._task, self._count_task):
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        await self._flush(force=True)

    def submit(self, job: LocJob) -> None:
        """Hand over a frame; never waits. A frame still waiting is replaced (skipped)."""
        if not job.targets:
            return
        self.stats.submitted += 1
        if self._pending is not None:
            self.stats.skipped += 1
            if self._pending.changed and not job.changed:
                # The frame it replaces was the first of a new scene: this one is "unchanged"
                # only against that frame, which the worker never saw. Without this the worker
                # reused the last scene's boxes and heatmap and wrote no row for the new one.
                job = replace(job, changed=True)
        self._pending = job
        self._wake.set()

    def note_beat(self, t_ms: int) -> None:
        """The runtime tells the localizer about every beat, before it reads results, so the
        allowed age follows the stream's beat gap (even while no ask has a target to locate)."""
        last = self._last_beat_ms
        self._last_beat_ms = t_ms
        if last is None or t_ms <= last:
            return
        gap = min(float(t_ms - last), self.config.max_age_cap_s * 1000.0)
        self._last_gap_ms = gap
        self._gap_ms = gap if self._gap_ms is None else 0.7 * self._gap_ms + 0.3 * gap

    def _allowed_age_ms(self, floor_s: float) -> float:
        """How old a result may be: the floor, or the beat gap times the factor when slower."""
        cfg = self.config
        gap = max(self._gap_ms or 0.0, self._last_gap_ms or 0.0)
        return min(cfg.max_age_cap_s * 1000.0, max(floor_s * 1000.0, cfg.max_age_gap_factor * gap))

    def beat_loc(self, ask_id: str, t_ms: int, target: str | None = None) -> BeatLocalization | None:
        """The latest localization of an ask, if it is recent enough to show at `t_ms`.
        `target`: the ask's phrase now; a result found for another phrase (the ask was
        edited) is not shown."""
        state = self._asks.get(ask_id)
        loc = state.loc if state is not None else None
        if loc is None or loc.t_ms is None or self._other_target(state, target):
            return None
        if t_ms - loc.t_ms > self._allowed_age_ms(self.config.show_max_age_s) or loc.t_ms > t_ms:
            return None
        return loc

    @staticmethod
    def _other_target(state: _AskTrack | None, target: str | None) -> bool:
        return (
            state is not None and target is not None and state.target is not None and state.target != target
        )

    def count_for(
        self, ask_id: str, t_ms: int, source: CountSource | None = None, target: str | None = None
    ) -> int | None:
        """The detector count that drives a count ask at `t_ms`, or None (use the VLM):
        the second detector's when fresh, else the box detector's when fresh. `target`: the
        ask's phrase now; a count found for another phrase (the ask was edited) is not used."""
        state = self._state(ask_id)
        state.counted = True  # only count asks ask for counts
        if (source or self.config.count_source) != "detector" or self._other_target(state, target):
            return None
        return self._count_value(state, t_ms)

    def _count_value(self, state: _AskTrack, t_ms: int) -> int | None:
        cfg = self.config
        if state.second_count is not None and state.second_count_ms is not None:
            age = t_ms - state.second_count_ms
            if 0 <= age <= self._allowed_age_ms(cfg.count_max_age_second_s):
                return state.second_count
        if state.count is None or state.count_ms is None:
            return None
        age = t_ms - state.count_ms
        if age < 0 or age > self._allowed_age_ms(cfg.count_max_age_s):
            return None
        return state.count

    def _shown_count(self, state: _AskTrack, t_ms: int) -> int | None:
        """The count a beat shows: the second detector's when fresh, else the box detector's."""
        if state.second_count is not None and state.second_count_ms is not None:
            age = t_ms - state.second_count_ms
            if 0 <= age <= self._allowed_age_ms(self.config.count_max_age_second_s):
                return state.second_count
        return state.count

    async def confirm(self, ask_id: str, target: str, jpeg: bytes, t_ms: int) -> Confirmation:
        """Is `target` in this frame, by the second detector? Bounded by
        `confirm_timeout_s`; never raises for perception problems (present=None then).

        For the engine, before it publishes an alert-bearing state change: call it from a
        background task (not on the beat loop) with the frame that made the change.
        """
        name = self.config.confirm_detector
        self.stats.confirm_calls += 1
        if name is None:
            return self._unknown("confirmation is off")
        client = self._client()
        if client is None:
            return self._unknown("perception endpoint not configured")
        try:
            async with asyncio.timeout(self.config.confirm_timeout_s):
                async with self._confirm_gate:
                    await self._capabilities(client)
                    if self._health is None or not self._health.offers(name):
                        return self._unknown(f"perception does not offer {name}")
                    batch = await client.detect(jpeg, [DetectTarget(id=ask_id, target=target)], detector=name)
        except TimeoutError:
            return self._unknown(f"{name} did not answer within {self.config.confirm_timeout_s:g} s")
        except InferenceError as exc:
            return self._unknown(f"{name}: {exc}")
        r = batch.results[0]
        _log.debug(
            "run %s: %s confirms %r at %d ms: %d box(es)", self.run_id, name, target, t_ms, len(r.boxes)
        )
        return Confirmation(
            present=bool(r.boxes),
            detector=batch.detector or name,
            presence=r.presence,
            max_score=r.max_score,
            boxes=tuple(b.box for b in r.boxes),
            reason=f"{len(r.boxes)} box(es) at score >= {r.box_threshold:g}",
        )

    def _unknown(self, reason: str) -> Confirmation:
        self.stats.confirm_unknown += 1
        return Confirmation(present=None, reason=reason)

    # --- worker ------------------------------------------------------------------------

    async def _run(self) -> None:
        while True:
            timeout = self.config.flush_interval_s if self._rows else None
            try:
                await asyncio.wait_for(self._wake.wait(), timeout)
            except TimeoutError:
                await self._flush()
                continue
            self._wake.clear()
            job, self._pending = self._pending, None
            if job is None:
                continue
            try:
                await self._process(job)
            except asyncio.CancelledError:
                raise
            except Exception:
                self.stats.failures += 1
                _log.exception("localization of run %s failed at %d ms", self.run_id, job.t_ms)
            self.stats.processed += 1
            await self._flush()
            self.processed_event.set()

    def _state(self, ask_id: str) -> _AskTrack:
        state = self._asks.get(ask_id)
        if state is None:
            state = _AskTrack(tracker=Tracker(self._tracker_cfg))
            self._asks[ask_id] = state
        return state

    def _count_due(self, t_ms: int, targets: Sequence[LocTarget], states: Mapping[str, _AskTrack]) -> bool:
        """A count ask's detector count is as old as it may be to drive the state: look again
        even if the change gate saw no change (it misses a person who covers a few pixels of its
        thumbnail), so a reused count never stands for a frame much older than that."""
        if not self._has_detector:
            return False
        limit = self._allowed_age_ms(self.config.count_max_age_s)
        for t in targets:
            st = states[t.ask_id]
            if not (t.count or st.counted) or st.last_detect_ms is None:
                continue
            if t_ms - st.last_detect_ms >= limit or t_ms < st.last_detect_ms:
                return True
        return False

    def _due(self, last_ms: int | None, t_ms: int, hz: float) -> bool:
        return last_ms is None or t_ms - last_ms >= 1000.0 / hz - 1e-6 or t_ms < last_ms

    async def _capabilities(self, client: LocalizationClient) -> None:
        now = self._clock.monotonic()
        if self._health_at is not None and now - self._health_at < self.config.health_every_s:
            return
        self._health_at = now
        health = await client.health()
        self._health = health
        self._has_detector = health.detector is not None or (
            self.config.box_detector is not None and health.offers(self.config.box_detector)
        )
        box_th, count_th = health.box_threshold, health.count_threshold
        own = health.summary(self.config.box_detector) if self.config.box_detector else None
        if own is not None:
            box_th, count_th = own.box_threshold, own.count_threshold
        if self.config.tracker is None and count_th is not None:
            low = box_th if box_th is not None else 0.1
            high = max(low, count_th)
            cfg = replace(TrackerConfig(), high_score=high, low_score=min(low, high), new_track_score=high)
            if cfg != self._tracker_cfg:
                self._tracker_cfg = cfg
                for state in self._asks.values():
                    state.tracker.config = cfg
        why = health.detector_problem or "not configured"
        if not self._has_detector:
            self.problem = f"perception has no detector ({why}): heatmap boxes only"
        elif not self._heatmaps_fail():  # that one ends with a heatmap, not with a health answer
            self.problem = None
        wanted = [n for n in (self.config.count_detector, self.config.box_detector) if n is not None]
        missing = [n for n in dict.fromkeys(wanted) if not health.offers(n)]
        if missing:
            self.second_problem = (
                f"perception does not offer {', '.join(missing)}: using the default detector"
            )
        elif self.second_problem and self.second_problem.startswith("perception does not offer"):
            self.second_problem = None

    def _reset_edited(self, targets: Sequence[LocTarget]) -> None:
        """An ask whose target phrase changed, or that stopped being a count ask, starts over:
        its tracks, counts, boxes and `counted` belong to what it used to be."""
        for t in targets:
            st = self._asks.get(t.ask_id)
            if st is None:
                continue
            if (st.target is not None and st.target != t.target) or (st.job_count and not t.count):
                self._asks[t.ask_id] = _AskTrack(tracker=Tracker(self._tracker_cfg))

    async def _process(self, job: LocJob) -> None:
        cfg = self.config
        targets = list(job.targets)
        self._reset_edited(targets)
        states = {t.ask_id: self._state(t.ask_id) for t in targets}
        for t in targets:
            states[t.ask_id].target, states[t.ask_id].job_count = t.target, t.count
        now = self._clock.monotonic()
        paused = now < max(self._retry_at or 0.0, self._heat_retry_at)
        if (
            not job.changed
            and all(states[t.ask_id].loc is not None for t in targets)
            and (paused or not any(states[t.ask_id].missed for t in targets))
            and not self._count_due(job.t_ms, targets, states)
        ):
            self.stats.cache_hits += 1
            for t in targets:  # the scene did not change: same boxes, now for this frame
                st = states[t.ask_id]
                assert st.loc is not None  # noqa: S101 - checked above
                st.loc = st.loc.model_copy(update={"t_ms": job.t_ms})
                if st.count is not None:
                    st.count_ms = job.t_ms
                if st.second_count is not None:
                    st.second_count_ms = job.t_ms
            return
        for t in targets:
            states[t.ask_id].missed = True
        if self._retry_at is not None and now < self._retry_at:
            return
        client = self._client()
        if client is None:
            self.problem = "perception endpoint not configured: no localization"
            return
        try:
            await self._capabilities(client)
            detect = [
                t
                for t in targets
                if self._has_detector
                and self._due(states[t.ask_id].last_detect_ms, job.t_ms, t.detect_hz or cfg.detect_hz)
            ]
            wanted = [
                t
                for t in targets
                if (t.heatmap or not self._has_detector)
                and self._due(states[t.ask_id].last_heat_ms, job.t_ms, t.detect_hz or cfg.detect_hz)
            ]
            heat = wanted if now >= self._heat_retry_at or not self._has_detector else []
            dets, heats = await asyncio.gather(
                self._detect(client, job, detect), self._heatmaps(client, job, heat)
            )
        except InferenceError as exc:
            self.stats.failures += 1
            self._retry_at = now + cfg.retry_after_s
            self._health_at = None  # re-read the capabilities when it is back
            self.problem = f"perception unavailable: {exc}"
            _log.info("run %s: localization paused for %.0f s: %s", self.run_id, cfg.retry_after_s, exc)
            return
        self._retry_at = None
        for t in targets:
            states[t.ask_id].missed = t in wanted and t.ask_id not in heats
        if self._has_detector and self.problem and self.problem.startswith("perception unavailable"):
            self.problem = None
        if self._heatmaps_fail() and not any(t.heatmap for t in targets):
            self.problem = None  # nobody wants one now
        await self._apply(job, targets, states, dets, heats)
        self._offer_counts(job, targets, states)

    async def _detect(
        self, client: LocalizationClient, job: LocJob, targets: Sequence[LocTarget]
    ) -> dict[str, TargetDetections]:
        if not targets:
            return {}
        self.stats.detect_calls += 1
        wanted = [DetectTarget(id=t.ask_id, target=_detector_target(t)) for t in targets]
        name = self._box_detector()  # None: the endpoint's default (and the old call form)
        if name is None:
            batch = await client.detect(job.jpeg, wanted)
        else:
            batch = await client.detect(job.jpeg, wanted, detector=name)
        return {r.id: r for r in batch.results}

    def _box_detector(self) -> str | None:
        name = self.config.box_detector
        return name if name is not None and self._health is not None and self._health.offers(name) else None

    def _second_detector(self) -> str | None:
        """The detector for count asks when it is not the box detector, and usable now."""
        name = self.config.count_detector
        if name is None or self._health is None or not self._health.offers(name):
            return None
        if name == (self._box_detector() or self._health.detector):
            return None  # the box detector already counts on every detection
        if self._second_retry_at is not None and self._clock.monotonic() < self._second_retry_at:
            return None
        return name

    # --- second-detector counts (own worker, latest wins) ---------------------------------

    def _offer_counts(
        self, job: LocJob, targets: Sequence[LocTarget], states: Mapping[str, _AskTrack]
    ) -> None:
        if self._second_detector() is None:
            return
        period = 1000.0 / self.config.count_hz
        due = tuple(
            t
            for t in targets
            if (t.count or states[t.ask_id].counted)
            and (
                states[t.ask_id].last_second_ms is None
                or job.t_ms - (states[t.ask_id].last_second_ms or 0) >= period - 1e-6
                or job.t_ms < (states[t.ask_id].last_second_ms or 0)
            )
        )
        if not due:
            return
        for t in due:
            states[t.ask_id].last_second_ms = job.t_ms
        if self._count_pending is not None:
            self.stats.second_skipped += 1
        self._count_pending = (job, due)
        self._count_wake.set()

    async def _count_run(self) -> None:
        while True:
            await self._count_wake.wait()
            self._count_wake.clear()
            item, self._count_pending = self._count_pending, None
            if item is None:
                continue
            try:
                await self._count_once(*item)
            except asyncio.CancelledError:
                raise
            except Exception:
                self.stats.second_failures += 1
                _log.exception("second-detector count of run %s failed", self.run_id)
            self.counted_event.set()

    async def _count_once(self, job: LocJob, targets: tuple[LocTarget, ...]) -> None:
        name = self._second_detector()
        client = self._client()
        if name is None or client is None:
            return
        self.stats.second_calls += 1
        try:
            batch = await client.detect(
                job.jpeg,
                [DetectTarget(id=t.ask_id, target=_detector_target(t)) for t in targets],
                detector=name,
            )
        except InferenceError as exc:
            self.stats.second_failures += 1
            self._second_retry_at = self._clock.monotonic() + self.config.retry_after_s
            self.second_problem = f"{name} unavailable ({exc}): counts from the default detector"
            _log.info(
                "run %s: %s counts paused for %.0f s: %s", self.run_id, name, self.config.retry_after_s, exc
            )
            return
        self._second_retry_at = None
        if self.second_problem and self.second_problem.startswith(f"{name} unavailable"):
            self.second_problem = None
        phrases = {t.ask_id: t.target for t in targets}
        for r in batch.results:
            st = self._asks.get(r.id)
            if st is None or (st.target is not None and st.target != phrases.get(r.id)):
                continue  # gone, or edited to another phrase while this count was computed
            if st.second_frame_ms is not None and st.second_frame_ms > job.t_ms:
                self.stats.second_stale += 1  # a newer frame's count is in already
                continue
            st.second_count, st.second_count_ms, st.second_frame_ms = r.count, job.t_ms, job.t_ms
            if st.loc is not None and st.loc.source == "detector" and st.loc.t_ms is not None:
                st.loc = st.loc.model_copy(update={"count": self._shown_count(st, st.loc.t_ms)})

    def _heatmaps_fail(self) -> bool:
        return self.problem is not None and self.problem.startswith("heatmaps unavailable")

    async def _heatmaps(
        self, client: LocalizationClient, job: LocJob, targets: Sequence[LocTarget]
    ) -> dict[str, TargetHeatmap]:
        if not targets:
            return {}
        self.stats.heatmap_calls += 1
        try:
            batch = await client.heatmaps(
                job.jpeg,
                [HeatmapTarget(id=t.ask_id, target=t.target, small=t.small) for t in targets],
                embedding=False,
            )
        except InferenceError as exc:
            if not self._has_detector:
                raise
            # The detectors are models of their own: one that cannot load must not take the boxes away.
            self.stats.failures += 1
            self._heat_retry_at = self._clock.monotonic() + self.config.retry_after_s
            self.problem = f"heatmaps unavailable: {exc}"
            _log.info("run %s: heatmaps paused for %.0f s: %s", self.run_id, self.config.retry_after_s, exc)
            return {}
        if self._heatmaps_fail():
            self.problem = None
        return {r.id: r for r in batch.results}

    async def _apply(
        self,
        job: LocJob,
        targets: Sequence[LocTarget],
        states: Mapping[str, _AskTrack],
        dets: Mapping[str, TargetDetections],
        heats: Mapping[str, TargetHeatmap],
    ) -> None:
        t_s = job.t_ms / 1000.0
        for t in targets:
            st = states[t.ask_id]
            computed = False
            h = heats.get(t.ask_id)
            if h is not None:
                st.grid, st.heat_boxes = await self._executors.run_image(_decode_heat, h)
                st.last_heat_ms = job.t_ms
                computed = True
            elif not t.heatmap and self._has_detector:
                st.grid, st.heat_boxes = NO_GRID, []
            d = dets.get(t.ask_id)
            tracks: list[TrackOut] = []
            source: LocSource = "heatmap"
            if self._has_detector:
                tracks = await self._executors.run_image(_step, st.tracker, t_s, d)
                source = "detector"
                if d is not None:
                    st.last_detect_ms = job.t_ms
                    st.count, st.count_ms = d.count, job.t_ms
                    computed = True
            boxes = [tr.box for tr in tracks] if source == "detector" else list(st.heat_boxes)
            w, h_, grid, raw = st.grid
            if t.count:
                st.counted = True
            st.loc = BeatLocalization(
                ask_id=t.ask_id,
                w=w,
                h=h_,
                grid=grid,
                boxes=boxes,
                tracks=[TrackBox(id=tr.id, box=tr.box, score=tr.score) for tr in tracks],
                count=self._shown_count(st, job.t_ms) if source == "detector" else None,
                t_ms=job.t_ms,
                source=source,
            )
            if computed and self._store is not None:
                self._buffer(st.loc, raw, job.t_ms)

    # --- persistence -------------------------------------------------------------------

    def _buffer(self, loc: BeatLocalization, grid: bytes, t_ms: int) -> None:
        self._rows.append(
            Localization(
                id=_loc_id(self.run_id, loc.ask_id, t_ms),
                run_id=self.run_id,
                ask_id=loc.ask_id,
                t_media_ms=t_ms,
                w=loc.w,
                h=loc.h,
                grid=grid,
                boxes=loc.boxes,
                tracks=loc.tracks,
                count=loc.count,
            )
        )
        while len(self._rows) > self.config.max_buffer:
            self._rows.popleft()
            self.stats.rows_dropped += 1

    async def _flush(self, *, force: bool = False) -> None:
        if self._store is None or not self._rows:
            return
        now = self._clock.monotonic()
        if (
            not force
            and len(self._rows) < self.config.flush_rows
            and now - self._flushed_at < self.config.flush_interval_s
        ):
            return
        self._flushed_at = now
        batch = list(self._rows)
        try:
            await self._write(batch)
        except Exception as exc:  # the database is down or a row exists already (replay)
            _log.info("run %s: localization batch not written (%s); trying row by row", self.run_id, exc)
            written = 0
            for row in batch:
                try:
                    await self._write([row])
                    written += 1
                except Exception:
                    self.stats.rows_dropped += 1
            self.stats.rows_written += written
        else:
            self.stats.rows_written += len(batch)
        for _ in batch:
            if self._rows:
                self._rows.popleft()

    async def _write(self, rows: Sequence[Localization]) -> None:
        assert self._store is not None  # noqa: S101 - callers check
        async with self._store.unit_of_work() as uow:
            for row in rows:
                await uow.localizations.add(row)
            await uow.commit()
