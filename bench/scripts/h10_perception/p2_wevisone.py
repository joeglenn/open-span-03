"""WeVisOne-VL through llama-server: boxes, points, counts, absent-target rejection.

Stdlib only. Prompts are the released checkpoint's own templates
(``wevisone_vl/prompts.py`` in Tencent/WeVisOne-VL, system prompt "You are a
helpful assistant.", greedy, repetition penalty 1.05). The model answers in
coordinate tokens on a 0-1000 grid: ``<ref>cat</ref><box><x0><y0><x1><y1>,...</box>``,
``<point><x><y></point>``, and ``<box>none</box>`` for an absent target.

Presence score for the dark-frame test: at the first token after ``<box>``,
1 - P("none") from the returned top log-probabilities.

Tasks:
  pointing  detection prompt on the H7 set (300 positives + 100 negatives); first box
  point     point prompt on the 300 positives; first point
  counts    count_box prompt on the count set; count = number of boxes
  counts_det  detection prompt on the count set; count = number of boxes (``none`` = 0)
  latency   detection prompt, N frames under the GPU lock

Env: OPENSPAN03_INFERENCE_KEY_FILE (bearer key), OPENSPAN03_GPU_LOCK (latency only).
The image-token budget is a server setting (--image-min/max-tokens); pass it as --tag.

Usage: python p2_wevisone.py --url http://127.0.0.1:8107 --data H7DATA --task pointing --out F.jsonl --tag t1024
"""

from __future__ import annotations

import argparse
import base64
import json
import math
import os
import re
import time
import urllib.request
from pathlib import Path
from typing import Any

import p2_common as pc

SYSTEM = "You are a helpful assistant."
BOX_RE = re.compile(r"<box>(.*?)(?:</box>|$)", re.DOTALL)
POINT_RE = re.compile(r"<point>(.*?)(?:</point>|$)", re.DOTALL)
COORD_RE = re.compile(r"<(\d{1,4})>")


def prompt(task: str, category: str) -> str:
    if task in ("pointing", "latency", "counts_det"):
        return f"Locate all the instances that match the following description: {category}."
    if task == "point":
        return f"point to: {category}"
    if task == "counts":
        return f"How many {category} in the image? Please count them with boxes."
    raise ValueError(task)


def parse_boxes(text: str, w: int, h: int) -> list[pc.Box]:
    out: list[pc.Box] = []
    for body in BOX_RE.findall(text):
        for seg in body.split(","):
            v = [int(x) for x in COORD_RE.findall(seg)]
            for k in range(0, len(v) - 3, 4):
                x0, y0, x1, y1 = v[k : k + 4]
                if x1 > x0 and y1 > y0:
                    out.append((x0 * w / 1000, y0 * h / 1000, x1 * w / 1000, y1 * h / 1000))
    return out


def parse_points(text: str, w: int, h: int) -> list[tuple[float, float]]:
    out = []
    for body in POINT_RE.findall(text):
        v = [int(x) for x in COORD_RE.findall(body)]
        out += [(v[k] * w / 1000, v[k + 1] * h / 1000) for k in range(0, len(v) - 1, 2)]
    return out


def presence(logprobs: list[dict[str, Any]]) -> float | None:
    """1 - P(none) at the first token after <box> (or <point>)."""
    for i, tok in enumerate(logprobs[:-1]):
        if tok["token"] in ("<box>", "<point>"):
            nxt = logprobs[i + 1]
            p_none = sum(math.exp(c["logprob"]) for c in nxt.get("top_logprobs", [])
                         if c["token"].strip().lower() == "none")
            return 1.0 - p_none
    return None


