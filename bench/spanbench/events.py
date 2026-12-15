"""Event-level scoring: replay the product's debounced yes/no state over 5 fps beats.

The product never reports a single frame. Each bool ask is evaluated on the beats its
cadence makes due, unless the frame is unchanged, the last answer fresh and the ask
settled (then the answer is carried and not fed); each fresh answer goes through the
runtime's abstain rule into the ask's hysteresis aggregator. This module replays that
loop with the runtime's own pieces (`AskTracker`, `plan_beat`, `Cadence`, the change
gate) over stored per-beat answers, then scores the state against interval labels
(bench/labels/events-*.jsonl):

* event recall: a positive interval counts as found if the state is on for any beat
  inside it, and separately if it is on for at least half of its beats;
* detection delay: first on-beat inside the interval minus its start (found ones);
* false alarms: maximal runs of on-beats that touch a negative span and no positive;
  per hour of negative footage;
* state flips (on <-> off) per hour of scored footage;
* frame-level accuracy of the debounced state and of the raw single-frame answer on
  the same beats (beats inside positive or negative spans only).

`unknown` (not enough beats yet) counts as not on. Intervals are half-open [s, e) ms.
"""

from __future__ import annotations

import copy
import itertools
import math
import random
import statistics
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from openspan03.domain.ask_rules import ABSTAIN_BELOW, CADENCE_HZ
from openspan03.domain.asks import AskOption, AskSpec, HysteresisAggregate, Sensitivity
from openspan03.domain.change import ChangeGate
from openspan03.domain.scheduling import BEAT_MS, Cadence, plan_beat

from openspan03.domain.tracker import AskTracker, Reading, p_on
from openspan03.services.stream_runtime import RuntimeConfig

__all__ = ["BEAT_MS"]

MAX_CARRY_S = RuntimeConfig().max_carry_s


# --- settings and answers --------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Setting:
    """One state-machine setting. Defaults are the product's (see PRODUCT).

    The state machine itself is the product's `AskTracker`; a setting only says how it is
    configured (the ask's aggregate and `abstain_below`) plus the cadence and `ma`.
    """

    enter_p: float = HysteresisAggregate().enter_p
    exit_p: float = HysteresisAggregate().exit_p
    enter_beats: int = HysteresisAggregate().enter_beats
    exit_s: float | None = HysteresisAggregate().exit_s  # None: exit_beats readings
    exit_beats: int = HysteresisAggregate().exit_beats
    stale_s: float | None = HysteresisAggregate().stale_s
    sensitivity: Sensitivity = "responsive"
    ma: int = 1  # moving average over the last N informative p(yes) (1 = none; not in the product)
    cadence_hz: float = CADENCE_HZ["bool"]  # the rate of the saved rows
    abstain_below: float = ABSTAIN_BELOW
    # Reduced reading rate made from the saved rows: keep the first `keep` of every `period`
    # due beats (1/1 = all, 1/2 = every second, 1/3 = every third, 2/3 = two of three).
    keep: int = 1
    period: int = 1

    @property
    def rate_hz(self) -> float:
        """Average readings per second after the subsampling (2/3 of the beats are not even)."""
        return self.cadence_hz * self.keep / self.period

    def aggregate(self) -> HysteresisAggregate:
        return HysteresisAggregate(
            enter_p=self.enter_p,
            exit_p=self.exit_p,
            enter_beats=self.enter_beats,
            exit_s=self.exit_s,
            exit_beats=self.exit_beats,
            stale_s=self.stale_s,
            sensitivity=self.sensitivity,
        )

    def name(self) -> str:
        exit_ = f"{self.exit_s:g}s" if self.exit_s is not None else f"x{self.exit_beats}"
        return (
            f"in>={self.enter_p:g}x{self.enter_beats} out<={self.exit_p:g} {exit_}"
            f" floor{self.abstain_below:g} ma{self.ma} {self.rate_hz:.2f}Hz"
            f"{'' if self.sensitivity == 'responsive' else ' ' + self.sensitivity}"
        )


PRODUCT = Setting()


@dataclass(frozen=True, slots=True)
class Answer:
    """One evaluated answer: p(yes), p(no), the readout's top confidence, whether the top
    option was "cannot tell" (or not yes/no), and whether too little mass was read."""

    p_yes: float
    p_no: float
    confidence: float
    abstain: bool
    low_mass: bool = False

    def raw(self) -> str:
        """The single-frame answer of round 1/2: yes or no, whichever is more probable."""
        return "yes" if self.p_yes > self.p_no else "no"

    def reading(self, abstain_below: float, p_yes: float | None = None) -> Reading:
        """The product's `Reading` of this answer (StreamRuntime._answer). `p_yes` replaces
        the pair's probabilities (a moving average); "cannot tell" keeps what is left."""
        yes, no = (self.p_yes, self.p_no) if p_yes is None else (p_yes, 1.0 - p_yes)
        cannot = max(0.0, 1.0 - yes - no)
        key: str | None = "yes" if yes >= no else "no"
        if self.abstain or self.low_mass or self.confidence < abstain_below:
            key = None
        return Reading(
            answer=key,
            confidence=self.confidence,
            probs={"yes": yes, "no": no, "abstain": cannot},
            readable=not self.low_mass,
        )


