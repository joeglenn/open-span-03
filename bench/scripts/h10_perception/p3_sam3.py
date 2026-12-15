"""SAM 3 round (Phase 3): timing by part, input size, dtype and masks; accuracy by size.

Runs the perception service's own SAM 3 adapter
(``perception/src/openspan03_perception/detectors/sam3.py``), so the numbers describe
the shipped code path. Needs PYTHONPATH with ``perception/src`` and this directory.

Tasks
- ``latency``: per image (30 COCO positives, 3 warm-ups, GPU lock held, GPU busy %
  recorded before), the image encoder alone, the DETR stage for 1, 2 and 4 phrases on
  a cached image embedding (with and without the mask decoder), uncached text encoding
  per phrase, and the end-to-end ``detect`` call (JPEG decode + preprocessing on the
  CPU, encoder, heads, candidates to the CPU) for 1, 2 and 4 phrases. One JSON line per
  (size, dtype) setting.
- ``pointing`` / ``counts``: the round-2 sets (H7 pointing + negatives, count set) with
  rows in the round-2 format (``p2_report.py`` reads them): top box, IoU and point hit
  per candidate, scores >= 0.05 after NMS at IoU 0.5; ``presence`` = top score,
  ``presence_model`` = SAM 3's own presence probability.

Usage:
  python p3_sam3.py --model-dir DIR --task latency --sizes 1008 672 336 --dtypes bf16 fp16 --data H7
  python p3_sam3.py --model-dir DIR --task pointing --size 672 --data H7 --out det_sam3-672_pointing.jsonl
"""

from __future__ import annotations

import argparse
import io
import json
import time
from pathlib import Path
from typing import Any

import numpy as np
import p2_common as pc

KEEP = 0.05
PHRASES = ["person", "car", "dog", "chair"]  # extra phrases for the 2- and 4-phrase timings


def load(model_dir: str, size: int, dtype_name: str) -> tuple[Any, Any, float]:
    import torch
    from openspan03_perception.detectors.sam3 import Sam3Detector, Sam3Preparer
    from openspan03_perception.encoder import read_snapshot

    if not torch.cuda.is_available():
        raise SystemExit("no GPU visible: refusing to fall back to CPU")
    dtype = {"bf16": torch.bfloat16, "fp16": torch.float16, "fp32": torch.float32}[dtype_name]
    snap = read_snapshot(model_dir)
    t0 = time.perf_counter()
    det = Sam3Detector.load(snap, torch.device("cuda"), dtype, image_size=size)
    prep = Sam3Preparer.load(snap, size)
    torch.cuda.synchronize()
    return det, prep, time.perf_counter() - t0


def jpeg_of(path: str) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.open(path).convert("RGB").save(buf, "JPEG", quality=90)
    return buf.getvalue()


def ms_stats(ms: list[float]) -> dict[str, float]:
    return {"p50": round(pc.pct(ms, 50), 1), "p95": round(pc.pct(ms, 95), 1)}


