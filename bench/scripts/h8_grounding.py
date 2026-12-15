#!/usr/bin/env python3
"""H8 bench: can the VLM return a usable bounding box as JSON for a named target?

Stdlib only. Settings come from env or flags:
  OPENSPAN03_DEEP_URL / OPENSPAN03_FAST_URL   llama-server base URLs (pick with --url)
  OPENSPAN03_INFERENCE_KEY_FILE             bearer key file
  OPENSPAN03_GPU_LOCK                       optional lock file held around each timed request

  prepare  pick N COCO val2017 images (CC BY 2.0 only) whose target category has exactly
           one labelled instance, download them, write manifest.json
  run      ask for the box with one prompt variant from prompts/grounding.json
  report   markdown tables: JSON validity, IoU under each coordinate convention, latency
"""

from __future__ import annotations

import argparse
import base64
import collections
import contextlib
import fcntl
import json
import math
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
PROMPTS = HERE / "prompts"
COCO_URL = "http://images.cocodataset.org/val2017/{:012d}.jpg"
CC_BY = 4  # COCO licence id for CC BY 2.0


def key_header(key_file: str | None) -> dict[str, str]:
    path = key_file or os.environ.get("OPENSPAN03_INFERENCE_KEY_FILE")
    return {"Authorization": "Bearer " + Path(path).expanduser().read_text().strip()} if path else {}


class GpuLock:
    """Shared GPU lock (flock) held across consecutive requests, released and re-taken
    once it has been held for `budget_s`, so other users get a turn and no run holds it
    for long. Idle time between requests is never spent waiting with the lock held."""

    def __init__(self, path: str | None, budget_s: float = 240) -> None:
        self.path, self.budget_s = path, budget_s
        self.fh: Any = None
        self.since = 0.0

    @contextlib.contextmanager
    def __call__(self) -> Iterator[None]:
        if not self.path:
            yield
            return
        if self.fh is not None and time.monotonic() - self.since > self.budget_s:
            self.release()
        if self.fh is None:
            self.fh = open(self.path, "a")  # noqa: SIM115 - held across calls on purpose
            fcntl.flock(self.fh, fcntl.LOCK_EX)
            self.since = time.monotonic()
        yield

    def release(self) -> None:
        if self.fh is not None:
            fcntl.flock(self.fh, fcntl.LOCK_UN)
            self.fh.close()
            self.fh = None


LOCK = GpuLock(None)


def pct(values: list[float], p: float) -> float:
    if not values:
        return float("nan")
    s = sorted(values)
    k = (len(s) - 1) * p / 100
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]


# ----------------------------------------------------------------- prepare


def cmd_prepare(a: argparse.Namespace) -> None:
    d = json.loads(Path(a.ann).read_text())
    cats = {c["id"]: c["name"] for c in d["categories"]}
    imgs = {i["id"]: i for i in d["images"] if i["license"] == CC_BY}
    per_img: dict[int, list[dict[str, Any]]] = collections.defaultdict(list)
    for an in d["annotations"]:
        if an["image_id"] in imgs:
            per_img[an["image_id"]].append(an)
    by_cat: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for iid, anns in per_img.items():
        if any(x["iscrowd"] for x in anns):
            continue
        counts = collections.Counter(x["category_id"] for x in anns)
        im = imgs[iid]
        for x in anns:
            frac = x["bbox"][2] * x["bbox"][3] / (im["width"] * im["height"])
            if counts[x["category_id"]] == 1 and a.min_area <= frac <= a.max_area and cats[x["category_id"]] != "person":
                bx, by, bw, bh = x["bbox"]
                by_cat[cats[x["category_id"]]].append(
                    {
                        "coco_id": iid,
                        "file": f"{iid}.jpg",
                        "w": im["width"],
                        "h": im["height"],
                        "target": cats[x["category_id"]],
                        "box": [bx, by, bx + bw, by + bh],
                        "area_frac": round(frac, 3),
                        "licence": "CC BY 2.0",
                        "flickr_url": im.get("flickr_url"),
                    }
                )
    rng = random.Random(a.seed)
    names = sorted(by_cat)
    rng.shuffle(names)
    for n in names:
        rng.shuffle(by_cat[n])
    picked: list[dict[str, Any]] = []
    round_ = 0
    while len(picked) < a.n and round_ < 5:  # round-robin over categories for variety
        for n in names:
            if round_ < len(by_cat[n]) and len(picked) < a.n and all(p["coco_id"] != by_cat[n][round_]["coco_id"] for p in picked):
                picked.append(by_cat[n][round_])
        round_ += 1
    out = Path(a.dir)
    out.mkdir(parents=True, exist_ok=True)
    for p in picked:
        dst = out / p["file"]
        if not dst.exists():
            urllib.request.urlretrieve(COCO_URL.format(p["coco_id"]), dst)
    (out / "manifest.json").write_text(
        json.dumps({"source": "COCO val2017 instances, licence id 4 (CC BY 2.0)", "items": picked}, indent=1)
    )
    print(f"{len(picked)} images, {len({p['target'] for p in picked})} categories -> {out}")


# ----------------------------------------------------------------- run


def iou(a: list[float], b: list[float]) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    ua = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / ua if ua > 0 else 0.0


def find_box(obj: Any) -> list[float] | None:
    """First list of 4 numbers anywhere in the parsed JSON (bbox_2d, bbox, box, or a bare list)."""
    if isinstance(obj, list) and len(obj) == 4 and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in obj):
        return [float(v) for v in obj]
    if isinstance(obj, dict):
        for k in ("bbox_2d", "bbox", "box"):
            if k in obj:
                r = find_box(obj[k])
                if r:
                    return r
        for v in obj.values():
            r = find_box(v)
            if r:
                return r
    if isinstance(obj, list):
        for v in obj:
            r = find_box(v)
            if r:
                return r
    return None


