from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

import numpy as np
import pytest
import torch
from PIL import Image

from openspan03_perception.detector import (
    DetectorService,
    DetectSpec,
    RawDetections,
    iou_matrix,
    nms,
    phrases_of,
    postprocess,
)
from openspan03_perception.detectors.owlv2 import Owlv2Preparer
from openspan03_perception.heatmap import decode_rgb
from openspan03_perception.service import Busy, ModelUnavailable, ShuttingDown, State
from tests.conftest import make_jpeg
from tests.tiny_owl import INFO, CountingDetector, tiny_detector, tiny_preparer

# --- shared post-processing (exact logic, computed truth) -------------------------------

BOXES = np.array(
    [
        [0.10, 0.10, 0.30, 0.30],  # 0: object A
        [0.11, 0.11, 0.31, 0.31],  # 1: duplicate of A (suppressed by NMS)
        [0.60, 0.60, 0.90, 0.90],  # 2: object B
        [0.50, 0.00, 0.60, 0.10],  # 3: weak
        [0.40, 0.40, 0.40, 0.50],  # 4: zero width (invalid)
    ],
    dtype=np.float32,
)


def test_iou_matrix_and_nms():
    ious = iou_matrix(BOXES[:3], BOXES[:3])
    assert ious[0, 0] == pytest.approx(1.0)
    assert ious[0, 1] > 0.8
    assert ious[0, 2] == 0.0
    assert nms(BOXES[:3], np.array([0.9, 0.95, 0.5], np.float32), 0.5) == [1, 2]
    assert nms(BOXES[:0], np.zeros(0, np.float32), 0.5) == []
    # ties: the lower index wins, deterministically
    assert nms(BOXES[:2], np.array([0.7, 0.7], np.float32), 0.5) == [0]


def test_postprocess_thresholds_nms_count_and_order():
    raw = RawDetections(boxes=BOXES, scores=np.array([[0.9, 0.8, 0.6, 0.2, 0.99]], np.float32))
    (res,) = postprocess(
        raw, [DetectSpec(id="a", target="dog")], default_box_threshold=0.15, default_count_threshold=0.5
    )
    assert [b.score for b in res.boxes] == [0.9, 0.6, 0.2]  # NMS dropped 1, invalid 4 dropped
    assert res.count == 2
    assert res.max_score == pytest.approx(0.99)
    assert (res.box_threshold, res.count_threshold) == (0.15, 0.5)
    assert all(0 <= v <= 1 for b in res.boxes for v in b.box)


def test_postprocess_per_target_overrides_and_cap():
    raw = RawDetections(boxes=BOXES, scores=np.array([[0.9, 0.8, 0.6, 0.2, 0.0]], np.float32))
    spec = DetectSpec(id="a", target="dog", box_threshold=0.5, count_threshold=0.95, max_boxes=1)
    (res,) = postprocess(raw, [spec], default_box_threshold=0.0, default_count_threshold=0.0)
    assert [b.score for b in res.boxes] == [0.9]
    assert res.count == 0


def test_negatives_suppress_boxes_they_win():
    # rows: dog, its negative "cat", then person
    scores = np.array(
        [
            [0.9, 0.0, 0.6, 0.3, 0.0],
            [0.95, 0.0, 0.1, 0.0, 0.0],
            [0.0, 0.0, 0.0, 0.8, 0.0],
        ],
        np.float32,
    )
    specs = [DetectSpec(id="a", target="dog", negatives=("cat",)), DetectSpec(id="b", target="person")]
    assert phrases_of(specs) == ["dog", "cat", "person"]
    a, b = postprocess(
        RawDetections(BOXES, scores), specs, default_box_threshold=0.25, default_count_threshold=0.25
    )
    assert [x.score for x in a.boxes] == [0.6, 0.3]  # box 0 is more "cat" than "dog"
    assert [x.score for x in b.boxes] == [0.8]
    assert (a.count, b.count) == (2, 1)


def test_postprocess_with_no_candidates():
    raw = RawDetections(np.zeros((0, 4), np.float32), np.zeros((1, 0), np.float32))
    (res,) = postprocess(
        raw, [DetectSpec(id="a", target="x")], default_box_threshold=0.1, default_count_threshold=0.1
    )
    assert (res.boxes, res.count, res.max_score) == ([], 0, 0.0)


