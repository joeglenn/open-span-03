"""Real-weights check of the perception service (no pytest needed).

Starts ``python -m openspan03_perception`` as a subprocess on the given port, sends
heatmap requests for a few JPEGs, and compares each grid with a float32 CPU reference
computed by the model's original code (Conv2d patch embedding, its own attention).
Also measures request latency, the idle unload and a clean SIGTERM shutdown.

    python tests/real_weights_check.py --model-dir DIR --key-file FILE --port 8113 \\
        --image a.jpg=dog --image b.jpg=car [--latency-requests 100]

Without ``--image`` it uses five synthetic frames. Prints one JSON report.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import signal
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import numpy as np

HERE = Path(__file__).resolve().parent
SRC = HERE.parent / "src"
Reference = Callable[[bytes, str, list[str]], np.ndarray]


def _request(url: str, key: str | None, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET")  # noqa: S310
    req.add_header("Content-Type", "application/json")
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    with urllib.request.urlopen(req, timeout=300) as resp:  # noqa: S310 - local service URL
        body: dict[str, Any] = json.loads(resp.read())
        return body


def synthetic_frames(n: int = 5) -> list[tuple[bytes, str]]:
    from PIL import Image, ImageDraw

    out = []
    for i in range(n):
        img = Image.new("RGB", (640, 480), (40 + 30 * i, 120, 200 - 20 * i))
        draw = ImageDraw.Draw(img)
        draw.ellipse((100 + 60 * i, 120, 300 + 60 * i, 360), fill=(220, 40, 40))
        draw.rectangle((420, 50, 600, 200), fill=(30, 200, 60))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=90)
        out.append((buf.getvalue(), ("red circle", "green square", "ball", "car", "dog")[i % 5]))
    return out


def original_code_reference(model_dir: str) -> Reference:
    """Float32 CPU heatmaps with the model's own Conv2d and attention."""
    import torch

    from openspan03_perception.encoder import TipsEncoder, read_snapshot
    from openspan03_perception.heatmap import (
        HEATMAP_TEMPLATES,
        filter_negatives,
        jpeg_to_pixels,
        normalise_phrase,
        prompts_for,
        target_grid,
    )

    enc = TipsEncoder.load(read_snapshot(model_dir), torch.device("cpu"), torch.float32, fast_paths=False)

    def text(phrase: str) -> torch.Tensor:
        emb = enc.encode_text(prompts_for(normalise_phrase(phrase), HEATMAP_TEMPLATES))
        return torch.nn.functional.normalize(emb.mean(dim=0), dim=-1)

    def ref(jpeg: bytes, target: str, negatives: list[str]) -> np.ndarray:
        patches = enc.encode_images(jpeg_to_pixels(jpeg, enc.image_size)).patches[0]
        negs = filter_negatives(negatives, target)
        nvec = torch.stack([text(n) for n in negs])
        heat = target_grid(
            patches, text(target), nvec, temperature=enc.temperature, grid=enc.grid, dark_threshold=0.0
        )
        return heat.grid

    return ref


def pearson(a: np.ndarray, b: np.ndarray) -> float:
    x = a.astype(np.float64).ravel() - a.mean()
    y = b.astype(np.float64).ravel() - b.mean()
    den = float(np.linalg.norm(x) * np.linalg.norm(y))
    return float(x @ y) / den if den > 0 else float("nan")


def wait_status(base: str, want: str, timeout: float) -> dict[str, Any]:
    end = time.monotonic() + timeout
    last: dict[str, Any] = {}
    while time.monotonic() < end:
        try:
            last = _request(f"{base}/health", None)
            if last.get("status") == want:
                return last
        except (urllib.error.URLError, ConnectionError):
            pass
        time.sleep(0.5)
    raise TimeoutError(f"service did not reach {want!r} in {timeout} s (last: {last})")