def parse_json(text: str) -> Any:
    t = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", t, re.DOTALL)
    if m:
        t = m.group(1).strip()
    return json.loads(t)


def conventions(box: list[float], w: int, h: int) -> dict[str, list[float]]:
    x1, y1, x2, y2 = box
    out = {
        "norm1000": [x1 * w / 1000, y1 * h / 1000, x2 * w / 1000, y2 * h / 1000],
        "pixels": [x1, y1, x2, y2],
    }
    if max(box) <= 1.0:
        out["norm1"] = [x1 * w, y1 * h, x2 * w, y2 * h]
    return out


def cmd_run(a: argparse.Namespace) -> None:
    cfg = json.loads((PROMPTS / "grounding.json").read_text())
    var = cfg["variants"][a.variant]
    man = json.loads((Path(a.dir) / "manifest.json").read_text())
    hdr = key_header(a.key_file)
    out = Path(a.out) / f"ground_{a.model}_{a.variant}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    url = a.url.rstrip("/") + "/v1/chat/completions"
    done = {r["coco_id"] for r in read_jsonl(out)} if out.exists() else set()
    for it in man["items"]:
        if it["coco_id"] in done:
            continue
        b64 = base64.b64encode((Path(a.dir) / it["file"]).read_bytes()).decode()
        text = var["text"].replace("{target}", it["target"]).replace("{w}", str(it["w"])).replace("{h}", str(it["h"]))
        body: dict[str, Any] = {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64}},
                        {"type": "text", "text": text},
                    ],
                }
            ],
            "max_tokens": 200,
            "temperature": 0,
            "chat_template_kwargs": {"enable_thinking": False},
        }
        if var["schema"]:
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "box", "schema": cfg["box_schema"]}}
        req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json", **hdr})
        resp, dt = None, 0.0
        for attempt in range(6):  # the server may be restarting (shared node): wait and retry
            try:
                with LOCK():
                    t0 = time.perf_counter()
                    with urllib.request.urlopen(req, timeout=300) as r:
                        resp = json.loads(r.read())
                    dt = time.perf_counter() - t0
                break
            except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
                LOCK.release()
                print(f"retry {attempt + 1}: {e}")
                time.sleep(15)
        if resp is None:
            sys.exit("server unavailable")
        content = resp["choices"][0]["message"].get("content") or ""
        row: dict[str, Any] = {
            "coco_id": it["coco_id"],
            "target": it["target"],
            "model": a.model,
            "variant": a.variant,
            "latency_s": dt,
            "content": content,
            "prompt_n": resp.get("timings", {}).get("prompt_n"),
            "predicted_n": resp.get("timings", {}).get("predicted_n"),
            "w": it["w"],
            "h": it["h"],
        }
        try:
            box = find_box(parse_json(content))
            row["json_ok"] = True
        except json.JSONDecodeError:
            box = None
            row["json_ok"] = False
        row["box_raw"] = box
        if box:
            row["iou"] = {k: iou(v, it["box"]) for k, v in conventions(box, it["w"], it["h"]).items()}
        with out.open("a") as fh:
            fh.write(json.dumps(row) + "\n")
        print(f"{dt:5.2f}s json={row['json_ok']} iou={row.get('iou')} {it['target']} raw={box} gt={[round(v) for v in it['box']]}")


# ----------------------------------------------------------------- report


def cmd_report(a: argparse.Namespace) -> None:
    print(
        "| model | prompt | n | JSON valid | box found | mean IoU 0-1000 | IoU>=0.5 0-1000 | mean IoU pixels | IoU>=0.5 pixels | p50 s | p95 s |"
    )
    print("|---|---|---|---|---|---|---|---|---|---|---|")
    for p in sorted(Path(a.out).glob("ground_*.jsonl")):
        rows = read_jsonl(p)
        n = len(rows)

        def stats(conv: str, rows: list[dict[str, Any]] = rows, n: int = n) -> tuple[str, str]:
            v = [r["iou"][conv] if r.get("iou") else 0.0 for r in rows]
            return f"{sum(v) / n:.3f}", f"{sum(x >= 0.5 for x in v)}/{n}"

        m1, h1 = stats("norm1000")
        m2, h2 = stats("pixels")
        lat = [r["latency_s"] for r in rows]
        print(
            f"| {rows[0]['model']} | {rows[0]['variant']} | {n} | {sum(r['json_ok'] for r in rows)}/{n} | "
            f"{sum(bool(r.get('box_raw')) for r in rows)}/{n} | {m1} | {h1} | {m2} | {h2} | {pct(lat, 50):.2f} | {pct(lat, 95):.2f} |"
        )


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default=os.environ.get("OPENSPAN03_DEEP_URL", "http://127.0.0.1:8102"))
    ap.add_argument("--key-file", default=None)
    ap.add_argument("--lock", default=os.environ.get("OPENSPAN03_GPU_LOCK"))
    ap.add_argument("--dir", default="grounding", help="image dir holding manifest.json")
    ap.add_argument("--out", default="out")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--ann", required=True, help="COCO instances_val2017.json")
    p.add_argument("--n", type=int, default=40)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--min-area", type=float, default=0.02)
    p.add_argument("--max-area", type=float, default=0.6)
    r = sub.add_parser("run")
    r.add_argument("--model", required=True, help="label for the results file, e.g. deep or fast")
    r.add_argument("--variant", required=True)
    sub.add_parser("report")
    a = ap.parse_args()
    LOCK.path = a.lock or None
    {"prepare": cmd_prepare, "run": cmd_run, "report": cmd_report}[a.cmd](a)
    LOCK.release()


if __name__ == "__main__":
    main()
