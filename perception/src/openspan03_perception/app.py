"""HTTP API (aiohttp): /health, /v1/heatmap, /v1/detect, /v1/embed/text, /v1/embed/image.

Every route except /health needs ``Authorization: Bearer <key>``. Errors are JSON:
``{"error": {"code": "...", "message": "..."}}`` with a stable code per failure.

Threads: the event loop only does network I/O and validation of small fields. Request
JSON/base64 parsing, JPEG decode and resize, grid encoding and response serialisation
run on the app's bounded ``perception-cpu`` pool; model work runs on the service's
single ``perception-model`` thread.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import concurrent.futures
import functools
import hmac
import json
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from aiohttp import BodyPartReader, web

from openspan03_perception.detector import (
    DetectorService,
    DetectorUnavailable,
    DetectResult,
    DetectSpec,
    DetectTimings,
    mask_rle,
    phrases_of,
    postprocess,
)
from openspan03_perception.detectors import yoloe
from openspan03_perception.heatmap import (
    GRID_ENCODING,
    TEMPLATES,
    VECTOR_ENCODING,
    InvalidImage,
    decode_rgb,
    encode_grid,
    encode_vector,
    jpeg_to_pixels,
    to_pixels,
)
from openspan03_perception.service import (
    Busy,
    HeatmapResult,
    ModelUnavailable,
    PerceptionService,
    ShuttingDown,
    TargetSpec,
    Timings,
)
from openspan03_perception.zoom import MAX_ZOOM, crop_box, merge, peak

LOG = logging.getLogger("openspan03_perception.app")


MAX_PARTS = 8  # multipart parts per request: `image` and `request` are the only ones used


@dataclass(frozen=True, slots=True)
class Limits:
    max_body_bytes: int = 8 * 2**20
    max_targets: int = 16
    max_negatives: int = 32
    max_phrase_chars: int = 200
    max_texts: int = 64
    max_id_chars: int = 64
    max_boxes: int = 300


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def error_response(status: int, code: str, message: str) -> web.Response:
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
    return web.json_response({"error": {"code": code, "message": message}}, status=status, headers=headers)


def _bad(message: str, code: str = "invalid_request") -> ApiError:
    return ApiError(400, code, message)


_HTTP_CODES = {
    400: "invalid_request",
    404: "not_found",
    405: "method_not_allowed",
    413: "payload_too_large",
    415: "unsupported_media_type",
}

# What the service passes to aiohttp's server. Since aiohttp 3.9 a handler is NOT cancelled when
# its client disconnects unless this is on; without it a request the app had timed out on stayed
# queued and was computed later (and queued jobs piled up while the model was slow).
SERVER_OPTIONS: dict[str, Any] = {"handler_cancellation": True}

SERVICE_KEY = web.AppKey("service", PerceptionService)
KEY_KEY = web.AppKey("key", bytes)
LIMITS_KEY = web.AppKey("limits", Limits)
CPU_POOL_KEY = web.AppKey("cpu_pool", concurrent.futures.ThreadPoolExecutor)
DETECTOR_KEY = web.AppKey("detector", DetectorService)
DETECTOR_PROBLEM_KEY = web.AppKey("detector_problem", str)
# every configured detector by id (the default one included), and why others are missing
DETECTORS_KEY = web.AppKey("detectors", dict[str, DetectorService])
DETECTOR_PROBLEMS_KEY = web.AppKey("detector_problems", dict[str, str])


async def off_loop(request: web.Request, fn: Callable[..., Any], *args: Any) -> Any:
    """Run CPU work on the app's bounded pool, never on the event loop."""
    return await asyncio.get_running_loop().run_in_executor(request.app[CPU_POOL_KEY], fn, *args)


def json_bytes_response(body: bytes) -> web.Response:
    return web.Response(body=body, content_type="application/json")


Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


