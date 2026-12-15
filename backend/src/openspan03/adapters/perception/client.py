"""HTTP client for the perception service (docs/perception.md).

Frames are downscaled before sending: to at most 448 px on the long side for heatmaps
(the service resizes to 448 x 448 anyway, and the link to the inference node can be
slow: in Phase 0 most of the heatmap latency from the app host was the JPEG transfer)
and to at most 960 px for detection (OWLv2's input size; small objects need the pixels).
A small-target heatmap is sent at up to 896 px so its zoomed second pass has detail. JPEG decode,
resize, re-encode, base64 and grid decoding run in a worker thread (the given
executor, else asyncio's default pool), never on the event loop.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import zlib
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Executor
from typing import Any

import cv2
import numpy as np

from openspan03.adapters.inference.endpoints import EndpointClient
from openspan03.errors import InferenceProtocolError
from openspan03.ports.perception import (
    PERCEPTION_STATUSES,
    DetectionBatch,
    DetectorSummary,
    DetectTarget,
    Heatmap,
    HeatmapBatch,
    HeatmapTarget,
    PerceptionHealth,
    ScoredBox,
    TargetDetections,
    TargetHeatmap,
    TextTemplates,
    check_targets,
)

MAX_SIDE = 448
ZOOM_MAX_SIDE = 896  # small targets: the 2x crop-and-zoom pass sees about 448 px
DETECT_MAX_SIDE = 960
JPEG_QUALITY = 90
# Per-detector request timeouts: SAM 3 loads on its first request (3-7 s measured) and
# then takes about 0.3-1 s per frame, past the endpoint's default 5 s on a cold start.
DETECT_TIMEOUTS_S: Mapping[str, float] = {"sam3": 20.0}


def downscale_jpeg(jpeg: bytes, *, max_side: int = MAX_SIDE, quality: int = JPEG_QUALITY) -> bytes:
    """The JPEG with its long side at most `max_side` px (unchanged when already small). Blocking."""
    if max_side < 1:
        raise ValueError("max_side must be >= 1")
    image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("not a decodable JPEG")
    height, width = image.shape[:2]
    if max(height, width) <= max_side:
        return jpeg
    scale = max_side / max(height, width)
    size = (max(1, round(width * scale)), max(1, round(height * scale)))
    small = cv2.resize(image, size, interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:  # pragma: no cover - OpenCV encodes any decoded image
        raise ValueError("JPEG encoding failed")
    return bytes(buf)


def _vector(data: str, dim: int) -> list[float]:
    raw = base64.b64decode(data, validate=True)
    values = np.frombuffer(raw, dtype="<f4")
    if dim < 1 or values.size != dim or not np.all(np.isfinite(values)):
        raise ValueError(f"expected {dim} finite float32 values")
    vector: list[float] = values.astype(np.float64).tolist()
    return vector


def _grid(data: str, w: int, h: int) -> Heatmap:
    cells = np.frombuffer(zlib.decompress(base64.b64decode(data, validate=True)), dtype=np.uint8)
    if cells.size != w * h:
        raise ValueError("grid size does not match w x h")
    values: list[float] = (cells.astype(np.float64) / 255.0).tolist()
    return Heatmap(w=w, h=h, values=values)


def _decode_batch(body: Mapping[str, Any]) -> HeatmapBatch:
    grid = body["grid"]
    w, h = int(grid["w"]), int(grid["h"])
    results = [
        TargetHeatmap(
            id=str(r["id"]),
            target=str(r["target"]),
            grid=_grid(r["grid"], int(r.get("w", w)), int(r.get("h", h))),  # zoomed: finer grid
            max=float(r["max"]),
            dark=bool(r["dark"]),
            dark_threshold=None if r.get("dark_threshold") is None else float(r["dark_threshold"]),
            negatives=tuple(str(n) for n in r.get("negatives") or ()),
        )
        for r in body["results"]
    ]
    emb = body.get("embedding")
    embedding = _vector(emb["data"], int(emb["dim"])) if emb else None
    return HeatmapBatch(results=results, embedding=embedding, model=str(body.get("model", "")))


def _unit(value: object) -> float:
    v = float(value)  # type: ignore[arg-type]
    if not 0.0 <= v <= 1.0:
        raise ValueError(f"{v} is outside [0, 1]")
    return v


def _decode_detections(body: Mapping[str, Any], targets: Sequence[DetectTarget]) -> DetectionBatch:
    results: list[TargetDetections] = []
    for r in body["results"]:
        boxes: list[ScoredBox] = []
        for b in r["boxes"]:
            x0, y0, x1, y1 = (_unit(v) for v in b["box"])
            if x1 < x0 or y1 < y0:
                raise ValueError("box corners out of order")
            boxes.append(ScoredBox(box=(x0, y0, x1, y1), score=_unit(b["score"])))
        results.append(
            TargetDetections(
                id=str(r["id"]),
                target=str(r["target"]),
                boxes=boxes,
                count=int(r["count"]),
                max_score=float(r.get("max_score", 0.0)),
                box_threshold=float(r["box_threshold"]),
                count_threshold=float(r["count_threshold"]),
                presence=None if r.get("presence") is None else _unit(r["presence"]),
            )
        )
    if [r.id for r in results] != [t.id for t in targets]:
        raise ValueError("one result per target, in order, expected")
    return DetectionBatch(
        results=results, detector=str(body.get("detector", "")), model=str(body.get("model", ""))
    )


class PerceptionHttpClient:
    def __init__(
        self,
        endpoint: EndpointClient,
        *,
        max_side: int = MAX_SIDE,
        detect_max_side: int = DETECT_MAX_SIDE,
        zoom_max_side: int = ZOOM_MAX_SIDE,
        executor: Executor | None = None,
        detect_timeouts_s: Mapping[str, float] | None = None,
    ) -> None:
        self._endpoint = endpoint
        self._detect_timeouts = dict(DETECT_TIMEOUTS_S if detect_timeouts_s is None else detect_timeouts_s)
        self._max_side = max_side
        self._detect_max_side = detect_max_side
        self._zoom_max_side = zoom_max_side
        self._executor = executor

    async def _off_loop[T](self, fn: Callable[[], T]) -> T:
        return await asyncio.get_running_loop().run_in_executor(self._executor, fn)

    async def _image_b64(self, image: bytes, max_side: int | None = None) -> str:
        side = max_side or self._max_side

        def prepare() -> str:
            return base64.b64encode(downscale_jpeg(image, max_side=side)).decode("ascii")

        try:
            return await self._off_loop(prepare)
        except ValueError as exc:
            raise InferenceProtocolError(f"perception: cannot prepare the frame ({exc})") from exc

    async def _decode[T](self, what: str, fn: Callable[[], T]) -> T:
        try:
            return await self._off_loop(fn)
        except (KeyError, TypeError, ValueError, IndexError, binascii.Error, zlib.error) as exc:
            raise InferenceProtocolError(f"perception: malformed {what} response ({exc})") from exc

    async def heatmaps(
        self,
        image: bytes,
        targets: Sequence[HeatmapTarget],
        *,
        dark_threshold: float | None = None,
        embedding: bool = True,
    ) -> HeatmapBatch:
        check_targets(targets)
        wire_targets: list[dict[str, Any]] = []
        for t in targets:
            item: dict[str, Any] = {"id": t.id, "target": t.target}
            if t.negatives is not None:  # omitted = the service's default set
                item["negatives"] = list(t.negatives)
            if t.small:
                item["small"] = True
            wire_targets.append(item)
        side = self._zoom_max_side if any(t.small for t in targets) else self._max_side
        body: dict[str, Any] = {
            "image": await self._image_b64(image, side),
            "targets": wire_targets,
            "embedding": embedding,
        }
        if dark_threshold is not None:
            body["dark_threshold"] = dark_threshold
        answer = await self._endpoint.post_json("/v1/heatmap", body)
        return await self._decode("heatmap", lambda: _decode_batch(answer))

    async def detect(
        self, image: bytes, targets: Sequence[DetectTarget], *, detector: str | None = None
    ) -> DetectionBatch:
        check_targets(targets)
        wire: list[dict[str, Any]] = []
        for t in targets:
            item: dict[str, Any] = {"id": t.id, "target": t.target}
            if t.negatives:
                item["negatives"] = list(t.negatives)
            if t.box_threshold is not None:
                item["box_threshold"] = t.box_threshold
            if t.count_threshold is not None:
                item["count_threshold"] = t.count_threshold
            wire.append(item)
        body: dict[str, Any] = {"image": await self._image_b64(image, self._detect_max_side), "targets": wire}
        if detector is not None:
            body["detector"] = detector
        timeout = self._detect_timeouts.get(detector) if detector is not None else None
        answer = await self._endpoint.post_json("/v1/detect", body, timeout_s=timeout)
        return await self._decode("detect", lambda: _decode_detections(answer, targets))

    async def embed_text(
        self, texts: Sequence[str], *, templates: TextTemplates = "plain"
    ) -> list[list[float]]:
        if not texts:
            return []
        answer = await self._endpoint.post_json(
            "/v1/embed/text", {"texts": list(texts), "templates": templates}
        )

        def decode() -> list[list[float]]:
            vectors = [_vector(v, int(answer["dim"])) for v in answer["embeddings"]]
            if len(vectors) != len(texts):
                raise ValueError("one embedding per text expected")
            return vectors

        return await self._decode("text embedding", decode)

    async def embed_image(self, image: bytes) -> list[float]:
        answer = await self._endpoint.post_json("/v1/embed/image", {"image": await self._image_b64(image)})
        return await self._decode("image embedding", lambda: _vector(answer["embedding"], int(answer["dim"])))

    async def health(self) -> PerceptionHealth:
        body = await self._endpoint.get_json("/health")
        status = body.get("status")
        if status not in PERCEPTION_STATUSES:
            raise InferenceProtocolError(f"perception: unknown health status {status!r}")

        def number(key: str) -> float | None:
            value = body.get(key)
            return float(value) if isinstance(value, int | float) else None

        grid, dim = number("grid"), number("embed_dim")
        det = body.get("detector")
        det = det if isinstance(det, dict) else {}

        def det_number(key: str) -> float | None:
            value = det.get(key)
            return float(value) if isinstance(value, int | float) else None

        problem = body.get("detector_problem")
        detectors: list[DetectorSummary] = []
        listed = body.get("detectors")
        for key, item in listed.items() if isinstance(listed, dict) else ():
            if not isinstance(item, dict):
                continue
            box, count = item.get("box_threshold"), item.get("count_threshold")
            detectors.append(
                DetectorSummary(
                    id=str(item.get("id") or key),
                    model=str(item["model"]) if item.get("model") else None,
                    box_threshold=float(box) if isinstance(box, int | float) else None,
                    count_threshold=float(count) if isinstance(count, int | float) else None,
                )
            )
        return PerceptionHealth(
            status=status,
            model=body.get("model"),
            grid=int(grid) if grid is not None else None,
            embed_dim=int(dim) if dim is not None else None,
            dark_threshold=number("dark_threshold"),
            last_error=body.get("last_error"),
            detector=str(det["id"]) if det.get("id") else None,
            detector_model=str(det["model"]) if det.get("model") else None,
            detector_problem=str(problem) if problem else None,
            box_threshold=det_number("box_threshold"),
            count_threshold=det_number("count_threshold"),
            detectors=tuple(detectors),
        )