def latency(a: argparse.Namespace) -> None:
    import torch

    pos = [i for i in pc.pointing_items(a.data) if i["split"] == "pos"][: a.n]
    jpegs = [jpeg_of(i["path"]) for i in pos]
    for size in a.sizes:
        for dname in a.dtypes:
            det, prep, load_s = load(a.model_dir, size, dname)
            frames = [prep(j) for j in jpegs[:3]]

            def sync() -> None:
                torch.cuda.synchronize()

            def timed(fn: Any, n: int) -> list[float]:
                out = []
                for k in range(n):
                    sync()
                    t0 = time.perf_counter()
                    fn(k)
                    sync()
                    out.append((time.perf_counter() - t0) * 1000)
                return out

            row: dict[str, Any] = {"model": f"sam3-{dname}", "size": size, "n": a.n, "load_s": round(load_s, 1)}
            busy_before = pc.gpu_busy()
            torch.cuda.reset_peak_memory_stats()
            with pc.gpu_lock(), torch.no_grad():
                row["busy_locked"] = pc.gpu_busy()
                for k in range(3):  # warm-up: every path once
                    det.detect([frames[k]], [PHRASES[:4]], masks=True)
                det.text(PHRASES)  # cached from here on
                vis = det.vision(frames[0].data)
                row["vision_ms"] = ms_stats(timed(lambda k: det.vision(frames[k % 3].data), a.n))
                for q in (1, 2, 4):
                    for masks in (False, True):
                        key = f"heads{q}{'_masks' if masks else ''}_ms"
                        row[key] = ms_stats(
                            timed(lambda k, q=q, m=masks: det.heads(vis, 0, PHRASES[:q], masks=m), a.n)
                        )
                fresh = [f"thing number {k}" for k in range(a.n)]
                row["text_uncached_ms"] = ms_stats(timed(lambda k: det.text([fresh[k]]), a.n))
                for q in (1, 2, 4):
                    for masks in (False, True):

                        def e2e(k: int, q: int = q, m: bool = masks) -> None:
                            it = pos[k % len(pos)]
                            phrases = [it["category"], *[p for p in PHRASES if p != it["category"]]][:q]
                            det.detect([prep(jpegs[k % len(jpegs)])], [phrases], masks=m)

                        row[f"detect{q}{'_masks' if masks else ''}_ms"] = ms_stats(timed(e2e, a.n))
                row["busy_mid"] = pc.gpu_busy()
            row["busy_before"] = busy_before
            row["torch_peak_mb"] = round(torch.cuda.max_memory_allocated() / 2**20)
            row["gtt_used_mb"] = round(pc.gtt_used_mb())
            print(json.dumps(row), flush=True)
            if a.out:
                pc.append_jsonl(a.out, row)
            det.close()
            del det
            torch.cuda.empty_cache()


def accuracy(a: argparse.Namespace) -> None:
    from openspan03_perception.detector import nms

    det, prep, _ = load(a.model_dir, a.size, a.dtypes[0])
    det.min_score = KEEP
    items = pc.pointing_items(a.data) if a.task == "pointing" else pc.count_items(a.data)
    out = Path(a.out)
    done = pc.done_keys(out, lambda r: (r.get("split"), r["image_id"], r["category"]))
    deadline = time.monotonic() + a.max_minutes * 60
    with pc.gpu_lock():
        for it in items:
            if (it.get("split"), it["image_id"], it["category"]) in done:
                continue
            if time.monotonic() > deadline:
                print("stopping at the time limit; rerun to continue", flush=True)
                break
            jpeg = jpeg_of(it["path"])
            t0 = time.perf_counter()
            (raw,) = det.detect([prep(jpeg)], [[it["category"]]])
            ms = (time.perf_counter() - t0) * 1000
            scores = raw.scores[0] if raw.scores.size else np.zeros(0, np.float32)
            keep = nms(raw.boxes, scores, 0.5)[:100]
            w, h = it["w"], it["h"]
            dets = [(float(scores[i]), tuple(float(v) for v in raw.boxes[i] * [w, h, w, h])) for i in keep]
            row: dict[str, Any] = {
                "image_id": it["image_id"], "category": it["category"], "tag": f"sam3-{a.size}-{a.dtypes[0]}",
                "split": it.get("split"), "ms": round(ms, 1), "scores": [round(s, 4) for s, _ in dets],
                "presence": dets[0][0] if dets else 0.0,
                "presence_model": round(float(raw.presence[0]), 4) if raw.presence is not None else None,
            }
            for k in ("size", "count"):
                if k in it:
                    row[k] = it[k]
            if it.get("gt"):
                gt = tuple(it["gt"])
                row["ious"] = [round(pc.iou(b, gt), 4) for _, b in dets[:20]]
                row["points"] = [pc.inside(pc.centre(b), gt) for _, b in dets[:20]]
            pc.append_jsonl(out, row)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model-dir", required=True)
    ap.add_argument("--data", required=True)
    ap.add_argument("--task", required=True, choices=["latency", "pointing", "counts"])
    ap.add_argument("--sizes", type=int, nargs="+", default=[1008])
    ap.add_argument("--size", type=int, default=1008)
    ap.add_argument("--dtypes", nargs="+", default=["bf16"], choices=["bf16", "fp16", "fp32"])
    ap.add_argument("--n", type=int, default=30)
    ap.add_argument("--max-minutes", type=float, default=9.0, help="stop an accuracy run (rerun resumes)")
    ap.add_argument("--out")
    a = ap.parse_args()
    if a.task == "latency":
        latency(a)
    else:
        if not a.out:
            ap.error("--out is required for accuracy runs")
        accuracy(a)


if __name__ == "__main__":
    main()
