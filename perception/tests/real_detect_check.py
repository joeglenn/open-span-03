"""Real-image check of /v1/detect and the heatmap crop-and-zoom (no pytest needed).

Runs against a running service (``--url``) with the real OWLv2 and TIPSv2 snapshots, on
the Phase 0 pointing set (COCO val2017, one instance per image, 100 per size class,
plus negatives; ``--data`` is the directory holding its ``manifest.json`` and
``images/``). Measures, per size class:

- detector point hit: centre of the top-scoring box inside the ground-truth box
- detector box IoU >= 0.5 of the top box
- heatmap point hit: argmax cell of the plain grid, and of the zoomed grid
  (``"small": true``, zoom 2) for small targets
- negatives: share of target-absent frames with a box at the detector's own threshold
- request latency (p50, p95), one request at a time

and compares the rates with the Phase 0 round 2 numbers (EXPECTED) within a
tolerance of ``max(--tolerance, 2.5 standard errors)``. Prints one JSON report;
exit status 1 when a rate is outside its tolerance.

    python tests/real_detect_check.py --url http://127.0.0.1:8108 --key-file KEY --data DIR \\
        [--per-class 30] [--negatives 30]
"""

from __future__ import annotations

import argparse
import base64
import json
import math
import statistics
import sys
import time
import urllib.request
import zlib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

# docs/benchmarks/phase0-perception-round2.md, tables 1 and 2 (OWLv2 bf16, TIPSv2-B/14 448)
EXPECTED = {
    "detect_point_small": 0.73,
    "detect_point_medium": 0.91,
    "detect_point_large": 0.96,
    "detect_iou50_small": 0.69,
    "heatmap_point_small": 0.32,
    "zoom_point_small": 0.44,
    "negatives_with_box": 0.04,
}

Box = tuple[float, float, float, float]


def post(url: str, key: str, path: str, body: dict[str, Any]) -> tuple[dict[str, Any], float]:
    req = urllib.request.Request(  # noqa: S310 - the URL is the operator's
        url.rstrip("/") + path, data=json.dumps(body).encode(), method="POST"
    )
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", f"Bearer {key}")
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=120) as resp:  # noqa: S310
        out: dict[str, Any] = json.loads(resp.read())
    return out, (time.perf_counter() - t0) * 1000


def inside(x: float, y: float, gt: Box) -> bool:
    return gt[0] <= x <= gt[2] and gt[1] <= y <= gt[3]


def iou(a: Box, b: Box) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def argmax_point(data: str, w: int, h: int) -> tuple[float, float]:
    cells = zlib.decompress(base64.b64decode(data))
    best = max(range(len(cells)), key=lambda i: (cells[i], -i))
    r, c = divmod(best, w)
    return ((c + 0.5) / w, (r + 0.5) / h)


