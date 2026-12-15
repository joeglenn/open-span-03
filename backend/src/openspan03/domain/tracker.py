"""The per-ask tracker: one ask's state, streaks and what a reading does to them.

Pure and I/O-free: no clock, no store, no model. The stream runtime feeds it one
`Reading` per fresh answer and asks it for the debounced state, for an event's onset and
for `unsettled()`; the benchmark replays stored answers through the very same class
(`bench/spanbench/events.py`), so what is measured is what runs.
"""

from __future__ import annotations

import math
import re
from collections import deque
from dataclasses import dataclass, replace
from typing import Final

from openspan03.domain.aggregation import (
    BoolAggregator,
    BoolState,
    HysteresisConfig,
    MajorityAggregator,
    MedianAggregator,
)
from openspan03.domain.asks import (
    MAX_CADENCE_HZ,
    AskSpec,
    HysteresisAggregate,
    MajorityAggregate,
    MedianAggregate,
)

_COUNT = re.compile(r"\d+")
ABSTAIN_KEY: Final = "abstain"  # the "cannot tell" option the compiler adds to every ask
COUNT_CAP: Final = 11  # count keys are "0".."10" and "11_plus"
WAITING: Final = "waiting"  # a window ask whose window is not full yet
STALE_READINGS: Final = 4  # a slow ask is not stale before this many of its own beat intervals


def parse_count(key: str | None) -> int | None:
    """A count option key as a number: "11_plus" is 11; "abstain" is no value."""
    if key is None or key == ABSTAIN_KEY:
        return None
    if key == f"{COUNT_CAP}_plus":
        return COUNT_CAP
    match = _COUNT.match(key)
    return int(match.group()) if match else None


def count_key(n: int) -> str:
    """A count back to its option key (11 and more: "11_plus")."""
    return f"{COUNT_CAP}_plus" if n >= COUNT_CAP else str(n)


# A count ask drives its state from the detector's count. When the language model's readout
# puts at least this probability on the open-ended top bucket ("11_plus") and the detector's
# count lands in another option, the readout is used. 0.9: on a crowd of dozens (probe,
# backend/tests/live/test_count_readout_live.py) the readout put 1.00 on "11_plus" at 448, 672,
# 896 and 1344 px and 0.96 with the options in the opposite order, while the detector counted 1,
# 3 or 10. A readout that is unsure of the bucket (under 0.9) does not override a count.
OPEN_TOP_MIN_P = 0.9


@dataclass(slots=True)
class Reading:
    """One fresh answer to one ask: the option it settled on (None: abstained), the
    readout's confidence and the probability of every option by key."""

    answer: str | None
    confidence: float
    probs: dict[str, float]
    covered_mass: float | None = None
    route: str | None = None
    readable: bool = True  # False: too little of the probability mass was read (low coverage)


def p_on(reading: Reading | None, spec: AskSpec, key: str = "yes") -> float | None:
    """What a bool reading says about `key` (yes unless a latch watches for no): its
    probability against the other of yes and no, "cannot tell" left out. None is no
    information: nothing readable, no yes or no mass at all, or a pair no more confident
    than the ask's `abstain_below` (the model could not choose between them)."""
    if reading is None or not reading.readable:
        return None
    yes, no = reading.probs.get("yes", 0.0), reading.probs.get("no", 0.0)
    total = yes + no
    if total <= 0.0:
        return None
    p = (yes if key == "yes" else no) / total
    if max(p, 1.0 - p) < spec.abstain_below:
        return None
    return p


Aggregator = BoolAggregator | MajorityAggregator | MedianAggregator


