"""Keyframe retrieval (T6): text -> image recall on COCO captions.

Gallery: every image of the H7 set and the count set (576 COCO val2017
images). Queries: the first COCO caption (by annotation id) of each image;
the right answer is that image. R@1 / R@5 over all queries; per-image
embedding time (median, unlocked, single image per call).

Embedders:
- ``tips``: TIPSv2 global (CLS) embedding at 448 px vs its text tower on the raw
  caption (the H7 model code)
- ``clipstral``: mistralai Mistral-Multimodal-Embed-1B (``trust_remote_code``),
  bf16, default ``keep_ratio`` transform
- ``llama``: a llama-server started with ``--embedding --mmproj`` (EmbeddingGemma 2):
  images as ``{"content": [image_url]}`` inputs of ``/v1/embeddings``, queries
  with the model's search prefix ``task: search result | query: ``

Usage: python p2_retrieval.py --embedder tips|clipstral|llama --model-dir DIR --data H7DATA COUNTDIR \
         --captions captions_val2017.json --out retrieval.jsonl [--url URL]
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import time
import urllib.request
from pathlib import Path
from typing import Any

import numpy as np
import p2_common as pc


def gallery(dirs: list[str], captions: str) -> tuple[list[Path], list[str]]:
    caps: dict[int, tuple[int, str]] = {}
    for c in json.loads(Path(captions).read_text())["annotations"]:
        if c["image_id"] not in caps or c["id"] < caps[c["image_id"]][0]:
            caps[c["image_id"]] = (c["id"], c["caption"].strip())
    paths, texts = [], []
    for d in dirs:
        man = pc.load_manifest(d)
        for iid in sorted(man["images"], key=int):
            paths.append(pc.image_path(d, man, iid))
            texts.append(caps[int(iid)][1])
    return paths, texts


class Tips:
    def __init__(self, model_dir: str) -> None:
        import h7_service as hs
        import torch

        self.torch, self.hs = torch, hs
        dev = torch.device("cuda")
        self.hm = hs.Heatmapper(hs.load_model(model_dir, dev), dev, bf16=True)

    def images(self, paths: list[Path]) -> np.ndarray:
        out = []
        for p in paths:
            out.append(self.hm.image_all(self.hs.jpeg_to_tensor(p.read_bytes()), value=False)["cls"][0].cpu().numpy())
        return np.stack(out)

    def texts(self, t: list[str]) -> np.ndarray:
        return np.concatenate([self.hm.text(t[i : i + 64], use_cache=False, templates="plain").cpu().numpy()
                               for i in range(0, len(t), 64)])


class Clipstral:
    def __init__(self, model_dir: str) -> None:
        import torch
        from transformers import AutoImageProcessor, AutoModel, AutoTokenizer

        self.torch = torch
        self.dev = torch.device("cuda")
        self.model = AutoModel.from_pretrained(model_dir, trust_remote_code=True,
                                               dtype=torch.bfloat16).eval().to(self.dev)
        self.tok = AutoTokenizer.from_pretrained(model_dir, trust_remote_code=True)
        self.proc = AutoImageProcessor.from_pretrained(model_dir, trust_remote_code=True)

    def images(self, paths: list[Path]) -> np.ndarray:
        from PIL import Image

        out = []
        with self.torch.inference_mode():
            for p in paths:
                pv = [x.to(self.dev, dtype=self.torch.bfloat16)
                      for x in self.proc([Image.open(p).convert("RGB")])["pixel_values"]]
                out.append(self.model.get_image_features(pv)[0].float().cpu().numpy())
        return np.stack(out)

    def texts(self, t: list[str]) -> np.ndarray:
        out = []
        with self.torch.inference_mode():
            for i in range(0, len(t), 64):
                tk = self.tok(t[i : i + 64], padding=True, return_tensors="pt")
                out.append(self.model.get_text_features(tk.input_ids.to(self.dev),
                                                        tk.attention_mask.to(self.dev)).float().cpu().numpy())
        return np.concatenate(out)


class Llama:
    def __init__(self, url: str) -> None:
        self.url = url.rstrip("/") + "/v1/embeddings"
        self.hdr = {"Content-Type": "application/json"}
        kf = os.environ.get("OPENSPAN03_INFERENCE_KEY_FILE")
        if kf:
            self.hdr["Authorization"] = "Bearer " + Path(kf).expanduser().read_text().strip()

    def _post(self, inp: list[Any]) -> np.ndarray:
        req = urllib.request.Request(self.url, json.dumps({"input": inp}).encode(), self.hdr)
        with urllib.request.urlopen(req, timeout=600) as r:
            d = json.loads(r.read())
        v = np.array([x["embedding"] for x in sorted(d["data"], key=lambda x: x["index"])], dtype=np.float32)
        return v / np.linalg.norm(v, axis=1, keepdims=True)

    def images(self, paths: list[Path]) -> np.ndarray:
        return np.concatenate([self._post([{"content": [{"type": "image_url", "image_url": {
            "url": "data:image/jpeg;base64," + base64.b64encode(p.read_bytes()).decode()}}]}]) for p in paths])

    def texts(self, t: list[str]) -> np.ndarray:
        return np.concatenate([self._post([f"task: search result | query: {x}" for x in t[i : i + 32]])
                               for i in range(0, len(t), 32)])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--embedder", required=True, choices=["tips", "clipstral", "llama"])
    ap.add_argument("--model-dir")
    ap.add_argument("--url", default="http://127.0.0.1:8107")
    ap.add_argument("--name")
    ap.add_argument("--data", nargs="+", required=True)
    ap.add_argument("--captions", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    paths, texts = gallery(a.data, a.captions)
    emb: Any = {"tips": lambda: Tips(a.model_dir), "clipstral": lambda: Clipstral(a.model_dir),
                "llama": lambda: Llama(a.url)}[a.embedder]()
    emb.images(paths[:3])  # warm-up
    t0 = time.perf_counter()
    per = []
    ims = []
    for p in paths:
        t1 = time.perf_counter()
        ims.append(emb.images([p])[0])
        per.append((time.perf_counter() - t1) * 1000)
    img = np.stack(ims)
    img /= np.linalg.norm(img, axis=1, keepdims=True)
    txt = emb.texts(texts)
    txt /= np.linalg.norm(txt, axis=1, keepdims=True)
    sim = txt @ img.T
    rank = (sim > sim[np.arange(len(texts)), np.arange(len(texts))][:, None]).sum(1)
    row = {"embedder": a.name or a.embedder, "gallery": len(paths), "queries": len(texts),
           "R@1": round(float((rank < 1).mean()), 3), "R@5": round(float((rank < 5).mean()), 3),
           "R@10": round(float((rank < 10).mean()), 3),
           "image_ms_p50_unlocked": round(pc.pct(per, 50), 1), "gpu_busy_end": pc.gpu_busy(),
           "total_s": round(time.perf_counter() - t0, 1)}
    pc.append_jsonl(a.out, row)
    print(row)


if __name__ == "__main__":
    main()
