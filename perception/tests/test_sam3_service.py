"""SAM 3 in the service: the second detector, request routing, masks, presence, the
residency policy (keep both loaded / swap) and the command line."""

from __future__ import annotations

import json
from typing import Any

import numpy as np
import pytest

from openspan03_perception import __main__ as cli
from openspan03_perception.app import DETECTOR_KEY, DETECTOR_PROBLEMS_KEY, DETECTORS_KEY, build_app
from openspan03_perception.detector import DetectorService, DetectSpec, RawDetections, mask_rle, postprocess
from tests.conftest import AUTH, KEY, b64, make_jpeg
from tests.pins import pin_snapshot
from tests.tiny_owl import INFO as OWL_INFO
from tests.tiny_owl import CountingDetector
from tests.tiny_owl import tiny_preparer as owl_preparer
from tests.tiny_sam3 import INFO as SAM_INFO
from tests.tiny_sam3 import tiny_detector as sam_detector
from tests.tiny_sam3 import tiny_preparer as sam_preparer

# --- exact logic ------------------------------------------------------------------------


def test_mask_rle_is_column_major_and_starts_with_zeros():
    m = np.array([[0, 1, 1], [0, 1, 0]], dtype=bool)  # columns: (0,0) (1,1) (1,0)
    assert mask_rle(m) == {"size": [2, 3], "counts": [2, 3, 1]}
    full = np.ones((2, 2), dtype=bool)
    assert mask_rle(full) == {"size": [2, 2], "counts": [0, 4]}
    assert mask_rle(np.zeros((1, 3), bool)) == {"size": [1, 3], "counts": [3]}


def test_postprocess_carries_presence_and_masks_in_nms_order():
    boxes = np.array([[0.1, 0.1, 0.3, 0.3], [0.6, 0.6, 0.9, 0.9], [0.11, 0.1, 0.31, 0.3]], np.float32)
    masks = np.zeros((3, 4, 4), bool)
    masks[1, 0, 0] = True
    raw = RawDetections(
        boxes=boxes,
        scores=np.array([[0.5, 0.9, 0.4]], np.float32),
        presence=np.array([0.8], np.float32),
        masks=masks,
    )
    (res,) = postprocess(
        raw, [DetectSpec(id="a", target="dog")], default_box_threshold=0.3, default_count_threshold=0.6
    )
    assert res.presence == pytest.approx(0.8)
    assert [b.score for b in res.boxes] == [0.9, 0.5]  # box 2 suppressed by box 0
    assert res.boxes[0].mask is not None
    assert bool(res.boxes[0].mask[0, 0])
    assert res.count == 1


# --- residency policy ---------------------------------------------------------------------


class Tracked(CountingDetector):
    live: set[int] = set()  # noqa: RUF012 - shared on purpose: models in memory right now
    most = 0

    def __init__(self) -> None:
        super().__init__()
        Tracked.live.add(id(self))
        Tracked.most = max(Tracked.most, len(Tracked.live))

    def close(self) -> None:
        Tracked.live.discard(id(self))
        super().close()


def _pair(swap: bool) -> tuple[DetectorService, DetectorService]:
    a = DetectorService(factory=Tracked, info=OWL_INFO, prepare=owl_preparer(), idle_unload_seconds=0)
    b = DetectorService(
        factory=Tracked, info=SAM_INFO, prepare=owl_preparer(), executor=a.executor, idle_unload_seconds=0
    )
    if swap:
        a.peers, b.peers = [b], [a]
    return a, b


@pytest.mark.parametrize("swap", [False, True])
async def test_residency_keep_holds_both_and_swap_holds_one(swap):
    Tracked.live.clear()
    Tracked.most = 0
    a, b = _pair(swap)
    await a.start()
    await b.start()
    frame = a.prepare(make_jpeg(1))
    for _ in range(3):
        await a.detect(frame, ["dog"])
        await b.detect(frame, ["dog"])
    assert Tracked.most == (1 if swap else 2)
    assert a.health()["loads"] == (3 if swap else 1)
    assert a.health()["evictions"] == (3 if swap else 0)
    assert b.health()["evictions"] == (2 if swap else 0)
    await b.close()
    await a.close()


