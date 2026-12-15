"""H7 client benchmarks (stdlib only, runs on any machine with Python 3.10+).

latency     p50/p95 of POST /v1/heatmap over N requests (keep-alive connection)
contention  decision beats/s on the fast VLM, alone vs with one heatmap
            request per beat running at the same time
props       print the fast server's /health and model (from /props)

A beat = one new frame + 4 yes/no asks, each a chat completion with
max_tokens=1, cache_prompt=true and thinking disabled (asks 2-4 reuse the
cached image prefix).

URLs and key files come from arguments or OPENSPAN03_* environment variables:
OPENSPAN03_PERCEPTION_URL, OPENSPAN03_FAST_URL, OPENSPAN03_INFERENCE_KEY_FILE.
"""

from __future__ import annotations

import argparse
import base64
import http.client
import json
import os
import statistics
import threading
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

ASKS = [
    "Is there a person in the image? Answer yes or no.",
    "Is there a vehicle in the image? Answer yes or no.",
    "Is there an animal in the image? Answer yes or no.",
    "Is the scene indoors? Answer yes or no.",
]
PHRASES = ["person", "car", "dog", "cup"]
NEGATIVES = ["background", "wall", "floor", "ground", "sky", "ceiling",
             "road", "grass", "tree", "building", "table", "water"]


def pct(v: list[float], p: float) -> float:
    s = sorted(v)
    k = (len(s) - 1) * p / 100
    f = int(k)
    c = min(f + 1, len(s) - 1)
    return s[f] + (s[c] - s[f]) * (k - f)


class Client:
    """Minimal keep-alive HTTP client."""

    def __init__(self, url: str, key: str, timeout: float = 120) -> None:
        u = urllib.parse.urlsplit(url)
        self.host, self.port = u.hostname or "localhost", u.port or 80
        self.key = key
        self.timeout = timeout
        self.conn: http.client.HTTPConnection | None = None

    def request(self, method: str, path: str, body: bytes | None = None,
                ctype: str | None = None) -> tuple[int, dict[str, Any]]:
        headers = {"Authorization": f"Bearer {self.key}"}
        if ctype:
            headers["Content-Type"] = ctype
        for attempt in range(2):
            if self.conn is None:
                self.conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
            try:
                self.conn.request(method, path, body=body, headers=headers)
                r = self.conn.getresponse()
                data = r.read()
                return r.status, json.loads(data) if data else {}
            except (http.client.HTTPException, ConnectionError):
                self.conn.close()
                self.conn = None
                if attempt:
                    raise
        raise RuntimeError("unreachable")


def multipart(fields: dict[str, str], image: bytes) -> tuple[bytes, str]:
    b = uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        parts.append(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    parts.append(
        f'--{b}\r\nContent-Disposition: form-data; name="image"; filename="f.jpg"\r\n'
        "Content-Type: image/jpeg\r\n\r\n".encode() + image + b"\r\n"
    )
    parts.append(f"--{b}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={b}"


def heatmap_call(cl: Client, image: bytes, phrases: list[str], negatives: list[str],
                 cache: bool = True) -> dict[str, Any]:
    fields = {"targets": json.dumps(phrases), "negatives": json.dumps(negatives),
              "format": "u8", "cache": "1" if cache else "0"}
    body, ctype = multipart(fields, image)
    st, js = cl.request("POST", "/v1/heatmap", body, ctype)
    if st != 200:
        raise RuntimeError(f"heatmap HTTP {st}: {js}")
    return js


def load_images(d: str, n: int) -> list[bytes]:
    files = sorted(Path(d).expanduser().glob("*.jpg"))[:n]
    if not files:
        raise SystemExit(f"no .jpg in {d}")
    return [f.read_bytes() for f in files]


def key_from(path: str | None) -> str:
    p = path or os.environ.get("OPENSPAN03_INFERENCE_KEY_FILE")
    if not p:
        raise SystemExit("key file: pass --key-file or set OPENSPAN03_INFERENCE_KEY_FILE")
    return Path(p).expanduser().read_text().strip()


def cmd_latency(a: argparse.Namespace) -> None:
    url = a.url or os.environ["OPENSPAN03_PERCEPTION_URL"]
    cl = Client(url, key_from(a.key_file))
    imgs = load_images(a.images, 50)
    phrases = PHRASES[: a.phrases]
    for i in range(a.warmup):
        heatmap_call(cl, imgs[i % len(imgs)], phrases, NEGATIVES)
    wall, server, gpu, recv = [], [], [], []
    for i in range(a.n):
        t = time.perf_counter()
        js = heatmap_call(cl, imgs[i % len(imgs)], phrases, NEGATIVES, cache=not a.no_cache)
        wall.append((time.perf_counter() - t) * 1000)
        server.append(js["timing_ms"]["total"])
        recv.append(js["timing_ms"]["decode"])
        gpu.append(js["timing_ms"]["image"] + js["timing_ms"]["text"])
    st, health = cl.request("GET", "/health")
    out = {
        "url_host": "redacted", "phrases": len(phrases), "negatives": len(NEGATIVES),
        "n": a.n, "text_cache": not a.no_cache, "model": health.get("model"),
        "device": health.get("device"),
        "wall_p50": pct(wall, 50), "wall_p95": pct(wall, 95), "wall_mean": statistics.mean(wall),
        "server_p50": pct(server, 50), "server_p95": pct(server, 95),
        "compute_p50": pct(gpu, 50), "compute_p95": pct(gpu, 95),
        "recv_decode_p50": pct(recv, 50), "image_kb_mean": sum(map(len, imgs)) / len(imgs) / 1024,
        "torch_max_alloc_mb": health.get("torch_max_alloc_mb"),
        "label": a.label,
    }
    print(json.dumps(out))


def fast_props(cl: Client) -> dict[str, Any]:
    st_h, h = cl.request("GET", "/health")
    st_p, p = cl.request("GET", "/props")
    model = p.get("model_path") or p.get("model_alias") or ""
    return {"health": h.get("status", st_h), "model": Path(str(model)).name,
            "build": p.get("build_info", "")}


def chat_body(image: bytes, ask: str) -> bytes:
    url = "data:image/jpeg;base64," + base64.b64encode(image).decode()
    return json.dumps({
        "messages": [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": url}},
            {"type": "text", "text": ask}]}],
        "max_tokens": 1, "temperature": 0, "cache_prompt": True,
        "logprobs": True, "top_logprobs": 5,
        "chat_template_kwargs": {"enable_thinking": False},
    }).encode()


