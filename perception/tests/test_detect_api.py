from __future__ import annotations

import asyncio
import time
from typing import Any

import numpy as np
import pytest
from aiohttp import FormData

from openspan03_perception.app import build_app
from openspan03_perception.detector import DetectorService
from openspan03_perception.heatmap import decode_grid
from openspan03_perception.zoom import crop_box, merge, peak
from tests.conftest import AUTH, KEY, b64, make_jpeg
from tests.tiny_owl import INFO, CountingDetector, tiny_preparer


@pytest.fixture
async def detect_client(aiohttp_client, make_service):
    made: list[Any] = []

    async def make(factory=CountingDetector, problem=None, with_detector=True, **service_kw):
        service = make_service(**service_kw)
        await service.start()
        det = None
        if with_detector:
            det = DetectorService(
                factory=factory,
                info=INFO,
                prepare=tiny_preparer(),
                executor=service.model_executor,
                idle_unload_seconds=0,
            )
            await det.start()
        made.append((det, service))
        return await aiohttp_client(build_app(service, KEY, detector=det, detector_problem=problem))

    yield make
    for det, service in made:
        if det is not None:
            await det.close()
        await service.close()


def payload(**kw: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "image": b64(make_jpeg(1, size=(160, 96))),
        "targets": [{"id": "a1", "target": "dog", "negatives": ["cat"]}, {"id": "a2", "target": "person"}],
        "box_threshold": 0.0,
        "count_threshold": 0.5,
        "max_boxes": 5,
    }
    body.update(kw)
    return body


async def test_detect_json(detect_client):
    client = await detect_client()
    resp = await client.post("/v1/detect", json=payload(), headers=AUTH)
    assert resp.status == 200, await resp.text()
    body = await resp.json()
    assert (body["detector"], body["model"], body["revision"]) == ("owlv2", "test/tiny-owlv2", "1" * 40)
    assert body["image"] == {"w": 160, "h": 96}
    a1, a2 = body["results"]
    assert (a1["id"], a1["target"], a1["negatives"], a2["id"]) == ("a1", "dog", ["cat"], "a2")
    assert a2["boxes"]
    for r in (a1, a2):
        assert len(r["boxes"]) <= 5
        scores = [b["score"] for b in r["boxes"]]
        assert scores == sorted(scores, reverse=True)
        assert all(0 <= v <= 1 for b in r["boxes"] for v in b["box"])
        assert r["count"] == sum(1 for s in scores if s >= 0.5)
        assert (r["box_threshold"], r["count_threshold"]) == (0.0, 0.5)
    assert set(body["timings_ms"]) == {"decode", "queue", "load", "model", "post", "total"}


async def test_detect_multipart_matches_json(detect_client):
    client = await detect_client()
    json_body = await (await client.post("/v1/detect", json=payload(), headers=AUTH)).json()
    form = FormData()
    fields = payload()
    image = fields.pop("image")
    import base64
    import json

    form.add_field("image", base64.b64decode(image), content_type="image/jpeg", filename="f.jpg")
    form.add_field("request", json.dumps(fields), content_type="application/json")
    resp = await client.post("/v1/detect", data=form, headers=AUTH)
    assert resp.status == 200
    assert (await resp.json())["results"] == json_body["results"]


async def test_detect_defaults_come_from_the_detector(detect_client):
    client = await detect_client()
    body = {"image": b64(make_jpeg(2)), "targets": [{"id": "a", "target": "dog"}]}
    resp = await client.post("/v1/detect", json=body, headers=AUTH)
    (r,) = (await resp.json())["results"]
    assert (r["box_threshold"], r["count_threshold"]) == (INFO.box_threshold, INFO.count_threshold)


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"targets": []}, "invalid_request"),
        ({"box_threshold": 2}, "invalid_request"),
        ({"count_threshold": "x"}, "invalid_request"),
        ({"max_boxes": 0}, "invalid_request"),
        ({"nms_iou": True}, "invalid_request"),
        ({"targets": [{"id": "a", "target": "dog", "max_boxes": 9999}]}, "invalid_request"),
        ({"targets": [{"id": "a", "target": "dog", "box_threshold": -1}]}, "invalid_request"),
        ({"image": b64(b"not a jpeg")}, "invalid_image"),
        ({"image": None}, "invalid_request"),
    ],
)
async def test_detect_validation(detect_client, change, code):
    client = await detect_client()
    body = payload(**change)
    if body.get("image") is None:
        body.pop("image")
    resp = await client.post("/v1/detect", json=body, headers=AUTH)
    assert resp.status == 400
    assert (await resp.json())["error"]["code"] == code


