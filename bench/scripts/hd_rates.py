"""Beats per second of one standard and one High detail stream: alone, then together.

One command for an idle-GPU window (nothing else on the GPU; the numbers are
only a measurement if it is quiet). Two closed-loop streams of the product's request layout
(system, image, task: ``h1_readout.split_messages``), one on the standard fast server and one
on the High detail server (`fast-hd`: the same model files at more image tokens), each on its
own slot, N asks per beat on a new frame each beat:

  1. standard alone      2. high detail alone      3. both at once

so the third phase shows how much a busy high-detail stream slows a standard one (and the
reverse), which share one GPU. Prints a table and writes ``<out>/hd_rates.csv`` (one row per
phase and stream). Also prints each server's model name and the prompt tokens of the first
ask of a beat (about twice as many on the high-detail server).

    OPENSPAN03_FAST_URL=http://node:8101 OPENSPAN03_FAST_HD_URL=http://node:8105 \\
    OPENSPAN03_INFERENCE_KEY_FILE=KEYFILE \\
      python3 bench/scripts/hd_rates.py --images frames --asks 2 --seconds 60

Stdlib only; the streams are threads (``concurrent.futures``).
"""

from __future__ import annotations

import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _common import (
    Client,
    asks,
    base_parser,
    load_frames,
    pct,
    read_key,
    timings,
    unique,
    write_csv,
)
from h3_latency import post_ok, run_beat, split_body


def stream_loop(
    c: Client, frames: list[bytes], n_asks: int, seconds: float, tag: str
) -> dict[str, Any]:
    """Closed-loop beats for `seconds`; returns the beat times."""
    ask_list = asks(n_asks)
    beat_ms: list[float] = []
    k = 0
    end = time.perf_counter() + seconds
    started = time.perf_counter()
    while time.perf_counter() < end:
        k += 1
        frame = unique(frames[k % len(frames)], f"{tag}:{k}")
        beat_ms.append(float(run_beat(c, "split", frame, ask_list, 0)["wall_ms"]))
    elapsed = time.perf_counter() - started
    return {"beats": len(beat_ms), "seconds": elapsed, "beat_ms": beat_ms}


def phase(
    name: str, streams: dict[str, Client], frames: list[bytes], n_asks: int, seconds: float
) -> list[dict[str, Any]]:
    with ThreadPoolExecutor(
        max_workers=max(1, len(streams)), thread_name_prefix=f"hd-rates-{name}"
    ) as pool:
        futures = {
            label: pool.submit(stream_loop, c, frames, n_asks, seconds, f"{name}:{label}")
            for label, c in streams.items()
        }
        results = {label: f.result() for label, f in futures.items()}
    rows = []
    for label, r in results.items():
        ms = r["beat_ms"]
        rows.append(
            {
                "phase": name,
                "stream": label,
                "asks": n_asks,
                "beats": r["beats"],
                "seconds": round(r["seconds"], 1),
                "beats_per_s": round(r["beats"] / r["seconds"], 3) if r["seconds"] else 0.0,
                "p50_ms": round(pct(ms, 0.5), 1),
                "p95_ms": round(pct(ms, 0.95), 1),
            }
        )
    return rows


def first_ask_tokens(c: Client, frame: bytes) -> tuple[str, int]:
    """(model name, prompt tokens of the first ask of a beat on an erased slot)."""
    code, models, _ = c.get("/v1/models")
    name = str(models["data"][0]["id"]) if code == 200 and models else "?"
    c.erase_slot(0)
    r = post_ok(c, split_body(unique(frame, "tokens"), asks(1)[0], 0))
    return name, int(timings(r)["prompt_n"])


def main() -> None:
    p = base_parser(__doc__ or "")
    p.add_argument(
        "--hd-url",
        default=os.environ.get("OPENSPAN03_FAST_HD_URL", ""),
        help="the High detail server",
    )
    p.add_argument("--asks", type=int, default=2, help="asks per beat (1-8)")
    p.add_argument("--seconds", type=float, default=60.0, help="length of each phase")
    a = p.parse_args()
    if not a.hd_url:
        raise SystemExit("give the High detail server with --hd-url or OPENSPAN03_FAST_HD_URL")
    if not 1 <= a.asks <= 8:
        raise SystemExit("--asks must be 1..8")
    key = read_key(a.key_file)
    std, high = Client(a.url, key), Client(a.hd_url, key)
    frames = [j for _, j in load_frames(a.images)]
    for label, c in (("standard", std), ("high", high)):
        waited = (
            c.wait_ready()
        )  # a sleeping server answers /health; its first request loads the model
        name, tokens = first_ask_tokens(c, frames[0])  # also loads it
        print(
            f"{label}: {c.url} model={name} first-ask prompt tokens={tokens}"
            f" (ready after {waited:.1f}s)",
            flush=True,
        )
    rows: list[dict[str, Any]] = []
    for name, streams in (
        ("standard alone", {"standard": std}),
        ("high detail alone", {"high": high}),
        ("both together", {"standard": std, "high": high}),
    ):
        print(f"phase: {name} ({a.seconds:g} s, {a.asks} asks per beat)", flush=True)
        rows += phase(name, streams, frames, a.asks, a.seconds)
    print()
    print(f"{'phase':<20}{'stream':<10}{'beats':>7}{'beats/s':>9}{'p50 ms':>9}{'p95 ms':>9}")
    for r in rows:
        print(
            f"{r['phase']:<20}{r['stream']:<10}{r['beats']:>7}{r['beats_per_s']:>9.3f}"
            f"{r['p50_ms']:>9.1f}{r['p95_ms']:>9.1f}"
        )
    out = Path(a.out) / "hd_rates.csv"
    write_csv(out, rows)
    print(f"\nwrote {out}")


if __name__ == "__main__":
    main()
