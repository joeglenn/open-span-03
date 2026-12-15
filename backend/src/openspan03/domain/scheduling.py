"""Beat scheduling (plan 2.3): which asks are due, when to carry answers, latest-wins.

A stream is sampled at 5 frames per second, one frame per 200 ms beat. Each ask has a
cadence between 0.2 and 5 Hz.

Cadence rule: an ask with rate r (Hz) is due at beat b when the number of whole
evaluation periods elapsed, floor(b * r / 5), grows at b. Beat 0 (the ask's start
beat) is always due. The count is exact rational arithmetic, so a rate that does not
divide 5 fps never drifts: over N beats an ask is evaluated ceil(N * r / 5) times
(within one), and every gap is the floor or the ceiling of the ideal 5 / r beats.
A 2 Hz ask is due at beats 0, 3, 5, 8, 10, ... (gaps 3, 2, 3, 2).

Answer ages are measured in media time (t_media_ms), so a file analysed faster than
real time ages its answers by the video's clock, not the wall clock.
"""

from __future__ import annotations

import asyncio
import math
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from fractions import Fraction
from typing import Literal

from openspan03.clock import Clock

STREAM_FPS = 5
BEAT_MS = 1000 // STREAM_FPS
MIN_RATE_HZ = Fraction(1, 5)
MAX_RATE_HZ = Fraction(STREAM_FPS)
_RATE_DENOMINATOR = 1000  # rates are kept as exact fractions with this precision


def beat_of(t_media_ms: int) -> int:
    """The beat a media time falls in."""
    if t_media_ms < 0:
        raise ValueError("t_media_ms must not be negative")
    return t_media_ms // BEAT_MS


class Cadence:
    """How often one ask is evaluated, counted from `start_beat`."""

    def __init__(self, rate_hz: float, *, start_beat: int = 0) -> None:
        if not math.isfinite(rate_hz):
            raise ValueError("rate must be a finite number of Hz")
        rate = Fraction(rate_hz).limit_denominator(_RATE_DENOMINATOR)
        if not MIN_RATE_HZ <= rate <= MAX_RATE_HZ:
            raise ValueError(f"rate must be between {float(MIN_RATE_HZ)} and {float(MAX_RATE_HZ)} Hz")
        self.rate = rate
        self.start_beat = start_beat
        self._per_beat = rate / STREAM_FPS  # evaluations per beat, in (0, 1]

    def due(self, beat: int) -> bool:
        n = beat - self.start_beat
        if n < 0:
            return False
        return math.floor(n * self._per_beat) != math.floor((n - 1) * self._per_beat)


class AskSchedule:
    """The cadences of a stream's asks; `due(b)` lists the asks to evaluate at beat b."""

    def __init__(self) -> None:
        self._cadences: dict[str, Cadence] = {}

    def set(self, ask_id: str, rate_hz: float, *, start_beat: int = 0) -> None:
        """Add an ask or change its rate; its cadence (re)starts at `start_beat`."""
        self._cadences.pop(ask_id, None)
        self._cadences[ask_id] = Cadence(rate_hz, start_beat=start_beat)

    def remove(self, ask_id: str) -> None:
        self._cadences.pop(ask_id, None)

    def ask_ids(self) -> list[str]:
        return list(self._cadences)

    def due(self, beat: int) -> list[str]:
        return [ask_id for ask_id, cadence in self._cadences.items() if cadence.due(beat)]

    def demand_hz(self) -> Fraction:
        """Answers per second this stream asks for (shown against measured capacity)."""
        return sum((c.rate for c in self._cadences.values()), Fraction(0))


@dataclass(frozen=True, slots=True)
class BeatPlan:
    """What to do at one beat: asks to send to the model, asks whose answer is carried."""

    beat: int
    evaluate: tuple[str, ...]
    carry: tuple[str, ...]


def plan_beat(
    *,
    beat: int,
    due: Iterable[str],
    changed: bool,
    last_eval_ms: Mapping[str, int],
    now_ms: int,
    max_carry_s: float,
) -> BeatPlan:
    """Carry-forward decision for one beat.

    Nothing due: nothing to do. Frame unchanged and every due ask answered less than
    `max_carry_s` ago (media time): carry all of them. Otherwise evaluate every due ask,
    because the image is paid for once per beat and the others then cost little.
    """
    due_ids = tuple(due)
    if not due_ids:
        return BeatPlan(beat=beat, evaluate=(), carry=())
    max_carry_ms = max_carry_s * 1000.0

    def fresh(ask_id: str) -> bool:
        last = last_eval_ms.get(ask_id)
        return last is not None and now_ms - last < max_carry_ms

    if not changed and all(fresh(a) for a in due_ids):
        return BeatPlan(beat=beat, evaluate=(), carry=due_ids)
    return BeatPlan(beat=beat, evaluate=due_ids, carry=())