def build_app(
    service: PerceptionService,
    key: str,
    limits: Limits | None = None,
    *,
    cpu_threads: int = 4,
    detector: DetectorService | None = None,
    detector_problem: str | None = None,
    extra_detectors: Mapping[str, DetectorService] | None = None,
    extra_problems: Mapping[str, str] | None = None,
) -> web.Application:
    """``detector``: the default instance detector (None: /v1/detect answers 501
    ``detector_unavailable`` and /health says why, from ``detector_problem``).
    ``extra_detectors``: more detectors a request can pick with ``"detector": "<id>"``
    (SAM 3); ``extra_problems``: why a known extra detector is not configured."""
    if not key:
        raise ValueError("an API key is required")
    lim = limits or Limits()
    expected = f"Bearer {key}".encode()

    @web.middleware
    async def errors_and_auth(  # noqa: PLR0911 - one return per error kind
        request: web.Request, handler: Handler
    ) -> web.StreamResponse:
        try:
            if request.path != "/health":
                given = request.headers.get("Authorization", "").encode()
                if not hmac.compare_digest(given, expected):
                    return error_response(401, "unauthorized", "missing or wrong bearer key")
                length = request.content_length
                if length is not None and length > lim.max_body_bytes:
                    return error_response(
                        413, "payload_too_large", f"body is over {lim.max_body_bytes} bytes"
                    )
            return await handler(request)
        except ApiError as exc:
            return error_response(exc.status, exc.code, exc.message)
        except web.HTTPException as exc:
            if exc.status >= 400:
                code = _HTTP_CODES.get(exc.status, "http_error")
                return error_response(exc.status, code, exc.reason)
            raise
        except ModelUnavailable as exc:
            return error_response(503, "model_unavailable", str(exc))
        except ShuttingDown as exc:
            return error_response(503, "shutting_down", str(exc))
        except Busy as exc:
            return error_response(503, "busy", str(exc))
        except DetectorUnavailable as exc:
            return error_response(501, "detector_unavailable", str(exc))
        except asyncio.CancelledError:
            raise
        except Exception:
            LOG.exception("unhandled error on %s", request.path)
            return error_response(500, "internal", "internal error")

    app = web.Application(client_max_size=lim.max_body_bytes, middlewares=[errors_and_auth])
    app[SERVICE_KEY] = service
    app[KEY_KEY] = expected
    app[LIMITS_KEY] = lim
    pool = concurrent.futures.ThreadPoolExecutor(
        max_workers=max(1, cpu_threads), thread_name_prefix="perception-cpu"
    )
    app[CPU_POOL_KEY] = pool
    if detector is not None:
        app[DETECTOR_KEY] = detector
    app[DETECTOR_PROBLEM_KEY] = detector_problem or ("" if detector is not None else "no detector configured")
    every: dict[str, DetectorService] = dict(extra_detectors or {})
    if detector is not None:
        every[detector.info.id] = detector
    app[DETECTORS_KEY] = every
    app[DETECTOR_PROBLEMS_KEY] = dict(extra_problems or {})

    async def close_pool(_: web.Application) -> None:
        await asyncio.get_running_loop().run_in_executor(None, lambda: pool.shutdown(wait=True))

    app.on_cleanup.append(close_pool)
    app.router.add_get("/health", health)
    app.router.add_post("/v1/heatmap", heatmap)
    app.router.add_post("/v1/detect", detect)
    app.router.add_post("/v1/embed/text", embed_text)
    app.router.add_post("/v1/embed/image", embed_image)
    return app


# --- request parsing -------------------------------------------------------------------


