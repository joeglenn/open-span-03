"""Second security review of the perception service: who may ask what, and what a hostile
request can cost."""

from __future__ import annotations

import io
import time

import pytest
from aiohttp import FormData
from PIL import Image

from tests.conftest import AUTH, KEY, b64, make_jpeg

ROUTES = [
    ("POST", "/v1/heatmap"),
    ("POST", "/v1/detect"),
    ("POST", "/v1/embed/text"),
    ("POST", "/v1/embed/image"),
    ("GET", "/v1/heatmap"),
    ("GET", "/metrics"),
    ("GET", "/"),
    ("GET", "/docs"),
    ("GET", "/openapi.json"),
    ("DELETE", "/v1/embed/text"),
    ("OPTIONS", "/v1/heatmap"),
]


@pytest.mark.parametrize(("method", "path"), ROUTES)
async def test_every_route_but_the_health_probe_needs_the_key(make_client, method, path):
    client = await make_client()
    for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": f"bearer {KEY}"}):
        resp = await client.request(method, path, headers=headers)
        assert resp.status == 401, (method, path, headers)


async def test_a_header_that_is_not_ascii_or_not_a_bearer_is_refused_not_a_server_error(make_client):
    client = await make_client()
    for value in ("Bearer \u00e9\u00e9", "Bearer " + "A" * 100_000, "Basic dGVzdDp0ZXN0", f"Bearer {KEY}x"):
        resp = await client.post("/v1/embed/text", json={"texts": ["x"]}, headers={"Authorization": value})
        assert resp.status in (400, 401), value[:20]  # 400: the HTTP parser's own header size limit
        assert resp.status != 200


async def test_the_unauthenticated_health_probe_says_only_whether_the_service_is_up(make_client):
    """The probe is open (container health checks, `curl`), so it carries nothing about the model,
    the library versions, the queue, how recently the service was used, or the last error."""
    client = await make_client()
    resp = await client.get("/health")
    assert resp.status == 200
    assert set(await resp.json()) == {"status"}


async def test_the_key_gets_the_full_health_report(make_client):
    client = await make_client()
    body = await (await client.get("/health", headers=AUTH)).json()
    assert body["model"] == "test/tiny-tips"
    assert body["grid"] == 32
    assert "queue" in body
    assert "capabilities" in body


def jpeg_of(width: int, height: int) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (width, height), (200, 30, 30)).save(out, "JPEG", quality=30)
    return out.getvalue()


async def test_a_pixel_bomb_is_refused_before_it_is_decoded(make_client):
    """8192 x 8192 passes a per-side cap yet decodes to 200 MB of pixels from a few KB of
    JPEG: the frame's total pixel count is capped."""
    client = await make_client()
    bomb = jpeg_of(8192, 8192)
    assert len(bomb) < 4_000_000
    for route, payload in (
        ("/v1/embed/image", {"image": b64(bomb)}),
        ("/v1/heatmap", {"image": b64(bomb), "targets": [{"id": "a", "target": "dog"}]}),
    ):
        started = time.monotonic()
        resp = await client.post(route, json=payload, headers=AUTH)
        assert resp.status == 400, route
        assert (await resp.json())["error"]["code"] == "invalid_image"
        assert time.monotonic() - started < 0.5, "refusal must not decode the picture"


async def test_a_large_but_sane_frame_still_works(make_client):
    client = await make_client()
    resp = await client.post("/v1/embed/image", json={"image": b64(jpeg_of(3840, 2160))}, headers=AUTH)
    assert resp.status == 200


async def test_deeply_nested_json_is_a_400_not_a_server_error(make_client):
    client = await make_client()
    body = b"[" * 500_000 + b"]" * 500_000
    resp = await client.post(
        "/v1/embed/text", data=body, headers={**AUTH, "Content-Type": "application/json"}
    )
    assert resp.status == 400
    assert (await resp.json())["error"]["code"] == "invalid_request"


async def test_a_multipart_body_of_endless_empty_parts_is_cut_off(make_client):
    client = await make_client()
    boundary = "xyz"
    part = f'--{boundary}\r\nContent-Disposition: form-data; name="junk"\r\n\r\n\r\n'
    body = (part * 40_000 + f"--{boundary}--\r\n").encode()
    resp = await client.post(
        "/v1/embed/image",
        data=body,
        headers={**AUTH, "Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    assert resp.status == 400
    assert (await resp.json())["error"]["code"] == "too_many_parts"


async def test_the_multipart_route_still_takes_a_normal_frame(make_client):
    client = await make_client()
    form = FormData()
    form.add_field("image", make_jpeg(1), filename="f.jpg", content_type="image/jpeg")
    resp = await client.post("/v1/embed/image", data=form, headers=AUTH)
    assert resp.status == 200


async def test_error_bodies_carry_no_traceback_or_path(make_client):
    client = await make_client()
    for route, payload in (
        ("/v1/heatmap", {"image": "not base64!!", "targets": []}),
        ("/v1/embed/text", {"texts": "x" * 10}),
        ("/v1/detect", {"image": b64(make_jpeg(1)), "targets": [{"id": "a", "target": "dog"}]}),
    ):
        resp = await client.post(route, json=payload, headers=AUTH)
        text = await resp.text()
        for leak in ("Traceback", "/src/", "site-packages"):
            assert leak not in text, text
        assert set((await resp.json())["error"]) == {"code", "message"}