class LatestWinsQueue[T]:
    """Beats waiting for inference.

    Live sources (`live=True`) hold one item: putting a newer beat drops the queued older
    one and counts the drop, so a live stream never falls behind real time. Batch mode
    never drops: `put` waits while `maxsize` items are queued.
    """

    def __init__(self, *, live: bool, maxsize: int = 1) -> None:
        if maxsize < 1:
            raise ValueError("maxsize must be at least 1")
        self.live = live
        self._maxsize = 1 if live else maxsize
        self._items: deque[T] = deque()
        self._changed = asyncio.Condition()
        self.dropped = 0

    def __len__(self) -> int:
        return len(self._items)

    async def put(self, item: T) -> None:
        async with self._changed:
            if self.live:
                self.dropped += len(self._items)
                self._items.clear()
            else:
                await self._changed.wait_for(lambda: len(self._items) < self._maxsize)
            self._items.append(item)
            self._changed.notify_all()

    async def get(self) -> T:
        async with self._changed:
            await self._changed.wait_for(lambda: bool(self._items))
            item = self._items.popleft()
            self._changed.notify_all()
            return item


class RateMeter:
    """Effective answers per second over a sliding window of `window_s` seconds.

    Before a full window has passed, the rate is over the time elapsed since creation.
    """

    def __init__(self, clock: Clock, *, window_s: float = 10.0) -> None:
        if window_s <= 0:
            raise ValueError("window_s must be positive")
        self._clock = clock
        self._window = window_s
        self._start = clock.monotonic()
        self._events: deque[tuple[float, int]] = deque()
        self._total = 0

    def record(self, count: int = 1) -> None:
        if count < 0:
            raise ValueError("count must not be negative")
        self._events.append((self._clock.monotonic(), count))
        self._total += count

    def elapsed(self) -> float:
        """Seconds since the meter was made."""
        return self._clock.monotonic() - self._start

    def rate(self) -> float:
        now = self._clock.monotonic()
        while self._events and self._events[0][0] < now - self._window:
            self._total -= self._events.popleft()[1]
        span = min(self._window, now - self._start)
        if span <= 0:
            return 0.0
        return self._total / span


# --- what limits a stream's reading rate ------------------------------------------------------

LimitedBy = Literal["source", "cadence", "model", "scene", "none"]
LIMIT_WARMUP_S = 5.0  # a run younger than this has no rates worth judging
_LIMIT_SHARE = 0.85  # "gets what it asks for": at least this share of the demand (rates are noisy)
_LIMIT_SLACK_HZ = 0.1  # one reading in a 10 s window
_LIMIT_BUSY = 0.5  # "the model was busy for most of the interval": at least this share of the window


@dataclass(frozen=True, slots=True)
class LimitInputs:
    """Measured rates of one stream over the same sliding window."""

    live: bool
    age_s: float  # seconds since the run's meters started
    demand_hz: float  # what the asks' cadences want
    max_cadence_hz: float  # the fastest ask: the frame rate the source must deliver
    source_hz: float  # frames the source delivered
    answers_hz: float  # readings from the model
    carried_hz: float  # readings carried forward on unchanged frames
    miss_hz: float  # due asks the model made wait or lose (a failed or replaced beat, a late ask)
    busy_share: float = 1.0  # share of the window this stream's requests were out at the model


def limiting_factor(i: LimitInputs) -> LimitedBy:
    """What holds a stream's reading rate down, in this order:

    - `model`: the model was busy for most of the window (this stream's requests were out
      at least half the time, queueing for the shared model included) and due asks waited
      for it: a beat failed or was replaced, or an ask fell due on a frame that was replaced
      while a request was out. The only value that means overload. A model that idles
      between beats is never `model`, and neither is a frame replaced with nothing due.
    - `source`: the source delivers fewer frames per second than the fastest ask needs.
    - `cadence`: the stream gets the readings its asks ask for (the asks' rates are the limit).
    - `scene`: fewer fresh readings than asked because the picture did not change and
      the last readings were carried (`max_carry_s`).
    - `none`: nothing to judge (not live, still warming up, or no shortfall explained).
    """
    if not i.live or i.age_s < LIMIT_WARMUP_S:
        return "none"
    if i.miss_hz > 0 and i.busy_share >= _LIMIT_BUSY:
        return "model"
    if i.source_hz < _LIMIT_SHARE * i.max_cadence_hz - _LIMIT_SLACK_HZ:
        return "source"
    if i.answers_hz >= _LIMIT_SHARE * i.demand_hz - _LIMIT_SLACK_HZ:
        return "cadence"
    if i.carried_hz > 0:
        return "scene"
    return "none"
