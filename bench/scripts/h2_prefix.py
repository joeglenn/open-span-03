"""H2: image-prefix reuse across asks on the same frame, one slot.

For each layout (where the image and the task text sit in the chat) and N asks per frame,
records ``timings.prompt_n``, ``timings.cache_n``, ``prompt_ms`` and wall time of every ask.
Also checks what must stay identical for reuse, and splits the cost of a new frame into
vision encode and LLM prefill (encode = image prompt_ms - prompt_ms of a text-only prompt
with the same token count).

Layouts:
  inline     system | user[image, task]
  split      system | user[image] | user[task]       (task in its own user message)
  textfirst  system | user[task, image]

    python3 h2_prefix.py --label qwen3.5-2b
"""

from __future__ import annotations

import json
import statistics
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _common import (  # noqa: E402
    NO_THINK,
    SYSTEM_PROMPT,
    Ask,
    Client,
    asks,
    base_parser,
    data_url,
    dump_json,
    load_frames,
    read_key,
    timings,
    unique,
    write_csv,
)


def messages(layout: str, frames: list[bytes], ask: Ask, system: str = SYSTEM_PROMPT) -> list[dict[str, Any]]:
    imgs: list[dict[str, Any]] = [{"type": "image_url", "image_url": {"url": data_url(f)}} for f in frames]
    task = {"type": "text", "text": ask.task_json()}
    sysm = {"role": "system", "content": system}
    if layout == "inline":
        return [sysm, {"role": "user", "content": [*imgs, task]}]
    if layout == "textfirst":
        return [sysm, {"role": "user", "content": [task, *imgs]}]
    if layout == "split":
        return [sysm, {"role": "user", "content": imgs}, {"role": "user", "content": ask.task_json()}]
    raise ValueError(layout)


def body(layout: str, frames: list[bytes], ask: Ask, system: str = SYSTEM_PROMPT, slot: int = 0) -> dict[str, Any]:
    return {
        "messages": messages(layout, frames, ask, system),
        "max_tokens": 1,
        "temperature": 0,
        "logprobs": True,
        "top_logprobs": 20,
        "cache_prompt": True,
        "id_slot": slot,
        **NO_THINK,
    }


def ask_once(c: Client, b: dict[str, Any]) -> dict[str, float]:
    t0 = time.perf_counter()
    code, r, _ = c.post("/v1/chat/completions", b)
    wall = (time.perf_counter() - t0) * 1000
    if code != 200:
        raise RuntimeError(f"{code} {r}")
    t = timings(r)
    t["wall_ms"] = wall
    return t


