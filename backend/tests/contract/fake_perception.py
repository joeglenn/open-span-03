"""An in-process fake of the perception service's HTTP API (docs/perception.md)."""

from __future__ import annotations

import base64
import hashlib
import zlib
from typing import Any

import cv2
import httpx
import numpy as np
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from openspan03.adapters.perception.fake import DEFAULT_NEGATIVES, hash_boxes

KEY = "perception-key"


def _vector(seed: bytes, dim: int) -> str:
    if dim < 1:
        return ""
    raw = np.frombuffer(hashlib.shake_256(seed).digest(dim * 4), dtype=np.uint32).astype(np.float32)
    raw -= raw.mean()
    raw /= np.linalg.norm(raw)
    return base64.b64encode(raw.astype("<f4").tobytes()).decode()


def _error(status: int, code: str, message: str = "") -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message or code}}, status_code=status)


class FakePerception:
    def __init__(
        self,
        *,
        grid: int = 32,
        dim: int = 768,
        dark_threshold: float = 0.99,
        detector: bool = True,
        sam3: bool = True,
    ) -> None:
        self.detector = detector
        self.sam3 = sam3
        self.grid = grid
        self.dim = dim
        self.dark_threshold = dark_threshold
        self.status = "ready"
        self.requests: list[tuple[str, dict[str, Any]]] = []
        self.image_sizes: list[tuple[int, int]] = []  # (w, h) of every received JPEG
        self.fail_with: list[tuple[int, str]] = []
        self.app = Starlette(
            routes=[
                Route("/health", self.health, methods=["GET"]),
                Route("/v1/heatmap", self.heatmap, methods=["POST"]),
                Route("/v1/detect", self.detect, methods=["POST"]),
                Route("/v1/embed/text", self.embed_text, methods=["POST"]),
                Route("/v1/embed/image", self.embed_image, methods=["POST"]),
            ]
        )

    def transport(self) -> httpx.AsyncBaseTransport:
        return httpx.ASGITransport(app=self.app)

    async def health(self, request: Request) -> Response:
        body: dict[str, Any] = {
            "status": self.status,
            "model": "google/tipsv2-b14",
            "revision": "0" * 40,
            "device": "cpu",
            "grid": self.grid,
            "image_size": 448,
            "embed_dim": self.dim,
            "dark_threshold": self.dark_threshold,
            "queue": 0,
        }
        if self.status == "failed":
            body["last_error"] = "weights missing"
        if self.detector:
            body["detector"] = {
                "id": "owlv2",
                "status": "ready",
                "model": "google/owlv2-base-patch16-ensemble",
                "box_threshold": 0.1,
                "count_threshold": 0.35,
            }
        else:
            body["detector"] = None
            body["detector_problem"] = "owlv2: no --detector-dir given"
        body["detectors"] = {}
        if self.detector:
            body["detectors"]["owlv2"] = body["detector"]
        if self.sam3:
            body["detectors"]["sam3"] = {
                "id": "sam3",
                "status": "idle-unloaded",
                "model": "facebook/sam3",
                "box_threshold": 0.5,
                "count_threshold": 0.6,
                "masks": True,
            }
        else:
            body["detectors_problems"] = {"sam3": "sam3: no --sam3-dir given"}
        body["capabilities"] = {"heatmap": True, "zoom": True, "detect": self.detector}
        return JSONResponse(body)

    async def detect(self, request: Request) -> Response:
        body, error = await self._begin(request, "/v1/detect")
        if error is not None or body is None:
            return error or _error(500, "internal")
        name = body.get("detector")
        if name is None and not self.detector:
            return _error(501, "detector_unavailable", "owlv2: no --detector-dir given")
        if name not in (None, "owlv2", "sam3") or (name == "sam3" and not self.sam3):
            return _error(501, "detector_unavailable", f"{name} is not configured on this service")
        sam = name == "sam3"
        jpeg = base64.b64decode(body["image"])
        results = []
        for t in body["targets"]:
            box_th = t.get("box_threshold", 0.5 if sam else 0.1)
            count_th = t.get("count_threshold", 0.6 if sam else 0.35)
            found = sorted(hash_boxes(jpeg + (b"sam3" if sam else b""), t["target"]), key=lambda b: -b.score)
            kept = [b for b in found if b.score >= box_th]
            results.append(
                {
                    "id": t["id"],
                    "target": t["target"],
                    "negatives": t.get("negatives", []),
                    "boxes": [{"box": list(b.box), "score": b.score} for b in kept],
                    "count": sum(1 for b in kept if b.score >= count_th),
                    "max_score": found[0].score if found else 0.0,
                    "box_threshold": box_th,
                    "count_threshold": count_th,
                    **({"presence": found[0].score if found else 0.0} if sam else {}),
                }
            )
        w, h = jpeg_size(jpeg)
        return JSONResponse(
            {
                "detector": "sam3" if sam else "owlv2",
                "model": "facebook/sam3" if sam else "google/owlv2-base-patch16-ensemble",
                "revision": "0" * 40,
                "image": {"w": w, "h": h},
                "results": results,
                "timings_ms": {"total": 1.0},
            }
        )

    async def _begin(self, request: Request, route: str) -> tuple[dict[str, Any] | None, Response | None]:
        if request.headers.get("authorization") != f"Bearer {KEY}":
            return None, _error(401, "unauthorized")
        if self.fail_with:
            status, code = self.fail_with.pop(0)
            return None, _error(status, code)
        body: dict[str, Any] = await request.json()
        self.requests.append((route, body))
        if "image" in body:
            jpeg = base64.b64decode(body["image"])
            if jpeg[:2] != b"\xff\xd8":
                return None, _error(400, "invalid_image", "not a JPEG (missing the JPEG signature)")
            self.image_sizes.append(jpeg_size(jpeg))
        return body, None

    async def heatmap(self, request: Request) -> Response:
        body, error = await self._begin(request, "/v1/heatmap")
        if error is not None or body is None:
            return error or _error(500, "internal")
        targets = body["targets"]
        if len(targets) > 16:
            return _error(400, "too_many_targets")
        threshold = body.get("dark_threshold", self.dark_threshold)
        results = []
        for t in targets:
            side = self.grid * 2 if t.get("small") else self.grid
            negatives = t.get("negatives")
            if negatives is None:
                negatives = [n for n in DEFAULT_NEGATIVES if n not in t["target"].split()]
            seed = hashlib.sha256((body["image"] + t["target"] + "|".join(negatives)).encode()).digest()
            n = side * side
            values = np.array([seed[i % 32] for i in range(n)], dtype=np.uint8)
            raw_max = float(values.max()) / 255.0
            if not negatives:
                dark, thr = False, None
            else:
                dark, thr = raw_max < threshold, threshold
            if dark:
                values = np.zeros(n, dtype=np.uint8)
            payload = base64.b64encode(zlib.compress(values.tobytes())).decode()
            item: dict[str, Any] = {
                "id": t["id"],
                "target": t["target"],
                "negatives": negatives,
                "grid": payload,
                "max": raw_max,
                "dark": dark,
                "dark_threshold": thr,
            }
            if side != self.grid:
                item |= {
                    "w": side,
                    "h": side,
                    "zoom": {"factor": 2, "crop": [0, 0, 0.5, 0.5], "max": raw_max},
                }
            results.append(item)
        answer: dict[str, Any] = {
            "model": "google/tipsv2-b14",
            "revision": "0" * 40,
            "grid": {"w": self.grid, "h": self.grid, "encoding": "u8-zlib-base64"},
            "results": results,
            "timings_ms": {"total": 1.0},
        }
        if body.get("embedding", True):
            answer["embedding"] = {
                "dim": self.dim,
                "encoding": "f32le-base64",
                "data": _vector(base64.b64decode(body["image"]), self.dim),
            }
        return JSONResponse(answer)

    async def embed_text(self, request: Request) -> Response:
        body, error = await self._begin(request, "/v1/embed/text")
        if error is not None or body is None:
            return error or _error(500, "internal")
        vectors = [_vector(f"{body.get('templates', 'plain')}|{t}".encode(), self.dim) for t in body["texts"]]
        templates = body.get("templates", "plain")
        return JSONResponse(
            {
                "model": "m",
                "templates": templates,
                "dim": self.dim,
                "encoding": "f32le-base64",
                "embeddings": vectors,
            }
        )

    async def embed_image(self, request: Request) -> Response:
        body, error = await self._begin(request, "/v1/embed/image")
        if error is not None or body is None:
            return error or _error(500, "internal")
        data = _vector(base64.b64decode(body["image"]), self.dim)
        return JSONResponse({"model": "m", "dim": self.dim, "encoding": "f32le-base64", "embedding": data})


def jpeg_size(jpeg: bytes) -> tuple[int, int]:
    """(width, height) of a JPEG."""
    img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    assert img is not None
    return int(img.shape[1]), int(img.shape[0])


def make_jpeg(width: int, height: int, *, seed: int = 0, quality: int = 85) -> bytes:
    rng = np.random.default_rng(seed)
    img = rng.integers(0, 255, (height, width, 3), dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    assert ok
    return bytes(buf)