def answer_from_probs(probs: Mapping[str, float], low_mass: bool = False) -> Answer:
    """Answer from keyed readout probabilities ({"yes", "no"[, "abstain"]})."""
    top = max(probs, key=probs.__getitem__)
    return Answer(
        p_yes=probs.get("yes", 0.0),
        p_no=probs.get("no", 0.0),
        confidence=probs[top],
        abstain=top not in ("yes", "no"),
        low_mass=low_mass,
    )


def informative(a: Answer, setting: Setting) -> bool:
    """Does the product read anything from this answer (`tracker.p_on`)?"""
    return p_on(a.reading(setting.abstain_below), ask_spec(setting)) is not None


# --- the beat plan and the replay ----------------------------------------------------------


CHANGE_WINDOW = 10  # beats: a reference older than max_carry_s is never carried from


def change_masks(grays: Sequence[Any], window: int = CHANGE_WINDOW) -> list[int]:
    """Per beat i, bit k-1 set when frame i counts as changed against frame i-k
    (ChangeGate.pair: the runtime's gate with frame i-k as the last evaluated one)."""
    out: list[int] = []
    for i, cur in enumerate(grays):
        mask = 0
        for k in range(1, min(window, i) + 1):
            if ChangeGate.pair(grays[i - k], cur).changed:
                mask |= 1 << (k - 1)
        out.append(mask)
    return out


def _changed(masks: Sequence[int], i: int, ref: int | None) -> bool:
    if ref is None:
        return True  # the first frame is always changed
    k = i - ref
    if k > CHANGE_WINDOW:
        return True  # outside the stored window; the answer is stale by then anyway
    return bool(masks[i] >> (k - 1) & 1)


def ask_spec(setting: Setting) -> AskSpec:
    """A bool ask as the rule compiler builds it, with the setting's aggregate."""
    return AskSpec(
        kind="bool",
        probe="Is it so?",
        options=[
            AskOption(label="A", key="yes", description="Yes."),
            AskOption(label="B", key="no", description="No."),
            AskOption(label="C", key="abstain", description="Cannot tell."),
        ],
        cadence_hz=setting.rate_hz,
        aggregate=setting.aggregate(),
        abstain_below=setting.abstain_below,
    )


@dataclass(slots=True)
class Replay:
    states: dict[str, list[str]]  # per ask: state after each beat
    evaluated: list[bool]  # beat sent to the model
    missing: int  # evaluated beats without a stored answer (fed as lost)
    # per ask: the state-change events the runtime would store (previous, new, start ms),
    # without escalation: the first state an ask settles in is no event
    events: dict[str, list[tuple[str | None, str, int]]] = field(default_factory=dict)


Confirm = Callable[[str, int, str], "bool | None"]  # (ask id, beat index, new state) -> verdict
REJECT_COOLDOWN_S = RuntimeConfig().reject_cooldown_s