async def read_request(request: web.Request) -> tuple[dict[str, Any], bytes | None]:
    """JSON body (image as base64 in ``image``) or multipart (``image`` file part plus
    an optional ``request`` part holding the JSON fields)."""
    ctype = request.content_type
    if ctype == "application/json":
        raw = await request.read()  # network I/O; honours client_max_size
        parsed: tuple[dict[str, Any], bytes | None] = await off_loop(request, parse_json_body, raw)
        return parsed
    if ctype == "multipart/form-data":
        fields: dict[str, Any] = {}
        data: bytes | None = None
        reader = await request.multipart()
        budget = request.app[LIMITS_KEY].max_body_bytes
        parts = 0
        while True:
            part = await reader.next()
            if part is None:
                break
            parts += 1
            if parts > MAX_PARTS:  # each part costs event-loop time even when it is empty
                raise _bad(f"at most {MAX_PARTS} parts per request", "too_many_parts")
            if not isinstance(part, BodyPartReader):  # nested multipart
                raise _bad("nested multipart is not supported")
            content = bytearray()
            while chunk := await part.read_chunk(64 * 1024):
                content.extend(chunk)
                budget -= len(chunk)
                if budget < 0:
                    raise ApiError(413, "payload_too_large", "body is over the size limit")
            if part.name == "image":
                data = bytes(content)
            elif part.name == "request":
                try:
                    parsed = json.loads(bytes(content))
                except (json.JSONDecodeError, UnicodeDecodeError, RecursionError) as exc:
                    raise _bad(f"'request' part is not valid JSON: {exc}") from exc
                if not isinstance(parsed, dict):
                    raise _bad("'request' part must be a JSON object")
                fields.update(parsed)
        return fields, data
    raise ApiError(415, "unsupported_media_type", "send application/json or multipart/form-data")


