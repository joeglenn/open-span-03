"""Instance detection: the ``Detector`` strategy, shared post-processing, and the
batching service around it.

A detector adapter (``detectors/owlv2.py`` by default, ``detectors/yoloe.py`` when the
optional ``ultralytics`` package is installed) turns frames and text phrases into raw
scores: for every frame, candidate boxes normalised to the frame (x0, y0, x1, y1 in
[0, 1]) and one score per (phrase, box). Everything after that is shared and lives
here: negative phrases, thresholds, class-agnostic NMS, the box cap and the count.

Threads (same rules as the heatmap route): JPEG decode and the adapter's input
preparation run on the app's ``perception-cpu`` pool; every model call (load, text
encode, image forward, unload) runs on the ONE ``perception-model`` thread that the
heatmap service also uses, so two models never run on the GPU at the same time.
Requests queue jobs; the worker takes everything queued at that moment as one batch.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Protocol

import numpy as np
import numpy.typing as npt
import torch

from openspan03_perception.service import LRU, Busy, ModelUnavailable, ShuttingDown, State

LOG = logging.getLogger("openspan03_perception.detector")

FloatArray = npt.NDArray[np.float32]


@dataclass(frozen=True, slots=True)
class DetectorInfo:
    """What /health reports before the model is loaded."""

    id: str  # adapter: "owlv2" | "yoloe"
    model_id: str  # e.g. google/owlv2-base-patch16-ensemble
    revision: str
    device: str
    dtype: str
    input_size: int  # model input side in pixels
    box_threshold: float  # default: boxes below this score are not returned
    count_threshold: float  # default: boxes at or above this score are counted
    licence: str
    masks: bool = False  # the adapter can return instance masks (SAM 3)


@dataclass(frozen=True, slots=True)
class PreparedFrame:
    """One frame ready for the model: built on the CPU pool, consumed on the model thread."""

    width: int
    height: int
    data: Any  # adapter-specific (a pixel tensor, a PIL image ...)


@dataclass(frozen=True, slots=True)
class RawDetections:
    """Adapter output for one frame. ``boxes`` (N, 4) x0 y0 x1 y1 as fractions of the
    frame; ``scores`` (Q, N) in [0, 1], one row per phrase in the order asked.
    ``presence`` (Q,): the model's own probability that each phrase is in the frame at
    all (SAM 3), else None. ``masks`` (N, h, w) bool at the model's mask resolution,
    aligned with ``boxes``, when masks were asked for and the model has them."""

    boxes: FloatArray
    scores: FloatArray
    presence: FloatArray | None = None
    masks: npt.NDArray[np.bool_] | None = None


class DetectorModel(Protocol):
    """A loaded detector; its methods run on the model thread only."""

    text_cache: LRU[str, Any]

    def detect(
        self, frames: Sequence[PreparedFrame], phrases: Sequence[Sequence[str]]
    ) -> list[RawDetections]:
        """Per frame, scores for that frame's phrases (each list may differ). Adapters
        with masks (``DetectorInfo.masks``) also take ``masks=True``."""
        ...

    def close(self) -> None: ...


class DetectorUnavailable(Exception):
    """No detector is configured, or its optional package is not installed."""


# --- request and result types ----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DetectSpec:
    """One phrase to find. Thresholds: None = the detector's defaults."""

    id: str
    target: str
    negatives: tuple[str, ...] = ()
    box_threshold: float | None = None
    count_threshold: float | None = None
    max_boxes: int = 100


@dataclass(frozen=True, slots=True)
class DetectedBox:
    box: tuple[float, float, float, float]
    score: float
    mask: npt.NDArray[np.bool_] | None = None  # (h, w) over the whole frame, model resolution


@dataclass(frozen=True, slots=True)
class DetectResult:
    id: str
    target: str
    negatives: tuple[str, ...]
    boxes: list[DetectedBox]  # score >= box_threshold, best first, after NMS
    count: int  # boxes with score >= count_threshold
    max_score: float  # best target score before thresholds (0 when no candidate)
    box_threshold: float
    count_threshold: float
    presence: float | None = None  # the model's own P(target in frame) (SAM 3), else None


@dataclass(frozen=True, slots=True)
class DetectTimings:
    queue_ms: float
    load_ms: float
    model_ms: float
    batch_jobs: int
    batch_frames: int


# --- shared post-processing (numpy, CPU) -------------------------------------------------


