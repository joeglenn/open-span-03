"""Open-vocabulary YOLO family through the ultralytics package (AGPL-3.0, optional).

Not vendored: the package is installed separately (``pip install --target``)
and imported here only. Set ``YOLO_AUTOINSTALL=False`` so ultralytics never
pip-installs into the active environment on its own (it does so by default
when a requirement such as ``clip`` is missing).

Models (weights downloaded by ultralytics from its assets release):
- ``yoloe-26{s,l,x}-seg.pt`` text-prompted with the 80 COCO names as one fixed
  vocabulary (set once; ultralytics rebuilds its predictor on every
  ``set_classes``, about 10 s), boxes of the queried class kept
- ``yoloe-26l-seg-pf.pt`` prompt-free: built-in vocabulary; boxes whose class
  name equals the category are kept
- ``yolov8x-worldv2.pt`` (YOLO-World v2, text-prompted)

Output rows match ``p2_detectors.py`` (scores sorted, IoU and point hit per
box), so ``p2_report.py`` handles them the same way.

Usage: python p2_yolo.py --weights yoloe-26l-seg.pt --data DIR --task pointing|counts|latency --out F.jsonl [--imgsz 640]
"""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
from typing import Any

import p2_common as pc

KEEP = 0.05
COCO80 = [
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat",
    "traffic light", "fire hydrant", "stop sign", "parking meter", "bench", "bird", "cat", "dog",
    "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe", "backpack", "umbrella",
    "handbag", "tie", "suitcase", "frisbee", "skis", "snowboard", "sports ball", "kite",
    "baseball bat", "baseball glove", "skateboard", "surfboard", "tennis racket", "bottle",
    "wine glass", "cup", "fork", "knife", "spoon", "bowl", "banana", "apple", "sandwich", "orange",
    "broccoli", "carrot", "hot dog", "pizza", "donut", "cake", "chair", "couch", "potted plant",
    "bed", "dining table", "toilet", "tv", "laptop", "mouse", "remote", "keyboard", "cell phone",
    "microwave", "oven", "toaster", "sink", "refrigerator", "book", "clock", "vase", "scissors",
    "teddy bear", "hair drier", "toothbrush",
]


class Yolo:
    def __init__(self, weights: str, imgsz: int) -> None:
        os.environ.setdefault("YOLO_AUTOINSTALL", "False")
        import torch
        from ultralytics import YOLO, YOLOE

        self.torch = torch
        self.imgsz = imgsz
        self.pf = weights.endswith("-pf.pt")
        self.world = "world" in weights
        t0 = time.perf_counter()
        self.model = YOLO(weights) if self.world else YOLOE(weights)
        self.load_s = time.perf_counter() - t0
        self._classes: tuple[str, ...] | None = None
        if not self.pf:
            self.set(COCO80)

    def set(self, names: list[str]) -> None:
        if self.pf or tuple(names) == self._classes:
            return
        self.model.set_classes(names)
        self._classes = tuple(names)

    def detect(self, img: Any, phrase: str) -> list[tuple[float, pc.Box]]:
        r = self.model.predict(img, imgsz=self.imgsz, conf=KEEP, device="cuda:0", verbose=False,
                               max_det=100)[0]
        out = []
        names = r.names
        for b, s, c in zip(r.boxes.xyxy.cpu().tolist(), r.boxes.conf.cpu().tolist(),
                           r.boxes.cls.cpu().tolist(), strict=True):
            if str(names[int(c)]).lower() != phrase.lower():
                continue
            out.append((float(s), (b[0], b[1], b[2], b[3])))
        return sorted(out, key=lambda t: -t[0])


def run(det: Yolo, items: list[dict[str, Any]], out: Path, tag: str) -> None:
    from PIL import Image

    done = pc.done_keys(out, lambda r: (r.get("split"), r["image_id"], r["category"]))
    for it in items:
        if (it.get("split"), it["image_id"], it["category"]) in done:
            continue
        img = Image.open(it["path"]).convert("RGB")
        t0 = time.perf_counter()
        dets = det.detect(img, it["category"])
        row: dict[str, Any] = {"image_id": it["image_id"], "category": it["category"], "tag": tag,
                               "split": it.get("split"), "ms": round((time.perf_counter() - t0) * 1000, 1),
                               "scores": [round(s, 4) for s, _ in dets],
                               "presence": dets[0][0] if dets else 0.0}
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
    ap.add_argument("--weights", required=True)
    ap.add_argument("--data", required=True)
    ap.add_argument("--task", required=True, choices=["pointing", "counts", "latency"])
    ap.add_argument("--out")
    ap.add_argument("--imgsz", type=int, default=640)
    ap.add_argument("--n", type=int, default=30)
    a = ap.parse_args()
    det = Yolo(a.weights, a.imgsz)
    tag = f"{Path(a.weights).stem}@{a.imgsz}"
    if a.task == "pointing":
        run(det, pc.pointing_items(a.data), Path(a.out), tag)
    elif a.task == "counts":
        run(det, pc.count_items(a.data), Path(a.out), tag)
    else:
        from PIL import Image

        torch = det.torch
        pos = [i for i in pc.pointing_items(a.data) if i["split"] == "pos"][: a.n]
        imgs = [Image.open(i["path"]).convert("RGB") for i in pos]

        def one(k: int) -> None:
            det.model.predict(imgs[k % len(pos)], imgsz=det.imgsz, conf=0.25, device="cuda:0", verbose=False)
            torch.cuda.synchronize()

        torch.cuda.reset_peak_memory_stats()
        stats = pc.timed_runs(one, n=a.n, warm=3)
        stats |= {"model": tag, "setting": "80-class vocabulary" if not det.pf else "prompt-free", "load_s": round(det.load_s, 1),
                  "torch_peak_mb": round(torch.cuda.max_memory_allocated() / 2**20),
                  "gtt_used_mb": round(pc.gtt_used_mb())}
        print(json.dumps(stats), flush=True)


if __name__ == "__main__":
    main()
