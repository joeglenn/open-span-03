"""Shared helpers for the perception round 2 (H10). Stdlib only.

Data: the H7 COCO subset (``manifest.json`` + ``images/`` from
``h7_heatmap/h7_data.py``: 300 single-instance pointing pairs, 100 per size
class, and 100 negatives) and the count set built by ``p2_counts.py``.

Every backend writes one JSONL row per item; ``p2_report.py`` turns them into
tables. Timed work goes through ``GpuLock`` (flock on ``OPENSPAN03_GPU_LOCK``)
and records the GPU busy percent of the card before and after, so latencies
taken while other jobs use the GPU can be labelled.
"""

from __future__ import annotations

import contextlib
import fcntl
import glob
import json
import math
import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

Box = tuple[float, float, float, float]  # x0, y0, x1, y1 in original image pixels
SIZES = ("small", "medium", "large")


def iou(a: Box, b: Box) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return float(inter / union) if union > 0 else 0.0


def xywh_to_xyxy(b: list[float]) -> Box:
    return (b[0], b[1], b[0] + b[2], b[1] + b[3])


def inside(pt: tuple[float, float], b: Box) -> bool:
    return bool(b[0] <= pt[0] <= b[2] and b[1] <= pt[1] <= b[3])


def centre(b: Box) -> tuple[float, float]:
    return ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)


def pct(values: list[float], p: float) -> float:
    if not values:
        return float("nan")
    s = sorted(values)
    k = (len(s) - 1) * p / 100
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


# ------------------------------------------------------------------ data


def load_manifest(data: str | Path) -> dict[str, Any]:
    return json.loads((Path(data).expanduser() / "manifest.json").read_text())


def image_path(data: str | Path, man: dict[str, Any], image_id: int | str) -> Path:
    return Path(data).expanduser() / "images" / man["images"][str(image_id)]["file"]


def pointing_items(data: str | Path) -> list[dict[str, Any]]:
    """Positives (one instance, with box and size class) then negatives (calib, test)."""
    man = load_manifest(data)
    out: list[dict[str, Any]] = []
    for p in man["pointing"]:
        info = man["images"][str(p["image_id"])]
        out.append({"split": "pos", "image_id": p["image_id"], "category": p["category"],
                    "size": p["size"], "gt": xywh_to_xyxy(p["bbox"]),
                    "w": info["width"], "h": info["height"],
                    "path": str(image_path(data, man, p["image_id"]))})
    for split in ("negatives_calib", "negatives_test"):
        for p in man[split]:
            info = man["images"][str(p["image_id"])]
            out.append({"split": split.replace("negatives_", "neg_"), "image_id": p["image_id"],
                        "category": p["category"], "w": info["width"], "h": info["height"],
                        "path": str(image_path(data, man, p["image_id"]))})
    return out


def count_items(data: str | Path) -> list[dict[str, Any]]:
    man = load_manifest(data)
    out = []
    for i, p in enumerate(man["counts"]):
        info = man["images"][str(p["image_id"])]
        out.append({"idx": i, "image_id": p["image_id"], "category": p["category"],
                    "count": p["count"], "w": info["width"], "h": info["height"],
                    "path": str(image_path(data, man, p["image_id"]))})
    return out


def plural(category: str) -> str:
    irregular = {"person": "people", "mouse": "mice", "sheep": "sheep", "skis": "skis",
                 "scissors": "scissors", "bus": "buses", "couch": "couches",
                 "wine glass": "wine glasses", "bench": "benches", "sandwich": "sandwiches",
                 "toothbrush": "toothbrushes", "knife": "knives"}
    if category in irregular:
        return irregular[category]
    return category + ("es" if category.endswith(("s", "x", "ch", "sh")) else "s")


# ------------------------------------------------------------------ results


def append_jsonl(path: str | Path, row: dict[str, Any]) -> None:
    p = Path(path).expanduser()
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a") as fh:
        fh.write(json.dumps(row) + "\n")


def read_jsonl(path: str | Path) -> list[dict[str, Any]]:
    p = Path(path).expanduser()
    if not p.exists():
        return []
    return [json.loads(x) for x in p.read_text().splitlines() if x.strip()]


def done_keys(path: str | Path, key: Callable[[dict[str, Any]], Any]) -> set[Any]:
    return {key(r) for r in read_jsonl(path)}


# ------------------------------------------------------------------ GPU


def gpu_busy() -> list[int]:
    out = []
    for f in sorted(glob.glob("/sys/class/drm/card*/device/gpu_busy_percent")):
        with contextlib.suppress(OSError, ValueError):
            out.append(int(Path(f).read_text().strip()))
    return out


def gtt_used_mb() -> float:
    tot = 0
    for f in glob.glob("/sys/class/drm/card*/device/mem_info_gtt_used"):
        with contextlib.suppress(OSError, ValueError):
            tot += int(Path(f).read_text().strip())
    return tot / 2**20


@contextlib.contextmanager
def gpu_lock(path: str | None = None) -> Iterator[None]:
    """Hold the shared GPU lock (flock) for one timed block. Keep blocks under 10 minutes."""
    path = path or os.environ.get("OPENSPAN03_GPU_LOCK")
    if not path:
        yield
        return
    with open(path, "a") as fh:  # noqa: PTH123
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def timed_runs(fn: Callable[[int], Any], n: int = 30, warm: int = 3,
               lock: str | None = None, sample_busy: bool = True) -> dict[str, Any]:
    """Call fn(i) warm + n times under the GPU lock; ms per call and GPU busy before/after.

    GPU busy is sampled just before taking the lock (other users' load) and
    right after the runs (includes our own load) as a note for the table.
    """
    busy_before = gpu_busy() if sample_busy else []
    busy_mid: list[int] = []
    with gpu_lock(lock):
        busy_locked = gpu_busy()
        for i in range(warm):
            fn(-1 - i)
        ms = []
        for i in range(n):
            t0 = time.perf_counter()
            fn(i)
            ms.append((time.perf_counter() - t0) * 1000)
            if i == n // 2:
                busy_mid = gpu_busy()
    busy_after = gpu_busy()
    return {"n": n, "p50_ms": round(pct(ms, 50), 1), "p95_ms": round(pct(ms, 95), 1),
            "mean_ms": round(sum(ms) / len(ms), 1), "busy_before": busy_before,
            "busy_locked": busy_locked, "busy_mid": busy_mid, "busy_after": busy_after}


# ------------------------------------------------------------------ metrics


def presence_stats(pos: list[float], calib: list[float], test: list[float]) -> dict[str, float]:
    """Threshold = max of calibration negatives; false positives on test negatives; AUC."""
    if not (pos and calib and test):
        return {}
    tau = max(calib)
    allneg = calib + test
    auc = sum((p > n) + 0.5 * (p == n) for p in pos for n in allneg) / (len(pos) * len(allneg))
    def lit(v: float) -> bool:  # a score of 0 (nothing found) never counts as lit
        return v >= tau and v > 0

    return {"tau": tau, "fp_test": sum(lit(t) for t in test) / len(test),
            "pos_lit": sum(lit(p) for p in pos) / len(pos), "auc": auc}
