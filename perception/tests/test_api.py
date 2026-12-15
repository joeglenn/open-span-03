from __future__ import annotations

import asyncio
import json
import threading
import time

import numpy as np
import pytest
from aiohttp import FormData

from openspan03_perception.app import SERVICE_KEY, Limits, build_app
from openspan03_perception.heatmap import decode_grid, decode_vector
from tests.conftest import AUTH, Factory, b64, make_jpeg
from tests.tiny_tips import CountingEncoder


async def test_health_needs_no_auth_and_the_report_needs_the_key(make_client):
    client = await make_client()
    resp = await client.get("/health")
    assert resp.status == 200
    assert (await resp.json())["status"] in ("loading", "ready")
    resp = await client.get("/health", headers=AUTH)
    body = await resp.json()
    assert body["status"] in ("loading", "ready")
    assert body["model"] == "test/tiny-tips"
    assert body["grid"] == 32


@pytest.mark.parametrize("header", [None, "Bearer wrong", "Bearer test-key-1234", "test-key-123"])
async def test_auth_is_required(make_client, header):
    client = await make_client()
    headers = {"Authorization": header} if header else {}
    resp = await client.post("/v1/embed/text", json={"texts": ["dog"]}, headers=headers)
    assert resp.status == 401
    assert resp.headers["WWW-Authenticate"] == "Bearer"
    assert (await resp.json())["error"]["code"] == "unauthorized"


def test_empty_key_is_refused(make_service):
    with pytest.raises(ValueError, match="key"):
        build_app(make_service(), "")


async def test_heatmap_json(make_client):
    client = await make_client()
    payload = {
        "image": b64(make_jpeg(1)),
        "targets": [
            {"id": "a1", "target": "person"},
            {"id": "a2", "target": "dog", "negatives": ["cat"]},
        ],
        "dark_threshold": 0,
    }
    resp = await client.post("/v1/heatmap", json=payload, headers=AUTH)
    assert resp.status == 200, await resp.text()
    body = await resp.json()
    assert body["model"] == "test/tiny-tips"
    assert body["revision"] == "0" * 40
    assert body["grid"] == {"w": 32, "h": 32, "encoding": "u8-zlib-base64"}
    a1, a2 = body["results"]
    assert (a1["id"], a1["target"], a2["id"]) == ("a1", "person", "a2")
    assert len(a1["negatives"]) == 12
    assert a2["negatives"] == ["cat"]
    grid = decode_grid(a1["grid"], 32, 32)
    assert grid.max() == round(a1["max"] * 255)
    assert a1["dark"] is False
    assert a1["dark_threshold"] == 0
    emb = decode_vector(body["embedding"]["data"])
    assert body["embedding"]["dim"] == 16 == emb.shape[0]
    assert body["embedding"]["encoding"] == "f32le-base64"
    assert np.linalg.norm(emb) == pytest.approx(1.0, abs=1e-5)
    for key in ("decode", "queue", "text", "image", "heatmap", "total"):
        assert key in body["timings_ms"]
    assert body["batch"]["jobs"] >= 1


async def test_heatmap_dark_flag_uses_the_service_default(make_client):
    client = await make_client(dark_threshold=1.0)
    payload = {"image": b64(make_jpeg(1)), "targets": [{"id": "x", "target": "dog"}], "embedding": False}
    body = await (await client.post("/v1/heatmap", json=payload, headers=AUTH)).json()
    res = body["results"][0]
    assert res["dark"] is True
    assert res["dark_threshold"] == 1.0
    assert 0 < res["max"] < 1
    assert not decode_grid(res["grid"], 32, 32).any()
    assert "embedding" not in body


async def test_heatmap_multipart_matches_json(make_client):
    client = await make_client()
    jpeg = make_jpeg(4)
    request = {"targets": [{"id": "a", "target": "car"}], "dark_threshold": 0}
    form = FormData()
    form.add_field("request", json.dumps(request), content_type="application/json")
    form.add_field("image", jpeg, filename="frame.jpg", content_type="image/jpeg")
    multi = await (await client.post("/v1/heatmap", data=form, headers=AUTH)).json()
    plain = await (
        await client.post("/v1/heatmap", json={"image": b64(jpeg), **request}, headers=AUTH)
    ).json()
    assert multi["results"][0]["grid"] == plain["results"][0]["grid"]
    assert multi["embedding"]["data"] == plain["embedding"]["data"]