def iou_matrix(a: FloatArray, b: FloatArray) -> FloatArray:
    """Pairwise IoU of (N, 4) and (M, 4) x0 y0 x1 y1 boxes."""
    if a.size == 0 or b.size == 0:
        return np.zeros((len(a), len(b)), dtype=np.float32)
    x0 = np.maximum(a[:, None, 0], b[None, :, 0])
    y0 = np.maximum(a[:, None, 1], b[None, :, 1])
    x1 = np.minimum(a[:, None, 2], b[None, :, 2])
    y1 = np.minimum(a[:, None, 3], b[None, :, 3])
    inter = np.clip(x1 - x0, 0, None) * np.clip(y1 - y0, 0, None)
    area_a = (a[:, 2] - a[:, 0]) * (a[:, 3] - a[:, 1])
    area_b = (b[:, 2] - b[:, 0]) * (b[:, 3] - b[:, 1])
    union = area_a[:, None] + area_b[None, :] - inter
    out: FloatArray = np.where(union > 0, inter / np.maximum(union, 1e-12), 0.0).astype(np.float32)
    return out


def nms(boxes: FloatArray, scores: FloatArray, iou_threshold: float) -> list[int]:
    """Greedy non-maximum suppression; indices kept, best score first (ties: lower index)."""
    order = sorted(range(len(scores)), key=lambda i: (-float(scores[i]), i))
    keep: list[int] = []
    suppressed = np.zeros(len(scores), dtype=bool)
    ious = iou_matrix(boxes, boxes)
    for i in order:
        if suppressed[i]:
            continue
        keep.append(i)
        suppressed |= ious[i] > iou_threshold
    return keep


def postprocess(
    raw: RawDetections,
    specs: Sequence[DetectSpec],
    *,
    default_box_threshold: float,
    default_count_threshold: float,
    nms_iou: float = 0.5,
) -> list[DetectResult]:
    """Raw scores -> per-phrase boxes and counts.

    ``raw.scores`` rows: for each spec its target, then its negatives, in order. A
    candidate is dropped for a target when one of that target's negatives scores at
    least as high on it (the box is more like the negative).
    """
    out: list[DetectResult] = []
    boxes = np.clip(np.asarray(raw.boxes, dtype=np.float32).reshape(-1, 4), 0.0, 1.0)
    scores = np.asarray(raw.scores, dtype=np.float32)
    row = 0
    for spec in specs:
        presence = None if raw.presence is None else round(float(raw.presence[row]), 6)
        target = scores[row] if scores.size else np.zeros(len(boxes), np.float32)
        negs = scores[row + 1 : row + 1 + len(spec.negatives)]
        row += 1 + len(spec.negatives)
        box_th = default_box_threshold if spec.box_threshold is None else spec.box_threshold
        count_th = default_count_threshold if spec.count_threshold is None else spec.count_threshold
        max_score = float(target.max()) if target.size else 0.0
        keep_mask = target >= box_th
        if len(negs):
            keep_mask &= target > negs.max(axis=0)
        valid = (boxes[:, 2] > boxes[:, 0]) & (boxes[:, 3] > boxes[:, 1])
        idx = np.nonzero(keep_mask & valid)[0]
        kept = [int(idx[i]) for i in nms(boxes[idx], target[idx], nms_iou)][: spec.max_boxes]
        found = [
            DetectedBox(
                box=tuple(round(float(v), 5) for v in boxes[i]),  # type: ignore[arg-type]
                score=round(float(target[i]), 5),
                mask=None if raw.masks is None else raw.masks[i],
            )
            for i in kept
        ]
        out.append(
            DetectResult(
                id=spec.id,
                target=spec.target,
                negatives=spec.negatives,
                boxes=found,
                count=sum(1 for b in found if b.score >= count_th),
                max_score=round(max_score, 6),
                box_threshold=box_th,
                count_threshold=count_th,
                presence=presence,
            )
        )
    return out


def mask_rle(mask: npt.NDArray[np.bool_]) -> dict[str, Any]:
    """Uncompressed COCO RLE of a 2-D bool mask: column-major run lengths, starting with
    a run of zeros (possibly 0 long)."""
    flat = np.asarray(mask, dtype=bool).reshape(mask.shape[0], mask.shape[1]).ravel(order="F")
    if flat.size == 0:
        return {"size": [int(mask.shape[0]), int(mask.shape[1])], "counts": []}
    change = np.flatnonzero(flat[1:] != flat[:-1]) + 1
    edges = np.concatenate([[0], change, [flat.size]])
    runs = np.diff(edges).tolist()
    if flat[0]:
        runs = [0, *runs]
    return {"size": [int(mask.shape[0]), int(mask.shape[1])], "counts": [int(r) for r in runs]}


def phrases_of(specs: Sequence[DetectSpec]) -> list[str]:
    """The phrases the adapter scores, in the order ``postprocess`` reads them."""
    out: list[str] = []
    for s in specs:
        out.append(s.target)
        out.extend(s.negatives)
    return out


