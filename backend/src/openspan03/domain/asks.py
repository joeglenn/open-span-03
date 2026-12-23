"""AskSpec: a plain-English question compiled into something the engine can run (plan 2.4).

Validation and clamps live here, so every spec that reaches the engine is runnable,
whether it came from the heuristic compiler, the deep model or the user.
Timeline rows store option keys, never letters, so option lists can grow.
"""

from __future__ import annotations

import math
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)

from openspan03.domain.aggregation import HysteresisConfig, MajorityConfig, MedianConfig
from openspan03.domain.readout import Readout

MIN_CADENCE_HZ = 0.2
MAX_CADENCE_HZ = 5.0
MIN_OPTIONS = 2
MAX_OPTIONS = 24
DEFAULT_WINDOW_S = 30.0
MAX_WINDOW_S = 600.0

AskKind = Literal["bool", "choice", "count", "window"]
ContextPolicy = Literal["frame", "pair", "strip"]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class AskOption(_Frozen):
    label: Annotated[str, Field(pattern=r"^[A-Z]$")]  # the letter the model answers with
    key: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_+-]{0,39}$")]  # what gets stored
    description: Annotated[str, Field(max_length=300)] = ""


# The yes/no debounce defaults (docs/asks.md, docs/benchmarks/phase0-events.md): a fast
# enter on one confident reading, a slow exit by duration, no information (an abstaining or
# unsure reading) neither advancing nor resetting a streak.
DEFAULT_ENTER_P = 0.5
DEFAULT_EXIT_P = 0.1
DEFAULT_ENTER_BEATS = 1
DEFAULT_EXIT_S = 4.5
DEFAULT_STALE_S = 10.0
MAX_EXIT_S = 300.0
# What a stored spec had before these defaults. A hysteresis aggregate that spells out
# exactly these four numbers, without exit_s, is an unedited stored default and reads as the
# new defaults; any other numbers are a user's choice and keep their meaning (exit by count).
_LEGACY_DEFAULTS = {"enter_p": 0.70, "exit_p": 0.40, "enter_beats": 2, "exit_beats": 3}
# A latched ask ("has X happened?") cannot be undone by the next frame: it keeps a stricter
# enter than a state ask (unmeasured: the benchmark covered state asks only).
LATCH_ENTER_P = 0.70
LATCH_ENTER_BEATS = 2
STRICT_ENTER_P = 0.70
STRICT_ENTER_BEATS = 3

Sensitivity = Literal["responsive", "strict"]