async def test_swap_reloads_a_model_that_a_peer_unloaded_between_load_and_call():
    a, b = _pair(swap=True)
    await a.start(load_now=True)
    await b.start(load_now=True)  # evicts a after a loaded
    assert a.health()["loaded"] is False
    raw, _ = await a.detect(a.prepare(make_jpeg(2)), ["dog"])
    assert raw.scores.shape[0] == 1
    assert a.health()["status"] == "ready"
    await b.close()
    await a.close()


# --- the API ----------------------------------------------------------------------------


@pytest.fixture
async def two_detectors(aiohttp_client, make_service):
    made: list[Any] = []

    async def make(*, sam: bool = True, problems: dict[str, str] | None = None):
        service = make_service()
        await service.start()
        owl = DetectorService(
            factory=CountingDetector,
            info=OWL_INFO,
            prepare=owl_preparer(),
            executor=service.model_executor,
            idle_unload_seconds=0,
        )
        extra = {}
        if sam:
            extra["sam3"] = DetectorService(
                factory=lambda: sam_detector(min_score=0.0),
                info=SAM_INFO,
                prepare=sam_preparer(),
                executor=service.model_executor,
                idle_unload_seconds=0,
            )
        for d in (owl, *extra.values()):
            await d.start()
        made.append((service, [owl, *extra.values()]))
        app = build_app(service, KEY, detector=owl, extra_detectors=extra, extra_problems=problems)
        return await aiohttp_client(app)

    yield make
    for service, dets in made:
        for d in dets:
            await d.close()
        await service.close()


def body(**kw: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "image": b64(make_jpeg(1, size=(160, 96))),
        "targets": [{"id": "a1", "target": "dog"}, {"id": "a2", "target": "person"}],
        "box_threshold": 0.0,
        "count_threshold": 0.26,
    }
    out.update(kw)
    return out


async def test_detect_routes_to_sam3_and_returns_presence(two_detectors):
    client = await two_detectors()
    resp = await client.post("/v1/detect", json=body(detector="sam3"), headers=AUTH)
    assert resp.status == 200, await resp.text()
    data = await resp.json()
    assert (data["detector"], data["model"]) == ("sam3", "test/tiny-sam3")
    for r in data["results"]:
        assert 0.0 <= r["presence"] <= 1.0
        assert r["count"] == sum(1 for b in r["boxes"] if b["score"] >= 0.26)
        assert all("mask" not in b for b in r["boxes"])
    default = await (await client.post("/v1/detect", json=body(), headers=AUTH)).json()
    assert default["detector"] == "owlv2"
    assert all("presence" not in r for r in default["results"])


async def test_sam3_masks_on_request(two_detectors):
    client = await two_detectors()
    data = await (
        await client.post("/v1/detect", json=body(detector="sam3", masks=True), headers=AUTH)
    ).json()
    boxes = [b for r in data["results"] for b in r["boxes"]]
    assert boxes
    for b in boxes:
        h, w = b["mask"]["size"]
        assert sum(b["mask"]["counts"]) == h * w
    resp = await client.post("/v1/detect", json=body(masks=True), headers=AUTH)
    assert resp.status == 400
    assert "no masks" in (await resp.json())["error"]["message"]
    resp = await client.post("/v1/detect", json=body(detector="sam3", masks="yes"), headers=AUTH)
    assert resp.status == 400


async def test_unconfigured_detector_is_501_with_the_reason(two_detectors):
    client = await two_detectors(sam=False, problems={"sam3": "sam3: no --sam3-dir given"})
    resp = await client.post("/v1/detect", json=body(detector="sam3"), headers=AUTH)
    assert resp.status == 501
    err = (await resp.json())["error"]
    assert (err["code"], err["message"]) == ("detector_unavailable", "sam3: no --sam3-dir given")
    resp = await client.post("/v1/detect", json=body(detector="nope"), headers=AUTH)
    assert resp.status == 501
    resp = await client.post("/v1/detect", json=body(detector=3), headers=AUTH)
    assert resp.status == 400
    health = await (await client.get("/health", headers=AUTH)).json()
    assert list(health["detectors"]) == ["owlv2"]
    assert health["detectors_problems"] == {"sam3": "sam3: no --sam3-dir given"}


