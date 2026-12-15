"""H3: per-beat latency. A beat = one new frame + N asks about it.

Modes:
  split  N first-token requests per beat on the stream's slot; the image sits in its own user
         message so asks 2..N reuse the cached image prefix (see H2)
  joint  one grammar-constrained request per beat (response_format json_schema) answering all
         N asks at once (the fallback if per-ask readout or prefix reuse fails)

``--slots S`` runs S streams at once, stream s on slot s (the server must run with ``-np >= S``).
Beats run back to back (closed loop); sustained beats/s = all beats / elapsed time.

    python3 h3_latency.py --label qwen3.5-2b --image-tokens 64 --asks 1,4,8 --slots 1 --beats 30
"""

from __future__ import annotations

import json
import sys
import threading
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
    gpu_busy_idle,
    load_frames,
    read_key,
    summary,
    timings,
    unique,
    write_csv,
)
from h1_readout import fixture_safe, no_paths, split_messages  # noqa: E402

JOINT_SYSTEM = (
    "You watch one camera frame and answer several decision tasks about it. "
    "Each task is JSON with an id, a question and lettered options. "
    "Reply with a JSON object that maps every task id to the letter of its best option."
)


def split_body(frame: bytes, ask: Ask, slot: int) -> dict[str, Any]:
    return {
        "messages": split_messages([frame], ask),
        "max_tokens": 1,
        "temperature": 0,
        "logprobs": True,
        "top_logprobs": 20,
        "cache_prompt": True,
        "id_slot": slot,
        **NO_THINK,
    }


def joint_body(frame: bytes, ask_list: list[Ask], slot: int) -> dict[str, Any]:
    tasks = []
    props: dict[str, Any] = {}
    for i, ask in enumerate(ask_list):
        t = json.loads(ask.task_json())
        t["id"] = f"q{i + 1}"
        tasks.append(t)
        props[f"q{i + 1}"] = {"type": "string", "enum": ask.labels}
    schema = {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}
    return {
        "messages": [
            {"role": "system", "content": JOINT_SYSTEM},
            {"role": "user", "content": [{"type": "image_url", "image_url": {"url": data_url(frame)}}]},
            {"role": "user", "content": json.dumps(tasks, separators=(",", ":"))},
        ],
        "max_tokens": 12 * len(ask_list) + 8,
        "temperature": 0,
        "cache_prompt": True,
        "id_slot": slot,
        "response_format": {"type": "json_schema", "json_schema": {"name": "answers", "schema": schema}},
        **NO_THINK,
    }


def post_ok(c: Client, body: dict[str, Any]) -> dict[str, Any]:
    code, r, _ = c.post("/v1/chat/completions", body)
    if code != 200:
        raise RuntimeError(f"{code} {str(r)[:300]}")
    return r


def run_beat(c: Client, mode: str, frame: bytes, ask_list: list[Ask], slot: int) -> dict[str, Any]:
    t0 = time.perf_counter()
    if mode == "split":
        first_ms = 0.0
        first_t: dict[str, float] = {}
        for i, ask in enumerate(ask_list):
            r = post_ok(c, split_body(frame, ask, slot))
            if i == 0:
                first_ms = (time.perf_counter() - t0) * 1000
                first_t = timings(r)
        wall = (time.perf_counter() - t0) * 1000
        return {"wall_ms": wall, "first_ms": first_ms, "first_prompt_n": first_t["prompt_n"],
                "first_cache_n": first_t["cache_n"], "ok": 1}
    r = post_ok(c, joint_body(frame, ask_list, slot))
    wall = (time.perf_counter() - t0) * 1000
    t = timings(r)
    try:
        ans = json.loads(r["choices"][0]["message"]["content"])
        ok = int(all(ans.get(f"q{i + 1}") in a.labels for i, a in enumerate(ask_list)))
    except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
        ok = 0
    return {"wall_ms": wall, "first_ms": wall, "first_prompt_n": t["prompt_n"], "first_cache_n": t["cache_n"], "ok": ok}


def image_tokens(c: Client, frame: bytes) -> int:
    """Image tokens (with the projector's wrapper tokens) for this server's image-token setting."""
    ask = asks(1)[0]
    c.erase_slot(0)
    r = post_ok(c, split_body(unique(frame, "imgtok"), ask, 0))
    t = timings(r)
    total = int(t["prompt_n"] + max(t["cache_n"], 0))
    code, tmpl, _ = c.post("/apply-template", {"messages": split_messages([frame], ask), **NO_THINK})
    marker = str(c.props().get("media_marker", ""))
    text = tmpl["prompt"].replace(marker, "")
    return total - len(c.tokenize(text))


