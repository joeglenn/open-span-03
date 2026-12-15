"""Perception port: text-conditioned heatmaps, instance boxes and image/text embeddings
(runs on the GPU node).

Mirrors what the perception service offers (docs/perception.md): one call per frame
with up to 16 targets, each compared against negative prompts, returning a grid, the
raw maximum, the dark-frame verdict and the frame's global embedding; and one detection
call per frame returning, per target phrase, boxes with scores and a count. The service
can host more than one detector (OWLv2 by default, SAM 3 as a second one); a detection
call names the one it wants, or gets the default.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

MAX_TARGETS = 16
TextTemplates = Literal["plain", "photo", "ensemble"]
PerceptionStatus = Literal["ready", "loading", "idle-unloaded", "failed"]
PERCEPTION_STATUSES: tuple[PerceptionStatus, ...] = ("ready", "loading", "idle-unloaded", "failed")


@dataclass(frozen=True, slots=True)
class Heatmap:
    """Row-major w x h grid of relevance values in [0, 1]."""

    w: int
    h: int
    values: Sequence[float]

    def __post_init__(self) -> None:
        if self.w < 1 or self.h < 1:
            raise ValueError("w and h must be >= 1")
        if len(self.values) != self.w * self.h:
            raise ValueError("values must hold w * h entries")


@dataclass(frozen=True, slots=True)
class HeatmapTarget:
    """One phrase to locate. `negatives`: None = the service's default set, () = none.
    `small`: a small-target ask; the service adds a crop-and-zoom pass around the peak
    and answers a finer grid for it."""

    id: str
    target: str
    negatives: Sequence[str] | None = None
    small: bool = False


@dataclass(frozen=True, slots=True)
class TargetHeatmap:
    id: str
    target: str
    grid: Heatmap  # all zero when `dark`
    max: float  # raw maximum before the dark rule (with no negatives: the highest cosine)
    dark: bool  # max under dark_threshold: the target is probably not in the frame
    dark_threshold: float | None  # None when no dark rule applied (no negatives)
    negatives: tuple[str, ...]  # what the service actually used


@dataclass(frozen=True, slots=True)
class HeatmapBatch:
    results: list[TargetHeatmap]  # same order as the targets
    embedding: list[float] | None  # the frame's global embedding, unit length (if asked for)
    model: str


@dataclass(frozen=True, slots=True)
class DetectTarget:
    """One phrase to find instances of. Thresholds: None = the detector's defaults."""

    id: str
    target: str
    negatives: Sequence[str] = ()
    box_threshold: float | None = None
    count_threshold: float | None = None


@dataclass(frozen=True, slots=True)
class ScoredBox:
    box: tuple[float, float, float, float]  # x0, y0, x1, y1 as fractions of the frame
    score: float


@dataclass(frozen=True, slots=True)
class TargetDetections:
    id: str
    target: str
    boxes: list[ScoredBox]  # best first, after NMS, score >= box_threshold
    count: int  # boxes with score >= count_threshold
    max_score: float
    box_threshold: float
    count_threshold: float
    presence: float | None = None  # the detector's own P(target in frame) (SAM 3), else None


@dataclass(frozen=True, slots=True)
class DetectionBatch:
    results: list[TargetDetections]  # same order as the targets
    detector: str  # adapter id, e.g. "owlv2"
    model: str


@dataclass(frozen=True, slots=True)
class DetectorSummary:
    """One detector the endpoint offers, with its default thresholds."""

    id: str  # "owlv2", "sam3", ...
    model: str | None = None
    box_threshold: float | None = None
    count_threshold: float | None = None


@dataclass(frozen=True, slots=True)
class PerceptionHealth:
    status: PerceptionStatus
    model: str | None = None
    grid: int | None = None
    embed_dim: int | None = None
    dark_threshold: float | None = None
    last_error: str | None = None
    detector: str | None = None  # None: /detect is not available (see detector_problem)
    detector_model: str | None = None
    detector_problem: str | None = None
    box_threshold: float | None = None  # the detector's defaults
    count_threshold: float | None = None
    detectors: tuple[DetectorSummary, ...] = ()  # every detector offered (the default one too)

    def offers(self, detector: str) -> bool:
        return any(d.id == detector for d in self.detectors) or self.detector == detector

    def summary(self, detector: str) -> DetectorSummary | None:
        return next((d for d in self.detectors if d.id == detector), None)


@runtime_checkable
class PerceptionClient(Protocol):
    async def heatmaps(
        self,
        image: bytes,
        targets: Sequence[HeatmapTarget],
        *,
        dark_threshold: float | None = None,
        embedding: bool = True,
    ) -> HeatmapBatch:
        """Where in the JPEG `image` each target is (1..MAX_TARGETS targets, unique ids)."""
        ...

    async def embed_text(
        self, texts: Sequence[str], *, templates: TextTemplates = "plain"
    ) -> list[list[float]]:
        """Unit-length text embeddings in the same space as the image embeddings."""
        ...

    async def embed_image(self, image: bytes) -> list[float]:
        """Unit-length image embedding (the same one heatmaps() returns)."""
        ...

    async def health(self) -> PerceptionHealth: ...


@runtime_checkable
class DetectorClient(Protocol):
    async def detect(
        self, image: bytes, targets: Sequence[DetectTarget], *, detector: str | None = None
    ) -> DetectionBatch:
        """Instances of each target in the JPEG `image` (1..MAX_TARGETS targets, unique ids),
        from `detector` (an id from health().detectors; None = the endpoint's default).
        Raises InferenceUnavailable when the endpoint has no such detector."""
        ...


@runtime_checkable
class LocalizationClient(PerceptionClient, DetectorClient, Protocol):
    """What the localization service needs: heatmaps, detections and health."""


def check_targets(targets: Sequence[HeatmapTarget] | Sequence[DetectTarget]) -> None:
    """Raise ValueError unless there are 1..MAX_TARGETS targets with unique ids."""
    if not 1 <= len(targets) <= MAX_TARGETS:
        raise ValueError(f"heatmaps need 1 to {MAX_TARGETS} targets, got {len(targets)}")
    if len({t.id for t in targets}) != len(targets):
        raise ValueError("target ids must be unique")