async def test_detect_needs_auth(detect_client):
    client = await detect_client()
    resp = await client.post("/v1/detect", json=payload())
    assert resp.status == 401


async def test_no_detector_is_501_and_health_says_why(detect_client):
    client = await detect_client(with_detector=False, problem="owlv2: no --detector-dir given")
    resp = await client.post("/v1/detect", json=payload(), headers=AUTH)
    assert resp.status == 501
    err = (await resp.json())["error"]
    assert err["code"] == "detector_unavailable"
    assert "detector-dir" in err["message"]
    health = await (await client.get("/health", headers=AUTH)).json()
    assert health["detector"] is None
    assert health["detector_problem"] == "owlv2: no --detector-dir given"
    assert health["capabilities"]["detect"] is False
    assert health["capabilities"]["detectors"]["yoloe"] == "not installed"


async def test_health_reports_the_detector(detect_client):
    client = await detect_client()
    health = await (await client.get("/health", headers=AUTH)).json()
    det = health["detector"]
    assert (det["id"], det["model"], det["device"], det["dtype"]) == (
        "owlv2",
        "test/tiny-owlv2",
        "cpu",
        "float32",
    )
    assert det["status"] in ("idle-unloaded", "loading", "ready")
    assert det["licence"].startswith("Apache")
    assert health["capabilities"] == {
        "heatmap": True,
        "zoom": True,
        "detect": True,
        "detectors": {"owlv2": True, "sam3": True, "yoloe": "not installed"},
    }
    assert "detector_problem" not in health


async def test_detector_load_failure_is_503(detect_client):
    def broken():
        raise RuntimeError("weights missing")

    client = await detect_client(factory=broken)
    resp = await client.post("/v1/detect", json=payload(), headers=AUTH)
    assert resp.status == 503
    assert (await resp.json())["error"]["code"] == "model_unavailable"


async def test_health_answers_fast_while_a_detection_runs(detect_client):
    client = await detect_client(factory=lambda: CountingDetector(delay=0.5))
    await client.post("/v1/detect", json=payload(), headers=AUTH)  # loaded
    pending = asyncio.ensure_future(client.post("/v1/detect", json=payload(), headers=AUTH))
    await asyncio.sleep(0.15)
    worst = 0.0
    for _ in range(3):
        t = time.perf_counter()
        assert (await client.get("/health")).status == 200
        worst = max(worst, time.perf_counter() - t)
    assert not pending.done()
    assert worst < 0.1, f"/health took {worst * 1000:.0f} ms"
    assert (await pending).status == 200


# --- crop-and-zoom on the heatmap route ---------------------------------------------------


def test_crop_box_is_square_centred_and_clamped():
    assert crop_box(640, 480, 0.5, 0.5, 2) == (200, 120, 440, 360)
    assert crop_box(640, 480, 0.0, 0.0, 2) == (0, 0, 240, 240)
    assert crop_box(640, 480, 1.0, 1.0, 2) == (400, 240, 640, 480)
    assert crop_box(100, 100, 0.5, 0.5, 1) == (0, 0, 100, 100)
    with pytest.raises(ValueError, match="zoom"):
        crop_box(10, 10, 0.5, 0.5, 0.5)