def parse_json_body(raw: bytes) -> tuple[dict[str, Any], bytes | None]:
    """JSON + base64 decoding (CPU work: runs on the pool)."""
    try:
        body = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError) as exc:
        raise _bad(f"body is not valid JSON: {type(exc).__name__}") from exc
    if not isinstance(body, dict):
        raise _bad("body must be a JSON object")
    image = body.pop("image", None)
    if image is None:
        return body, None
    if not isinstance(image, str):
        raise _bad("'image' must be a base64 string")
    try:
        return body, base64.b64decode(image, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise _bad("'image' is not valid base64") from exc


def _phrase(value: object, what: str, lim: Limits) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _bad(f"{what} must be a non-empty string")
    if len(value) > lim.max_phrase_chars:
        raise _bad(f"{what} is over {lim.max_phrase_chars} characters")
    return value


def parse_targets(raw: object, lim: Limits) -> list[TargetSpec]:
    if not isinstance(raw, list) or not raw:
        raise _bad("'targets' must be a non-empty list")
    if len(raw) > lim.max_targets:
        raise _bad(f"at most {lim.max_targets} targets per request", "too_many_targets")
    specs: list[TargetSpec] = []
    seen: set[str] = set()
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            raise _bad(f"targets[{i}] must be an object")
        tid = item.get("id")
        if not isinstance(tid, str) or not tid or len(tid) > lim.max_id_chars:
            raise _bad(f"targets[{i}].id must be a string of 1..{lim.max_id_chars} characters")
        if tid in seen:
            raise _bad(f"duplicate target id {tid!r}")
        seen.add(tid)
        target = _phrase(item.get("target"), f"targets[{i}].target", lim)
        negs = item.get("negatives")
        negatives: tuple[str, ...] | None = None
        if negs is not None:
            if not isinstance(negs, list) or len(negs) > lim.max_negatives:
                raise _bad(f"targets[{i}].negatives must be a list of at most {lim.max_negatives}")
            negatives = tuple(_phrase(n, f"targets[{i}].negatives[]", lim) for n in negs)
        specs.append(TargetSpec(id=tid, target=target, negatives=negatives))
    return specs


async def decode_frame(request: web.Request, data: bytes | None, size: int) -> Any:
    if not data:
        raise _bad("'image' (one JPEG frame) is required")
    try:
        return await off_loop(request, jpeg_to_pixels, data, size)
    except InvalidImage as exc:
        raise _bad(str(exc), "invalid_image") from exc


def _timings(t: Timings, decode_ms: float, t_start: float) -> dict[str, Any]:
    return {
        "decode": round(decode_ms, 2),
        "queue": round(t.queue_ms, 2),
        "load": round(t.load_ms, 2),
        "text": round(t.text_ms, 2),
        "image": round(t.image_ms, 2),
        "heatmap": round(t.heatmap_ms, 2),
        "total": round((time.perf_counter() - t_start) * 1000, 2),
    }


# --- handlers --------------------------------------------------------------------------


def has_key(request: web.Request) -> bool:
    """Whether the request carries the bearer key (the middleware has left /health open)."""
    expected: bytes = request.app[KEY_KEY]
    return hmac.compare_digest(request.headers.get("Authorization", "").encode(), expected)


async def health(request: web.Request) -> web.Response:
    """Open probe: `{"status": ...}` only. The full report (model, versions, queue, idle time,
    last error, detectors) is for the key: it says how the service is used."""
    body = request.app[SERVICE_KEY].health()
    if not has_key(request):
        return web.json_response({"status": body["status"]})
    detector = request.app.get(DETECTOR_KEY)
    body["detector"] = detector.health() if detector is not None else None
    problem = request.app[DETECTOR_PROBLEM_KEY]
    if problem:
        body["detector_problem"] = problem
    every = request.app[DETECTORS_KEY]
    body["detectors"] = {k: v.health() for k, v in every.items()}
    problems = request.app[DETECTOR_PROBLEMS_KEY]
    if problems:
        body["detectors_problems"] = problems
    body["capabilities"] = {
        "heatmap": True,
        "zoom": True,
        "detect": detector is not None,
        "detectors": {
            "owlv2": True,
            "sam3": True,
            "yoloe": "installed" if yoloe.installed() else "not installed",
        },
    }
    return web.json_response(body)


def parse_small(raw: object, lim: Limits) -> set[str]:
    """Target ids flagged ``"small": true`` (crop-and-zoom candidates)."""
    out: set[str] = set()
    if not isinstance(raw, list):
        return out
    for i, item in enumerate(raw[: lim.max_targets]):
        if not isinstance(item, dict) or "small" not in item:
            continue
        flag = item["small"]
        if not isinstance(flag, bool):
            raise _bad(f"targets[{i}].small must be true or false")
        if flag:
            out.add(str(item.get("id")))
    return out


def parse_zoom(value: object) -> int:
    if value is None:
        return 2
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_ZOOM:
        raise _bad(f"'zoom' must be an integer in [1, {MAX_ZOOM}] (1 = no second pass)")
    return value


@dataclass(frozen=True, slots=True)
class Zoomed:
    """A target's second pass: the merged grid and where the crop was."""

    grid: Any  # (h, w) float32
    crop: tuple[float, float, float, float]  # fractions of the frame
    max: float
    peak: tuple[float, float]  # the zoomed pass's highest cell, fractions of the frame


async def heatmap(request: web.Request) -> web.Response:
    t_start = time.perf_counter()
    service = request.app[SERVICE_KEY]
    lim = request.app[LIMITS_KEY]
    fields, data = await read_request(request)
    targets = parse_targets(fields.get("targets"), lim)
    small = parse_small(fields.get("targets"), lim)
    zoom = parse_zoom(fields.get("zoom"))
    threshold = fields.get("dark_threshold")
    if threshold is not None and (
        isinstance(threshold, bool) or not isinstance(threshold, int | float) or not 0 <= threshold <= 1
    ):
        raise _bad("'dark_threshold' must be a number in [0, 1]")
    want_embedding = fields.get("embedding", True)
    if not isinstance(want_embedding, bool):
        raise _bad("'embedding' must be true or false")
    image: Any = None
    if small and zoom > 1:
        if not data:
            raise _bad("'image' (one JPEG frame) is required")
        try:
            image = await off_loop(request, decode_rgb, data)
        except InvalidImage as exc:
            raise _bad(str(exc), "invalid_image") from exc
        pixels = await off_loop(request, to_pixels, image, service.info.image_size)
    else:
        pixels = await decode_frame(request, data, service.info.image_size)
    decode_ms = (time.perf_counter() - t_start) * 1000
    assert data is not None  # noqa: S101 - decode_frame rejects None
    dark = None if threshold is None else float(threshold)
    res: HeatmapResult = await service.heatmap(data, pixels, targets, dark)
    zoomed: dict[str, Zoomed] = {}
    if image is not None:
        zoomed = await zoom_pass(request, service, data, image, res, small=small, zoom=zoom, dark=dark)
    body = await off_loop(
        request,
        functools.partial(heatmap_body, zoomed=zoomed, zoom=zoom),
        service,
        res,
        want_embedding,
        decode_ms,
        t_start,
    )
    return json_bytes_response(body)


async def zoom_pass(
    request: web.Request,
    service: PerceptionService,
    data: bytes,
    image: Any,
    res: HeatmapResult,
    *,
    small: set[str],
    zoom: int,
    dark: float | None,
) -> dict[str, Zoomed]:
    """Second pass around each small, non-dark target's peak; all passes queued at once
    so the service batches them."""
    w, h = image.size
    jobs: list[tuple[str, tuple[int, int, int, int], Awaitable[HeatmapResult]]] = []
    specs = {t.id: t for t in targets_of(res)}
    for r in res.targets:
        if r.id not in small or r.heat.dark:
            continue
        fx, fy = peak(r.heat.grid)
        box = crop_box(w, h, fx, fy, zoom)
        crop_pixels = await off_loop(request, lambda b=box: to_pixels(image.crop(b), service.info.image_size))
        key = data + f"|zoom|{box}".encode()
        jobs.append((r.id, box, service.heatmap(key, crop_pixels, [specs[r.id]], dark)))
    if not jobs:
        return {}
    passes = await asyncio.gather(*(j[2] for j in jobs))
    base = {r.id: r.heat.grid for r in res.targets}
    out: dict[str, Zoomed] = {}
    for (tid, box, _), second in zip(jobs, passes, strict=True):
        frac = (box[0] / w, box[1] / h, box[2] / w, box[3] / h)
        zgrid = second.targets[0].heat.grid
        grid = await off_loop(request, merge, base[tid], zgrid, frac, zoom)
        zx, zy = peak(zgrid)
        at = (frac[0] + zx * (frac[2] - frac[0]), frac[1] + zy * (frac[3] - frac[1]))
        out[tid] = Zoomed(grid=grid, crop=frac, max=second.targets[0].heat.raw_max, peak=at)
    return out


def targets_of(res: HeatmapResult) -> list[TargetSpec]:
    """The specs to repeat for a second pass: the negatives the first pass used."""
    return [TargetSpec(id=r.id, target=r.target, negatives=tuple(r.negatives)) for r in res.targets]


def heatmap_body(
    service: PerceptionService,
    res: HeatmapResult,
    want_embedding: bool,
    decode_ms: float,
    t_start: float,
    *,
    zoomed: dict[str, Zoomed] | None = None,
    zoom: int = 1,
) -> bytes:
    """Grid encoding (zlib, base64) and JSON serialisation (CPU work: runs on the pool)."""
    grid = service.info.grid
    zoomed = zoomed or {}
    results: list[dict[str, Any]] = []
    for r in res.targets:
        item: dict[str, Any] = {
            "id": r.id,
            "target": r.target,
            "negatives": list(r.negatives),
            "grid": encode_grid(r.heat.grid),
            "max": round(r.heat.raw_max, 6),
            "dark": r.heat.dark,
            "dark_threshold": r.heat.dark_threshold,
        }
        z = zoomed.get(r.id)
        if z is not None:
            item["grid"] = encode_grid(z.grid)
            item["w"], item["h"] = int(z.grid.shape[1]), int(z.grid.shape[0])
            item["zoom"] = {
                "factor": zoom,
                "crop": [round(v, 5) for v in z.crop],
                "max": round(z.max, 6),
                "peak": [round(v, 5) for v in z.peak],
            }
        results.append(item)
    body: dict[str, Any] = {
        "model": service.info.model_id,
        "revision": service.info.revision,
        "grid": {"w": grid, "h": grid, "encoding": GRID_ENCODING},
        "results": results,
        "timings_ms": _timings(res.timings, decode_ms, t_start),
        "batch": {"jobs": res.timings.batch_jobs, "frames": res.timings.batch_frames},
    }
    if want_embedding:
        body["embedding"] = {
            "dim": int(res.embedding.shape[-1]),
            "encoding": VECTOR_ENCODING,
            "data": encode_vector(res.embedding),
        }
    return json.dumps(body).encode()


# --- detection ---------------------------------------------------------------------------


def _threshold(value: object, what: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value <= 1:
        raise _bad(f"{what} must be a number in [0, 1]")
    return float(value)


def pick_detector(request: web.Request, fields: dict[str, Any]) -> DetectorService:
    """``detector`` (optional): the id of a configured detector; omitted = the default."""
    name = fields.get("detector")
    if name is None:
        detector = request.app.get(DETECTOR_KEY)
        if detector is None:
            raise DetectorUnavailable(request.app[DETECTOR_PROBLEM_KEY] or "no detector configured")
        return detector
    if not isinstance(name, str) or not name:
        raise _bad('\'detector\' must be a detector id such as "owlv2" or "sam3"')
    found = request.app[DETECTORS_KEY].get(name)
    if found is None:
        why = request.app[DETECTOR_PROBLEMS_KEY].get(name) or f"{name} is not configured on this service"
        raise DetectorUnavailable(why)
    return found


def parse_detect(fields: dict[str, Any], lim: Limits) -> tuple[list[DetectSpec], float]:
    """``targets`` (as for heatmaps, plus optional per-target thresholds and max_boxes),
    request-wide ``box_threshold``, ``count_threshold``, ``max_boxes``, ``nms_iou``."""
    specs = parse_targets(fields.get("targets"), lim)
    raw = fields["targets"]
    box_all = _threshold(fields.get("box_threshold"), "'box_threshold'")
    count_all = _threshold(fields.get("count_threshold"), "'count_threshold'")
    nms_iou = _threshold(fields.get("nms_iou"), "'nms_iou'")
    max_all = fields.get("max_boxes", 100)
    if isinstance(max_all, bool) or not isinstance(max_all, int) or not 1 <= max_all <= lim.max_boxes:
        raise _bad(f"'max_boxes' must be an integer in [1, {lim.max_boxes}]")
    out: list[DetectSpec] = []
    for i, (spec, item) in enumerate(zip(specs, raw, strict=True)):
        box_th = _threshold(item.get("box_threshold"), f"targets[{i}].box_threshold")
        count_th = _threshold(item.get("count_threshold"), f"targets[{i}].count_threshold")
        max_boxes = item.get("max_boxes", max_all)
        if (
            isinstance(max_boxes, bool)
            or not isinstance(max_boxes, int)
            or not 1 <= max_boxes <= lim.max_boxes
        ):
            raise _bad(f"targets[{i}].max_boxes must be an integer in [1, {lim.max_boxes}]")
        out.append(
            DetectSpec(
                id=spec.id,
                target=spec.target.strip(),
                negatives=tuple(n.strip() for n in spec.negatives or ()),
                box_threshold=box_th if box_th is not None else box_all,
                count_threshold=count_th if count_th is not None else count_all,
                max_boxes=max_boxes,
            )
        )
    return out, 0.5 if nms_iou is None else nms_iou


async def detect(request: web.Request) -> web.Response:
    t_start = time.perf_counter()
    if request.app.get(DETECTOR_KEY) is None and not request.app[DETECTORS_KEY]:
        raise DetectorUnavailable(request.app[DETECTOR_PROBLEM_KEY] or "no detector configured")
    lim = request.app[LIMITS_KEY]
    fields, data = await read_request(request)
    detector = pick_detector(request, fields)
    specs, nms_iou = parse_detect(fields, lim)
    want_masks = fields.get("masks", False)
    if not isinstance(want_masks, bool):
        raise _bad("'masks' must be true or false")
    if want_masks and not detector.info.masks:
        raise _bad(f"the {detector.info.id} detector has no masks (sam3 has)")
    if not data:
        raise _bad("'image' (one JPEG frame) is required")
    try:
        frame = await off_loop(request, detector.prepare, data)
    except InvalidImage as exc:
        raise _bad(str(exc), "invalid_image") from exc
    decode_ms = (time.perf_counter() - t_start) * 1000
    raw, timings = await detector.detect(frame, phrases_of(specs), masks=want_masks)
    info = detector.info

    def body() -> bytes:
        t_post = time.perf_counter()
        results = postprocess(
            raw,
            specs,
            default_box_threshold=info.box_threshold,
            default_count_threshold=info.count_threshold,
            nms_iou=nms_iou,
        )
        post_ms = (time.perf_counter() - t_post) * 1000
        return detect_body(
            detector_id=info.id,
            model=info.model_id,
            revision=info.revision,
            width=frame.width,
            height=frame.height,
            results=results,
            t=timings,
            decode_ms=decode_ms,
            post_ms=post_ms,
            t_start=t_start,
            masks=want_masks,
        )

    return json_bytes_response(await off_loop(request, body))


def _box_json(b: Any, masks: bool) -> dict[str, Any]:
    item: dict[str, Any] = {"box": list(b.box), "score": b.score}
    if masks and b.mask is not None:
        item["mask"] = mask_rle(b.mask)
    return item


def _result_json(r: DetectResult, masks: bool) -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": r.id,
        "target": r.target,
        "negatives": list(r.negatives),
        "boxes": [_box_json(b, masks) for b in r.boxes],
        "count": r.count,
        "max_score": r.max_score,
        "box_threshold": r.box_threshold,
        "count_threshold": r.count_threshold,
    }
    if r.presence is not None:
        item["presence"] = r.presence
    return item


def detect_body(
    *,
    detector_id: str,
    model: str,
    revision: str,
    width: int,
    height: int,
    results: list[DetectResult],
    t: DetectTimings,
    decode_ms: float,
    post_ms: float,
    t_start: float,
    masks: bool = False,
) -> bytes:
    return json.dumps(
        {
            "detector": detector_id,
            "model": model,
            "revision": revision,
            "image": {"w": width, "h": height},
            "results": [_result_json(r, masks) for r in results],
            "timings_ms": {
                "decode": round(decode_ms, 2),
                "queue": round(t.queue_ms, 2),
                "load": round(t.load_ms, 2),
                "model": round(t.model_ms, 2),
                "post": round(post_ms, 2),
                "total": round((time.perf_counter() - t_start) * 1000, 2),
            },
            "batch": {"jobs": t.batch_jobs, "frames": t.batch_frames},
        }
    ).encode()


async def embed_text(request: web.Request) -> web.Response:
    t_start = time.perf_counter()
    service = request.app[SERVICE_KEY]
    lim = request.app[LIMITS_KEY]
    if request.content_type != "application/json":
        raise ApiError(415, "unsupported_media_type", "send application/json")
    fields, _ = await read_request(request)
    texts = fields.get("texts")
    if not isinstance(texts, list) or not texts:
        raise _bad("'texts' must be a non-empty list")
    if len(texts) > lim.max_texts:
        raise _bad(f"at most {lim.max_texts} texts per request", "too_many_texts")
    phrases = [_phrase(t, "texts[]", lim) for t in texts]
    templates = fields.get("templates", "plain")
    if templates not in TEMPLATES:
        raise _bad(f"'templates' must be one of {', '.join(TEMPLATES)}")
    res = await service.embed_text(phrases, templates)

    def body() -> bytes:
        return json.dumps(
            {
                "model": service.info.model_id,
                "revision": service.info.revision,
                "templates": templates,
                "dim": int(res.vectors.shape[-1]),
                "encoding": VECTOR_ENCODING,
                "embeddings": [encode_vector(v) for v in res.vectors],
                "timings_ms": _timings(res.timings, 0.0, t_start),
            }
        ).encode()

    return json_bytes_response(await off_loop(request, body))


async def embed_image(request: web.Request) -> web.Response:
    t_start = time.perf_counter()
    service = request.app[SERVICE_KEY]
    _, data = await read_request(request)
    pixels = await decode_frame(request, data, service.info.image_size)
    decode_ms = (time.perf_counter() - t_start) * 1000
    assert data is not None  # noqa: S101 - decode_frame rejects None
    res = await service.embed_image(data, pixels)

    def body() -> bytes:
        return json.dumps(
            {
                "model": service.info.model_id,
                "revision": service.info.revision,
                "dim": int(res.vectors.shape[-1]),
                "encoding": VECTOR_ENCODING,
                "embedding": encode_vector(res.vectors[0]),
                "timings_ms": _timings(res.timings, decode_ms, t_start),
            }
        ).encode()

    return json_bytes_response(await off_loop(request, body))