class HysteresisAggregate(_Frozen):
    """Debounce of a yes/no state. A reading is p(yes) against p(no); a reading that cannot
    tell (\"cannot tell\" on top and no clear yes or no, a confidence under the ask's
    `abstain_below`, an unreadable answer) is no information: it neither advances nor resets
    a streak, and after `stale_s` seconds of it the shown state is \"unknown\"."""

    type: Literal["hysteresis"] = "hysteresis"
    enter_p: float = DEFAULT_ENTER_P
    exit_p: float = DEFAULT_EXIT_P
    enter_beats: int = DEFAULT_ENTER_BEATS  # readings in a row at or above enter_p
    exit_beats: int = 3  # readings in a row at or below exit_p, used only when exit_s is null
    latch: bool = False
    exit_s: Annotated[float, Field(gt=0, le=MAX_EXIT_S)] | None = DEFAULT_EXIT_S
    stale_s: Annotated[float, Field(gt=0, le=3600)] | None = DEFAULT_STALE_S
    sensitivity: Sensitivity = "responsive"

    @model_validator(mode="before")
    @classmethod
    def _stored_specs(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        latched = data.get("latch") is True
        if "exit_s" not in data and "exit_beats" in data:
            legacy = all(data.get(k, v) == v for k, v in _LEGACY_DEFAULTS.items())
            if legacy and not latched:
                # an unedited stored default: the new defaults
                data = {k: v for k, v in data.items() if k not in _LEGACY_DEFAULTS}
            else:
                data = {**data, "exit_s": None}  # the user's counts keep their meaning
        if latched:
            data = {
                "enter_p": LATCH_ENTER_P,
                "enter_beats": LATCH_ENTER_BEATS,
                **data,
            }
        return data

    @model_validator(mode="after")
    def _check(self) -> Self:
        self.config()  # raises ValueError for inconsistent thresholds
        return self

    def settings(self) -> tuple[float, int]:
        """(enter_p, enter_beats) after the sensitivity preset: `strict` asks for at least
        STRICT_ENTER_P on STRICT_ENTER_BEATS readings in a row, whatever else is set."""
        if self.sensitivity == "strict":
            return max(self.enter_p, STRICT_ENTER_P), max(self.enter_beats, STRICT_ENTER_BEATS)
        return self.enter_p, self.enter_beats

    def config(self) -> HysteresisConfig:
        enter_p, enter_beats = self.settings()
        return HysteresisConfig(
            enter_p=enter_p,
            exit_p=self.exit_p,
            enter_beats=enter_beats,
            exit_beats=self.exit_beats,
            latch=self.latch,
            exit_s=self.exit_s,
            stale_s=self.stale_s,
        )


class MajorityAggregate(_Frozen):
    type: Literal["majority"] = "majority"
    window: int = 5
    min_votes: int = 3

    @model_validator(mode="after")
    def _check(self) -> Self:
        self.config()
        return self

    def config(self) -> MajorityConfig:
        return MajorityConfig(window=self.window, min_votes=self.min_votes)


class MedianAggregate(_Frozen):
    type: Literal["median"] = "median"
    window: int = 5

    @model_validator(mode="after")
    def _check(self) -> Self:
        self.config()
        return self

    def config(self) -> MedianConfig:
        return MedianConfig(window=self.window)


Aggregate = Annotated[HysteresisAggregate | MajorityAggregate | MedianAggregate, Field(discriminator="type")]

# Which aggregators fit which kind; the first one is the default.
_AGGREGATES_FOR_KIND: dict[str, tuple[str, ...]] = {
    "bool": ("hysteresis",),
    "choice": ("majority",),
    "count": ("median",),
    "window": ("hysteresis", "majority"),
}


class LatchRule(_Frozen):
    """A latched "has X happened?" ask: which answer proves the event.

    The engine feeds p(`on`) to the latching hysteresis aggregator. With `after`, the
    latch arms only once the debounced state has been `after` ("the motorcycle has left"
    = not in view after having been in view).
    """

    on: Literal["yes", "no"]
    after: Literal["yes", "no"] | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.after == self.on:
            raise ValueError("latch.after must differ from latch.on")
        return self


class Escalation(_Frozen):
    on_transition: bool = True
    low_confidence_streak: Annotated[int, Field(ge=1)] = 5


class Alert(_Frozen):
    on: str  # option key that raises the alert
    min_duration_s: Annotated[float, Field(ge=0)] = 0.0
    cooldown_s: Annotated[float, Field(ge=0)] = 60.0

    @model_validator(mode="before")
    @classmethod
    def _stored_infinity(cls, data: object) -> object:
        # Infinity was accepted once and is stored as null: read it as the default.
        if not isinstance(data, dict):
            return data
        return {k: v for k, v in data.items() if v is not None or k not in ("min_duration_s", "cooldown_s")}


class Localize(_Frozen):
    """Per-ask localization options (asks with a `target`). Defaults: the stream's."""

    detect_hz: Annotated[float, Field(gt=0, le=MAX_CADENCE_HZ)] | None = None  # detector cadence
    heatmap: bool = True  # also compute the heatmap grid (off: boxes and tracks only)
    small: bool = False  # small target: the heatmap adds a crop-and-zoom pass
    count_source: Literal["detector", "vlm"] | None = None  # count asks: what drives the state


_EXTENSION_DEFAULTS: dict[str, object] = {"latch": None, "window_s": None, "notes": "", "localize": None}


class AskSpec(_Frozen):
    kind: AskKind
    probe: Annotated[str, Field(min_length=1, max_length=500)]
    options: Annotated[list[AskOption], Field(min_length=MIN_OPTIONS, max_length=MAX_OPTIONS)]
    target: Annotated[str, Field(min_length=1, max_length=200)] | None = None
    cadence_hz: float = 1.0
    context: ContextPolicy = "frame"
    aggregate: Aggregate = Field(default_factory=HysteresisAggregate)
    abstain_below: Annotated[float, Field(ge=0.0, le=1.0)] = 0.55
    escalate: Escalation = Field(default_factory=Escalation)
    alert: Alert | None = None
    latch: LatchRule | None = None  # set together with aggregate.latch (bool asks only)
    window_s: Annotated[float, Field(gt=0, le=MAX_WINDOW_S)] | None = None  # window asks only
    notes: Annotated[str, Field(max_length=500)] = ""  # limitations shown to the user
    localize: Localize | None = None  # asks with a target; None: the stream's defaults

    @model_validator(mode="before")
    @classmethod
    def _defaults_for_kind(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        kind = data.get("kind")
        if data.get("aggregate") is None and isinstance(kind, str) and kind in _AGGREGATES_FOR_KIND:
            data = {**data, "aggregate": {"type": _AGGREGATES_FOR_KIND[kind][0]}}
        if kind == "window" and data.get("window_s") is None:
            data = {**data, "window_s": DEFAULT_WINDOW_S}
        aggregate = data.get("aggregate")
        if isinstance(aggregate, dict):
            latched = aggregate.get("latch")
        else:
            latched = getattr(aggregate, "latch", False)
        if latched is True and data.get("latch") is None:  # specs from before LatchRule latch on "yes"
            data = {**data, "latch": {"on": "yes"}}
        return data

    @field_validator("cadence_hz", mode="after")
    @classmethod
    def _clamp_cadence(cls, value: float) -> float:
        if not math.isfinite(value) or value <= 0:
            raise ValueError("cadence_hz must be a positive number")
        return min(MAX_CADENCE_HZ, max(MIN_CADENCE_HZ, value))

    @model_validator(mode="after")
    def _check_consistency(self) -> Self:
        labels = self.labels()
        keys = [o.key for o in self.options]
        if len(set(labels)) != len(labels):
            raise ValueError("option labels must be unique")
        if len(set(keys)) != len(keys):
            raise ValueError("option keys must be unique")
        if self.kind == "bool" and not {"yes", "no"} <= set(keys):
            raise ValueError("bool asks need options with keys 'yes' and 'no'")
        if self.aggregate.type not in _AGGREGATES_FOR_KIND[self.kind]:
            raise ValueError(f"aggregate '{self.aggregate.type}' does not fit kind '{self.kind}'")
        if self.alert is not None and self.alert.on not in keys:
            raise ValueError("alert.on must be one of the option keys")
        if self.latch is not None:
            if self.kind != "bool":
                raise ValueError("only bool asks latch")
            if not (isinstance(self.aggregate, HysteresisAggregate) and self.aggregate.latch):
                raise ValueError("a latch rule needs a hysteresis aggregate with latch true")
        if self.window_s is not None and self.kind != "window":
            raise ValueError("window_s is only for window asks")
        return self

    @model_serializer(mode="wrap")
    def _omit_default_extensions(self, handler: SerializerFunctionWrapHandler) -> dict[str, object]:
        # latch, window_s and notes came after the plan 2.4 format: leave them out at their
        # defaults so specs without them keep the exact shape (stored rows, API, plan example).
        data: dict[str, object] = handler(self)
        for name, default in _EXTENSION_DEFAULTS.items():
            if name in data and data[name] == default:
                del data[name]
        return data

    def labels(self) -> list[str]:
        return [o.label for o in self.options]

    def key_for(self, label: str) -> str:
        for option in self.options:
            if option.label == label:
                return option.key
        raise KeyError(label)

    def keyed_probs(self, readout: Readout) -> dict[str, float]:
        """Readout probabilities by option key (what is stored and sent), not by letter."""
        return {self.key_for(label): p for label, p in readout.probs.items()}
