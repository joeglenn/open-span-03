"""Shared helpers for the Phase 0 engine benchmarks (stdlib only).

Every script takes the server URL from ``--url`` or ``OPENSPAN03_FAST_URL`` and the
bearer key from ``--key-file`` or ``OPENSPAN03_INFERENCE_KEY_FILE``.
"""

from __future__ import annotations

import argparse
import base64
import csv
import json
import math
import os
import statistics
import time
import urllib.error
import urllib.request
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"

SYSTEM_PROMPT = (
    "You watch one camera frame and answer one decision task about it. "
    "The task is JSON with a state, a question and lettered options. "
    "Reply with the letter of the single best option and nothing else."
)

# Asks used by the benchmarks: (question, [(key, description), ...]).
ASKS: list[tuple[str, list[tuple[str, str]]]] = [
    ("Is there a person in the frame?", [("yes", "at least one person is visible"), ("no", "no person is visible")]),
    ("Is there a vehicle in the frame?", [("yes", "a car, truck, forklift or other vehicle is visible"), ("no", "no vehicle")]),
    ("Is there an animal in the frame?", [("yes", "a dog, cat, deer or other animal is visible"), ("no", "no animal")]),
    (
        "Where was this frame taken?",
        [("outdoor_street", "street, road or parking area"), ("indoor_home", "inside a home"),
         ("indoor_industrial", "warehouse, store or other work site"), ("nature", "field, forest or garden")],
    ),
    ("Is it night time or very dark?", [("yes", "night or very dark"), ("no", "daylight or well lit")]),
    (
        "How many people are visible?",
        [("zero", "no people"), ("one", "exactly one"), ("two_to_five", "two to five"), ("more", "more than five")],
    ),
    ("Is any door or gate open?", [("yes", "an open door or gate is visible"), ("no", "no open door or gate")]),
    ("Is there any text or signage readable?", [("yes", "readable text or signs"), ("no", "no readable text")]),
]


@dataclass(frozen=True, slots=True)
class Ask:
    question: str
    options: list[tuple[str, str]]

    @property
    def labels(self) -> list[str]:
        return [LETTERS[i] for i in range(len(self.options))]

    def task_json(self, state: str = "watching a live camera") -> str:
        opts = [{"label": LETTERS[i], "key": k, "description": d} for i, (k, d) in enumerate(self.options)]
        return json.dumps({"state": state, "question": self.question, "options": opts}, separators=(",", ":"))


def asks(n: int) -> list[Ask]:
    return [Ask(q, o) for q, o in ASKS[:n]]


def many_option_ask(n_options: int) -> Ask:
    opts = [(f"class_{i}", f"object class number {i}") for i in range(n_options)]
    return Ask("Which object class best describes the main subject?", opts)


# ---------------------------------------------------------------- arguments


def base_parser(description: str) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=description)
    p.add_argument("--url", default=os.environ.get("OPENSPAN03_FAST_URL", "http://127.0.0.1:8101"))
    p.add_argument("--key-file", default=os.environ.get("OPENSPAN03_INFERENCE_KEY_FILE", ""))
    p.add_argument("--images", default="frames", help="directory of test JPEG frames")
    p.add_argument("--out", default="out", help="output directory")
    p.add_argument("--label", default="", help="free text tag written to CSV rows (e.g. model name)")
    return p


def read_key(path: str) -> str:
    return Path(path).read_text().strip() if path else ""


# ---------------------------------------------------------------- HTTP