def main() -> None:
    p = base_parser(__doc__ or "")
    p.add_argument("--image-tokens", default="", help="server image-token setting, written to the CSV")
    p.add_argument("--asks", default="1,4,8")
    p.add_argument("--slots", default="1")
    p.add_argument("--modes", default="split")
    p.add_argument("--beats", type=int, default=30, help="beats per stream")
    p.add_argument("--warmup", type=int, default=2)
    p.add_argument("--fixtures", default="")
    p.add_argument("--fixture-image", default="")
    a = p.parse_args()
    c = Client(a.url, read_key(a.key_file))
    out = Path(a.out)
    frames = [j for _, j in load_frames(a.images)]
    label = a.label or "model"
    n_img = image_tokens(c, frames[0])
    print(f"{label}: image tokens measured = {n_img}", flush=True)
    beat_rows: list[dict[str, Any]] = []
    summ_rows: list[dict[str, Any]] = []
    counter = [0]
    lock = threading.Lock()

    def frame_for() -> bytes:
        with lock:
            counter[0] += 1
            k = counter[0]
        return unique(frames[k % len(frames)], k)

    if a.fixtures and a.fixture_image:
        fx = Path(a.fixture_image).read_bytes()
        req = joint_body(frames[0], asks(4), 0)
        resp = post_ok(c, req)
        dump_json(Path(a.fixtures) / f"{label}__joint_json_schema.json",
                  {"request": fixture_safe(req, fx), "response": no_paths(resp)})

    for mode in a.modes.split(","):
        for n_asks in [int(x) for x in a.asks.split(",")]:
            for n_slots in [int(x) for x in a.slots.split(",")]:
                ask_list = asks(n_asks)
                results: list[list[dict[str, Any]]] = [[] for _ in range(n_slots)]
                errors: list[str] = []

                def stream(s: int, ask_list: list[Ask] = ask_list, results: list[list[dict[str, Any]]] = results,
                           errors: list[str] = errors) -> None:
                    try:
                        for _ in range(a.warmup):
                            run_beat(c, mode, frame_for(), ask_list, s)
                        barrier.wait()
                        for b in range(a.beats):
                            r = run_beat(c, mode, frame_for(), ask_list, s)
                            r["t_end"] = time.perf_counter()
                            r["beat"] = b
                            results[s].append(r)
                    except Exception as e:  # noqa: BLE001 - report and continue the sweep
                        errors.append(repr(e))
                        try:
                            barrier.abort()
                        except threading.BrokenBarrierError:
                            pass

                busy0 = gpu_busy_idle(1.0)
                barrier = threading.Barrier(n_slots + 1)
                threads = [threading.Thread(target=stream, args=(s,)) for s in range(n_slots)]
                for t in threads:
                    t.start()
                try:
                    barrier.wait()
                except threading.BrokenBarrierError:
                    pass
                t_start = time.perf_counter()
                for t in threads:
                    t.join()
                busy = round(max(busy0, gpu_busy_idle(1.0)), 1)
                if errors:
                    print(f"{mode} asks={n_asks} slots={n_slots}: ERROR {errors[0]}", flush=True)
                    summ_rows.append({"model": label, "image_tokens_setting": a.image_tokens,
                                      "image_tokens": n_img, "mode": mode, "asks": n_asks, "slots": n_slots,
                                      "beats": 0, "p50_ms": "", "p95_ms": "", "mean_ms": "",
                                      "first_ask_p50_ms": "", "beats_per_s": "", "ok_rate": "",
                                      "error": errors[0][:120], "other_gpu_busy_pct": busy})
                    continue
                elapsed = max(r["t_end"] for rs in results for r in rs) - t_start
                walls = [r["wall_ms"] for rs in results for r in rs]
                firsts = [r["first_ms"] for rs in results for r in rs]
                oks = [r["ok"] for rs in results for r in rs]
                st = summary(walls)
                row = {
                    "model": label,
                    "image_tokens_setting": a.image_tokens,
                    "image_tokens": n_img,
                    "mode": mode,
                    "asks": n_asks,
                    "slots": n_slots,
                    "beats": len(walls),
                    "p50_ms": round(st["p50"], 1),
                    "p95_ms": round(st["p95"], 1),
                    "mean_ms": round(st["mean"], 1),
                    "first_ask_p50_ms": round(summary(firsts)["p50"], 1),
                    "beats_per_s": round(len(walls) / elapsed, 3),
                    "ok_rate": round(sum(oks) / len(oks), 3),
                    "error": "",
                    "other_gpu_busy_pct": busy,
                }
                summ_rows.append(row)
                print(json.dumps(row), flush=True)
                for s, rs in enumerate(results):
                    for r in rs:
                        beat_rows.append({"model": label, "image_tokens_setting": a.image_tokens, "mode": mode,
                                          "asks": n_asks, "slots": n_slots, "stream": s, "beat": r["beat"],
                                          "wall_ms": round(r["wall_ms"], 1), "first_ms": round(r["first_ms"], 1),
                                          "first_prompt_n": r["first_prompt_n"], "first_cache_n": r["first_cache_n"],
                                          "ok": r["ok"]})
    write_csv(out / "h3_latency.csv", summ_rows, append=True)
    write_csv(out / "h3_beats.csv", beat_rows, append=True)


if __name__ == "__main__":
    main()