class Client:
    def __init__(self, url: str, key_file: str | None) -> None:
        self.url = url.rstrip("/") + "/v1/chat/completions"
        path = key_file or os.environ.get("OPENSPAN03_INFERENCE_KEY_FILE")
        self.hdr = {"Content-Type": "application/json"}
        if path:
            self.hdr["Authorization"] = "Bearer " + Path(path).expanduser().read_text().strip()

    def ask(self, jpeg: bytes, text: str, max_tokens: int = 1024) -> dict[str, Any]:
        b64 = base64.b64encode(jpeg).decode()
        body = {
            "messages": [
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": [
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64}},
                    {"type": "text", "text": text}]},
            ],
            "max_tokens": max_tokens, "temperature": 0, "repeat_penalty": 1.05,
            "logprobs": True, "top_logprobs": 5, "cache_prompt": False,
        }
        req = urllib.request.Request(self.url, json.dumps(body).encode(), self.hdr)
        t0 = time.perf_counter()
        with urllib.request.urlopen(req, timeout=600) as r:
            d = json.loads(r.read())
        d["_ms"] = (time.perf_counter() - t0) * 1000
        return d


def run_items(c: Client, task: str, items: list[dict[str, Any]], out: Path, tag: str) -> None:
    done = pc.done_keys(out, lambda r: (r.get("split"), r["image_id"], r["category"]))
    for it in items:
        if (it.get("split"), it["image_id"], it["category"]) in done:
            continue
        d = c.ask(Path(it["path"]).read_bytes(), prompt(task, it["category"]))
        ch = d["choices"][0]
        text = ch["message"].get("content") or ""
        w, h = it["w"], it["h"]
        row: dict[str, Any] = {k: it[k] for k in ("image_id", "category") if k in it}
        row |= {"tag": tag, "task": task, "split": it.get("split"), "text": text[:2000],
                "ms": round(d["_ms"], 1), "prompt_n": d.get("timings", {}).get("prompt_n"),
                "predicted_n": d.get("timings", {}).get("predicted_n"),
                "presence": presence((ch.get("logprobs") or {}).get("content") or [])}
        boxes = parse_boxes(text, w, h)
        row["n_boxes"] = len(boxes)
        if "size" in it:
            row["size"] = it["size"]
        if "count" in it:
            row["count"] = it["count"]
        gt = tuple(it["gt"]) if it.get("gt") else None
        if gt is not None and task == "pointing":
            row["iou"] = pc.iou(boxes[0], gt) if boxes else 0.0
            row["point"] = pc.inside(pc.centre(boxes[0]), gt) if boxes else False
            row["best_iou"] = max((pc.iou(b, gt) for b in boxes), default=0.0)
        if gt is not None and task == "point":
            pts = parse_points(text, w, h)
            row["n_points"] = len(pts)
            row["point"] = pc.inside(pts[0], gt) if pts else False
        pc.append_jsonl(out, row)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=os.environ.get("OPENSPAN03_WEVISONE_URL", "http://127.0.0.1:8107"))
    ap.add_argument("--key-file")
    ap.add_argument("--data", required=True, help="H7 data dir (pointing) or count-set dir (counts)")
    ap.add_argument("--task", required=True, choices=["pointing", "point", "counts", "counts_det", "latency"])
    ap.add_argument("--out")
    ap.add_argument("--tag", default="")
    ap.add_argument("--n", type=int, default=30)
    a = ap.parse_args()
    c = Client(a.url, a.key_file)
    if a.task in ("counts", "counts_det"):
        run_items(c, a.task, pc.count_items(a.data), Path(a.out), a.tag)
    elif a.task == "latency":
        pos = [i for i in pc.pointing_items(a.data) if i["split"] == "pos"][: a.n]
        jpegs = [Path(i["path"]).read_bytes() for i in pos]
        toks: list[int] = []

        def one(k: int) -> None:
            d = c.ask(jpegs[k % len(pos)], prompt("pointing", pos[k % len(pos)]["category"]))
            if k >= 0:
                toks.append(int(d.get("timings", {}).get("prompt_n", 0)))

        stats = pc.timed_runs(one, n=a.n, warm=2)
        stats |= {"model": "wevisone-vl-2b", "tag": a.tag, "prompt_n_mean": round(sum(toks) / len(toks)),
                  "gtt_used_mb": round(pc.gtt_used_mb())}
        print(json.dumps(stats), flush=True)
    else:
        items = pc.pointing_items(a.data)
        if a.task == "point":
            items = [i for i in items if i["split"] == "pos"]
        run_items(c, a.task, items, Path(a.out), a.tag)


if __name__ == "__main__":
    main()