def run_check(  # noqa: PLR0915 - one linear script
    *,
    model_dir: str,
    key_file: str,
    port: int,
    frames: Sequence[tuple[bytes, str]],
    reference: Reference | None = None,
    latency_requests: int = 100,
    idle_unload_seconds: float = 20.0,
    python: str = sys.executable,
    log_path: str | None = None,
) -> dict[str, Any]:
    from openspan03_perception.heatmap import DEFAULT_NEGATIVES, decode_grid

    key = Path(key_file).expanduser().read_text().strip()
    base = f"http://127.0.0.1:{port}"
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(SRC), env.get("PYTHONPATH", "")]).rstrip(os.pathsep)
    cmd = [
        python, "-m", "openspan03_perception", "--host", "127.0.0.1", "--port", str(port),
        "--key-file", key_file, "--model-dir", model_dir, "--device", "auto",
        "--idle-unload-seconds", str(idle_unload_seconds),
        "--frame-cache-size", "0",  # every latency request encodes its frame
    ]  # fmt: skip
    log = open(log_path or os.devnull, "wb")  # noqa: SIM115 - closed below
    proc = subprocess.Popen(cmd, env=env, stdout=log, stderr=subprocess.STDOUT)  # noqa: S603
    report: dict[str, Any] = {"command": " ".join(cmd[1:])}
    try:
        t0 = time.monotonic()
        report["health_ready"] = wait_status(base, "ready", 600)
        report["startup_s"] = round(time.monotonic() - t0, 1)
        ref = reference or original_code_reference(model_dir)
        per_image = []
        for jpeg, target in frames:
            payload: dict[str, Any] = {
                "image": base64.b64encode(jpeg).decode(),
                "targets": [{"id": "t", "target": target}],
                "dark_threshold": 0,
            }
            body = _request(f"{base}/v1/heatmap", key, payload)
            res = body["results"][0]
            got = decode_grid(res["grid"], body["grid"]["w"], body["grid"]["h"]).astype(np.float32) / 255
            want = ref(jpeg, target, list(DEFAULT_NEGATIVES))
            per_image.append(
                {
                    "target": target,
                    "r": round(pearson(got, want), 5),
                    "max_service": res["max"],
                    "max_reference": round(float(want.max()), 5),
                    "same_argmax": int(np.argmax(got)) == int(np.argmax(want)),
                }
            )
        report["images"] = per_image
        report["r_min"] = min(p["r"] for p in per_image)
        # latency: frames in turn (frame cache off), one target + default negatives,
        # cached text, a new connection per request (urllib)
        payloads: list[dict[str, Any]] = [
            {"image": base64.b64encode(j).decode(), "targets": [{"id": "t", "target": tg}]}
            for j, tg in frames
        ]
        for p in payloads:
            _request(f"{base}/v1/heatmap", key, p)
        lat, server, body = [], [], {}
        for i in range(latency_requests):
            t = time.perf_counter()
            body = _request(f"{base}/v1/heatmap", key, payloads[i % len(payloads)])
            lat.append((time.perf_counter() - t) * 1000)
            server.append(body["timings_ms"]["total"])
        lat.sort()
        report["latency_ms"] = {
            "n": len(lat),
            "jpeg_bytes_mean": round(statistics.mean(len(j) for j, _ in frames)),
            "p50": round(statistics.median(lat), 1),
            "p95": round(lat[int(0.95 * (len(lat) - 1))], 1),
            "server_total_p50": round(statistics.median(server), 1),
            "last_timings": body["timings_ms"],
        }
        # event-loop responsiveness: /health while 8 heatmap requests run at once
        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(8, thread_name_prefix="check") as pool:
            futs = [
                pool.submit(_request, f"{base}/v1/heatmap", key, payloads[i % len(payloads)])
                for i in range(8)
            ]
            health_ms = []
            while not all(f.done() for f in futs):
                t = time.perf_counter()
                _request(f"{base}/health", None)
                health_ms.append((time.perf_counter() - t) * 1000)
            jobs = [f.result()["batch"]["jobs"] for f in futs]
        report["concurrent"] = {
            "requests": 8,
            "health_probes": len(health_ms),
            "health_max_ms": round(max(health_ms), 1) if health_ms else None,
            "max_batch_jobs": max(jobs),
        }
        payload = payloads[0]
        text = _request(f"{base}/v1/embed/text", key, {"texts": ["a dog", "a car"]})
        image = _request(f"{base}/v1/embed/image", key, {"image": payload["image"]})
        report["embed"] = {"text_dim": text["dim"], "image_dim": image["dim"]}
        # idle unload and reload
        if idle_unload_seconds > 0:
            loaded = _request(f"{base}/health", None)
            idle = wait_status(base, "idle-unloaded", idle_unload_seconds + 30)
            t = time.perf_counter()
            _request(f"{base}/v1/heatmap", key, payload)
            report["idle_unload"] = {
                "gpu_mb_loaded": loaded.get("gpu_memory_allocated_mb"),
                "gpu_mb_unloaded": idle.get("gpu_memory_allocated_mb"),
                "first_request_after_unload_ms": round((time.perf_counter() - t) * 1000, 1),
                "status_after": _request(f"{base}/health", None)["status"],
            }
    finally:
        proc.send_signal(signal.SIGTERM)
        try:
            report["exit_code"] = proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            proc.kill()
            report["exit_code"] = "killed"
        log.close()
    return report


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    ap.add_argument("--model-dir", required=True)
    ap.add_argument("--key-file", required=True)
    ap.add_argument("--port", type=int, default=8113)
    ap.add_argument("--image", action="append", default=[], help="path=target phrase")
    ap.add_argument("--latency-requests", type=int, default=100)
    ap.add_argument("--idle-unload-seconds", type=float, default=20.0)
    ap.add_argument("--log", default=None)
    args = ap.parse_args()
    sys.path.insert(0, str(SRC))
    frames = []
    for item in args.image:
        path, _, target = item.partition("=")
        frames.append((Path(path).read_bytes(), target))
    report = run_check(
        model_dir=args.model_dir,
        key_file=args.key_file,
        port=args.port,
        frames=frames or synthetic_frames(),
        latency_requests=args.latency_requests,
        idle_unload_seconds=args.idle_unload_seconds,
        log_path=args.log,
    )
    print(json.dumps(report, indent=1))


if __name__ == "__main__":
    main()
