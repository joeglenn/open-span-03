"""H7 pointing game, connected-component boxes and dark-frame rule (needs torch).

For each (image, category) pair in manifest["pointing"] (one instance of the
category in the image) the heatmap of the category phrase is computed for every
patch-feature mode (plain tokens / last-block value attention), prompt template
set (plain name, "a photo of a ...", 9-template ensemble) and negative set:

- pointing hit: the centre of the argmax patch lies inside the ground-truth box
- box hit: IoU >= 0.3 between the ground-truth box and the bounding box of the
  connected component (8-neighbour) that contains the argmax, after min-max
  normalising the grid and thresholding at 0.5; on the 32x32 patch grid and on
  a 4x bilinear upsample (128x128)

Without negatives the grid is the raw patch-text cosine similarity (same argmax
as a spatial softmax). With negatives it is the softmax probability of the
target against the negatives. Negatives sharing a word with the target are
dropped for that target.

For the dark-frame rule, per-frame scores (max patch similarity, similarity
range, global-embedding similarity, max probability per negative set) are
collected on the positives and on the
negative pairs (category absent from the image); a threshold is calibrated on
negatives_calib (its maximum, and its 90th percentile) and the false-heat rate
is measured on negatives_test.

Usage: python h7_pointing.py --model-dir DIR --data DIR --out FILE
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any

import numpy as np

FEATURES = ("plain", "value")
NEG_SETS: dict[str, list[str]] = {
    "none": [],
    "background": ["background"],
    "stuff": [
        "background", "wall", "floor", "ground", "sky", "ceiling",
        "road", "grass", "tree", "building", "table", "water",
    ],
}
IOU_HIT = 0.3


def filter_negatives(negs: list[str], category: str) -> list[str]:
    words = set(category.lower().split())
    return [n for n in negs if not (set(n.lower().split()) & words)]


def read_image(data: Path, man: dict[str, Any], image_id: int) -> bytes:
    return (data / "images" / man["images"][str(image_id)]["file"]).read_bytes()


def iou(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def cc_box(grid: np.ndarray, up: int, thr: float = 0.5) -> tuple[float, float, float, float]:
    """Box (x0, y0, x1, y1) in 448-px space of the component holding the argmax."""
    import torch
    from scipy import ndimage

    g = torch.from_numpy(grid).float()[None, None]
    if up > 1:
        g = torch.nn.functional.interpolate(
            g, scale_factor=up, mode="bilinear", align_corners=False)
    a = g[0, 0].numpy()
    lo, hi = float(a.min()), float(a.max())
    n = (a - lo) / (hi - lo) if hi > lo else np.zeros_like(a)
    lab, _ = ndimage.label(n >= thr, structure=np.ones((3, 3)))
    r, c = np.unravel_index(int(np.argmax(a)), a.shape)
    rows, cols = np.nonzero(lab == lab[r, c])
    cell = 448.0 / a.shape[0]
    return (cols.min() * cell, rows.min() * cell, (cols.max() + 1) * cell, (rows.max() + 1) * cell)


def main() -> None:
    import h7_service as hs
    import torch

    ap = argparse.ArgumentParser()
    ap.add_argument("--model-dir", required=True)
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--device", default="cuda")
    args = ap.parse_args()
    data = Path(args.data).expanduser()
    man = json.loads((data / "manifest.json").read_text())
    dev = torch.device(args.device)
    if dev.type == "cuda" and not torch.cuda.is_available():
        raise SystemExit("no GPU visible: refusing to fall back to CPU")
    hm = hs.Heatmapper(hs.load_model(args.model_dir, dev), dev, bf16=True)
    temp = hm.temperature
    t0 = time.perf_counter()

    def frame_scores(image_id: int, category: str, box: list[float] | None) -> dict[str, Any]:
        info = man["images"][str(image_id)]
        sx, sy = 448.0 / info["width"], 448.0 / info["height"]
        feats = hm.image_all(hs.jpeg_to_tensor(read_image(data, man, image_id)))
        rec: dict[str, Any] = {"image_id": image_id, "category": category}
        gt = None
        if box is not None:
            x, y, w, h = box
            gt = (x * sx, y * sy, (x + w) * sx, (y + h) * sy)
        for pname in (f"{f}/{t}" for f in FEATURES for t in hs.TEMPLATES):
            feat, tname = pname.split("/")
            patches = feats[feat][0]
            tvec = hm.text([category], templates=tname)[0]
            sim = patches @ tvec  # 1024
            for nname, nset in NEG_SETS.items():
                negs = filter_negatives(nset, category)
                if negs:
                    nvec = hm.text(negs, templates=tname)
                    logits = torch.cat([sim[:, None], patches @ nvec.t()], dim=1) / temp
                    grid_t = logits.softmax(dim=1)[:, 0]
                else:
                    grid_t = sim
                grid = grid_t.reshape(hs.GRID, hs.GRID).float().cpu().numpy()
                key = f"{pname}/{nname}"
                r_: dict[str, Any] = {"max": float(grid.max())}
                if gt is not None:
                    r, c = np.unravel_index(int(np.argmax(grid)), grid.shape)
                    px, py = (c + 0.5) * hs.PATCH, (r + 0.5) * hs.PATCH
                    r_["point"] = bool(gt[0] <= px <= gt[2] and gt[1] <= py <= gt[3])
                    r_["iou32"] = iou(cc_box(grid, 1), gt)
                    r_["iou128"] = iou(cc_box(grid, 4), gt)
                rec[key] = r_
            s = sim.float().cpu()
            rec[f"{pname}/cls_sim"] = float(feats["cls"][0] @ tvec)
            rec[f"{pname}/sim_max"] = float(s.max())
            rec[f"{pname}/sim_range"] = float(s.max() - s.min())
        return rec

    with torch.no_grad():
        pos = [frame_scores(p["image_id"], p["category"], p["bbox"]) | {"size": p["size"]}
               for p in man["pointing"]]
        ncal = [frame_scores(p["image_id"], p["category"], None) for p in man["negatives_calib"]]
        ntest = [frame_scores(p["image_id"], p["category"], None) for p in man["negatives_test"]]
    elapsed = time.perf_counter() - t0

    summary: dict[str, Any] = {"model": Path(args.model_dir).name, "n_pos": len(pos),
                               "n_neg_calib": len(ncal), "n_neg_test": len(ntest),
                               "elapsed_s": elapsed, "pointing": {}, "dark": {}}
    for pname in (f"{f}/{t}" for f in FEATURES for t in hs.TEMPLATES):
        for nname in NEG_SETS:
            key = f"{pname}/{nname}"
            row: dict[str, Any] = {}
            for size in ("all", "small", "medium", "large"):
                sel = [p for p in pos if size == "all" or p["size"] == size]
                row[size] = {
                    "n": len(sel),
                    "point": float(np.mean([p[key]["point"] for p in sel])),
                    "box32": float(np.mean([p[key]["iou32"] >= IOU_HIT for p in sel])),
                    "box128": float(np.mean([p[key]["iou128"] >= IOU_HIT for p in sel])),
                }
            summary["pointing"][key] = row
        scores = {f"{pname}/sim_max": "sim_max", f"{pname}/sim_range": "sim_range",
                  f"{pname}/cls_sim": "cls_sim"}
        scores |= {f"{pname}/{n}": f"prob_max[{n}]" for n in NEG_SETS if n != "none"}
        for skey, label in scores.items():
            def val(r: dict[str, Any], k: str = skey) -> float:
                v = r[k]
                return float(v["max"] if isinstance(v, dict) else v)
            pv = np.array([val(r) for r in pos])
            cv = np.array([val(r) for r in ncal])
            tv = np.array([val(r) for r in ntest])
            tau = float(cv.max())
            tau90 = float(np.percentile(cv, 90))
            allneg = np.concatenate([cv, tv])
            auc = float(np.mean([(p > n) + 0.5 * (p == n) for p in pv for n in allneg]))
            summary["dark"][f"{pname}/{label}"] = {
                "tau": tau,
                "false_heat_test": float(np.mean(tv >= tau)),
                "true_heat_pos": float(np.mean(pv >= tau)),
                "tau_p90": tau90,
                "false_heat_test_p90": float(np.mean(tv >= tau90)),
                "true_heat_pos_p90": float(np.mean(pv >= tau90)),
                "auc": auc,
                "pos_median": float(np.median(pv)),
                "neg_median": float(np.median(allneg)),
                "neg_p95": float(np.percentile(allneg, 95)),
            }
    Path(args.out).write_text(json.dumps({"summary": summary, "pos": pos,
                                          "neg_calib": ncal, "neg_test": ntest}, indent=1))
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
