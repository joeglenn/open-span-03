"""Temporal aggregation: raw per-beat answers to a debounced state (plan 2.5, 8.2)."""

from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass
from enum import StrEnum
from statistics import median_low


class BoolState(StrEnum):
    UNKNOWN = "unknown"
    OFF = "off"
    ON = "on"


@dataclass(frozen=True, slots=True)
class HysteresisConfig:
    enter_p: float = 0.70  # p(yes) at or above this is a positive beat
    exit_p: float = 0.40  # p(yes) at or below this is a negative beat
    enter_beats: int = 2  # consecutive positive readings needed to switch ON
    exit_beats: int = 3  # consecutive negative readings needed to switch OFF (exit_s unset)
    latch: bool = False  # True: once ON it stays ON until reset() ("has X happened?")
    exit_s: float | None = None  # switch OFF after this many seconds of negative readings
    stale_s: float | None = None  # a gap without a reading longer than this breaks a streak

    def __post_init__(self) -> None:
        if not 0.0 <= self.exit_p < self.enter_p <= 1.0:
            raise ValueError("need 0 <= exit_p < enter_p <= 1")
        if self.enter_beats < 1 or self.exit_beats < 1:
            raise ValueError("beat counts must be >= 1")
        for name in ("exit_s", "stale_s"):
            value = getattr(self, name)
            if value is not None and not value > 0.0:
                raise ValueError(f"{name} must be a positive number of seconds")


@dataclass(frozen=True, slots=True)
class Transition:
    previous: BoolState
    current: BoolState


class BoolAggregator:
    """Debounced yes/no state.

    A reading is p(yes). No information (None: the model abstained, or was not sure
    enough) neither advances nor resets a streak. A reading between exit_p and enter_p
    is information that points nowhere: it resets both streaks. The state turns ON after
    `enter_beats` readings at or above enter_p in a row, and OFF after readings at or
    below exit_p in a row for `exit_s` seconds (`t_ms` of each reading; the first one
    starts the clock, so it holds at any cadence) or, with no exit_s, for `exit_beats`
    readings. With `stale_s`, a gap without any reading longer than that breaks both
    streaks: readings that far apart are not "in a row".
    """

    def __init__(self, config: HysteresisConfig | None = None) -> None:
        self._cfg = config or HysteresisConfig()
        self._state = BoolState.UNKNOWN
        self._pos = 0
        self._neg = 0
        self._neg_since: int | None = None
        self._last_ms: int | None = None

    @property
    def state(self) -> BoolState:
        return self._state

    def reset(self) -> None:
        self._state = BoolState.UNKNOWN
        self._clear()
        self._last_ms = None

    def force(self, state: BoolState) -> None:
        """Set the state (resume from a stored one); the streaks begin again."""
        self._state = state
        self._clear()
        self._last_ms = None

    def _clear(self) -> None:
        self._pos = self._neg = 0
        self._neg_since = None

    def update(self, p_yes: float | None, t_ms: int | None = None) -> Transition | None:
        cfg = self._cfg
        if p_yes is not None and not 0.0 <= p_yes <= 1.0:
            raise ValueError("p_yes must be within [0, 1]")
        if cfg.exit_s is not None and t_ms is None and p_yes is not None:
            raise ValueError("t_ms is needed when the exit is a duration (exit_s)")
        if p_yes is None:
            return None  # no information
        if (
            cfg.stale_s is not None
            and t_ms is not None
            and self._last_ms is not None
            and t_ms - self._last_ms > cfg.stale_s * 1000
        ):
            self._clear()
        self._last_ms = t_ms
        if cfg.exit_p < p_yes < cfg.enter_p:
            self._clear()
            return None
        return self._positive() if p_yes >= cfg.enter_p else self._negative(t_ms)

    def _positive(self) -> Transition | None:
        self._pos, self._neg, self._neg_since = self._pos + 1, 0, None
        if self._state is not BoolState.ON and self._pos >= self._cfg.enter_beats:
            return self._switch(BoolState.ON)
        return None

    def _negative(self, t_ms: int | None) -> Transition | None:
        self._neg, self._pos = self._neg + 1, 0
        if self._neg_since is None:
            self._neg_since = t_ms
        if self._state is BoolState.ON and self._cfg.latch:
            return None
        if self._state is not BoolState.OFF and self._exit_reached(t_ms):
            return self._switch(BoolState.OFF)
        return None

    def _exit_reached(self, t_ms: int | None) -> bool:
        cfg = self._cfg
        if cfg.exit_s is None:
            return self._neg >= cfg.exit_beats
        if t_ms is None or self._neg_since is None:  # unreachable: checked in update
            return False
        return t_ms - self._neg_since >= cfg.exit_s * 1000

    def _switch(self, new: BoolState) -> Transition:
        transition = Transition(previous=self._state, current=new)
        self._state = new
        return transition


# --- Majority over a short window, for choice asks -------------------------------


@dataclass(frozen=True, slots=True)
class MajorityConfig:
    window: int = 5  # last N beats; abstentions (None) take a slot but cast no vote
    min_votes: int = 3  # votes an option needs within the window to become the state

    def __post_init__(self) -> None:
        if self.window < 1:
            raise ValueError("window must be >= 1")
        if not 1 <= self.min_votes <= self.window:
            raise ValueError("need 1 <= min_votes <= window")


@dataclass(frozen=True, slots=True)
class ChoiceTransition:
    previous: str | None
    current: str


class MajorityAggregator:
    """Debounced choice state: the option key with at least min_votes in the last
    window beats. With no such key, or a tie, the state stays as it is."""

    def __init__(self, config: MajorityConfig | None = None) -> None:
        self._cfg = config or MajorityConfig()
        self._window: deque[str | None] = deque(maxlen=self._cfg.window)
        self._state: str | None = None

    @property
    def state(self) -> str | None:
        return self._state

    def reset(self) -> None:
        self._window.clear()
        self._state = None

    def update(self, answer: str | None) -> ChoiceTransition | None:
        self._window.append(answer)
        votes = Counter(key for key in self._window if key is not None)
        leaders = [key for key, n in votes.items() if n >= self._cfg.min_votes]
        if len(leaders) != 1:
            return None
        winner = leaders[0]
        if winner == self._state:
            return None
        transition = ChoiceTransition(previous=self._state, current=winner)
        self._state = winner
        return transition


# --- Median over a short window, for count asks ----------------------------------


@dataclass(frozen=True, slots=True)
class MedianConfig:
    window: int = 5  # last N beats; abstentions (None) take a slot but give no value

    def __post_init__(self) -> None:
        if self.window < 1:
            raise ValueError("window must be >= 1")


@dataclass(frozen=True, slots=True)
class CountTransition:
    previous: int | None
    current: int


class MedianAggregator:
    """Count state: the (lower) median of the counts in the last window beats.
    A window with only abstentions keeps the state as it is."""

    def __init__(self, config: MedianConfig | None = None) -> None:
        self._cfg = config or MedianConfig()
        self._window: deque[int | None] = deque(maxlen=self._cfg.window)
        self._state: int | None = None

    @property
    def state(self) -> int | None:
        return self._state

    def reset(self) -> None:
        self._window.clear()
        self._state = None

    def update(self, count: int | None) -> CountTransition | None:
        if count is not None and count < 0:
            raise ValueError("count must be >= 0")
        self._window.append(count)
        values = [c for c in self._window if c is not None]
        if not values:
            return None
        median = median_low(values)
        if median == self._state:
            return None
        transition = CountTransition(previous=self._state, current=median)
        self._state = median
        return transition