# --- the OWLv2 adapter with tiny random weights ---------------------------------------


def test_tiny_owlv2_scores_every_phrase_and_maps_boxes_into_the_frame():
    det = tiny_detector(min_score=0.0)
    prep = tiny_preparer()
    wide = prep(make_jpeg(1, size=(160, 64)))
    tall = prep(make_jpeg(2, size=(48, 120)))
    assert (wide.width, wide.height, tuple(wide.data.shape)) == (160, 64, (1, 3, 64, 64))
    outs = det.detect([wide, tall], [["dog", "cat"], ["person"]])
    assert outs[0].scores.shape == (2, outs[0].boxes.shape[0])
    assert outs[1].scores.shape == (1, outs[1].boxes.shape[0])
    for o in outs:
        assert o.boxes.shape[0] == 16  # (64 / 16) ** 2 patches, nothing filtered at min_score 0
        assert np.all((o.boxes >= 0) & (o.boxes <= 1))
        assert np.all((o.scores >= 0) & (o.scores <= 1))
    # the same frame alone gives the same scores (batching does not change results)
    alone = det.detect([wide], [["dog", "cat"]])[0]
    np.testing.assert_allclose(alone.scores, outs[0].scores, atol=1e-5)


def test_a_long_thin_picture_is_shrunk_before_it_is_padded_to_a_square():
    """8192 x 16 is a JPEG of a few KB, but 8192 x 8192 once padded: about 10 GB in the processor."""
    seen = []

    def processor(images: Image.Image, return_tensors: str) -> dict[str, torch.Tensor]:
        seen.append(images.size)
        return {"pixel_values": torch.zeros(1, 3, 64, 64)}

    thin = Owlv2Preparer(processor)(make_jpeg(1, size=(8192, 16)))
    assert seen == [(1920, 4)]
    assert (thin.width, thin.height) == (8192, 16)


def test_a_usual_picture_reaches_the_processor_unchanged():
    prep = tiny_preparer()
    jpeg = make_jpeg(1, size=(1920, 1080))
    direct = prep.processor(images=decode_rgb(jpeg), return_tensors="pt")["pixel_values"]
    assert torch.equal(prep(jpeg).data, direct)


def test_tiny_owlv2_caches_phrase_embeddings():
    det = tiny_detector()
    frame = tiny_preparer()(make_jpeg(3))
    det.detect([frame], [["dog", "cat"]])
    assert det.text_cache.stats()["misses"] == 2
    det.detect([frame], [["cat", "dog", "dog"]])
    stats = det.text_cache.stats()
    assert (stats["size"], stats["hits"], stats["misses"]) == (2, 2, 2)


def test_tiny_owlv2_with_no_phrases_for_a_frame():
    det = tiny_detector()
    frame = tiny_preparer()(make_jpeg(3))
    (out,) = det.detect([frame], [[]])
    assert out.boxes.shape == (0, 4)


# --- the service ----------------------------------------------------------------------


def _service(factory: Any = None, **kw: Any) -> DetectorService:
    return DetectorService(
        factory=factory or CountingDetector, info=INFO, prepare=tiny_preparer(), idle_unload_seconds=0, **kw
    )


async def test_concurrent_requests_are_batched_on_one_model_thread():
    built: list[CountingDetector] = []

    def factory():
        d = CountingDetector(delay=0.05)
        built.append(d)
        return d

    svc = _service(factory)
    await svc.start(load_now=True)
    frames = [svc.prepare(make_jpeg(i)) for i in range(4)]
    await svc.detect(frames[0], ["warm"])
    results = await asyncio.gather(*(svc.detect(f, ["dog"]) for f in frames))
    model = built[0]
    assert sum(n for n, _ in model.calls[1:]) == 4
    assert len(model.calls) < 5  # at least two frames shared a batch
    assert set(model.threads) == {"perception-model_0"}
    assert all(r[1].batch_jobs >= 1 for r in results)
    assert svc.health()["status"] == "ready"
    assert svc.health()["text_cache"]["size"] == 2
    await svc.close()
    assert model.closed