class AskTracker:
    """One ask's aggregation and event bookkeeping within a run.

    Bool asks (hysteresis): a reading is p(yes) against p(no) (`p_on`); one with no
    information neither advances nor resets a streak; the state turns on at once on a
    confident yes and off after a duration of confident no (see `BoolAggregator`); and a
    state with no informative reading for `stale_s` is shown as "unknown" (`state`).

    Latched bool asks ("has the motorcycle left?") feed p(latch.on) to the latching
    aggregator, and arm only once a non-latching twin, fed p(yes), has been
    `latch.after` (the motorcycle was in view); until then the ask reads "off".
    """

    def __init__(self, ask_id: str, spec: AskSpec) -> None:
        self.id = ask_id
        self.spec = spec
        agg = spec.aggregate
        self.agg: Aggregator
        self.cfg: HysteresisConfig | None = None
        self.latch = spec.latch
        self.armed = True
        self.arming: BoolAggregator | None = None
        if isinstance(agg, HysteresisAggregate):
            self.cfg = agg.config()
            if self.cfg.stale_s is not None:  # an ask at 0.2 Hz hears from the model every 5 s
                stale_s = max(self.cfg.stale_s, STALE_READINGS / spec.cadence_hz)
                self.cfg = replace(self.cfg, stale_s=stale_s)
            self.agg = BoolAggregator(self.cfg)
            exit_readings = (
                self.cfg.exit_beats
                if self.cfg.exit_s is None
                else math.ceil(self.cfg.exit_s * MAX_CADENCE_HZ) + 1
            )
            depth = max(self.cfg.enter_beats, exit_readings)
            if self.latch is not None and self.latch.after is not None:
                self.armed = False
                self.arming = BoolAggregator(replace(self.cfg, latch=False))
        elif isinstance(agg, MajorityAggregate):
            self.agg = MajorityAggregator(agg.config())
            depth = agg.window
        else:
            assert isinstance(agg, MedianAggregate)  # noqa: S101  # the union is closed
            self.agg = MedianAggregator(agg.config())
            depth = agg.window
        self.history: deque[tuple[int, object]] = deque(maxlen=max(depth, 1) * 4 + 8)
        self.established = False  # a state was reached once (the baseline is no event)
        self.last: Reading | None = None
        self.last_eval_ms: int | None = None
        self.now_ms: int | None = None  # media time of the latest beat seen
        self.info_ms: int | None = None  # media time of the latest reading with information

    # --- state ------------------------------------------------------------------------

    def core_state(self) -> str | None:
        """The debounced state itself (what changes are events of)."""
        value = self.agg.state
        if value is None:
            return None
        if isinstance(value, BoolState):
            return value.value
        if isinstance(self.agg, MedianAggregator) and isinstance(value, int):
            return count_key(value)
        return str(value)

    def state(self) -> str | None:
        """The state to show: the debounced one, or "unknown" once a bool ask has had no
        reading with information for `stale_s` (a latch that fired stays fired). The
        state underneath is untouched, so this is no state change and no event."""
        value = self.core_state()
        if value in (BoolState.ON.value, BoolState.OFF.value) and self.is_stale():
            return BoolState.UNKNOWN.value
        return value

    def is_stale(self) -> bool:
        """A state ask has gone more than `stale_s` without a reading that says anything."""
        cfg = self.cfg
        if cfg is None or cfg.stale_s is None or cfg.latch:
            return False
        if self.now_ms is None or self.info_ms is None:
            return False
        return self.now_ms - self.info_ms > cfg.stale_s * 1000

    def tick(self, t_ms: int) -> None:
        """Time passes (a beat in which the ask was not evaluated)."""
        self.now_ms = t_ms if self.now_ms is None else max(self.now_ms, t_ms)

    def carry(self, t_ms: int) -> None:
        """A beat that carried the last answer: it feeds no streak, but an answer that had
        information still holds on an unchanged frame."""
        self.tick(t_ms)
        if self.informative(self.last):
            self.info_ms = t_ms

    def informative(self, answer: Reading | None) -> bool:
        """Does this reading say anything to this ask?"""
        if isinstance(self.agg, BoolAggregator):
            return self._p_main(answer) is not None
        return answer is not None and answer.answer is not None

    # --- readings ---------------------------------------------------------------------

    def _p(self, answer: Reading | None, key: str = "yes") -> float | None:
        return p_on(answer, self.spec, key)

    def _p_main(self, answer: Reading | None) -> float | None:
        """What the bool aggregator is fed: p(latch.on) for latched asks, 0 until armed."""
        p = self._p(answer, self.latch.on if self.latch is not None else "yes")
        if p is not None and not self.armed:
            return 0.0
        return p

    def signal(self, answer: Reading | None) -> object:
        """What the aggregator sees, reduced to a comparable value (for event onsets)."""
        if isinstance(self.agg, BoolAggregator):
            assert self.cfg is not None  # noqa: S101
            p = self._p_main(answer)
            if p is None:
                return None
            return "on" if p >= self.cfg.enter_p else "off" if p <= self.cfg.exit_p else None
        if answer is None or answer.answer is None:
            return None
        if isinstance(self.agg, MedianAggregator):
            n = parse_count(answer.answer)
            return None if n is None else count_key(n)
        return answer.answer

    def _arm(self, t_ms: int, answer: Reading | None) -> None:
        if self.armed or self.arming is None or self.latch is None or self.latch.after is None:
            return
        self.arming.update(self._p(answer), t_ms)
        wanted = BoolState.ON if self.latch.after == "yes" else BoolState.OFF
        if self.arming.state is wanted:
            self.armed = True

    def feed(self, t_ms: int, answer: Reading | None) -> tuple[str | None, str] | None:
        """Update the aggregator with a fresh reading; (previous, new) state on a change."""
        before = self.core_state()
        self.tick(t_ms)
        was_armed = self.armed
        self._arm(t_ms, answer)
        if not was_armed and self.armed:
            self.history.clear()  # onsets count from the arming
        signal = self.signal(answer)
        if isinstance(self.agg, BoolAggregator):
            p = self._p_main(answer)
            if p is not None:
                self.info_ms = t_ms
                self.history.append((t_ms, signal))  # no information leaves no mark
            changed = self.agg.update(p, t_ms) is not None
        elif isinstance(self.agg, MajorityAggregator):
            self.history.append((t_ms, signal))
            changed = self.agg.update(None if answer is None else answer.answer) is not None
        else:
            self.history.append((t_ms, signal))
            changed = self.agg.update(None if answer is None else parse_count(answer.answer)) is not None
        after = self.core_state()
        if not changed or after is None:
            return None
        return before, after

    def unsettled(self) -> bool:
        """The last fresh answer points away from the current state: a streak toward a
        change has begun. Such an ask is evaluated again rather than carried, so a change
        always rests on fresh readings (a carried answer is the same reading repeated)."""
        signal = self.signal(self.last)
        return signal is not None and signal != self.core_state()

    def onset(self, state: str, now_ms: int) -> int:
        """Media time the new state began: the start of the run of beats showing it."""
        start = now_ms
        for t_ms, signal in reversed(self.history):
            if signal != state:
                break
            start = t_ms
        return start

    def is_baseline(self, previous: str | None) -> bool:
        """The first state an ask settles in is no event, except a bool ask that starts ON."""
        if self.established:
            return False
        if isinstance(self.agg, BoolAggregator):
            return previous == BoolState.UNKNOWN.value and self.core_state() == BoolState.OFF.value
        return previous is None

    def prime(self, state: str | None) -> None:
        """Resume: bring a fresh aggregator to a stored state."""
        if state is None or state in (BoolState.UNKNOWN.value, WAITING):
            return
        if isinstance(self.agg, BoolAggregator):
            on = state == BoolState.ON.value
            self.agg.force(BoolState.ON if on else BoolState.OFF)
            self.armed = self.armed or on  # a latch that fired was armed
        elif isinstance(self.agg, MajorityAggregator):
            cfg_m = self.spec.aggregate
            assert isinstance(cfg_m, MajorityAggregate)  # noqa: S101
            for _ in range(cfg_m.min_votes):
                self.agg.update(state)
        else:
            count = parse_count(state)
            if count is not None:
                self.agg.update(count)
        self.established = True


def readout_overrides_detector(spec: AskSpec, readout: Reading | None, detector: Reading) -> bool:
    """True when a count ask should take the language model's readout, not the detector's count:
    the readout's answer is the open-ended top bucket with probability of at least
    OPEN_TOP_MIN_P, and the detector's count maps to a different option. Ordinary small counts
    never qualify."""
    top = count_key(COUNT_CAP)
    if readout is None or readout.answer != top or detector.answer == top:
        return False
    if top not in {o.key for o in spec.options}:
        return False
    return readout.probs.get(top, 0.0) >= OPEN_TOP_MIN_P