class Client:
    def __init__(self, url: str, key: str, timeout: float = 120.0) -> None:
        self.url = url.rstrip("/")
        self.key = key
        self.timeout = timeout

    def _req(self, method: str, path: str, body: Any | None) -> tuple[int, Any, float]:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.url + path, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        if self.key:
            req.add_header("Authorization", f"Bearer {self.key}")
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                raw = r.read()
                code = r.status
        except urllib.error.HTTPError as e:
            raw = e.read()
            code = e.code
        dt = time.perf_counter() - t0
        try:
            parsed: Any = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            parsed = raw.decode(errors="replace")
        return code, parsed, dt

    def post(self, path: str, body: Any) -> tuple[int, Any, float]:
        return self._req("POST", path, body)

    def get(self, path: str) -> tuple[int, Any, float]:
        return self._req("GET", path, None)

    def props(self) -> dict[str, Any]:
        code, body, _ = self.get("/props")
        if code != 200 or not isinstance(body, dict):
            raise RuntimeError(f"/props failed: {code} {body}")
        return body

    def erase_slot(self, slot: int = 0) -> None:
        self.post(f"/slots/{slot}?action=erase", {})

    def tokenize(self, text: str) -> list[int]:
        code, body, _ = self.post("/tokenize", {"content": text, "add_special": False, "parse_special": True})
        if code != 200:
            raise RuntimeError(f"/tokenize failed: {code} {body}")
        return list(body["tokens"])

    def wait_ready(self, timeout: float = 300.0) -> float:
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < timeout:
            try:
                code, _, _ = self.get("/health")
                if code == 200:
                    return time.perf_counter() - t0
            except (urllib.error.URLError, ConnectionError, TimeoutError, OSError):
                pass
            time.sleep(0.05)
        raise TimeoutError("server not ready")


# ---------------------------------------------------------------- images


def load_frames(directory: str) -> list[tuple[str, bytes]]:
    files = sorted(Path(directory).glob("*.jpg"))
    if not files:
        raise SystemExit(f"no *.jpg in {directory}")
    return [(f.stem, f.read_bytes()) for f in files]


def data_url(jpeg: bytes) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")


_RUN_NONCE = os.urandom(6).hex()


def unique(jpeg: bytes, tag: object) -> bytes:
    """Same pixels, new bytes: bytes after the JPEG end marker are ignored by the decoder but
    change the server's image hash, so every beat is a new frame to the prompt cache (the server
    also keeps old prompts in a RAM cache, which would otherwise make reused test frames free)."""
    return jpeg + f"\x00openspan03-bench:{_RUN_NONCE}:{tag}".encode()


# ---------------------------------------------------------------- requests

NO_THINK: dict[str, Any] = {"chat_template_kwargs": {"enable_thinking": False}}


def chat_messages(
    frames: Sequence[bytes], task_json: str, system: str = SYSTEM_PROMPT, text_first: bool = False
) -> list[dict[str, Any]]:
    content: list[dict[str, Any]] = [{"type": "image_url", "image_url": {"url": data_url(f)}} for f in frames]
    text = {"type": "text", "text": task_json}
    content = [text, *content] if text_first else [*content, text]
    return [{"role": "system", "content": system}, {"role": "user", "content": content}]


def decision_body(
    frames: Sequence[bytes],
    ask: Ask,
    *,
    top_logprobs: int = 20,
    slot: int | None = 0,
    extra: Mapping[str, Any] | None = None,
    text_first: bool = False,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "messages": chat_messages(frames, ask.task_json(), text_first=text_first),
        "max_tokens": 1,
        "temperature": 0,
        "logprobs": True,
        "top_logprobs": top_logprobs,
        "cache_prompt": True,
    }
    if slot is not None:
        body["id_slot"] = slot
    body.update(NO_THINK)
    body.update(extra or {})
    return body


def first_token_logprobs(resp: Mapping[str, Any]) -> dict[str, float]:
    """OpenAI shape: choices[0].logprobs.content[0].top_logprobs -> {token: logprob}."""
    first = resp["choices"][0]["logprobs"]["content"][0]
    out: dict[str, float] = {}
    for item in first["top_logprobs"]:
        tok = item["token"]
        out[tok] = max(out.get(tok, -1e9), float(item["logprob"]))
    return out


def completion_first_probs(resp: Mapping[str, Any]) -> dict[str, float]:
    """llama.cpp /completion shape -> {token: logprob} (handles top_probs and top_logprobs)."""
    first = resp["completion_probabilities"][0]
    out: dict[str, float] = {}
    if "top_probs" in first:
        for item in first["top_probs"]:
            p = float(item["prob"])
            out[item["token"]] = math.log(p) if p > 0 else -1e9
    else:
        for item in first["top_logprobs"]:
            out[item["token"]] = float(item["logprob"])
    return out


def chat_first_probs(resp: Mapping[str, Any]) -> dict[str, float]:
    """Chat route, either logprob or post-sampling prob form -> {token: logprob}."""
    first = resp["choices"][0]["logprobs"]["content"][0]
    out: dict[str, float] = {}
    if "top_probs" in first:
        for item in first["top_probs"]:
            p = float(item["prob"])
            out[item["token"]] = math.log(p) if p > 0 else -1e9
    else:
        for item in first["top_logprobs"]:
            out[item["token"]] = max(out.get(item["token"], -1e9), float(item["logprob"]))
    return out