async def test_concurrent_http_requests_are_batched(make_client, factory):
    client = await make_client()
    await client.post("/v1/embed/text", json={"texts": ["warm"]}, headers=AUTH)  # wait for load
    jpeg = b64(make_jpeg(2))
    reqs = [
        client.post(
            "/v1/heatmap",
            json={"image": jpeg, "targets": [{"id": str(i), "target": f"thing {i}"}]},
            headers=AUTH,
        )
        for i in range(6)
    ]
    bodies = [await r.json() for r in await asyncio.gather(*reqs)]
    assert all("results" in b for b in bodies)
    assert factory.last.image_calls == 1
    assert max(b["batch"]["jobs"] for b in bodies) > 1


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({"targets": [{"id": "a", "target": "dog"}]}, "invalid_request"),
        ({"image": "!!!", "targets": [{"id": "a", "target": "dog"}]}, "invalid_request"),
        ({"image": b64(b"not a jpeg"), "targets": [{"id": "a", "target": "dog"}]}, "invalid_image"),
        ({"image": b64(make_jpeg()), "targets": []}, "invalid_request"),
        ({"image": b64(make_jpeg()), "targets": [{"id": "a"}]}, "invalid_request"),
        ({"image": b64(make_jpeg()), "targets": [{"id": "", "target": "dog"}]}, "invalid_request"),
        ({"image": b64(make_jpeg()), "targets": [{"id": "a", "target": "x" * 201}]}, "invalid_request"),
        ({"image": b64(make_jpeg()), "targets": [{"id": "a", "target": "dog"}] * 2}, "invalid_request"),
        (
            {"image": b64(make_jpeg()), "targets": [{"id": "a", "target": "dog", "negatives": "cat"}]},
            "invalid_request",
        ),
        (
            {"image": b64(make_jpeg()), "targets": [{"id": "a", "target": "dog"}], "dark_threshold": 2},
            "invalid_request",
        ),
        (
            {"image": b64(make_jpeg()), "targets": [{"id": "a", "target": "dog"}], "dark_threshold": True},
            "invalid_request",
        ),
        (
            {"image": b64(make_jpeg()), "targets": [{"id": "a", "target": "dog"}], "embedding": "yes"},
            "invalid_request",
        ),
        (
            {"image": b64(make_jpeg()), "targets": [{"id": str(i), "target": "d"} for i in range(17)]},
            "too_many_targets",
        ),
    ],
)
async def test_heatmap_validation(make_client, payload, code):
    client = await make_client()
    resp = await client.post("/v1/heatmap", json=payload, headers=AUTH)
    assert resp.status == 400
    body = await resp.json()
    assert body["error"]["code"] == code
    assert body["error"]["message"]


async def test_bad_json_and_media_types(make_client):
    client = await make_client()
    resp = await client.post(
        "/v1/heatmap", data=b"{oops", headers={**AUTH, "Content-Type": "application/json"}
    )
    assert (resp.status, (await resp.json())["error"]["code"]) == (400, "invalid_request")
    resp = await client.post("/v1/heatmap", data=b"[1]", headers={**AUTH, "Content-Type": "application/json"})
    assert resp.status == 400
    resp = await client.post("/v1/heatmap", data=b"x", headers={**AUTH, "Content-Type": "text/plain"})
    assert (resp.status, (await resp.json())["error"]["code"]) == (415, "unsupported_media_type")


async def test_body_size_cap(make_client):
    client = await make_client(limits=Limits(max_body_bytes=4096))
    big = {
        "image": b64(make_jpeg(1, size=(400, 400)) + b"\0" * 8000),
        "targets": [{"id": "a", "target": "x"}],
    }
    resp = await client.post("/v1/heatmap", json=big, headers=AUTH)
    assert resp.status == 413
    assert (await resp.json())["error"]["code"] == "payload_too_large"
    form = FormData()
    form.add_field("image", b"\xff\xd8\xff" + b"\0" * 8000, filename="f.jpg", content_type="image/jpeg")
    resp = await client.post("/v1/heatmap", data=form, headers=AUTH)
    assert resp.status == 413


async def test_unknown_route_and_method_are_json(make_client):
    client = await make_client()
    resp = await client.get("/nope", headers=AUTH)
    assert (resp.status, (await resp.json())["error"]["code"]) == (404, "not_found")
    resp = await client.get("/v1/heatmap", headers=AUTH)
    assert (resp.status, (await resp.json())["error"]["code"]) == (405, "method_not_allowed")


async def test_embed_text(make_client):
    client = await make_client()
    resp = await client.post("/v1/embed/text", json={"texts": ["a dog", "a car"]}, headers=AUTH)
    assert resp.status == 200
    body = await resp.json()
    assert body["templates"] == "plain"
    assert body["dim"] == 16
    vecs = [decode_vector(v) for v in body["embeddings"]]
    assert len(vecs) == 2
    assert np.linalg.norm(vecs[0]) == pytest.approx(1.0, abs=1e-5)
    ens = await (
        await client.post("/v1/embed/text", json={"texts": ["a dog"], "templates": "ensemble"}, headers=AUTH)
    ).json()
    assert ens["templates"] == "ensemble"


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({}, "invalid_request"),
        ({"texts": []}, "invalid_request"),
        ({"texts": [""]}, "invalid_request"),
        ({"texts": [1]}, "invalid_request"),
        ({"texts": ["a"], "templates": "x"}, "invalid_request"),
        ({"texts": ["a"] * 65}, "too_many_texts"),
    ],
)
async def test_embed_text_validation(make_client, payload, code):
    client = await make_client()
    resp = await client.post("/v1/embed/text", json=payload, headers=AUTH)
    assert resp.status == 400
    assert (await resp.json())["error"]["code"] == code