def run_beats(fast: Client, heat: Client | None, imgs: list[bytes], beats: int,
              offset: int) -> dict[str, Any]:
    beat_ms, heat_ms, ask_ms = [], [], []
    t_start = time.perf_counter()
    for b in range(beats):
        img = imgs[(offset + b) % len(imgs)]
        th: threading.Thread | None = None
        hres: list[float] = []
        tb = time.perf_counter()
        if heat is not None:
            hc = heat

            def work(img: bytes = img, hc: Client = hc, out: list[float] = hres) -> None:
                t = time.perf_counter()
                heatmap_call(hc, img, PHRASES[:1], NEGATIVES)
                out.append((time.perf_counter() - t) * 1000)

            th = threading.Thread(target=work)
            th.start()
        for ask in ASKS:
            t = time.perf_counter()
            st, js = fast.request("POST", "/v1/chat/completions", chat_body(img, ask),
                                  "application/json")
            if st != 200:
                raise RuntimeError(f"fast HTTP {st}: {js}")
            ask_ms.append((time.perf_counter() - t) * 1000)
        if th is not None:
            th.join()
            heat_ms.extend(hres)
        beat_ms.append((time.perf_counter() - tb) * 1000)
    total = time.perf_counter() - t_start
    out: dict[str, Any] = {
        "beats": beats, "beats_per_s": beats / total,
        "beat_p50": pct(beat_ms, 50), "beat_p95": pct(beat_ms, 95),
        "ask_p50": pct(ask_ms, 50),
    }
    if heat_ms:
        out["heat_p50"] = pct(heat_ms, 50)
        out["heat_p95"] = pct(heat_ms, 95)
    return out


def cmd_contention(a: argparse.Namespace) -> None:
    fast_url = a.fast_url or os.environ["OPENSPAN03_FAST_URL"]
    heat_url = a.url or os.environ["OPENSPAN03_PERCEPTION_URL"]
    fast = Client(fast_url, key_from(a.fast_key_file))
    heat = Client(heat_url, key_from(a.key_file))
    imgs = load_images(a.images, 60)
    before = fast_props(fast)
    run_beats(fast, heat, imgs, 3, 1000)  # warm both
    rounds = []
    for r in range(a.rounds):
        for mode in ("alone", "with_heatmap"):
            res = run_beats(fast, heat if mode == "with_heatmap" else None, imgs, a.beats, 0)
            res |= {"mode": mode, "round": r}
            rounds.append(res)
            print(json.dumps(res), flush=True)
    after = fast_props(fast)
    alone = statistics.mean(x["beats_per_s"] for x in rounds if x["mode"] == "alone")
    withh = statistics.mean(x["beats_per_s"] for x in rounds if x["mode"] == "with_heatmap")
    print(json.dumps({
        "summary": True, "fast_before": before, "fast_after": after,
        "model_changed": before["model"] != after["model"],
        "alone_beats_per_s": alone, "with_heatmap_beats_per_s": withh,
        "loss_pct": 100 * (alone - withh) / alone, "label": a.label,
    }))


def cmd_props(a: argparse.Namespace) -> None:
    fast = Client(a.fast_url or os.environ["OPENSPAN03_FAST_URL"], key_from(a.fast_key_file))
    print(json.dumps(fast_props(fast)))


def main() -> None:
    ap = argparse.ArgumentParser(description="H7 heatmap client benchmarks")
    sub = ap.add_subparsers(dest="cmd", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--url", help="perception URL (default $OPENSPAN03_PERCEPTION_URL)")
    common.add_argument("--key-file", help="perception key file")
    common.add_argument("--fast-url", help="fast VLM URL (default $OPENSPAN03_FAST_URL)")
    common.add_argument("--fast-key-file", help="fast VLM key file")
    common.add_argument("--images", default="images", help="dir of .jpg frames")
    common.add_argument("--label", default="")
    p = sub.add_parser("latency", parents=[common])
    p.add_argument("--phrases", type=int, default=1, choices=[1, 2, 3, 4])
    p.add_argument("--n", type=int, default=100)
    p.add_argument("--warmup", type=int, default=5)
    p.add_argument("--no-cache", action="store_true", help="re-encode phrases every call")
    p.set_defaults(fn=cmd_latency)
    p = sub.add_parser("contention", parents=[common])
    p.add_argument("--beats", type=int, default=40)
    p.add_argument("--rounds", type=int, default=2)
    p.set_defaults(fn=cmd_contention)
    p = sub.add_parser("props", parents=[common])
    p.set_defaults(fn=cmd_props)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