def main() -> None:
    p = base_parser(__doc__ or "")
    p.add_argument("--frames-per-case", type=int, default=3)
    a = p.parse_args()
    c = Client(a.url, read_key(a.key_file))
    out = Path(a.out)
    frames = [j for _, j in load_frames(a.images)]
    label = a.label or "model"
    rows: list[dict[str, Any]] = []
    fi = 0

    def next_frame() -> bytes:
        nonlocal fi
        fi += 1
        return unique(frames[fi % len(frames)], fi)

    ask_list = asks(8)
    ask_once(c, body("split", [frames[0]], ask_list[0]))  # warm-up

    # 1. N asks on the same frame, per layout
    for layout in ("inline", "split", "textfirst"):
        for n in (2, 4, 8):
            for rep in range(a.frames_per_case):
                f = next_frame()
                for i in range(n):
                    t = ask_once(c, body(layout, [f], ask_list[i]))
                    rows.append({"model": label, "case": "asks", "layout": layout, "n_asks": n, "rep": rep,
                                 "ask": i, **{k: round(v, 2) for k, v in t.items()}})

    # 2. what must stay identical (split layout): two asks, second one changes something
    checks: dict[str, dict[str, float]] = {}
    f = next_frame()
    ask_once(c, body("split", [f], ask_list[0]))
    checks["same_system_same_image"] = ask_once(c, body("split", [f], ask_list[1]))
    f = next_frame()
    ask_once(c, body("split", [f], ask_list[0]))
    checks["system_prompt_changed"] = ask_once(c, body("split", [f], ask_list[1], system=SYSTEM_PROMPT + " Be careful."))
    f = next_frame()
    ask_once(c, body("split", [f], ask_list[0]))
    checks["same_pixels_other_bytes"] = ask_once(c, body("split", [f + b"\x00" * 64], ask_list[1]))
    fa, fb = next_frame(), next_frame()
    ask_once(c, body("split", [fa], ask_list[0]))
    ask_once(c, body("split", [fb], ask_list[0]))
    checks["back_to_previous_frame_after_other"] = ask_once(c, body("split", [fa], ask_list[1]))
    checks["same_frame_after_slot_erase"] = {}
    c.erase_slot(0)
    checks["same_frame_after_slot_erase"] = ask_once(c, body("split", [fa], ask_list[2]))
    for k, v in checks.items():
        rows.append({"model": label, "case": k, "layout": "split", "n_asks": 2, "rep": 0, "ask": 1,
                     **{kk: round(vv, 2) for kk, vv in v.items()}})

    # 3. new frame cost split: vision encode vs prefill
    img_ms: list[float] = []
    img_n: list[float] = []
    for _ in range(5):
        f = next_frame()
        c.erase_slot(0)
        t = ask_once(c, body("split", [f], ask_list[0]))
        img_ms.append(t["prompt_ms"])
        img_n.append(t["prompt_n"])
    n_target = int(statistics.median(img_n))
    filler = "the quick brown fox jumps over the lazy dog " * 200
    txt_ms: list[float] = []
    txt_n: list[float] = []
    for i in range(5):
        c.erase_slot(0)
        words = filler.split()
        lo, hi = 1, len(words)
        # binary search a text-only prompt with the same prompt_n as the image prompt
        while lo < hi:
            mid = (lo + hi) // 2
            n_tok = len(c.tokenize(" ".join(words[:mid])))
            if n_tok < n_target - 30:
                lo = mid + 1
            else:
                hi = mid
        b = body("split", [], ask_list[0])
        b["messages"][1] = {"role": "user", "content": f"{i} " + " ".join(words[:lo])}
        t = ask_once(c, b)
        txt_ms.append(t["prompt_ms"])
        txt_n.append(t["prompt_n"])
    split = {
        "image_prompt_n_median": statistics.median(img_n),
        "image_prompt_ms_median": statistics.median(img_ms),
        "text_prompt_n_median": statistics.median(txt_n),
        "text_prompt_ms_median": statistics.median(txt_ms),
    }
    per_tok = split["text_prompt_ms_median"] / split["text_prompt_n_median"]
    split["prefill_ms_est"] = per_tok * split["image_prompt_n_median"]
    split["vision_encode_ms_est"] = split["image_prompt_ms_median"] - split["prefill_ms_est"]

    # summary per layout and N: first ask vs later asks
    summ: dict[str, Any] = {}
    for layout in ("inline", "split", "textfirst"):
        for n in (2, 4, 8):
            rs = [r for r in rows if r["case"] == "asks" and r["layout"] == layout and r["n_asks"] == n]
            first = [r for r in rs if r["ask"] == 0]
            later = [r for r in rs if r["ask"] > 0]
            beat = [sum(r["wall_ms"] for r in rs if r["rep"] == k) for k in range(a.frames_per_case)]
            summ[f"{layout}/{n}"] = {
                "first_prompt_n": statistics.median(r["prompt_n"] for r in first),
                "first_wall_ms": round(statistics.median(r["wall_ms"] for r in first), 1),
                "later_prompt_n": statistics.median(r["prompt_n"] for r in later),
                "later_cache_n": statistics.median(r["cache_n"] for r in later),
                "later_wall_ms": round(statistics.median(r["wall_ms"] for r in later), 1),
                "beat_wall_ms_median": round(statistics.median(beat), 1),
            }
    result = {"model": label, "layouts": summ, "identity_checks": checks, "new_frame_split": split}
    print(json.dumps(result, indent=1))
    dump_json(out / f"h2_{label}.json", result)
    write_csv(out / "h2_prefix.csv", rows, append=True)


if __name__ == "__main__":
    main()
