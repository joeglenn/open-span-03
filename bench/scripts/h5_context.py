"""H5: context policy cost. frame (current only), pair (previous + current), strip N (last N frames).

A stream is simulated: at beat k the request carries the last 1, 2 or N frames (sliding window,
oldest first) in one user message, then the task in its own user message. Records the first-ask
and later-ask cost and the beat wall time. Run once on a server started normally and once with
``--cache-reuse N`` to see whether KV shifting helps with image chunks.

    python3 h5_context.py --label qwen3.5-2b --tag default --asks 1,4 --beats 30
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _common import (  # noqa: E402
    NO_THINK,
    Ask,
    Client,
    asks,
    base_parser,
    gpu_busy_idle,
    load_frames,
    read_key,
    summary,
    timings,
    unique,
    write_csv,
)
from h1_readout import split_messages  # noqa: E402

POLICIES = {"frame": 1, "pair": 2, "strip4": 4, "strip8": 8}


def body(window: list[bytes], ask: Ask, n_cache_reuse: int) -> dict[str, Any]:
    b: dict[str, Any] = {
        "messages": split_messages(window, ask),
        "max_tokens": 1,
        "temperature": 0,
        "logprobs": True,
        "top_logprobs": 20,
        "cache_prompt": True,
        "id_slot": 0,
        **NO_THINK,
    }
    if n_cache_reuse:
        b["n_cache_reuse"] = n_cache_reuse
    return b


def main() -> None:
    p = base_parser(__doc__ or "")
    p.add_argument("--tag", default="", help="server variant, e.g. default or cache-reuse-256")
    p.add_argument("--asks", default="1,4")
    p.add_argument("--policies", default="frame,pair,strip4,strip8")
    p.add_argument("--beats", type=int, default=30)
    p.add_argument("--n-cache-reuse", type=int, default=0, help="request field n_cache_reuse")
    a = p.parse_args()
    c = Client(a.url, read_key(a.key_file))
    frames = [j for _, j in load_frames(a.images)]
    out = Path(a.out)
    rows: list[dict[str, Any]] = []
    k = 0
    for pol in a.policies.split(","):
        n_win = POLICIES[pol]
        for n_asks in [int(x) for x in a.asks.split(",")]:
            ask_list = asks(n_asks)
            history: list[bytes] = []
            walls: list[float] = []
            firsts: list[float] = []
            first_pn: list[float] = []
            first_cn: list[float] = []
            later_pn: list[float] = []
            busy0 = gpu_busy_idle(1.0)
            for beat in range(a.beats + n_win):  # the first n_win beats fill the window
                k += 1
                history = [*history, unique(frames[k % len(frames)], k)][-n_win:]
                t0 = time.perf_counter()
                for i, ask in enumerate(ask_list):
                    code, r, _ = c.post("/v1/chat/completions", body(history, ask, a.n_cache_reuse))
                    if code != 200:
                        raise RuntimeError(f"{code} {str(r)[:300]}")
                    t = timings(r)
                    if beat >= n_win:
                        if i == 0:
                            firsts.append((time.perf_counter() - t0) * 1000)
                            first_pn.append(t["prompt_n"])
                            first_cn.append(t["cache_n"])
                        else:
                            later_pn.append(t["prompt_n"])
                if beat >= n_win:
                    walls.append((time.perf_counter() - t0) * 1000)
            st = summary(walls)
            row = {
                "model": a.label,
                "server": a.tag,
                "policy": pol,
                "frames": n_win,
                "asks": n_asks,
                "beats": len(walls),
                "first_prompt_n_p50": summary(first_pn)["p50"],
                "first_cache_n_p50": summary(first_cn)["p50"],
                "later_prompt_n_p50": summary(later_pn)["p50"] if later_pn else "",
                "first_ask_p50_ms": round(summary(firsts)["p50"], 1),
                "beat_p50_ms": round(st["p50"], 1),
                "beat_p95_ms": round(st["p95"], 1),
                "beats_per_s": round(1000 * len(walls) / sum(walls), 3),
                "other_gpu_busy_pct": round(max(busy0, gpu_busy_idle(1.0)), 1),
            }
            rows.append(row)
            print(json.dumps(row), flush=True)
    write_csv(out / "h5_context.csv", rows, append=True)


if __name__ == "__main__":
    main()