def test_peak_and_merge():
    base = np.zeros((4, 4), np.float32)
    base[0, 3] = 0.4
    assert peak(base) == (0.875, 0.125)
    zoomed = np.zeros((4, 4), np.float32)
    zoomed[1, 2] = 0.9  # inside the crop's top-left quarter of the frame
    out = merge(base, zoomed, (0.0, 0.0, 0.5, 0.5), 2)
    assert out.shape == (8, 8)
    assert out[0, 6] == pytest.approx(0.4)  # the base, repeated, outside the crop
    assert out[0, 7] == pytest.approx(0.4)
    assert out[1, 2] == pytest.approx(0.9)  # crop cell (1, 2) -> fine cell (1, 2)
    assert out.max() == pytest.approx(0.9)
    assert np.count_nonzero(out == np.float32(0.9)) == 1
    # inside the crop the zoomed pass replaces the base, outside the base stays
    base2 = np.full((4, 4), 0.7, np.float32)
    out2 = merge(base2, zoomed, (0.0, 0.0, 0.5, 0.5), 2)
    assert out2[:4, :4].sum() == pytest.approx(0.9)
    assert (out2[4:, :] == np.float32(0.7)).all()
    assert (out2[:, 4:] == np.float32(0.7)).all()
    with pytest.raises(ValueError, match="factor"):
        merge(base, zoomed, (0, 0, 1, 1), 0)


async def test_heatmap_zooms_only_small_targets(detect_client):
    client = await detect_client()
    body = {
        "image": b64(make_jpeg(4, size=(320, 240))),
        "targets": [
            {"id": "s", "target": "bird", "small": True},
            {"id": "b", "target": "car"},
        ],
        "dark_threshold": 0,
        "embedding": False,
    }
    resp = await client.post("/v1/heatmap", json=body, headers=AUTH)
    assert resp.status == 200, await resp.text()
    data = await resp.json()
    s, b = data["results"]
    assert (s["w"], s["h"]) == (64, 64)
    assert s["zoom"]["factor"] == 2
    x0, y0, x1, y1 = s["zoom"]["crop"]
    assert x1 - x0 == pytest.approx(0.375, abs=0.01)  # 120 px of 320
    assert y1 - y0 == pytest.approx(0.5, abs=0.01)  # 120 px of 240
    px, py = s["zoom"]["peak"]
    assert x0 <= px <= x1
    assert y0 <= py <= y1
    assert decode_grid(s["grid"], 64, 64).shape == (64, 64)
    assert "w" not in b
    assert "zoom" not in b
    assert decode_grid(b["grid"], 32, 32).shape == (32, 32)
    assert data["grid"]["w"] == 32
    assert data["batch"]["frames"] >= 1


async def test_zoom_one_and_dark_targets_get_no_second_pass(detect_client):
    client = await detect_client()
    base = {"image": b64(make_jpeg(5)), "targets": [{"id": "s", "target": "bird", "small": True}]}
    one = await (await client.post("/v1/heatmap", json={**base, "zoom": 1}, headers=AUTH)).json()
    assert "zoom" not in one["results"][0]
    dark = await (await client.post("/v1/heatmap", json={**base, "dark_threshold": 1}, headers=AUTH)).json()
    assert dark["results"][0]["dark"] is True
    assert "zoom" not in dark["results"][0]


@pytest.mark.parametrize("change", [{"zoom": 0}, {"zoom": 9}, {"zoom": "2"}, {"zoom": True}])
async def test_zoom_validation(detect_client, change):
    client = await detect_client()
    body = {"image": b64(make_jpeg(5)), "targets": [{"id": "s", "target": "bird", "small": True}], **change}
    resp = await client.post("/v1/heatmap", json=body, headers=AUTH)
    assert resp.status == 400


async def test_small_flag_validation_and_bad_image(detect_client):
    client = await detect_client()
    bad = {"image": b64(make_jpeg(5)), "targets": [{"id": "s", "target": "bird", "small": "yes"}]}
    assert (await client.post("/v1/heatmap", json=bad, headers=AUTH)).status == 400
    broken = {"image": b64(b"\xff\xd8\xffjunk"), "targets": [{"id": "s", "target": "bird", "small": True}]}
    resp = await client.post("/v1/heatmap", json=broken, headers=AUTH)
    assert (await resp.json())["error"]["code"] == "invalid_image"
