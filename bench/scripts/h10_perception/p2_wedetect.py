"""WeDetect (GPL-3.0, optional) through its own mmdet-free PyTorch code.

Not vendored: point ``--code`` at a checkout of WeChatCV/WeDetect; this adapter
imports ``deploy/test_coco_pytorch.py`` from there (``SimpleYOLOWorldDetector``,
``XLMRobertaLanguageBackbone``, ``load_vision_checkpoint``, the Chinese COCO
class names). The text tower's weights come from the WeDetect checkpoint; the
XLM-RoBERTa directory only supplies config and tokenizer.

WeDetect expects Chinese class names, so the vocabulary is the 80 COCO classes
in Chinese as shipped with the code (one fixed vocabulary, text encoded once);
boxes of the queried class are kept. Input 640 (base) / 1280 (large), as in
its configs.

Usage: python p2_wedetect.py --code DIR --variant base --checkpoint F.pth --xlmr DIR --data DIR --task pointing --out F.jsonl
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

import p2_common as pc
import p2_yolo


def plain_checkpoint(path: str) -> str:
    """The released .pth files pickle mmengine objects next to the weights; keep only
    ``state_dict`` (tensors) in ``<path>.state_dict.pt`` so it loads with
    ``weights_only=True`` and without mmengine installed."""
    import pickle
    import types

    import torch

    dst = path + ".state_dict.pt"
    if Path(dst).exists():
        return dst

    class StubMeta(type):
        def __getattr__(cls, name: str) -> Any:
            return cls

    class Stub(metaclass=StubMeta):
        def __init__(self, *a: Any, **k: Any) -> None:
            pass

        def __setstate__(self, state: Any) -> None:
            pass

    class Unpickler(pickle.Unpickler):
        def find_class(self, module: str, name: str) -> Any:
            if module.startswith(("mmengine", "mmdet", "mmcv", "mmyolo", "wedetect", "yolo_world")):
                return Stub
            return super().find_class(module, name)

    mod = types.ModuleType("stub_pickle")
    mod.Unpickler = Unpickler  # type: ignore[attr-defined]
    mod.load = pickle.load  # type: ignore[attr-defined]
    ck = torch.load(path, map_location="cpu", weights_only=False, pickle_module=mod)
    torch.save({"state_dict": dict(ck["state_dict"])}, dst)
    return dst


class WeDetect:
    def __init__(self, code: str, variant: str, ckpt: str, xlmr: str) -> None:
        import torch
        import torch.nn.functional as F

        sys.path.insert(0, str(Path(code) / "deploy"))
        import test_coco_pytorch as wd

        self.torch = torch
        dev = torch.device("cuda")
        t0 = time.perf_counter()
        ckpt = plain_checkpoint(ckpt)
        lang = wd.XLMRobertaLanguageBackbone(xlmr, ckpt).to(dev).eval()
        with torch.no_grad():
            self.emb = F.normalize(lang(wd.COCO_CLASSES_ZH), dim=-1).to(dev).squeeze()
        del lang
        self.model = wd.SimpleYOLOWorldDetector(variant, score_thr=0.05, nms_iou=0.7)
        wd.load_vision_checkpoint(self.model, ckpt)
        self.model = self.model.to(dev).eval()
        self.load_s = time.perf_counter() - t0
        self.names = p2_yolo.COCO80

    def detect_path(self, path: str, phrase: str) -> list[tuple[float, pc.Box]]:
        with self.torch.no_grad():
            r = self.model([path], self.emb)[0]
        want = self.names.index(phrase)
        out = [(float(s), tuple(float(v) for v in b)) for b, s, lab in
               zip(r["bboxes"].cpu().tolist(), r["scores"].cpu().tolist(), r["labels"].cpu().tolist(), strict=True)
               if int(lab) == want]
        return sorted(out, key=lambda t: -t[0])  # type: ignore[return-value]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--code", required=True)
    ap.add_argument("--variant", default="base", choices=["tiny", "base", "large"])
    ap.add_argument("--checkpoint", required=True)
    ap.add_argument("--xlmr", required=True)
    ap.add_argument("--data", required=True)
    ap.add_argument("--task", required=True, choices=["pointing", "counts", "latency"])
    ap.add_argument("--out")
    ap.add_argument("--n", type=int, default=30)
    a = ap.parse_args()
    det = WeDetect(a.code, a.variant, a.checkpoint, a.xlmr)
    tag = f"wedetect-{a.variant}"
    if a.task == "latency":
        pos = [i for i in pc.pointing_items(a.data) if i["split"] == "pos"][: a.n]
        torch = det.torch
        torch.cuda.reset_peak_memory_stats()

        def one(k: int) -> None:
            det.detect_path(pos[k % len(pos)]["path"], pos[k % len(pos)]["category"])
            torch.cuda.synchronize()

        stats = pc.timed_runs(one, n=a.n, warm=3)
        stats |= {"model": tag, "setting": "80-class vocabulary", "load_s": round(det.load_s, 1),
                  "torch_peak_mb": round(torch.cuda.max_memory_allocated() / 2**20),
                  "gtt_used_mb": round(pc.gtt_used_mb())}
        print(json.dumps(stats), flush=True)
        return
    items = pc.pointing_items(a.data) if a.task == "pointing" else pc.count_items(a.data)
    out = Path(a.out)
    done = pc.done_keys(out, lambda r: (r.get("split"), r["image_id"], r["category"]))
    for it in items:
        if (it.get("split"), it["image_id"], it["category"]) in done:
            continue
        t0 = time.perf_counter()
        dets = det.detect_path(it["path"], it["category"])
        row: dict[str, Any] = {"image_id": it["image_id"], "category": it["category"], "tag": tag,
                               "split": it.get("split"), "ms": round((time.perf_counter() - t0) * 1000, 1),
                               "scores": [round(s, 4) for s, _ in dets], "presence": dets[0][0] if dets else 0.0}
        for k in ("size", "count"):
            if k in it:
                row[k] = it[k]
        if it.get("gt"):
            gt = tuple(it["gt"])
            row["ious"] = [round(pc.iou(b, gt), 4) for _, b in dets[:20]]
            row["points"] = [pc.inside(pc.centre(b), gt) for _, b in dets[:20]]
        pc.append_jsonl(out, row)


if __name__ == "__main__":
    main()
