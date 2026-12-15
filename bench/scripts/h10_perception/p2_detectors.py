"""Open-vocabulary detectors in PyTorch (ROCm): LLMDet-large, OWLv2, OmDet-Turbo, SAM 3.

Pure transformers code paths (no custom kernels: grid_sample deformable
attention for MM-GroundingDINO / OmDet, plain ViT for OWLv2), bf16 autocast
off (fp32) unless ``--bf16``. One phrase per call (the category name).

Every call keeps the boxes with score >= ``KEEP`` after class-agnostic NMS at
IoU 0.5 (top 100), so thresholds can be chosen afterwards:
- pointing: top-scoring box -> point hit (its centre in the GT box), IoU
- presence: the top score (dark-frame threshold calibrated on negatives_calib)
- counts: number of boxes at or above a threshold

Tasks: pointing (H7 set), counts (count set), latency (N frames, GPU lock).

SAM 3 (facebook/sam3) goes through transformers' own Sam3Model/Sam3Processor (the
official code path in transformers >= 5; image mode, text prompt = the category
name): instance scores, boxes and masks from ``post_process_instance_segmentation``
(score = detection score x presence score). Its video-tracking mode (Sam3VideoModel)
is not used here.

Usage: python p2_detectors.py --model llmdet|owlv2|omdet|sam3 --model-dir DIR --data DIR --task pointing --out F.jsonl
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any

import p2_common as pc

KEEP = 0.05


class Detector:
    def __init__(self, kind: str, model_dir: str, bf16: bool) -> None:
        import torch
        import transformers as tf

        if not torch.cuda.is_available():
            raise SystemExit("no GPU visible: refusing to fall back to CPU")
        torch.backends.cudnn.enabled = False  # no MIOpen kernel compilation
        self.torch, self.kind = torch, kind
        self.dev = torch.device("cuda")
        self.bf16 = bf16
        t0 = time.perf_counter()
        if kind == "llmdet":
            self.proc = tf.AutoProcessor.from_pretrained(model_dir)
            self.model = tf.AutoModelForZeroShotObjectDetection.from_pretrained(
                model_dir, disable_custom_kernels=True)
        elif kind == "owlv2":
            self.proc = tf.Owlv2Processor.from_pretrained(model_dir)
            self.model = tf.Owlv2ForObjectDetection.from_pretrained(model_dir)
        elif kind == "omdet":
            self.proc = tf.AutoProcessor.from_pretrained(model_dir)
            self.model = tf.OmDetTurboForObjectDetection.from_pretrained(model_dir)
        elif kind == "sam3":
            self.proc = tf.Sam3Processor.from_pretrained(model_dir)
            self.model = tf.Sam3Model.from_pretrained(model_dir)
        else:
            raise ValueError(kind)
        self.model.eval().to(self.dev)
        self.load_s = time.perf_counter() - t0

    def detect(self, img: Any, phrase: str) -> list[tuple[float, pc.Box]]:
        import torchvision

        torch = self.torch
        w, h = img.size
        with torch.no_grad(), torch.autocast("cuda", dtype=torch.bfloat16, enabled=self.bf16):
            if self.kind == "llmdet":
                inp = self.proc(images=img, text=[[phrase]], return_tensors="pt").to(self.dev)
                out = self.model(**inp)
                res = self.proc.post_process_grounded_object_detection(
                    out, inp.input_ids, threshold=KEEP, text_threshold=0.0, target_sizes=[(h, w)])[0]
            elif self.kind == "owlv2":
                inp = self.proc(text=[[f"a photo of a {phrase}"]], images=img, return_tensors="pt").to(self.dev)
                out = self.model(**inp)
                s = max(w, h)  # OWLv2 pads to a square at the bottom/right
                res = self.proc.post_process_grounded_object_detection(
                    out, threshold=KEEP, target_sizes=[(s, s)])[0]
            elif self.kind == "sam3":
                inp = self.proc(images=img, text=phrase, return_tensors="pt").to(self.dev)
                out = self.model(**inp)
                res = self.proc.post_process_instance_segmentation(
                    out, threshold=KEEP, mask_threshold=0.5, target_sizes=inp.get("original_sizes").tolist())[0]
            else:
                inp = self.proc(img, text=[phrase], return_tensors="pt").to(self.dev)
                out = self.model(**inp)
                res = self.proc.post_process_grounded_object_detection(
                    out, text_labels=[[phrase]], threshold=KEEP, nms_threshold=0.5,
                    target_sizes=[(h, w)])[0]
        boxes = res["boxes"].float()
        scores = res["scores"].float()
        if len(scores):
            keep = torchvision.ops.nms(boxes, scores, 0.5)[:100]
            boxes, scores = boxes[keep], scores[keep]
        out_l = [(float(sc), (max(0.0, float(b[0])), max(0.0, float(b[1])), min(w, float(b[2])), min(h, float(b[3]))))
                 for sc, b in zip(scores.cpu(), boxes.cpu(), strict=True)]
        return sorted(out_l, key=lambda t: -t[0])


def run(det: Detector, items: list[dict[str, Any]], out: Path, tag: str) -> None:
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
    ap.add_argument("--model", required=True, choices=["llmdet", "owlv2", "omdet", "sam3"])
    ap.add_argument("--model-dir", required=True)
    ap.add_argument("--data", required=True)
    ap.add_argument("--task", required=True, choices=["pointing", "counts", "latency"])
    ap.add_argument("--out")
    ap.add_argument("--bf16", action="store_true")
    ap.add_argument("--n", type=int, default=30)
    a = ap.parse_args()
    det = Detector(a.model, a.model_dir, a.bf16)
    tag = a.model + ("-bf16" if a.bf16 else "")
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
            det.detect(imgs[k % len(pos)], pos[k % len(pos)]["category"])
            torch.cuda.synchronize()

        torch.cuda.reset_peak_memory_stats()
        stats = pc.timed_runs(one, n=a.n, warm=3)
        stats |= {"model": tag, "load_s": round(det.load_s, 1),
                  "torch_peak_mb": round(torch.cuda.max_memory_allocated() / 2**20),
                  "gtt_used_mb": round(pc.gtt_used_mb())}
        print(json.dumps(stats), flush=True)


if __name__ == "__main__":
    main()
