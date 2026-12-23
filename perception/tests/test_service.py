from __future__ import annotations

import asyncio

import numpy as np
import pytest
import torch

from openspan03_perception.heatmap import jpeg_to_pixels
from openspan03_perception.service import (
    LRU,
    ModelUnavailable,
    PerceptionService,
    ShuttingDown,
    State,
    TargetSpec,
)
from tests.conftest import INFO, Factory, make_jpeg


def _frame(seed: int) -> tuple[bytes, torch.Tensor]:
    data = make_jpeg(seed)
    return data, jpeg_to_pixels(data, 448)


def _state(service: PerceptionService) -> State:
    return service.state


def _targets(*names: str) -> list[TargetSpec]:
    return [TargetSpec(id=f"t{i}", target=n, negatives=None) for i, n in enumerate(names)]


async def test_concurrent_requests_share_one_image_and_one_text_encode(make_service, factory):
    service = make_service()
    await service.start()
    frame, px = _frame(1)
    other, px2 = _frame(2)
    jobs = [
        service.heatmap(frame, px, _targets("dog"), None),
        service.heatmap(frame, px, _targets("car", "person"), None),
        service.heatmap(other, px2, _targets("dog"), None),
        service.embed_image(frame, px),
    ]
    results = await asyncio.gather(*jobs)
    enc = factory.last
    assert enc.image_calls == 1  # one batched forward for the two distinct frames
    assert enc.image_frames == 2
    assert enc.tiny.text_calls == 1  # all new phrases in one text call
    assert service.counters["batches"] == 1
    assert results[0].timings.batch_jobs == 4
    assert results[0].timings.batch_frames == 2
    # same frame -> same global embedding, also from /embed/image
    assert np.array_equal(results[0].embedding, results[1].embedding)
    assert np.array_equal(results[3].vectors[0], results[0].embedding)
    assert not np.array_equal(results[0].embedding, results[2].embedding)
    assert [t.id for t in results[1].targets] == ["t0", "t1"]
    await service.close()


async def test_text_cache_avoids_text_encodes(make_service, factory):
    service = make_service()
    await service.start()
    frame, px = _frame(1)
    await service.heatmap(frame, px, _targets("dog"), None)
    calls = factory.last.tiny.text_calls
    prompts = factory.last.tiny.text_prompts
    assert prompts == 9 * 13  # target + 12 default negatives, 9 templates each
    res = await service.heatmap(frame, px, _targets("DOG "), None)  # normalised phrase
    assert factory.last.tiny.text_calls == calls
    assert service.text_cache.hits >= 13
    assert res.targets[0].target == "DOG "
    await service.heatmap(frame, px, _targets("cat"), None)
    assert factory.last.tiny.text_prompts == prompts + 9  # only the new phrase
    await service.close()


async def test_frame_cache_reuses_encodes_for_the_same_jpeg(make_service, factory):
    service = make_service(frame_cache_size=2)
    await service.start()
    frame, px = _frame(1)
    await service.heatmap(frame, px, _targets("dog"), None)
    await service.heatmap(frame, px, _targets("cat"), None)
    assert factory.last.image_calls == 1
    for seed in (2, 3):
        f, p = _frame(seed)
        await service.embed_image(f, p)
    await service.heatmap(frame, px, _targets("dog"), None)  # evicted by now
    assert factory.last.image_calls == 4
    await service.close()


async def test_frame_cache_can_be_disabled(make_service, factory):
    service = make_service(frame_cache_size=0)
    await service.start()
    frame, px = _frame(1)
    await service.embed_image(frame, px)
    await service.embed_image(frame, px)
    assert factory.last.image_calls == 2
    await service.close()


async def test_negatives_default_explicit_and_none(make_service):
    service = make_service()
    await service.start()
    frame, px = _frame(1)
    specs = [
        TargetSpec(id="a", target="dining table", negatives=None),
        TargetSpec(id="b", target="dog", negatives=("cat", "Dog bed")),
        TargetSpec(id="c", target="dog", negatives=()),
    ]
    res = await service.heatmap(frame, px, specs, None)
    a, b, c = res.targets
    assert "table" not in a.negatives
    assert len(a.negatives) == 11
    assert b.negatives == ("cat",)
    assert c.negatives == ()
    assert c.heat.dark_threshold is None
    assert c.heat.grid.max() == pytest.approx(1.0)
    await service.close()


async def test_dark_threshold_default_and_override(make_service):
    service = make_service(dark_threshold=1.0)
    await service.start()
    frame, px = _frame(1)
    dark = (await service.heatmap(frame, px, _targets("dog"), None)).targets[0].heat
    assert dark.dark
    assert dark.dark_threshold == 1.0
    assert not dark.grid.any()
    assert 0 < dark.raw_max < 1
    lit = (await service.heatmap(frame, px, _targets("dog"), 0.0)).targets[0].heat
    assert not lit.dark
    assert lit.raw_max == pytest.approx(dark.raw_max)
    assert lit.grid.max() == pytest.approx(lit.raw_max)
    await service.close()