# --- the service ---------------------------------------------------------------------


@dataclass(slots=True)
class _Job:
    frame: PreparedFrame
    phrases: list[str]
    future: asyncio.Future[tuple[RawDetections, DetectTimings]]
    enqueued: float
    masks: bool = False
    taken: bool = False  # the worker has taken it off the queue


@dataclass(slots=True)
class DetectorService:
    """Batching, lazy load and idle unload around one detector adapter.

    ``executor`` is the single model thread shared with the heatmap service; when None
    (tests, a detector-only service) the service makes its own single thread.

    ``peers``: other detectors that must not stay loaded together with this one (the
    "swap" residency policy, for GPUs that cannot hold both): loading this detector first
    unloads them, on the model thread. Load and model call of a batch run in one model-
    thread task, so a peer can never unload a model between its load and its use.
    """

    factory: Callable[[], DetectorModel]
    info: DetectorInfo
    prepare: Callable[[bytes], PreparedFrame]  # thread-safe CPU work (decode, resize): app pool
    executor: ThreadPoolExecutor | None = None
    idle_unload_seconds: float = 300.0
    max_batch_frames: int = 4
    max_queue: int = 64
    clock: Callable[[], float] = time.monotonic
    state: State = State.IDLE
    last_error: str | None = None
    counters: dict[str, int] = field(
        default_factory=lambda: dict.fromkeys(
            ("requests", "batches", "loads", "unloads", "frames", "evictions", "abandoned"), 0
        )
    )
    peers: list[DetectorService] = field(default_factory=list)
    _model: DetectorModel | None = None
    _queue: asyncio.Queue[_Job | None] = field(default_factory=asyncio.Queue)
    _dead: int = 0  # queued jobs whose client has gone (cancelled, not yet taken off the queue)
    _worker: asyncio.Task[None] | None = None
    _own_executor: bool = False
    _closing: bool = False
    _last_used: float = 0.0

    def __post_init__(self) -> None:
        if self.executor is None:
            self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="perception-model")
            self._own_executor = True
        self._last_used = self.clock()

    # lifecycle

    async def start(self, *, load_now: bool = False) -> None:
        self._worker = asyncio.create_task(self._run(load_now), name="perception-detector")

    async def close(self, timeout: float = 30.0) -> None:
        if self._closing:
            return
        self._closing = True
        self._queue.put_nowait(None)
        if self._worker is not None:
            try:
                await asyncio.wait_for(asyncio.shield(self._worker), timeout)
            except TimeoutError:
                self._worker.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._worker
        while not self._queue.empty():
            job = self._queue.get_nowait()
            if job is not None and not job.future.done():
                job.future.set_exception(ShuttingDown("the service is shutting down"))
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(self.executor, self._unload_sync)
        if self._own_executor and self.executor is not None:
            pool = self.executor
            await loop.run_in_executor(None, lambda: pool.shutdown(wait=True))

    def health(self) -> dict[str, Any]:
        i = self.info
        body: dict[str, Any] = {
            "id": i.id,
            "status": self.state.value,
            "model": i.model_id,
            "revision": i.revision,
            "device": i.device,
            "dtype": i.dtype,
            "input_size": i.input_size,
            "box_threshold": i.box_threshold,
            "count_threshold": i.count_threshold,
            "licence": i.licence,
            "masks": i.masks,
            "loaded": self._model is not None,
            "queue": self._queue.qsize() - self._dead,
            **self.counters,
        }
        model = self._model
        if model is not None:
            body["text_cache"] = model.text_cache.stats()
        if self.last_error:
            body["last_error"] = self.last_error
        return body

    # public API

    async def detect(
        self, frame: PreparedFrame, phrases: Sequence[str], *, masks: bool = False
    ) -> tuple[RawDetections, DetectTimings]:
        if self._closing:
            raise ShuttingDown("the service is shutting down")
        if self._worker is None or self._worker.done():
            raise ModelUnavailable("the detector worker is not running")
        waiting = self._queue.qsize() - self._dead  # jobs whose client has gone do not count
        if waiting >= self.max_queue:
            raise Busy(f"{waiting} detection jobs queued; try again shortly")
        loop = asyncio.get_running_loop()
        job = _Job(
            frame=frame,
            phrases=list(phrases),
            future=loop.create_future(),
            enqueued=self.clock(),
            masks=masks and self.info.masks,
        )
        self.counters["requests"] += 1
        self._last_used = self.clock()
        self._queue.put_nowait(job)
        try:
            return await job.future
        except asyncio.CancelledError:  # the client gave up (the server cancels its handler)
            if not job.taken:
                self._dead += 1
            raise

    # worker

    async def _run(self, load_now: bool) -> None:
        loop = asyncio.get_running_loop()
        if load_now:
            with contextlib.suppress(ModelUnavailable):
                await self._ensure_loaded(loop)
        while True:
            timeout = None
            if self._model is not None and self.idle_unload_seconds > 0:
                timeout = max(0.0, self._last_used + self.idle_unload_seconds - self.clock())
            try:
                first = await asyncio.wait_for(self._queue.get(), timeout)
            except TimeoutError:
                if self.clock() - self._last_used >= self.idle_unload_seconds:
                    LOG.info("detector idle for %.0f s: unloading", self.idle_unload_seconds)
                    try:
                        await loop.run_in_executor(self.executor, self._unload_sync)
                    except Exception:
                        LOG.exception("detector unload failed")
                continue
            if first is None:
                return
            batch = [first]
            stop = False
            while len(batch) < self.max_batch_frames and not self._queue.empty():
                nxt = self._queue.get_nowait()
                if nxt is None:
                    stop = True
                    break
                batch.append(nxt)
            batch = self._live(batch)
            if batch:
                await self._process(loop, batch)
            self._last_used = self.clock()
            if stop:
                return

    def _live(self, batch: list[_Job]) -> list[_Job]:
        """The jobs whose client is still waiting; the others are dropped before the model."""
        kept = []
        for job in batch:
            if job.future.cancelled():  # the client gave up
                self._dead = max(0, self._dead - 1)
                self.counters["abandoned"] += 1
            elif not job.future.done():
                job.taken = True
                kept.append(job)
        return kept

    async def _ensure_loaded(self, loop: asyncio.AbstractEventLoop) -> float:
        if self._model is not None:
            return 0.0
        self.state = State.LOADING
        t0 = time.perf_counter()
        try:
            await loop.run_in_executor(self.executor, self._load_sync)
        except Exception as exc:
            self.state = State.FAILED
            self.last_error = f"{type(exc).__name__}: {exc}"
            LOG.exception("detector load failed")
            raise ModelUnavailable(self.last_error) from exc
        self.state = State.READY
        self.last_error = None
        return (time.perf_counter() - t0) * 1000

    def _load_sync(self) -> None:
        for peer in self.peers:  # swap policy: never two of the group in memory
            if peer._model is not None:
                LOG.info("detector %s: unloading %s first (swap policy)", self.info.id, peer.info.id)
                peer._unload_sync()
                peer.counters["evictions"] += 1
        self._model = self.factory()
        self.counters["loads"] += 1
        self.state = State.READY

    def _detect_sync(
        self, frames: list[PreparedFrame], phrases: list[list[str]], masks: bool
    ) -> list[RawDetections]:
        """Model thread: (re)load if a peer unloaded the model since, then run the batch."""
        if self._model is None:
            self._load_sync()
        model = self._model
        assert model is not None  # noqa: S101 - just loaded
        if masks:
            return model.detect(frames, phrases, masks=True)  # type: ignore[call-arg]
        return model.detect(frames, phrases)

    def _unload_sync(self) -> None:
        model = self._model
        if model is None:
            return
        self._model = None
        model.close()
        del model
        if torch.cuda.is_available() and self.info.device.startswith("cuda"):
            torch.cuda.synchronize()
            torch.cuda.empty_cache()
        self.counters["unloads"] += 1
        self.state = State.IDLE

    async def _process(self, loop: asyncio.AbstractEventLoop, batch: list[_Job]) -> None:
        start = self.clock()
        try:
            load_ms = await self._ensure_loaded(loop)
        except ModelUnavailable as exc:
            for job in batch:
                if not job.future.done():
                    job.future.set_exception(exc)
            return
        self.counters["batches"] += 1
        self.counters["frames"] += len(batch)
        t0 = time.perf_counter()
        try:
            outs = await loop.run_in_executor(
                self.executor,
                self._detect_sync,
                [j.frame for j in batch],
                [j.phrases for j in batch],
                any(j.masks for j in batch),
            )
        except Exception as exc:
            LOG.exception("detection batch failed")
            for job in batch:
                if not job.future.done():
                    job.future.set_exception(exc)
            return
        model_ms = (time.perf_counter() - t0) * 1000
        for job, raw in zip(batch, outs, strict=True):
            if not job.future.done():
                timings = DetectTimings(
                    queue_ms=(start - job.enqueued) * 1000,
                    load_ms=load_ms,
                    model_ms=model_ms,
                    batch_jobs=len(batch),
                    batch_frames=len(batch),
                )
                job.future.set_result((raw, timings))
