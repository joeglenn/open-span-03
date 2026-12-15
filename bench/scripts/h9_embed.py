#!/usr/bin/env python3
"""H9 bench: the note embedder (llama-server --embedding --pooling last, OpenAI /v1/embeddings).

Stdlib only. Settings come from env or flags:
  OPENSPAN03_EMBED_URL           embed server base URL
  OPENSPAN03_INFERENCE_KEY_FILE  bearer key file
  OPENSPAN03_GPU_LOCK            optional lock file held around each timed request

  info        dimension, norm, tokens for one text
  throughput  texts/s for 1, 8, 32 short notes per request
  retrieval   60 notes + 20 queries (prompts/embed_retrieval.json): top-1 / top-3 by cosine,
              with and without the Qwen3-Embedding instruction prefix on queries
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import math
import os
import time
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
PROMPTS = HERE / "prompts"
INSTRUCT = "Instruct: Given a question about what a camera saw, retrieve the scene note that answers it\nQuery: "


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


def embed(a: argparse.Namespace, texts: list[str]) -> tuple[list[list[float]], float, int]:
    req = urllib.request.Request(
        a.url.rstrip("/") + "/v1/embeddings",
        data=json.dumps({"input": texts}).encode(),
        headers={"Content-Type": "application/json", **key_header(a.key_file)},
    )
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=300) as r:
        out = json.loads(r.read())
    dt = time.perf_counter() - t0
    vecs = [d["embedding"] for d in sorted(out["data"], key=lambda d: d["index"])]
    return vecs, dt, out.get("usage", {}).get("prompt_tokens", 0)


def cos(u: list[float], v: list[float]) -> float:
    nu = math.sqrt(sum(x * x for x in u))
    nv = math.sqrt(sum(x * x for x in v))
    return sum(x * y for x, y in zip(u, v, strict=True)) / (nu * nv)


def notes() -> dict[str, Any]:
    return json.loads((PROMPTS / "embed_retrieval.json").read_text())


def cmd_info(a: argparse.Namespace) -> None:
    with LOCK():
        v, dt, toks = embed(a, ["hello world"])
    print(json.dumps({"dim": len(v[0]), "norm": math.sqrt(sum(x * x for x in v[0])), "prompt_tokens": toks, "latency_s": dt}))


def cmd_throughput(a: argparse.Namespace) -> None:
    pool = notes()["notes"]
    rows = []
    with LOCK():
        embed(a, pool[:4])  # warm-up
        for bs in (1, 8, 32):
            n_req = max(1, a.texts // bs)
            lat: list[float] = []
            toks = 0
            t0 = time.perf_counter()
            for i in range(n_req):
                batch = [pool[(i * bs + j) % len(pool)] for j in range(bs)]
                _, dt, tk = embed(a, batch)
                lat.append(dt)
                toks += tk
            wall = time.perf_counter() - t0
            rows.append(
                {
                    "batch": bs,
                    "requests": n_req,
                    "texts": n_req * bs,
                    "wall_s": wall,
                    "texts_per_s": n_req * bs / wall,
                    "tokens_per_s": toks / wall,
                    "req_p50_ms": sorted(lat)[len(lat) // 2] * 1000,
                    "mean_tokens_per_text": toks / (n_req * bs),
                }
            )
    print("| texts per request | requests | texts/s | tokens/s | request p50 ms | tokens per text |")
    print("|---|---|---|---|---|---|")
    for r in rows:
        print(
            f"| {r['batch']} | {r['requests']} | {r['texts_per_s']:.0f} | {r['tokens_per_s']:.0f} | {r['req_p50_ms']:.0f} | {r['mean_tokens_per_text']:.1f} |"
        )
    if a.out:
        Path(a.out).mkdir(parents=True, exist_ok=True)
        (Path(a.out) / "embed_throughput.json").write_text(json.dumps(rows, indent=1))


def cmd_retrieval(a: argparse.Namespace) -> None:
    d = notes()
    with LOCK():
        nv, _, _ = embed(a, d["notes"])
        qs = [q["q"] for q in d["queries"]]
        raw, _, _ = embed(a, qs)
        ins, _, _ = embed(a, [INSTRUCT + q for q in qs])
    print("| query form | top-1 | top-3 | mean rank of best note |")
    print("|---|---|---|---|")
    result = {}
    for label, qv in (("raw query", raw), ("instruction prefix", ins)):
        t1 = t3 = 0
        ranks = []
        misses = []
        for q, v in zip(d["queries"], qv, strict=True):
            order = sorted(range(len(nv)), key=lambda i: -cos(v, nv[i]))
            rank = order.index(q["best"]) + 1
            ranks.append(rank)
            t1 += rank == 1
            t3 += rank <= 3
            if rank > 1:
                misses.append(f"{q['q']!r}: best at rank {rank}; top-1 was {d['notes'][order[0]]!r}")
        result[label] = {"top1": t1, "top3": t3, "ranks": ranks, "misses": misses}
        print(f"| {label} | {t1}/{len(qv)} | {t3}/{len(qv)} | {sum(ranks) / len(ranks):.2f} |")
    for label, r in result.items():
        print(f"\nMisses ({label}):")
        for m in r["misses"]:
            print("- " + m)
    if a.out:
        Path(a.out).mkdir(parents=True, exist_ok=True)
        (Path(a.out) / "embed_retrieval.json").write_text(json.dumps(result, indent=1))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default=os.environ.get("OPENSPAN03_EMBED_URL", "http://127.0.0.1:8104"))
    ap.add_argument("--key-file", default=None)
    ap.add_argument("--lock", default=os.environ.get("OPENSPAN03_GPU_LOCK"))
    ap.add_argument("--out", default="out")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("info")
    t = sub.add_parser("throughput")
    t.add_argument("--texts", type=int, default=256, help="texts per batch size")
    sub.add_parser("retrieval")
    a = ap.parse_args()
    LOCK.path = a.lock or None
    {"info": cmd_info, "throughput": cmd_throughput, "retrieval": cmd_retrieval}[a.cmd](a)
    LOCK.release()


if __name__ == "__main__":
    main()