async def test_embed_text_templates_and_normalisation(make_service, factory):
    service = make_service()
    await service.start()
    res = await service.embed_text(["a red car", "A  red car", "dog"])
    assert res.vectors.shape == (3, 16)
    assert np.allclose(np.linalg.norm(res.vectors, axis=1), 1.0, atol=1e-5)
    assert np.array_equal(res.vectors[0], res.vectors[1])
    ens = await service.embed_text(["dog"], "ensemble")
    assert not np.allclose(ens.vectors[0], res.vectors[2])
    with pytest.raises(ValueError, match="templates"):
        await service.embed_text(["dog"], "fancy")
    await service.close()


async def test_idle_unload_frees_and_reloads(make_service, factory):
    service = make_service(idle_unload_seconds=0.15)
    await service.start()
    frame, px = _frame(1)
    await service.heatmap(frame, px, _targets("dog"), None)
    assert _state(service) is State.READY
    first = factory.last
    for _ in range(50):
        await asyncio.sleep(0.05)
        if _state(service) is State.IDLE:
            break
    assert _state(service) is State.IDLE
    assert first.closed
    assert len(service.frame_cache) == 0
    assert len(service.text_cache) > 0  # CPU cache survives
    assert service.health()["status"] == "idle-unloaded"
    res = await service.heatmap(frame, px, _targets("dog"), None)
    assert len(factory.built) == 2
    assert _state(service) is State.READY
    assert res.timings.load_ms > 0
    assert factory.last.tiny.text_calls == 0  # served from the text cache
    assert service.counters["unloads"] == 1
    await service.close()


async def test_lazy_start_reports_idle_then_loads(make_service, factory):
    service = make_service()
    await service.start(load_now=False)
    await asyncio.sleep(0)
    assert service.health()["status"] == "idle-unloaded"
    assert factory.built == []
    await service.embed_text(["dog"])
    assert service.health()["status"] == "ready"
    await service.close()


async def test_load_failure_is_reported(make_service):
    bad = Factory(fail=True)
    service = make_service(encoder_factory=bad)
    await service.start()
    for _ in range(20):
        await asyncio.sleep(0.01)
        if service.state is State.FAILED:
            break
    assert service.state is State.FAILED
    with pytest.raises(ModelUnavailable, match="weights missing"):
        await service.embed_text(["dog"])
    assert "weights missing" in service.health()["last_error"]
    await service.close()


async def test_close_finishes_queued_work_then_refuses(make_service, factory):
    service = make_service()
    await service.start()
    frame, px = _frame(1)
    pending = [asyncio.ensure_future(service.heatmap(frame, px, _targets("dog"), None)) for _ in range(3)]
    await asyncio.sleep(0)
    await service.close()
    for fut in pending:
        assert fut.done()
        assert fut.result().targets[0].id == "t0"
    assert factory.last.closed
    with pytest.raises(ShuttingDown):
        await service.embed_text(["dog"])


async def test_one_bad_job_does_not_fail_the_batch(make_service):
    service = make_service()
    await service.start()
    frame, px = _frame(1)
    good = service.heatmap(frame, px, _targets("dog"), None)
    bad_px = px[:, :, :100, :100]  # wrong size for the model: this job's frame encode fails
    bad = service.heatmap(make_jpeg(9), bad_px, _targets("dog"), None)
    results = await asyncio.gather(good, bad, return_exceptions=True)
    assert not isinstance(results[0], BaseException)
    assert results[0].targets[0].heat.grid.shape == (32, 32)
    assert isinstance(results[1], Exception)
    again = await service.heatmap(frame, px, _targets("dog"), None)
    assert again.targets[0].heat.grid.shape == (32, 32)
    await service.close()


async def test_a_lone_bad_frame_does_not_fail_the_batch(make_service):
    service = make_service()
    await service.start()
    _, px = _frame(1)
    bad = service.heatmap(make_jpeg(9), px[:, :, :100, :100], _targets("dog"), None)
    text = service.embed_text(["dog"])
    results = await asyncio.gather(bad, text, return_exceptions=True)
    assert isinstance(results[0], Exception)
    assert not isinstance(results[1], BaseException)
    await service.close()


def test_lru():
    lru: LRU[str, int] = LRU(2)
    lru.put("a", 1)
    lru.put("b", 2)
    assert lru.get("a") == 1
    lru.put("c", 3)
    assert "b" not in lru
    assert lru.get("b") is None
    assert lru.stats() == {"size": 2, "capacity": 2, "hits": 1, "misses": 1}
    off: LRU[str, int] = LRU(0)
    off.put("a", 1)
    assert len(off) == 0


def test_health_shape():
    service = PerceptionService(Factory(), info=INFO, dark_threshold=0.99)
    body = service.health()
    for key in ("status", "model", "revision", "device", "dtype", "torch", "grid", "text_cache"):
        assert key in body
    assert body["status"] == "idle-unloaded"
