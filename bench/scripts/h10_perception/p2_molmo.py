"""Molmo3-4B (PyTorch, ``trust_remote_code``): pointing and counting.

bf16 weights on the GPU, SDPA attention, the processor's default 8 crops
(``--max-crops`` to change; the published numbers use 24). Molmo3 points
through its own grounding heads; ``processor.decode`` returns the points with
a per-element ``confidence``.

- pointing: "Point to the {category}." -> first point (hit if inside the box);
  presence = the element's confidence (0 when nothing is pointed at)
- counts: "Point to all the {plural}." -> count = number of points

Usage: python p2_molmo.py --model-dir DIR --data DIR --task pointing|counts|latency --out F.jsonl
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any

import p2_common as pc


class Molmo:
    def __init__(self, model_dir: str, max_crops: int) -> None:
        import torch
        from transformers import AutoModelForImageTextToText, AutoProcessor

        self.torch = torch
        t0 = time.perf_counter()
        self.proc = AutoProcessor.from_pretrained(model_dir, trust_remote_code=True, max_crops=max_crops)
        self.model = AutoModelForImageTextToText.from_pretrained(
            model_dir, trust_remote_code=True, dtype=torch.bfloat16).cuda().eval()
        self.load_s = time.perf_counter() - t0

    def points(self, img: Any, text: str) -> tuple[list[tuple[float, float]], float, str]:
        msgs = [{"role": "user", "content": [{"type": "image"}, {"type": "text", "text": text}]}]
        inp = self.proc.apply_chat_template(msgs, images=[img], tokenize=True).to("cuda")
        with self.torch.inference_mode():
            out = self.model.generate(**inp, max_new_tokens=256, do_sample=False, return_dict_in_generate=True)
        ids = out.sequences[0, inp["input_ids"].shape[1]:]
        doc = self.proc.decode(ids, out.grounding[0], images=[img])
        pts, conf = [], 0.0
        for el in doc.get("multi_modal", []) if isinstance(doc, dict) else []:
            if el.get("type") == "points":
                conf = max(conf, float(el.get("confidence") or 0.0))
                pts += [(c["x"], c["y"]) for c in el.get("coordinates", [])]
        return pts, conf, (doc.get("text", "") if isinstance(doc, dict) else str(doc))[:300]


def main() -> None:
    from PIL import Image

    ap = argparse.ArgumentParser()
    ap.add_argument("--model-dir", required=True)
    ap.add_argument("--data", required=True)
    ap.add_argument("--task", required=True, choices=["pointing", "counts", "latency"])
    ap.add_argument("--out")
    ap.add_argument("--max-crops", type=int, default=8)
    ap.add_argument("--n", type=int, default=20)
    a = ap.parse_args()
    m = Molmo(a.model_dir, a.max_crops)
    tag = f"molmo3-4b@crops{a.max_crops}"
    if a.task == "latency":
        pos = [i for i in pc.pointing_items(a.data) if i["split"] == "pos"][: a.n]
        imgs = [Image.open(i["path"]).convert("RGB") for i in pos]
        m.torch.cuda.reset_peak_memory_stats()
        stats = pc.timed_runs(lambda k: m.points(imgs[k % len(pos)], f"Point to the {pos[k % len(pos)]['category']}."),
                              n=a.n, warm=2)
        stats |= {"model": tag, "setting": "point prompt", "load_s": round(m.load_s, 1),
                  "torch_peak_mb": round(m.torch.cuda.max_memory_allocated() / 2**20),
                  "gtt_used_mb": round(pc.gtt_used_mb())}
        print(json.dumps(stats), flush=True)
        return
    items = pc.pointing_items(a.data) if a.task == "pointing" else pc.count_items(a.data)
    out = Path(a.out)
    done = pc.done_keys(out, lambda r: (r.get("split"), r["image_id"], r["category"]))
    for it in items:
        if (it.get("split"), it["image_id"], it["category"]) in done:
            continue
        img = Image.open(it["path"]).convert("RGB")
        q = f"Point to the {it['category']}." if a.task == "pointing" else f"Point to all the {pc.plural(it['category'])}."
        t0 = time.perf_counter()
        pts, conf, text = m.points(img, q)
        row: dict[str, Any] = {"image_id": it["image_id"], "category": it["category"], "tag": tag,
                               "split": it.get("split"), "ms": round((time.perf_counter() - t0) * 1000, 1),
                               "n_points": len(pts), "n_boxes": len(pts), "pred": len(pts),
                               "presence": conf if pts else 0.0, "text": text}
        for k in ("size", "count"):
            if k in it:
                row[k] = it[k]
        if it.get("gt"):
            row["point"] = pc.inside(pts[0], tuple(it["gt"])) if pts else False
        pc.append_jsonl(out, row)


if __name__ == "__main__":
    main()