async def test_shares_the_heatmap_model_thread(make_service):
    service = make_service()
    await service.start()
    svc = _service(executor=service.model_executor)
    await svc.start()
    await svc.detect(svc.prepare(make_jpeg(1)), ["dog"])
    names = await asyncio.get_running_loop().run_in_executor(
        service.model_executor, lambda: threading.current_thread().name
    )
    assert names == "perception-model_0"
    assert svc.health()["frames"] == 1
    await svc.close()
    await service.close()


async def test_one_gpu_model_at_a_time_with_heatmaps(make_service, factory):
    """Heatmap and detector work interleave on one thread: they never overlap."""
    active = 0
    worst = 0
    lock = threading.Lock()

    def enter() -> None:
        nonlocal active, worst
        with lock:
            active += 1
            worst = max(worst, active)

    def leave() -> None:
        nonlocal active
        with lock:
            active -= 1

    class Slow(CountingDetector):
        def detect(self, frames, phrases):
            enter()
            time.sleep(0.02)
            try:
                return super().detect(frames, phrases)
            finally:
                leave()

    from tests.tiny_tips import CountingEncoder

    class SlowEnc(CountingEncoder):
        def encode_images(self, pixels):
            enter()
            time.sleep(0.02)
            try:
                return super().encode_images(pixels)
            finally:
                leave()

    service = make_service(encoder_factory=SlowEnc)
    await service.start()
    svc = _service(Slow, executor=service.model_executor)
    await svc.start()
    from openspan03_perception.heatmap import jpeg_to_pixels
    from openspan03_perception.service import TargetSpec

    jobs = []
    for i in range(4):
        jpeg = make_jpeg(20 + i)
        jobs.append(service.heatmap(jpeg, jpeg_to_pixels(jpeg, 448), [TargetSpec("a", "dog", None)], 0.0))
        jobs.append(svc.detect(svc.prepare(jpeg), ["dog"]))
    await asyncio.gather(*jobs)
    assert worst == 1
    await svc.close()
    await service.close()


async def test_idle_unload_then_reload():
    clock = [0.0]
    built: list[CountingDetector] = []

    def factory():
        d = CountingDetector()
        built.append(d)
        return d

    svc = DetectorService(
        factory=factory, info=INFO, prepare=tiny_preparer(), idle_unload_seconds=0.05, clock=lambda: clock[0]
    )
    await svc.start(load_now=True)
    frame = svc.prepare(make_jpeg(1))
    await svc.detect(frame, ["dog"])
    clock[0] = 1.0
    for _ in range(100):
        await asyncio.sleep(0.01)
        if svc.state is State.IDLE:
            break
    assert svc.state is State.IDLE
    assert built[0].closed
    await svc.detect(frame, ["dog"])
    assert len(built) == 2
    assert svc.health()["loads"] == 2
    await svc.close()


async def test_load_failure_is_model_unavailable():
    def broken():
        raise RuntimeError("no weights")

    svc = _service(broken)
    await svc.start()
    with pytest.raises(ModelUnavailable, match="no weights"):
        await svc.detect(svc.prepare(make_jpeg(1)), ["dog"])
    assert svc.health()["status"] == "failed"
    assert "no weights" in svc.health()["last_error"]
    await svc.close()


async def test_full_queue_is_busy_and_closed_service_refuses():
    svc = _service(lambda: CountingDetector(delay=0.2), max_queue=1)
    await svc.start(load_now=True)
    frame = svc.prepare(make_jpeg(1))
    first = asyncio.ensure_future(svc.detect(frame, ["dog"]))
    await asyncio.sleep(0.05)  # the worker took it
    second = asyncio.ensure_future(svc.detect(frame, ["dog"]))
    await asyncio.sleep(0)
    with pytest.raises(Busy):
        await svc.detect(frame, ["dog"])
    await asyncio.gather(first, second)
    await svc.close()
    with pytest.raises(ShuttingDown):
        await svc.detect(frame, ["dog"])


async def test_not_started_is_unavailable():
    svc = _service()
    with pytest.raises(ModelUnavailable):
        await svc.detect(svc.prepare(make_jpeg(1)), ["dog"])
    await svc.close()