async def test_embed_text_needs_json(make_client):
    client = await make_client()
    form = FormData()
    form.add_field("texts", "dog")
    resp = await client.post("/v1/embed/text", data=form, headers=AUTH)
    assert resp.status == 415


async def test_embed_image_json_and_multipart(make_client):
    client = await make_client()
    jpeg = make_jpeg(6)
    a = await (await client.post("/v1/embed/image", json={"image": b64(jpeg)}, headers=AUTH)).json()
    form = FormData()
    form.add_field("image", jpeg, filename="f.jpg", content_type="image/jpeg")
    b = await (await client.post("/v1/embed/image", data=form, headers=AUTH)).json()
    assert a["embedding"] == b["embedding"]
    assert a["dim"] == 16
    resp = await client.post("/v1/embed/image", json={"image": b64(b"GIF89a")}, headers=AUTH)
    assert (resp.status, (await resp.json())["error"]["code"]) == (400, "invalid_image")


async def test_model_unavailable_is_503(make_client):
    client = await make_client(encoder_factory=Factory(fail=True))
    resp = await client.post("/v1/embed/text", json={"texts": ["dog"]}, headers=AUTH)
    assert resp.status == 503
    assert (await resp.json())["error"]["code"] == "model_unavailable"
    health = await (await client.get("/health")).json()
    assert health["status"] == "failed"


async def test_shutting_down_is_503(make_client):
    client = await make_client()
    await client.app[SERVICE_KEY].close()
    resp = await client.post("/v1/embed/text", json={"texts": ["dog"]}, headers=AUTH)
    assert resp.status == 503
    assert (await resp.json())["error"]["code"] == "shutting_down"


async def test_internal_errors_are_json(make_client, monkeypatch):
    client = await make_client()

    async def boom(*_a, **_k):
        raise RuntimeError("secret detail")

    monkeypatch.setattr(client.app[SERVICE_KEY], "embed_text", boom)
    resp = await client.post("/v1/embed/text", json={"texts": ["dog"]}, headers=AUTH)
    assert resp.status == 500
    body = await resp.json()
    assert body == {"error": {"code": "internal", "message": "internal error"}}


class SlowEncoder(CountingEncoder):
    """The stand-in model made artificially slow (blocks its thread, like a GPU call)."""

    delay = 0.6

    def encode_images(self, pixels):
        time.sleep(self.delay)
        return super().encode_images(pixels)


async def test_health_answers_fast_while_a_heatmap_is_computed(make_client):
    client = await make_client(encoder_factory=SlowEncoder)
    await client.post("/v1/embed/text", json={"texts": ["warm"]}, headers=AUTH)  # model loaded
    payload = {"image": b64(make_jpeg(1, size=(1920, 1080))), "targets": [{"id": "a", "target": "dog"}]}
    pending = asyncio.ensure_future(client.post("/v1/heatmap", json=payload, headers=AUTH))
    await asyncio.sleep(0.2)  # decode done, the model thread is inside the slow encode
    worst = 0.0
    for _ in range(3):
        t = time.perf_counter()
        resp = await client.get("/health")
        worst = max(worst, time.perf_counter() - t)
        assert resp.status == 200
    assert not pending.done()
    assert worst < 0.1, f"/health took {worst * 1000:.0f} ms"
    assert (await pending).status == 200


async def test_cpu_work_runs_on_the_named_pool(make_client, monkeypatch):
    from openspan03_perception.heatmap import jpeg_to_pixels as real

    seen: list[str] = []

    def spy(data, size):
        seen.append(threading.current_thread().name)
        return real(data, size)

    monkeypatch.setattr("openspan03_perception.app.jpeg_to_pixels", spy)
    client = await make_client()
    resp = await client.post("/v1/embed/image", json={"image": b64(make_jpeg(2))}, headers=AUTH)
    assert resp.status == 200
    assert seen
    assert seen[0].startswith("perception-cpu")


async def test_model_work_runs_on_the_model_thread(make_client, factory):
    seen: list[str] = []

    class Spy(CountingEncoder):
        def encode_text(self, prompts):
            seen.append(threading.current_thread().name)
            return super().encode_text(prompts)

    client = await make_client(encoder_factory=Spy)
    await client.post("/v1/embed/text", json={"texts": ["dog"]}, headers=AUTH)
    assert seen == ["perception-model_0"]


async def test_full_queue_is_503_busy(make_client):
    client = await make_client(encoder_factory=SlowEncoder, max_queue=1)
    await client.post("/v1/embed/text", json={"texts": ["warm"]}, headers=AUTH)
    reqs = [
        client.post("/v1/embed/image", json={"image": b64(make_jpeg(10 + i))}, headers=AUTH) for i in range(4)
    ]
    statuses = sorted([r.status for r in await asyncio.gather(*reqs)])
    assert statuses[0] == 200
    assert 503 in statuses