def replay_clip(
    answers: Mapping[str, Sequence[Answer | None]],
    masks: Sequence[int],
    t_ms: Sequence[int],
    setting: Setting,
    max_carry_s: float = MAX_CARRY_S,
    confirm: Confirm | None = None,
) -> Replay:
    """The runtime's beat loop for one stream with the given asks (StreamRuntime._beat
    and _aggregate): due asks by cadence, carry when the frame is unchanged, the answer
    fresh and the ask settled (`AskTracker.unsettled`), carried beats not fed, every
    evaluated answer fed to the ask's own `AskTracker`. `ma` > 1 averages p(yes) over
    the last informative answers first (not in the product). `confirm` stands for the deep
    model's check of a change into \"on\" (`StreamRuntime._on_change`, inline form): a
    rejected change is rolled back and the same change is held back for the reject cooldown;
    it is called on the beat of the change."""
    spec = ask_spec(setting)
    holds: dict[str, tuple[str, int]] = {}
    asks = {aid: AskTracker(aid, spec) for aid in answers}
    hist = {aid: deque[float](maxlen=setting.ma) for aid in answers}
    cadence = Cadence(setting.cadence_hz, start_beat=t_ms[0] // BEAT_MS if t_ms else 0)
    ref: int | None = None
    out = Replay(
        states={aid: [] for aid in answers},
        evaluated=[],
        missing=0,
        events={aid: [] for aid in answers},
    )
    n_due = 0  # due beats of the saved rate so far: the subsampling keeps some of them
    for i, t in enumerate(t_ms):
        beat = t // BEAT_MS
        due = []
        if cadence.due(beat):
            if n_due % setting.period < setting.keep:
                due = list(asks)
            n_due += 1
        plan = plan_beat(
            beat=beat,
            due=due,
            changed=_changed(masks, i, ref),
            last_eval_ms={
                aid: a.last_eval_ms
                for aid, a in asks.items()
                if a.last_eval_ms is not None and not a.unsettled()
            },
            now_ms=t,
            max_carry_s=max_carry_s,
        )
        if plan.evaluate:
            ref = i
        for ask in asks.values():
            ask.tick(t)
        for aid in plan.evaluate:
            raw = answers[aid][i]
            if raw is None:
                out.missing += 1
            reading = None if raw is None else raw.reading(setting.abstain_below)
            if raw is not None and reading is not None and setting.ma > 1:
                p = p_on(reading, spec)
                if p is not None:
                    hist[aid].append(p)
                    reading = raw.reading(setting.abstain_below, sum(hist[aid]) / len(hist[aid]))
            ask = asks[aid]
            ask.last = reading
            ask.last_eval_ms = t
            before = copy.deepcopy(ask.agg) if confirm is not None else None
            change = ask.feed(t, reading)
            if change is not None:  # StreamRuntime._on_change
                held = holds.get(aid)
                if before is not None and held is not None and held[0] == change[1] and t < held[1]:
                    ask.agg = before  # rejected a moment ago: held back
                    continue
                if not ask.is_baseline(change[0]):
                    if confirm is not None and change[1] == "on" and confirm(aid, i, "on") is False:
                        ask.agg = before
                        holds[aid] = ("on", t + int(REJECT_COOLDOWN_S * 1000))
                        continue
                    out.events[aid].append((change[0], change[1], ask.onset(change[1], t)))
                ask.established = True
        for aid in plan.carry:
            asks[aid].carry(t)
        out.evaluated.append(bool(plan.evaluate))
        for aid, a in asks.items():
            out.states[aid].append(a.state() or "unknown")
    return out


def latest_raw(answers: Sequence[Answer | None]) -> list[str]:
    """Single-frame answer per beat: the model's answer on the latest asked beat."""
    out: list[str] = []
    last = "no"
    for a in answers:
        if a is not None:
            last = a.raw()
        out.append(last)
    return out


# --- truth and scoring ---------------------------------------------------------------------


def _inside(spans: Sequence[Sequence[int]], t: int) -> bool:
    return any(s <= t < e for s, e in spans)


def truth_at(label: Mapping[str, Any], t_ms: int) -> str | None:
    if _inside(label["positives"], t_ms):
        return "yes"
    if _inside(label["negatives"], t_ms):
        return "no"
    return None


@dataclass(frozen=True, slots=True)
class Counts:
    tp: int = 0
    fp: int = 0
    tn: int = 0
    fn: int = 0

    def __add__(self, other: Counts) -> Counts:
        return Counts(
            self.tp + other.tp, self.fp + other.fp, self.tn + other.tn, self.fn + other.fn
        )

    @property
    def n(self) -> int:
        return self.tp + self.fp + self.tn + self.fn

    def acc(self) -> float:
        return (self.tp + self.tn) / self.n if self.n else math.nan

    def balanced(self) -> float:
        pos, neg = self.tp + self.fn, self.tn + self.fp
        if not pos or not neg:
            return math.nan
        return (self.tp / pos + self.tn / neg) / 2


def _count(pairs: Sequence[tuple[str, bool]]) -> Counts:
    tp = sum(1 for t, p in pairs if t == "yes" and p)
    fn = sum(1 for t, p in pairs if t == "yes" and not p)
    fp = sum(1 for t, p in pairs if t == "no" and p)
    tn = sum(1 for t, p in pairs if t == "no" and not p)
    return Counts(tp=tp, fp=fp, tn=tn, fn=fn)


@dataclass(frozen=True, slots=True)
class EventScore:
    start_ms: int
    end_ms: int
    found: bool
    overlap: float  # share of the interval's beats with the state on
    delay_ms: int | None


@dataclass(frozen=True, slots=True)
class ClipScore:
    clip_id: str
    label_id: str
    events: tuple[EventScore, ...]
    false_alarms: int
    fa_starts: tuple[int, ...]  # start ms of each false-alarm run
    neg_ms: int
    flips: int
    dur_ms: int
    state: Counts
    raw: Counts
    extra: dict[str, Any] = field(default_factory=dict)

    def with_clip(self, clip_id: str) -> ClipScore:
        return replace(self, clip_id=clip_id)


def score_clip(
    label: Mapping[str, Any], t_ms: Sequence[int], states: Sequence[str], raws: Sequence[str]
) -> ClipScore:
    if not len(t_ms) == len(states) == len(raws):
        raise ValueError("t_ms, states and raws differ in length")
    on = [s == "on" for s in states]
    truths = [truth_at(label, t) for t in t_ms]
    evs: list[EventScore] = []
    for s, e in label["positives"]:
        idx = [i for i, t in enumerate(t_ms) if s <= t < e]
        if not idx:
            continue
        hits = [i for i in idx if on[i]]
        evs.append(
            EventScore(
                start_ms=s,
                end_ms=e,
                found=bool(hits),
                overlap=len(hits) / len(idx),
                delay_ms=(t_ms[hits[0]] - s) if hits else None,
            )
        )
    fa_starts: list[int] = []
    i = 0
    while i < len(on):
        if not on[i]:
            i += 1
            continue
        j = i
        while j < len(on) and on[j]:
            j += 1
        run = range(i, j)
        if not any(truths[k] == "yes" for k in run) and any(truths[k] == "no" for k in run):
            fa_starts.append(t_ms[i])
        i = j
    flips = sum(
        1 for a, b in itertools.pairwise(states) if a != b and a != "unknown" and b != "unknown"
    )
    flips += sum(1 for a, b in itertools.pairwise(states) if a == "unknown" and b == "on")
    scored = [(t, i) for i, t in enumerate(truths) if t is not None]
    return ClipScore(
        clip_id=str(label["clip_id"]),
        label_id=str(label["id"]),
        events=tuple(evs),
        false_alarms=len(fa_starts),
        fa_starts=tuple(fa_starts),
        neg_ms=sum(BEAT_MS for t in truths if t == "no"),
        flips=flips,
        dur_ms=len(t_ms) * BEAT_MS,
        state=_count([(t, on[i]) for t, i in scored]),
        raw=_count([(t, raws[i] == "yes") for t, i in scored]),
    )


def _quantile(values: Sequence[float], q: float) -> float:
    if not values:
        return math.nan
    xs = sorted(values)
    pos = (len(xs) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def metrics(scores: Sequence[ClipScore]) -> dict[str, float]:
    evs = [e for s in scores for e in s.events]
    found = [e for e in evs if e.found]
    delays = [e.delay_ms / 1000 for e in found if e.delay_ms is not None]
    neg_h = sum(s.neg_ms for s in scores) / 3.6e6
    dur_h = sum(s.dur_ms for s in scores) / 3.6e6
    state = sum((s.state for s in scores), Counts())
    raw = sum((s.raw for s in scores), Counts())
    nan = math.nan
    return {
        "events": float(len(evs)),
        "recall_any": len(found) / len(evs) if evs else nan,
        "recall_50": sum(1 for e in evs if e.overlap >= 0.5) / len(evs) if evs else nan,
        "delay_median_s": statistics.median(delays) if delays else nan,
        "delay_p90_s": _quantile(delays, 0.9),
        "neg_h": neg_h,
        "false_alarms": float(sum(s.false_alarms for s in scores)),
        "fa_per_h": sum(s.false_alarms for s in scores) / neg_h if neg_h else nan,
        "flips_per_h": sum(s.flips for s in scores) / dur_h if dur_h else nan,
        "beats": float(state.n),
        "acc_state": state.acc(),
        "bal_state": state.balanced(),
        "acc_raw": raw.acc(),
        "bal_raw": raw.balanced(),
    }


def bootstrap(
    scores: Sequence[ClipScore],
    metric: str,
    n: int = 2000,
    seed: int = 0,
    fn: Callable[[Sequence[ClipScore]], dict[str, float]] = metrics,
) -> tuple[float, float]:
    """95 % percentile interval of a metric, resampling whole clips with replacement."""
    by_clip: dict[str, list[ClipScore]] = {}
    for s in scores:
        by_clip.setdefault(s.clip_id, []).append(s)
    clips = list(by_clip.values())
    if not clips:
        return math.nan, math.nan
    rng = random.Random(seed)
    vals: list[float] = []
    for _ in range(n):
        sample = [s for _ in clips for s in rng.choice(clips)]
        v = fn(sample)[metric]
        if not math.isnan(v):
            vals.append(v)
    return _quantile(vals, 0.025), _quantile(vals, 0.975)