def readout(token_logprobs: Mapping[str, float], labels: Sequence[str]) -> tuple[dict[str, float], float]:
    """Softmax over the listed labels only (same rule as the domain readout). Returns (probs, covered_mass)."""
    raw = {lab: 0.0 for lab in labels}
    for tok, lp in token_logprobs.items():
        k = tok.strip()
        if k in raw:
            raw[k] += math.exp(lp)
    covered = min(1.0, sum(raw.values()))
    scaled = {lab: (math.log(p) if p > 0 else -30.0) for lab, p in raw.items()}
    peak = max(scaled.values())
    exps = {lab: math.exp(v - peak) for lab, v in scaled.items()}
    tot = sum(exps.values())
    return {lab: v / tot for lab, v in exps.items()}, covered


def timings(resp: Mapping[str, Any]) -> dict[str, float]:
    t = resp.get("timings") or {}
    return {
        "prompt_n": float(t.get("prompt_n", -1)),
        "prompt_ms": float(t.get("prompt_ms", -1)),
        "predicted_ms": float(t.get("predicted_ms", -1)),
        "cache_n": float(t.get("cache_n", -1)),
    }


# ---------------------------------------------------------------- stats and output


def pct(values: Sequence[float], q: float) -> float:
    if not values:
        return float("nan")
    s = sorted(values)
    k = (len(s) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] if lo == hi else s[lo] + (s[hi] - s[lo]) * (k - lo)


def summary(values: Sequence[float]) -> dict[str, float]:
    return {
        "n": float(len(values)),
        "p50": pct(values, 0.5),
        "p95": pct(values, 0.95),
        "mean": statistics.fmean(values) if values else float("nan"),
    }


def write_csv(path: str | Path, rows: Iterable[Mapping[str, Any]], append: bool = False) -> None:
    rows = list(rows)
    if not rows:
        return
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not (append and path.exists())
    with path.open("a" if append else "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()), restval="", extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerows(rows)


def dump_json(path: str | Path, obj: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=1, sort_keys=True) + "\n")


# ---------------------------------------------------------------- local memory probes (Linux)


def gpu_gtt_used() -> int:
    total = 0
    for p in Path("/sys/class/drm").glob("card*/device/mem_info_gtt_used"):
        try:
            total += int(p.read_text().strip())
        except (OSError, ValueError):
            pass
    return total


def gpu_vram_used() -> int:
    total = 0
    for p in Path("/sys/class/drm").glob("card*/device/mem_info_vram_used"):
        try:
            total += int(p.read_text().strip())
        except (OSError, ValueError):
            pass
    return total


def gpu_busy_idle(seconds: float = 1.0) -> float:
    """Mean GPU busy % while this client sends nothing: > a few % means someone else uses the GPU."""
    paths = list(Path("/sys/class/drm").glob("card*/device/gpu_busy_percent"))
    if not paths:
        return float("nan")
    vals: list[float] = []
    t_end = time.perf_counter() + seconds
    while time.perf_counter() < t_end:
        for p in paths:
            try:
                vals.append(float(p.read_text().strip()))
            except (OSError, ValueError):
                pass
        time.sleep(0.02)
    return statistics.fmean(vals) if vals else float("nan")


def pid_rss(pid: int) -> int:
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    except OSError:
        pass
    return 0


def pid_on_port(port: int) -> int:
    """PID of the llama-server listening on a port (best effort, own processes only)."""
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            cmd = (proc / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if cmd and cmd[0].endswith(b"llama-server") and str(port).encode() in cmd:
            return int(proc.name)
    return 0


def strip_images(obj: Any, replacement: str) -> Any:
    """Replace every base64 image payload in a request/response with a small fixture payload."""
    if isinstance(obj, dict):
        return {k: strip_images(v, replacement) for k, v in obj.items()}
    if isinstance(obj, list):
        return [strip_images(v, replacement) for v in obj]
    if isinstance(obj, str) and obj.startswith("data:image/") and len(obj) > len(replacement):
        return replacement
    return obj