async def test_health_lists_every_detector(two_detectors):
    client = await two_detectors()
    health = await (await client.get("/health", headers=AUTH)).json()
    assert set(health["detectors"]) == {"owlv2", "sam3"}
    assert health["detector"]["id"] == "owlv2"
    sam = health["detectors"]["sam3"]
    assert (sam["masks"], sam["loaded"], sam["box_threshold"]) == (True, False, 0.0)
    assert health["capabilities"]["detectors"]["sam3"] is True


# --- command line -----------------------------------------------------------------------

REV = "c" * 40


def _snapshots(tmp_path: Any) -> tuple[Any, Any, Any]:
    model = tmp_path / "tips"
    model.mkdir()
    (model / "config.json").write_text(json.dumps({"vision_config": {"image_size": 448, "patch_size": 14}}))
    pin_snapshot(model, "google/tipsv2-b14", REV)
    key = tmp_path / "key"
    key.write_text("k")
    key.chmod(0o600)
    sam = tmp_path / "sam3"
    sam.mkdir()
    (sam / "config.json").write_text("{}")
    pin_snapshot(sam, "facebook/sam3", REV)
    return model, key, sam


def _app(tmp_path, monkeypatch, extra: list[str]) -> Any:
    from openspan03_perception.detectors import sam3
    from openspan03_perception.encoder import TipsEncoder
    from tests.tiny_tips import CountingEncoder

    model, key, _ = _snapshots(tmp_path)
    captured: dict[str, Any] = {}
    monkeypatch.setattr("aiohttp.web.run_app", lambda app, **kw: captured.update(app=app))
    monkeypatch.setattr(TipsEncoder, "load", classmethod(lambda cls, *a, **k: CountingEncoder()))
    monkeypatch.setattr(sam3.Sam3Preparer, "load", classmethod(lambda cls, snap, size: sam_preparer()))
    rc = cli.main(["--key-file", str(key), "--model-dir", str(model), "--device", "cpu", "--lazy", *extra])
    assert rc == 0
    return captured["app"]


def test_sam3_dir_adds_the_second_detector(tmp_path, monkeypatch):
    sam = tmp_path / "sam3"
    app = _app(tmp_path, monkeypatch, ["--detector", "none", "--sam3-dir", str(sam), "--sam3-size", "672"])
    det = app[DETECTORS_KEY]["sam3"]
    assert (det.info.id, det.info.model_id, det.info.input_size, det.info.masks) == (
        "sam3",
        "facebook/sam3",
        672,
        True,
    )
    assert det.peers == []  # keep policy by default
    assert app.get(DETECTOR_KEY) is None


def test_sam3_as_the_default_detector_and_swap_policy(tmp_path, monkeypatch):
    sam = tmp_path / "sam3"
    app = _app(
        tmp_path, monkeypatch, ["--detector", "sam3", "--sam3-dir", str(sam), "--detector-residency", "swap"]
    )
    assert app[DETECTOR_KEY].info.id == "sam3"
    assert set(app[DETECTORS_KEY]) == {"sam3"}


def test_missing_sam3_snapshot_names_the_gated_repo(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch, ["--detector", "none", "--sam3-dir", str(tmp_path / "absent")])
    why = app[DETECTOR_PROBLEMS_KEY]["sam3"]
    assert "does not exist" in why
    assert "gated" in why
    assert "docs/perception.md" in why


def test_sam3_size_must_be_a_multiple_of_14():
    with pytest.raises(SystemExit):
        cli.parse_args(["--key-file", "k", "--model-dir", "m", "--sam3-size", "1000"])
