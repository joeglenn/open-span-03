"""TIPSv2 resolution sweep and crop-and-zoom on the H7 pointing set (needs torch).

Reuses the H7 model code (``h7_service.load_model`` / ``Heatmapper``: value
attention in the last block, 9-template prompt ensemble, 12 "stuff"
negatives, bf16 autocast, SDPA). Only the input side changes: the frame is
resized to R x R (R = 448, 672, 896; the patch grid is R/14) and the model
interpolates its position embedding.

Per (image, category):
- point hit: centre of the argmax patch inside the ground-truth box
- box IoU: bounding box of the 8-connected component holding the argmax after
  min-max normalising the probability grid and thresholding at 0.5
- presence score: the grid maximum (calibrated on negatives_calib)
- zoom (``--zoom``): a second pass at 448 px on a square crop of side
  min(W, H) / Z centred on the first pass's peak (clamped to the frame); point
  and box are taken from the crop and mapped back.

``--latency`` times the image tower + similarity per frame under the GPU lock.

Usage:
  python p2_tips.py --model-dir DIR --data H7DATA --out FILE.jsonl --res 448 672 896 --zoom 2 3
  python p2_tips.py --model-dir DIR --data H7DATA --latency --res 448 672 896 --zoom 2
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

NEG = ["background", "wall", "floor", "ground", "sky", "ceiling",
       "road", "grass", "tree", "building", "table", "water"]


def to_pixels(img: Any, size: int) -> Any:
    import torch
    from PIL import Image

    arr = np.asarray(img.convert("RGB").resize((size, size), Image.BILINEAR), dtype=np.float32) / 255.0
    return torch.from_numpy(arr).permute(2, 0, 1).unsqueeze(0).contiguous()


def cc_box_norm(grid: np.ndarray, thr: float = 0.5) -> tuple[float, float, float, float]:
    """Component box around the argmax, in [0, 1] frame coordinates."""
    from scipy import ndimage

    lo, hi = float(grid.min()), float(grid.max())
    n = (grid - lo) / (hi - lo) if hi > lo else np.zeros_like(grid)
    lab, _ = ndimage.label(n >= thr, structure=np.ones((3, 3)))
    r, c = np.unravel_index(int(np.argmax(grid)), grid.shape)
    rows, cols = np.nonzero(lab == lab[r, c])
    g = grid.shape[0]
    return (cols.min() / g, rows.min() / g, (cols.max() + 1) / g, (rows.max() + 1) / g)


class Tips:
    def __init__(self, model_dir: str) -> None:
        import h7_service as hs
        import torch

        self.torch = torch
        self.dev = torch.device("cuda")
        if not torch.cuda.is_available():
            raise SystemExit("no GPU visible: refusing to fall back to CPU")
        self.hm = hs.Heatmapper(hs.load_model(model_dir, self.dev), self.dev, bf16=True)

    def grid(self, img: Any, category: str, size: int) -> np.ndarray:
        torch = self.torch
        with torch.no_grad():
            feats = self.hm.image_all(to_pixels(img, size))["value"][0]
            tvec = self.hm.text([category], templates="tcl")[0]
            negs = [n for n in NEG if not (set(n.split()) & set(category.lower().split()))]
            nvec = self.hm.text(negs, templates="tcl")
            logits = torch.cat([(feats @ tvec)[:, None], feats @ nvec.t()], dim=1) / self.hm.temperature
            prob = logits.softmax(dim=1)[:, 0]
            g = size // 14
            return prob.reshape(g, g).float().cpu().numpy()


def peak(grid: np.ndarray) -> tuple[float, float]:
    r, c = np.unravel_index(int(np.argmax(grid)), grid.shape)
    g = grid.shape[0]
    return ((c + 0.5) / g, (r + 0.5) / g)


def crop_box(w: int, h: int, cx: float, cy: float, zoom: float) -> tuple[int, int, int, int]:
    side = min(w, h) / zoom
    x0 = min(max(cx - side / 2, 0), w - side)
    y0 = min(max(cy - side / 2, 0), h - side)
    return (int(round(x0)), int(round(y0)), int(round(x0 + side)), int(round(y0 + side)))


def evaluate(t: Tips, items: list[dict[str, Any]], res: list[int], zooms: list[float],
             out: Path) -> None:
    from PIL import Image

    done = pc.done_keys(out, lambda r: (r["split"], r["image_id"], r["category"]))
    for it in items:
        if (it["split"], it["image_id"], it["category"]) in done:
            continue
        img = Image.open(it["path"]).convert("RGB")
        w, h = img.size
        row: dict[str, Any] = {k: it[k] for k in ("split", "image_id", "category")}
        if "size" in it:
            row["size"] = it["size"]
        gt = tuple(it["gt"]) if "gt" in it else None
        base = None
        for r in res:
            g = t.grid(img, it["category"], r)
            if r == 448:
                base = g
            rec: dict[str, Any] = {"max": float(g.max())}
            if gt is not None:
                px, py = peak(g)
                b = cc_box_norm(g)
                rec["point"] = pc.inside((px * w, py * h), gt)
                rec["iou"] = pc.iou((b[0] * w, b[1] * h, b[2] * w, b[3] * h), gt)
            row[f"r{r}"] = rec
        if base is None:
            base = t.grid(img, it["category"], 448)
        px, py = peak(base)
        for z in zooms:
            x0, y0, x1, y1 = crop_box(w, h, px * w, py * h, z)
            g = t.grid(img.crop((x0, y0, x1, y1)), it["category"], 448)
            rec = {"max": float(g.max())}
            if gt is not None:
                qx, qy = peak(g)
                b = cc_box_norm(g)
                sw, sh = x1 - x0, y1 - y0
                rec["point"] = pc.inside((x0 + qx * sw, y0 + qy * sh), gt)
                rec["iou"] = pc.iou((x0 + b[0] * sw, y0 + b[1] * sh, x0 + b[2] * sw, y0 + b[3] * sh), gt)
            row[f"zoom{z:g}"] = rec
        pc.append_jsonl(out, row)


def latency(t: Tips, items: list[dict[str, Any]], res: list[int], zooms: list[float],
            n: int, model: str) -> None:
    """Per frame: JPEG decode + resize + image tower + similarity (text embeddings cached)."""
    from PIL import Image

    torch = t.torch
    pos = [i for i in items if i["split"] == "pos"][:n]
    jpegs = [Path(i["path"]).read_bytes() for i in pos]
    for i in pos:  # fill the text cache
        t.grid(Image.new("RGB", (64, 64)), i["category"], 448)

    def one(r: int, k: int, zoom: float | None) -> None:
        it = pos[k % len(pos)]
        img = Image.open(io.BytesIO(jpegs[k % len(pos)])).convert("RGB")
        g = t.grid(img, it["category"], r)
        if zoom:
            px, py = peak(g)
            w, h = img.size
            g = t.grid(img.crop(crop_box(w, h, px * w, py * h, zoom)), it["category"], 448)
        torch.cuda.synchronize()

    settings: list[tuple[int, float | None]] = [(r, None) for r in res] + [(448, z) for z in zooms]
    for r, z in settings:
        torch.cuda.reset_peak_memory_stats()
        stats = pc.timed_runs(lambda k, r=r, z=z: one(r, k, z), n=n, warm=3)
        stats |= {"model": model, "setting": f"{r} px" if not z else f"448 + crop-zoom x{z:g}",
                  "torch_peak_mb": round(torch.cuda.max_memory_allocated() / 2**20),
                  "gtt_used_mb": round(pc.gtt_used_mb())}
        print(json.dumps(stats), flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model-dir", required=True)
    ap.add_argument("--data", required=True)
    ap.add_argument("--out")
    ap.add_argument("--res", type=int, nargs="+", default=[448, 672, 896])
    ap.add_argument("--zoom", type=float, nargs="*", default=[2.0, 3.0])
    ap.add_argument("--latency", action="store_true")
    ap.add_argument("--n", type=int, default=30)
    args = ap.parse_args()
    t0 = time.perf_counter()
    t = Tips(args.model_dir)
    items = pc.pointing_items(args.data)
    if args.latency:
        latency(t, items, args.res, args.zoom, args.n, Path(args.model_dir).name)
    else:
        evaluate(t, items, args.res, args.zoom, Path(args.out))
    print(f"done in {time.perf_counter() - t0:.0f}s")


if __name__ == "__main__":
    main()