def items(data: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    man = json.loads((data / "manifest.json").read_text())
    pos = []
    for p in man["pointing"]:
        info = man["images"][str(p["image_id"])]
        x, y, bw, bh = p["bbox"]
        pos.append(
            {
                "path": data / "images" / info["file"],
                "category": p["category"],
                "size": p["size"],
                "w": info["width"],
                "h": info["height"],
                "gt": (x, y, x + bw, y + bh),
            }
        )
    neg = []
    for p in man.get("negatives_test", []):
        info = man["images"][str(p["image_id"])]
        neg.append({"path": data / "images" / info["file"], "category": p["category"]})
    return pos, neg


def rate(hits: list[bool]) -> float:
    return sum(hits) / len(hits) if hits else float("nan")


def run(  # noqa: PLR0915, PLR0917 - one linear measurement pass
    url: str, key: str, data: Path, per_class: int, negatives: int, tolerance: float, sizes: Sequence[str]
) -> dict[str, Any]:
    pos, neg = items(data)
    picked: list[dict[str, Any]] = []
    for size in sizes:
        picked += [p for p in pos if p["size"] == size][:per_class]
    hits: dict[str, list[bool]] = {}
    lat: dict[str, list[float]] = {"detect": [], "heatmap": [], "heatmap_zoom": []}
    for it in picked:
        img = b64(it["path"])
        w, h, size = it["w"], it["h"], it["size"]
        gt = it["gt"]
        det, ms = post(
            url, key, "/v1/detect", {"image": img, "targets": [{"id": "t", "target": it["category"]}]}
        )
        lat["detect"].append(ms)
        boxes = det["results"][0]["boxes"]
        if boxes:
            x0, y0, x1, y1 = boxes[0]["box"]
            top = (x0 * w, y0 * h, x1 * w, y1 * h)
            hits.setdefault(f"detect_point_{size}", []).append(
                inside((top[0] + top[2]) / 2, (top[1] + top[3]) / 2, gt)
            )
            hits.setdefault(f"detect_iou50_{size}", []).append(iou(top, gt) >= 0.5)
        else:
            hits.setdefault(f"detect_point_{size}", []).append(False)
            hits.setdefault(f"detect_iou50_{size}", []).append(False)
        base = {
            "image": img,
            "targets": [{"id": "t", "target": it["category"]}],
            "dark_threshold": 0,
            "embedding": False,
        }
        hm, ms = post(url, key, "/v1/heatmap", base)
        lat["heatmap"].append(ms)
        r = hm["results"][0]
        px, py = argmax_point(r["grid"], hm["grid"]["w"], hm["grid"]["h"])
        hits.setdefault(f"heatmap_point_{size}", []).append(inside(px * w, py * h, gt))
        if size == "small":
            zoomed = {**base, "targets": [{"id": "t", "target": it["category"], "small": True}], "zoom": 2}
            hz, ms = post(url, key, "/v1/heatmap", zoomed)
            lat["heatmap_zoom"].append(ms)
            z = hz["results"][0]
            px, py = argmax_point(z["grid"], z.get("w", hz["grid"]["w"]), z.get("h", hz["grid"]["h"]))
            hits.setdefault("zoom_grid_point_small", []).append(inside(px * w, py * h, gt))
            if "zoom" in z:  # the benchmark's rule: the zoomed pass's own peak
                px, py = z["zoom"]["peak"]
            hits.setdefault("zoom_point_small", []).append(inside(px * w, py * h, gt))
    for it in neg[:negatives]:
        det, ms = post(
            url,
            key,
            "/v1/detect",
            {"image": b64(it["path"]), "targets": [{"id": "t", "target": it["category"]}]},
        )
        lat["detect"].append(ms)
        hits.setdefault("negatives_with_box", []).append(bool(det["results"][0]["boxes"]))
    rates = {k: {"n": len(v), "rate": round(rate(v), 3)} for k, v in sorted(hits.items())}
    checks = {}
    ok = True
    for k, expected in EXPECTED.items():
        if k not in rates:
            continue
        n = rates[k]["n"]
        se = math.sqrt(max(expected * (1 - expected), 0.01) / n)
        tol = max(tolerance, 2.5 * se)
        got = rates[k]["rate"]
        passed = abs(got - expected) <= tol
        ok &= passed
        checks[k] = {"expected": expected, "got": got, "n": n, "tolerance": round(tol, 3), "pass": passed}
    latency = {
        k: {
            "n": len(v),
            "p50": round(statistics.median(v), 1),
            "p95": round(sorted(v)[int(0.95 * (len(v) - 1))], 1),
        }
        for k, v in lat.items()
        if v
    }
    return {"rates": rates, "checks": checks, "latency_ms": latency, "pass": ok}


def b64(path: Path) -> str:
    return base64.b64encode(Path(path).read_bytes()).decode()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Real-image check of /v1/detect and crop-and-zoom.")
    ap.add_argument("--url", required=True)
    ap.add_argument("--key-file", required=True)
    ap.add_argument("--data", required=True, help="pointing set: manifest.json + images/")
    ap.add_argument("--per-class", type=int, default=30)
    ap.add_argument("--negatives", type=int, default=30)
    ap.add_argument("--tolerance", type=float, default=0.1)
    ap.add_argument("--sizes", default="small,medium,large", help="size classes, comma separated")
    a = ap.parse_args(argv)
    key = Path(a.key_file).expanduser().read_text().strip()
    report = run(
        a.url, key, Path(a.data).expanduser(), a.per_class, a.negatives, a.tolerance, a.sizes.split(",")
    )
    print(json.dumps(report, indent=1))
    return 0 if report["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
