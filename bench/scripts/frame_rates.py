"""Beats per second at each picture size and image-token count, with the product's request layout.

One command for an idle-GPU window (nothing else on the GPU; the numbers are
only a measurement if it is quiet). The frames come from one real clip, cut by ffmpeg with the
product's own filter (5 frames a second, long side at most S px, never enlarged, MJPEG quality
5), once per picture size. One stream runs closed-loop on each server in turn (the standard
server: 256 image tokens; the High detail server: 512), N asks per beat on a new frame each
beat (system, image, task: ``h1_readout.split_messages``), for every size:

    sizes (default 448, 896, 1280)  x  servers (standard 256 tokens, High detail 512 tokens)

so the table answers "what does a bigger picture cost in readings per second, at each token
count". It also prints the prompt tokens of a first ask (the image-token count fixes it, so it
should not change with the picture size: a bigger picture is scaled down by the server, see
docs/models.md "Picture size") and the mean bytes per frame (disk and bandwidth). Writes
``<out>/frame_rates.csv``, one row per server and size.

    OPENSPAN03_FAST_URL=http://node:8101 OPENSPAN03_FAST_HD_URL=http://node:8105 \\
    OPENSPAN03_INFERENCE_KEY_FILE=KEYFILE \\
      python3 bench/scripts/frame_rates.py --clip some_clip.mp4 --asks 2 --seconds 30

Without --hd-url only the standard server is measured. Stdlib only (ffmpeg is run as a program).
"""

from __future__ import annotations

import os
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _common import Client, asks, base_parser, pct, read_key, timings, unique, write_csv
from h3_latency import post_ok, run_beat, split_body

QUALITY = 5  # the file source's MJPEG quality (adapters/sources/ffmpeg.py FfmpegOptions.quality)
FPS = 5
_SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}


def jpeg_size(data: bytes) -> tuple[int, int]:
    """(width, height) from the first start-of-frame marker."""
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in _SOF:
            height, width = struct.unpack(">HH", data[i + 5 : i + 9])
            return width, height
        i += 2 + struct.unpack(">H", data[i + 2 : i + 4])[0]
    raise ValueError("no start-of-frame marker: not a JPEG")


def cut_frames(clip: Path, side: int, count: int, directory: Path, ffmpeg: str) -> list[bytes]:
    """`count` frames of the clip as the product's file source would hand them to the model."""
    directory.mkdir(parents=True, exist_ok=True)
    scale = f"scale=w='min({side},iw)':h='min({side},ih)':force_original_aspect_ratio=decrease"
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-threads", "2",
        "-i", str(clip), "-an", "-vf", f"fps={FPS},{scale}", "-frames:v", str(count),
        "-q:v", str(QUALITY), str(directory / "%04d.jpg"),
    ]  # fmt: skip
    subprocess.run(cmd, check=True, timeout=600)  # noqa: S603  # fixed arguments, a clip the caller names
    frames = [f.read_bytes() for f in sorted(directory.glob("*.jpg"))]
    if len(frames) < count:
        raise SystemExit(f"{clip} gave {len(frames)} frames at {side} px; need {count} (use a longer clip)")
    return frames


def first_ask(c: Client, frame: bytes) -> tuple[str, int]:
    """(model name, prompt tokens of the first ask of a beat on an erased slot)."""
    code, models, _ = c.get("/v1/models")
    name = str(models["data"][0]["id"]) if code == 200 and models else "?"
    c.erase_slot(0)
    r = post_ok(c, split_body(unique(frame, "tokens"), asks(1)[0], 0))
    return name, int(timings(r)["prompt_n"])


def beats(c: Client, frames: list[bytes], n_asks: int, seconds: float, tag: str) -> list[float]:
    """Closed-loop beats for `seconds` (one warm-up beat first); the wall time of each in ms."""
    ask_list = asks(n_asks)
    run_beat(c, "split", unique(frames[0], f"{tag}:warm"), ask_list, 0)
    out: list[float] = []
    end = time.perf_counter() + seconds
    k = 0
    while time.perf_counter() < end:
        k += 1
        frame = unique(frames[k % len(frames)], f"{tag}:{k}")
        out.append(float(run_beat(c, "split", frame, ask_list, 0)["wall_ms"]))
    return out


def main() -> None:
    p = base_parser(__doc__ or "")
    p.add_argument("--clip", required=True, help="a real video clip (the frames are cut from it)")
    p.add_argument("--hd-url", default=os.environ.get("OPENSPAN03_FAST_HD_URL", ""), help="the High detail server")
    p.add_argument("--sizes", default="448,896,1280", help="picture sizes (long side, px), comma separated")
    p.add_argument("--asks", type=int, default=2, help="asks per beat (1-8)")
    p.add_argument("--seconds", type=float, default=30.0, help="length of each measured run")
    p.add_argument("--frames", type=int, default=40, help="distinct frames cut per size")
    p.add_argument("--ffmpeg", default="ffmpeg")
    a = p.parse_args()
    if not 1 <= a.asks <= 8:
        raise SystemExit("--asks must be 1..8")
    sizes = [int(s) for s in a.sizes.split(",") if s.strip()]
    key = read_key(a.key_file)
    servers = [("standard (256 tokens)", Client(a.url, key))]
    if a.hd_url:
        servers.append(("high detail (512 tokens)", Client(a.hd_url, key)))
    work = Path(tempfile.mkdtemp(prefix="frame-rates-"))
    rows: list[dict[str, Any]] = []
    try:
        cut = {s: cut_frames(Path(a.clip), s, a.frames, work / str(s), a.ffmpeg) for s in sizes}
        for label, c in servers:
            waited = c.wait_ready()  # a sleeping server answers /health; its first request loads the model
            for side in sizes:
                frames = cut[side]
                width, height = jpeg_size(frames[0])
                model, tokens = first_ask(c, frames[0])
                print(f"{label}: {side} px -> {width}x{height}, first-ask prompt tokens {tokens} ({model}, ready {waited:.1f}s)", flush=True)
                ms = beats(c, frames, a.asks, a.seconds, f"{label}:{side}")
                total_s = sum(ms) / 1000
                rows.append(
                    {
                        "server": label,
                        "picture_size": side,
                        "frame_px": f"{width}x{height}",
                        "mean_frame_bytes": round(statistics.mean(len(f) for f in frames)),
                        "first_ask_prompt_tokens": tokens,
                        "asks": a.asks,
                        "beats": len(ms),
                        "beats_per_s": round(len(ms) / total_s, 3) if total_s else 0.0,
                        "p50_ms": round(pct(ms, 0.5), 1),
                        "p95_ms": round(pct(ms, 0.95), 1),
                    }
                )
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print()
    print(f"{'server':<26}{'size':>6}{'frame':>10}{'bytes':>8}{'tokens':>8}{'beats/s':>9}{'p50 ms':>9}{'p95 ms':>9}")
    for r in rows:
        print(
            f"{r['server']:<26}{r['picture_size']:>6}{r['frame_px']:>10}{r['mean_frame_bytes']:>8}"
            f"{r['first_ask_prompt_tokens']:>8}{r['beats_per_s']:>9.3f}{r['p50_ms']:>9.1f}{r['p95_ms']:>9.1f}"
        )
    out = Path(a.out) / "frame_rates.csv"
    write_csv(out, rows)
    print(f"\nwrote {out}")


if __name__ == "__main__":
    main()
