"""Deterministic perception fake: heatmaps, detections and embeddings derived from a hash.

Tests that need particular boxes set `scene`: a function (jpeg, target) -> scored boxes;
`scenes` gives a detector its own (e.g. {"sam3": ...}). `delays` (seconds per detector
id) make a detector slow, to test that callers do not wait for it.
"""

from __future__ import annotations

import asyncio
import hashlib
import math
from collections.abc import Callable, Sequence

from openspan03.errors import InferenceUnavailable
from openspan03.ports.perception import (
    DetectionBatch,
    DetectorSummary,
    DetectTarget,
    Heatmap,
    HeatmapBatch,
    HeatmapTarget,
    PerceptionHealth,
    PerceptionStatus,
    ScoredBox,
    TargetDetections,
    TargetHeatmap,
    TextTemplates,
    check_targets,
)

# The service's default negatives (docs/perception.md).
DEFAULT_NEGATIVES = (
    *("background", "wall", "floor", "ground", "sky", "ceiling"),
    *("road", "grass", "tree", "building", "table", "water"),
)


def hash_unit_vector(data: bytes, dimensions: int) -> list[float]:
    """A deterministic unit vector for `data` (same input, same vector)."""
    values: list[float] = []
    counter = 0
    while len(values) < dimensions:
        block = hashlib.sha256(data + counter.to_bytes(4, "big")).digest()
        values.extend((b - 127.5) / 127.5 for b in block)
        counter += 1
    values = values[:dimensions]
    norm = math.sqrt(sum(v * v for v in values)) or 1.0
    return [v / norm for v in values]


Scene = Callable[[bytes, str], list[ScoredBox]]


def hash_boxes(image: bytes, target: str) -> list[ScoredBox]:
    """0 to 3 deterministic boxes for (image, target)."""
    seed = hashlib.sha256(image + b"|" + target.encode()).digest()
    out: list[ScoredBox] = []
    for i in range(seed[0] % 4):
        b = seed[1 + 4 * i : 5 + 4 * i]
        x0, y0 = b[0] / 255 * 0.7, b[1] / 255 * 0.7
        w, h = 0.05 + b[2] / 255 * 0.25, 0.05 + b[3] / 255 * 0.25
        out.append(ScoredBox(box=(x0, y0, x0 + w, y0 + h), score=0.2 + 0.79 * seed[20 + i] / 255))
    return out


