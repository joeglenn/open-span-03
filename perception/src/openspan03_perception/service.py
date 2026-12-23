"""Model lifecycle, micro-batching and caches.

One worker task owns the model; every model call (text and image encoding, heatmap
maths, load and unload) runs on one dedicated thread, ``perception-model``, which is
the model lock. The job queue is bounded (``max_queue``; beyond it requests get
``Busy``). Requests queue jobs; the worker takes everything queued at that
moment as one batch, encodes every new phrase in one text call and every distinct
frame once, then answers each job. When nothing has been asked for
``idle_unload_seconds`` the worker drops the model and frees device memory; the next
job loads it again (health reports ``idle-unloaded`` and then ``loading``).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import hashlib
import logging
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Generic, TypeVar

import numpy as np
import torch
import torch.nn.functional as F

from openspan03_perception.encoder import Encoder, release_device_memory, synchronize
from openspan03_perception.heatmap import (
    DEFAULT_NEGATIVES,
    HEATMAP_TEMPLATES,
    TEMPLATES,
    TargetGrid,
    filter_negatives,
    normalise_phrase,
    prompts_for,
    target_grid,
)

LOG = logging.getLogger("openspan03_perception.service")

K = TypeVar("K", bound=Hashable)
V = TypeVar("V")


class State(StrEnum):
    LOADING = "loading"
    READY = "ready"
    IDLE = "idle-unloaded"
    FAILED = "failed"


class ModelUnavailable(Exception):
    """The model could not be loaded."""


class ShuttingDown(Exception):
    """The service is stopping and takes no new work."""


class Busy(Exception):
    """The job queue is full."""


class LRU(Generic[K, V]):
    def __init__(self, capacity: int) -> None:
        self.capacity = capacity
        self._data: OrderedDict[K, V] = OrderedDict()
        self.hits = 0
        self.misses = 0

    def get(self, key: K) -> V | None:
        value = self._data.get(key)
        if value is None:
            self.misses += 1
            return None
        self._data.move_to_end(key)
        self.hits += 1
        return value

    def put(self, key: K, value: V) -> None:
        if self.capacity <= 0:
            return
        self._data[key] = value
        self._data.move_to_end(key)
        while len(self._data) > self.capacity:
            self._data.popitem(last=False)

    def clear(self) -> None:
        self._data.clear()

    def __contains__(self, key: object) -> bool:
        return key in self._data

    def __len__(self) -> int:
        return len(self._data)

    def stats(self) -> dict[str, int]:
        return {"size": len(self._data), "capacity": self.capacity, "hits": self.hits, "misses": self.misses}


@dataclass(frozen=True, slots=True)
class TargetSpec:
    id: str
    target: str
    negatives: tuple[str, ...] | None  # None: the default negative set


@dataclass(frozen=True, slots=True)
class TargetResult:
    id: str
    target: str
    negatives: tuple[str, ...]
    heat: TargetGrid


@dataclass(frozen=True, slots=True)
class Timings:
    queue_ms: float
    load_ms: float
    text_ms: float
    image_ms: float
    heatmap_ms: float
    batch_jobs: int
    batch_frames: int


@dataclass(frozen=True, slots=True)
class HeatmapResult:
    targets: list[TargetResult]
    embedding: np.ndarray
    timings: Timings


@dataclass(frozen=True, slots=True)
class EmbedResult:
    vectors: np.ndarray  # (n, D) float32, unit length
    timings: Timings


@dataclass(slots=True)
class _Job:
    kind: str  # "heatmap" | "text" | "image"
    future: asyncio.Future[Any]
    enqueued: float
    frame_key: str = ""
    pixels: torch.Tensor | None = None
    targets: Sequence[TargetSpec] = ()
    dark_threshold: float = 0.0
    texts: Sequence[str] = ()
    templates: str = "plain"
    negatives_used: list[tuple[str, ...]] = field(default_factory=list)
    taken: bool = False  # the worker has taken it off the queue


def frame_key(jpeg: bytes) -> str:
    return hashlib.sha256(jpeg).hexdigest()


@dataclass(frozen=True, slots=True)
class ModelInfo:
    model_id: str
    revision: str
    device: str
    dtype: str
    embed_dim: int
    image_size: int
    grid: int


class PerceptionService:
    def __init__(
        self,
        encoder_factory: Callable[[], Encoder],
        *,
        info: ModelInfo,
        dark_threshold: float,
        idle_unload_seconds: float = 300.0,
        text_cache_size: int = 4096,
        frame_cache_size: int = 8,
        max_batch_frames: int = 8,
        max_batch_jobs: int = 64,
        max_queue: int = 256,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._factory = encoder_factory
        self.info = info
        self.dark_threshold = dark_threshold
        self.idle_unload_seconds = idle_unload_seconds
        self.max_batch_frames = max(1, max_batch_frames)
        self.max_batch_jobs = max(1, max_batch_jobs)
        self.max_queue = max(1, max_queue)
        self._clock = clock
        self._encoder: Encoder | None = None
        self.state = State.IDLE
        self.last_error: str | None = None
        self.text_cache: LRU[tuple[str, str], torch.Tensor] = LRU(text_cache_size)
        self.frame_cache: LRU[str, tuple[torch.Tensor, torch.Tensor]] = LRU(frame_cache_size)
        self._queue: asyncio.Queue[_Job | None] = asyncio.Queue()
        self._pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="perception-model"
        )
        self._worker: asyncio.Task[None] | None = None
        self._closing = False
        self._last_used = clock()
        self.counters = dict.fromkeys(
            ("requests", "batches", "loads", "unloads", "text_encodes", "image_encodes", "abandoned"), 0
        )
        self._dead = 0  # queued jobs whose client has gone (cancelled, not yet taken off the queue)

    @property
    def model_executor(self) -> concurrent.futures.ThreadPoolExecutor:
        """The single model thread; the detector runs on it too (one GPU model at a time)."""
        return self._pool

    # --- lifecycle -------------------------------------------------------------------

    async def start(self, *, load_now: bool = True) -> None:
        self._worker = asyncio.create_task(self._run(load_now), name="perception-worker")

    async def close(self, timeout: float = 30.0) -> None:
        """Finish queued work, then unload and stop the model thread."""
        if self._closing:
            return
        self._closing = True
        self._queue.put_nowait(None)
        if self._worker is not None:
            try:
                await asyncio.wait_for(asyncio.shield(self._worker), timeout)
            except TimeoutError:
                LOG.warning("shutdown: worker did not finish in %.0f s; cancelling", timeout)
                self._worker.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._worker
        while not self._queue.empty():
            job = self._queue.get_nowait()
            if job is not None and not job.future.done():
                job.future.set_exception(ShuttingDown("the service is shutting down"))
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(self._pool, self._unload_sync)
        await loop.run_in_executor(None, lambda: self._pool.shutdown(wait=True))

    def health(self) -> dict[str, Any]:
        info = self.info
        body: dict[str, Any] = {
            "status": self.state.value,
            "model": info.model_id,
            "revision": info.revision,
            "device": info.device,
            "dtype": info.dtype,
            "torch": torch.__version__,
            "grid": info.grid,
            "image_size": info.image_size,
            "embed_dim": info.embed_dim,
            "dark_threshold": self.dark_threshold,
            "idle_unload_seconds": self.idle_unload_seconds,
            "idle_seconds": round(self._clock() - self._last_used, 1),
            "queue": self._queue.qsize() - self._dead,
            "text_cache": self.text_cache.stats(),
            "frame_cache": self.frame_cache.stats(),
            **self.counters,
        }
        if self.last_error:
            body["last_error"] = self.last_error
        if info.device.startswith("cuda"):
            body["gpu_memory_allocated_mb"] = round(torch.cuda.memory_allocated() / 2**20, 1)
        return body

    # --- public API --------------------------------------------------------------------

    async def heatmap(
        self, jpeg: bytes, pixels: torch.Tensor, targets: Sequence[TargetSpec], dark_threshold: float | None
    ) -> HeatmapResult:
        job = self._job("heatmap")
        job.frame_key = frame_key(jpeg)
        job.pixels = pixels
        job.targets = targets
        job.dark_threshold = self.dark_threshold if dark_threshold is None else dark_threshold
        result: HeatmapResult = await self._submit(job)
        return result

    async def embed_text(self, texts: Sequence[str], templates: str = "plain") -> EmbedResult:
        if templates not in TEMPLATES:
            raise ValueError(f"templates must be one of {', '.join(TEMPLATES)}")
        job = self._job("text")
        job.texts = texts
        job.templates = templates
        result: EmbedResult = await self._submit(job)
        return result

    async def embed_image(self, jpeg: bytes, pixels: torch.Tensor) -> EmbedResult:
        job = self._job("image")
        job.frame_key = frame_key(jpeg)
        job.pixels = pixels
        result: EmbedResult = await self._submit(job)
        return result

    def _job(self, kind: str) -> _Job:
        if self._closing:
            raise ShuttingDown("the service is shutting down")
        loop = asyncio.get_running_loop()
        return _Job(kind=kind, future=loop.create_future(), enqueued=self._clock())

    async def _submit(self, job: _Job) -> Any:
        if self._worker is None or self._worker.done():
            raise ModelUnavailable("the model worker is not running")
        waiting = self._queue.qsize() - self._dead  # jobs whose client has gone do not count
        if waiting >= self.max_queue:
            raise Busy(f"{waiting} jobs queued; try again shortly")
        self.counters["requests"] += 1
        self._last_used = self._clock()
        self._queue.put_nowait(job)
        try:
            return await job.future
        except asyncio.CancelledError:  # the client gave up (the server cancels its handler)
            if not job.taken:
                self._dead += 1
            raise

    # --- worker ------------------------------------------------------------------------

    async def _run(self, load_now: bool) -> None:
        loop = asyncio.get_running_loop()
        if load_now:
            with contextlib.suppress(ModelUnavailable):  # reported by health; retried per batch
                await self._ensure_loaded(loop)
        while True:
            timeout = None
            if self._encoder is not None and self.idle_unload_seconds > 0:
                timeout = max(0.0, self._last_used + self.idle_unload_seconds - self._clock())
            try:
                first = await asyncio.wait_for(self._queue.get(), timeout)
            except TimeoutError:
                if self._clock() - self._last_used >= self.idle_unload_seconds:
                    LOG.info("idle for %.0f s: unloading the model", self.idle_unload_seconds)
                    try:
                        await loop.run_in_executor(self._pool, self._unload_sync)
                    except Exception:
                        LOG.exception("unload failed")
                continue
            if first is None:
                return
            batch = [first]
            stop = False
            while len(batch) < self.max_batch_jobs and not self._queue.empty():
                nxt = self._queue.get_nowait()
                if nxt is None:
                    stop = True
                    break
                batch.append(nxt)
            batch = self._live(batch)
            if batch:
                await self._process(loop, batch)
            self._last_used = self._clock()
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
        if self._encoder is not None:
            return 0.0
        self.state = State.LOADING
        t0 = time.perf_counter()
        try:
            await loop.run_in_executor(self._pool, self._load_sync)
        except Exception as exc:
            self.state = State.FAILED
            self.last_error = f"{type(exc).__name__}: {exc}"
            LOG.exception("model load failed")
            raise ModelUnavailable(self.last_error) from exc
        self.state = State.READY
        self.last_error = None
        ms = (time.perf_counter() - t0) * 1000
        LOG.info("model ready in %.0f ms", ms)
        return ms

    def _load_sync(self) -> None:
        self._encoder = self._factory()
        self.counters["loads"] += 1

    def _unload_sync(self) -> None:
        enc = self._encoder
        if enc is None:
            return
        self._encoder = None
        self.frame_cache.clear()  # device tensors; the text cache is on the CPU and stays
        enc.close()
        del enc
        release_device_memory(torch.device("cuda" if self.info.device.startswith("cuda") else "cpu"))
        self.counters["unloads"] += 1
        self.state = State.IDLE

    async def _process(self, loop: asyncio.AbstractEventLoop, batch: list[_Job]) -> None:
        start = self._clock()
        try:
            load_ms = await self._ensure_loaded(loop)
        except ModelUnavailable as exc:
            for job in batch:
                if not job.future.done():
                    job.future.set_exception(exc)
            return
        self.counters["batches"] += 1
        try:
            outputs, text_ms, image_ms, n_frames = await loop.run_in_executor(
                self._pool, self._compute_sync, batch
            )
        except Exception as exc:
            LOG.exception("batch failed")
            for job in batch:
                if not job.future.done():
                    job.future.set_exception(exc)
            return
        for job, res in zip(batch, outputs, strict=True):
            if job.future.done():
                continue
            if isinstance(res, Exception):
                job.future.set_exception(res)
                continue
            vectors_or_targets, embedding, heat_ms = res
            timings = Timings(
                queue_ms=(start - job.enqueued) * 1000,
                load_ms=load_ms,
                text_ms=text_ms,
                image_ms=image_ms,
                heatmap_ms=heat_ms,
                batch_jobs=len(batch),
                batch_frames=n_frames,
            )
            if job.kind == "heatmap":
                job.future.set_result(HeatmapResult(vectors_or_targets, embedding, timings))
            else:
                job.future.set_result(EmbedResult(embedding, timings))

    # --- model thread ------------------------------------------------------------------

    def _compute_sync(self, batch: list[_Job]) -> tuple[list[Any], float, float, int]:
        """Returns per job ``(targets, vectors, heatmap_ms)`` or an exception, plus the
        batch's text and image milliseconds and its number of distinct frames."""
        enc = self._encoder
        if enc is None:  # pragma: no cover - guarded by _ensure_loaded
            raise ModelUnavailable("model not loaded")
        # 1. every phrase this batch needs, as (template set, phrase) keys
        keys: list[tuple[str, str]] = []
        for job in batch:
            if job.kind == "heatmap":
                job.negatives_used = []
                for spec in job.targets:
                    negs = DEFAULT_NEGATIVES if spec.negatives is None else spec.negatives
                    used = tuple(filter_negatives(negs, spec.target))
                    job.negatives_used.append(used)
                    keys.append((HEATMAP_TEMPLATES, normalise_phrase(spec.target)))
                    keys.extend((HEATMAP_TEMPLATES, n) for n in used)
            elif job.kind == "text":
                keys.extend((job.templates, normalise_phrase(t)) for t in job.texts)
        t0 = time.perf_counter()
        text = self._text_vectors(enc, keys)
        synchronize(enc.device)
        t1 = time.perf_counter()
        # 2. every distinct frame once (frame cache first, then batched encodes)
        failed: dict[str, Exception] = {}
        frames = self._frame_features(enc, batch, failed)
        synchronize(enc.device)
        t2 = time.perf_counter()
        out: list[Any] = []
        for job in batch:
            if job.kind != "text" and job.frame_key in failed:
                out.append(failed[job.frame_key])
                continue
            try:
                if job.kind == "text":
                    vecs = torch.stack([text[(job.templates, normalise_phrase(t))] for t in job.texts])
                    out.append(([], vecs.numpy().astype(np.float32), 0.0))
                elif job.kind == "image":
                    glob, _ = frames[job.frame_key]
                    out.append(([], glob[None].numpy().astype(np.float32), 0.0))
                else:
                    th = time.perf_counter()
                    targets = self._heat(enc, job, text, frames[job.frame_key][1])
                    emb = frames[job.frame_key][0].numpy().astype(np.float32)
                    out.append((targets, emb, (time.perf_counter() - th) * 1000))
            except Exception as exc:
                LOG.exception("job failed")
                out.append(exc)
        return out, (t1 - t0) * 1000, (t2 - t1) * 1000, len(frames)

    def _heat(
        self, enc: Encoder, job: _Job, text: dict[tuple[str, str], torch.Tensor], patches: torch.Tensor
    ) -> list[TargetResult]:
        results: list[TargetResult] = []
        empty = torch.zeros(0, enc.embed_dim, device=patches.device)
        for spec, used in zip(job.targets, job.negatives_used, strict=True):
            tvec = text[(HEATMAP_TEMPLATES, normalise_phrase(spec.target))].to(patches.device)
            nvec = (
                torch.stack([text[(HEATMAP_TEMPLATES, n)] for n in used]).to(patches.device)
                if used
                else empty
            )
            heat = target_grid(
                patches,
                tvec,
                nvec,
                temperature=enc.temperature,
                grid=enc.grid,
                dark_threshold=job.dark_threshold,
            )
            results.append(TargetResult(id=spec.id, target=spec.target, negatives=used, heat=heat))
        return results

    def _text_vectors(self, enc: Encoder, keys: list[tuple[str, str]]) -> dict[tuple[str, str], torch.Tensor]:
        found: dict[tuple[str, str], torch.Tensor] = {}
        missing: list[tuple[str, str]] = []
        for key in dict.fromkeys(keys):
            vec = self.text_cache.get(key)
            if vec is None:
                missing.append(key)
            else:
                found[key] = vec
        if missing:
            prompts: list[str] = []
            for tset, phrase in missing:
                prompts.extend(prompts_for(phrase, tset))
            emb = enc.encode_text(prompts).float().cpu()
            self.counters["text_encodes"] += 1
            pos = 0
            for key in missing:
                n = len(TEMPLATES[key[0]])
                vec = F.normalize(emb[pos : pos + n].mean(dim=0), dim=-1)
                pos += n
                found[key] = vec
                self.text_cache.put(key, vec)
        return found

    def _frame_features(
        self, enc: Encoder, batch: list[_Job], failed: dict[str, Exception]
    ) -> dict[str, tuple[torch.Tensor, torch.Tensor]]:
        frames: dict[str, tuple[torch.Tensor, torch.Tensor]] = {}
        todo: dict[str, torch.Tensor] = {}
        for job in batch:
            if job.kind == "text" or job.frame_key in frames or job.frame_key in todo:
                continue
            cached = self.frame_cache.get(job.frame_key)
            if cached is not None:
                frames[job.frame_key] = cached
            elif job.pixels is not None:
                todo[job.frame_key] = job.pixels
        items = list(todo.items())
        for i in range(0, len(items), self.max_batch_frames):
            chunk = items[i : i + self.max_batch_frames]
            try:
                self._encode_frames(enc, chunk, frames)
            except Exception as exc:
                if len(chunk) == 1:
                    failed[chunk[0][0]] = exc
                    continue
                LOG.warning("batched frame encode failed; encoding %d frames one by one", len(chunk))
                for item in chunk:
                    try:
                        self._encode_frames(enc, [item], frames)
                    except Exception as exc:
                        failed[item[0]] = exc
        return frames

    def _encode_frames(
        self,
        enc: Encoder,
        chunk: list[tuple[str, torch.Tensor]],
        frames: dict[str, tuple[torch.Tensor, torch.Tensor]],
    ) -> None:
        feats = enc.encode_images(torch.cat([px for _, px in chunk], dim=0))
        self.counters["image_encodes"] += 1
        for j, (key, _) in enumerate(chunk):
            entry = (feats.global_embedding[j].cpu(), feats.patches[j])
            frames[key] = entry
            self.frame_cache.put(key, entry)
