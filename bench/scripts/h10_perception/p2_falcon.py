"""Falcon-Perception (T4) through its own remote code (compiled FlexAttention + Triton).

Only run after the T0 probe passes. Needs ``pycocotools`` and ``einops``
(``pip install --target``, not into the env). Weights: tiiuae/Falcon-Perception
at the RL revision (branch ``19-08-2026``), loaded from a local snapshot with
``trust_remote_code``.

``generate`` returns per instance a centre ``xy`` and size ``hw`` (0-1) and an
RLE mask, no score: the first instance is taken as "the" answer, the count is
the number of instances, and absent-target rejection is "no instance".
Compile time of the first call is recorded separately.

Usage: python p2_falcon.py --model-dir DIR --data DIR --task pointing|counts|latency --out F.jsonl [--max-dim 768]
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any

import p2_common as pc


class Falcon:
    def __init__(self, model_dir: str, max_dim: int, compile_: bool) -> None:
        import torch
        from transformers import AutoModelForCausalLM

        self.torch = torch
        t0 = time.perf_counter()
        self.model = AutoModelForCausalLM.from_pretrained(model_dir, trust_remote_code=True,
                                                          device_map={"": "cuda:0"})
        self.load_s = time.perf_counter() - t0
        self.max_dim, self.compile = max_dim, compile_

    def detect(self, img: Any, phrase: str) -> list[pc.Box]:
        w, h = img.size
        preds = self.model.generate(img, phrase, max_dimension=self.max_dim, compile=self.compile)[0]
        out = []
        for p in preds:
            cx, cy, bw, bh = p["xy"]["x"] * w, p["xy"]["y"] * h, p["hw"]["w"] * w, p["hw"]["h"] * h
            out.append((cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2))
        return out


def main() -> None:
    from PIL import Image

    ap = argparse.ArgumentParser()
    ap.add_argument("--model-dir", required=True)
    ap.add_argument("--data", required=True)
    ap.add_argument("--task", required=True, choices=["pointing", "counts", "latency"])
    ap.add_argument("--out")
    ap.add_argument("--max-dim", type=int, default=768)
    ap.add_argument("--no-compile", action="store_true")
    ap.add_argument("--n", type=int, default=30)
    a = ap.parse_args()
    f = Falcon(a.model_dir, a.max_dim, not a.no_compile)
    tag = f"falcon-rl@{a.max_dim}" + ("-nocompile" if a.no_compile else "")
    items = pc.pointing_items(a.data) if a.task != "counts" else pc.count_items(a.data)
    t0 = time.perf_counter()
    f.detect(Image.open(items[0]["path"]).convert("RGB"), items[0]["category"])
    first_s = time.perf_counter() - t0
    print(json.dumps({"load_s": round(f.load_s, 1), "first_call_s": round(first_s, 1)}), flush=True)
    if a.task == "latency":
        pos = [i for i in items if i["split"] == "pos"][: a.n]
        imgs = [Image.open(i["path"]).convert("RGB") for i in pos]
        torch = f.torch
        torch.cuda.reset_peak_memory_stats()

        def one(k: int) -> None:
            f.detect(imgs[k % len(pos)], pos[k % len(pos)]["category"])
            torch.cuda.synchronize()

        stats = pc.timed_runs(one, n=a.n, warm=2)
        stats |= {"model": tag, "setting": "detection, first call compiled before", "first_call_s": round(first_s, 1),
                  "torch_peak_mb": round(torch.cuda.max_memory_allocated() / 2**20),
                  "gtt_used_mb": round(pc.gtt_used_mb())}
        print(json.dumps(stats), flush=True)
        return
    out = Path(a.out)
    done = pc.done_keys(out, lambda r: (r.get("split"), r["image_id"], r["category"]))
    for it in items:
        if (it.get("split"), it["image_id"], it["category"]) in done:
            continue
        img = Image.open(it["path"]).convert("RGB")
        t1 = time.perf_counter()
        boxes = f.detect(img, it["category"])
        row: dict[str, Any] = {"image_id": it["image_id"], "category": it["category"], "tag": tag,
                               "split": it.get("split"), "ms": round((time.perf_counter() - t1) * 1000, 1),
                               "n_boxes": len(boxes), "pred": len(boxes), "presence": float(bool(boxes))}
        for k in ("size", "count"):
            if k in it:
                row[k] = it[k]
        if it.get("gt"):
            gt = tuple(it["gt"])
            row["point"] = pc.inside(pc.centre(boxes[0]), gt) if boxes else False
            row["iou"] = pc.iou(boxes[0], gt) if boxes else 0.0
        pc.append_jsonl(out, row)


if __name__ == "__main__":
    main()