class FakePerceptionClient:
    """`detector=False`: no default detector (detect raises InferenceUnavailable, health
    says so). `extra`: more detector ids offered (e.g. ("sam3",)). `down=True`: every
    call raises InferenceUnavailable."""

    box_threshold = 0.1
    count_threshold = 0.35
    extra_thresholds = (0.5, 0.6)  # box, count of the extra detectors (SAM 3's defaults)

    def __init__(
        self,
        *,
        grid: int = 4,
        dimensions: int = 32,
        dark_threshold: float = 0.5,
        detector: bool = True,
        scene: Scene | None = None,
        extra: Sequence[str] = (),
        scenes: dict[str, Scene] | None = None,
        delays: dict[str, float] | None = None,
        broken: Sequence[str] = (),
    ) -> None:
        self.grid = grid
        self.dimensions = dimensions
        self.dark_threshold = dark_threshold
        self.status: PerceptionStatus = "ready"
        self.calls: list[tuple[str, str]] = []
        self.detector = detector
        self.scene = scene or hash_boxes
        self.extra = tuple(extra)
        self.scenes = dict(scenes or {})
        self.delays = dict(delays or {})
        self.broken = set(broken)  # detector ids that answer 503
        self.down = False
        self.detect_calls: list[tuple[str, tuple[str, ...]]] = []  # (detector id, targets)

    def _check_up(self) -> None:
        if self.down:
            raise InferenceUnavailable("perception: cannot reach the endpoint (fake down)")

    async def detect(
        self, image: bytes, targets: Sequence[DetectTarget], *, detector: str | None = None
    ) -> DetectionBatch:
        check_targets(targets)
        self._check_up()
        name = detector or "fake"
        if detector is None and not self.detector:
            raise InferenceUnavailable("perception: HTTP 501 from /v1/detect: no detector configured")
        if detector is not None and detector not in self.extra and not (self.detector and detector == "fake"):
            raise InferenceUnavailable(f"perception: HTTP 501 from /v1/detect: {detector} is not configured")
        self.detect_calls.append((name, tuple(t.target for t in targets)))
        delay = self.delays.get(name, 0.0)
        if delay:
            await asyncio.sleep(delay)
        if name in self.broken:
            raise InferenceUnavailable(f"perception: HTTP 503 from /v1/detect: {name} failed to load")
        scene = self.scenes.get(name, self.scene)
        extra = name in self.extra
        results: list[TargetDetections] = []
        for t in targets:
            self.calls.append(("detect", t.target))
            box_default, count_default = (
                self.extra_thresholds if extra else (self.box_threshold, self.count_threshold)
            )
            box_th = box_default if t.box_threshold is None else t.box_threshold
            count_th = count_default if t.count_threshold is None else t.count_threshold
            found = sorted(scene(image, t.target), key=lambda b: -b.score)
            kept = [b for b in found if b.score >= box_th]
            results.append(
                TargetDetections(
                    id=t.id,
                    target=t.target,
                    boxes=kept,
                    count=sum(1 for b in kept if b.score >= count_th),
                    max_score=found[0].score if found else 0.0,
                    box_threshold=box_th,
                    count_threshold=count_th,
                    presence=(found[0].score if found else 0.0) if extra else None,
                )
            )
        return DetectionBatch(results=results, detector=name, model=f"{name}-detector")

    async def heatmaps(
        self,
        image: bytes,
        targets: Sequence[HeatmapTarget],
        *,
        dark_threshold: float | None = None,
        embedding: bool = True,
    ) -> HeatmapBatch:
        check_targets(targets)
        self._check_up()
        threshold = self.dark_threshold if dark_threshold is None else dark_threshold
        results: list[TargetHeatmap] = []
        for t in targets:
            self.calls.append(("heatmap", t.target))
            side = self.grid * (2 if t.small else 1)  # small targets: the zoomed, finer grid
            words = set(t.target.lower().split())
            negatives = (
                tuple(n for n in DEFAULT_NEGATIVES if n not in words)
                if t.negatives is None
                else tuple(t.negatives)
            )
            seed = hashlib.sha256(image + t.target.encode() + "|".join(negatives).encode()).digest()
            n = side * side
            values = [seed[i % len(seed)] / 255 for i in range(n)]
            raw_max = max(values)
            ruled = bool(negatives)
            dark = ruled and raw_max < threshold
            results.append(
                TargetHeatmap(
                    id=t.id,
                    target=t.target,
                    grid=Heatmap(w=side, h=side, values=[0.0] * n if dark else values),
                    max=raw_max,
                    dark=dark,
                    dark_threshold=threshold if ruled else None,
                    negatives=negatives,
                )
            )
        vector = hash_unit_vector(image, self.dimensions) if embedding else None
        return HeatmapBatch(results=results, embedding=vector, model="fake")

    async def embed_text(
        self, texts: Sequence[str], *, templates: TextTemplates = "plain"
    ) -> list[list[float]]:
        self.calls.extend(("embed_text", t) for t in texts)
        return [hash_unit_vector(f"{templates}|{t}".encode(), self.dimensions) for t in texts]

    async def embed_image(self, image: bytes) -> list[float]:
        self.calls.append(("embed_image", ""))
        return hash_unit_vector(image, self.dimensions)

    async def health(self) -> PerceptionHealth:
        self._check_up()
        return PerceptionHealth(
            status=self.status,
            model="fake",
            grid=self.grid,
            embed_dim=self.dimensions,
            dark_threshold=self.dark_threshold,
            detector="fake" if self.detector else None,
            detector_model="fake-detector" if self.detector else None,
            detector_problem=None if self.detector else "no detector configured",
            box_threshold=self.box_threshold if self.detector else None,
            count_threshold=self.count_threshold if self.detector else None,
            detectors=(
                *(
                    (DetectorSummary("fake", "fake-detector", self.box_threshold, self.count_threshold),)
                    if self.detector
                    else ()
                ),
                *(DetectorSummary(x, f"{x}-detector", *self.extra_thresholds) for x in self.extra),
            ),
        )
