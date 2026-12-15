#!/usr/bin/env python3
"""H9 bench: the deep VLM for ask compiling, scene notes, evidence-bound Q&A,
event confirmation, plus server lifecycle (cold start, memory, sleep/wake).

Stdlib only. Settings come from env or flags:
  OPENSPAN03_DEEP_URL            deep llama-server base URL
  OPENSPAN03_INFERENCE_KEY_FILE  bearer key file
  OPENSPAN03_GPU_LOCK            optional lock file; each timed request holds it (flock)

Subcommands (results are JSONL files under --out):
  fetch      download the COCO sample frames listed in prompts/scenes.json and qa_cases.json
  compile    question -> AskSpec JSON (prompts/compile_system.txt, askspec.schema.json)
  notes      frame(s) + ask states -> scene note JSON
  qa         notes (+ keyframes) -> streamed answer with citations or "No evidence"
  confirm    yes/no check read from one token's logprobs
  lifecycle  stop/start a server, cold start, RSS + GPU memory, sleep release, wake latency
  report     print markdown tables for every JSONL file in --out
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import fcntl
import glob
import json
import math
import os
import re
import shutil
import subprocess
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
NO_THINK = {"enable_thinking": False}
THINK = {"enable_thinking": True}

# ----------------------------------------------------------------- helpers


def key_header(key_file: str | None) -> dict[str, str]:
    path = key_file or os.environ.get("OPENSPAN03_INFERENCE_KEY_FILE")
    if not path:
        return {}
    return {"Authorization": "Bearer " + Path(path).expanduser().read_text().strip()}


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


def post(url: str, body: dict[str, Any], headers: dict[str, str], timeout: float = 600) -> tuple[dict[str, Any], float]:
    data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", **headers})
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        out = json.loads(resp.read())
    return out, time.perf_counter() - t0


def post_stream(url: str, body: dict[str, Any], headers: dict[str, str], timeout: float = 600) -> dict[str, Any]:
    """Stream a chat completion; return text, reasoning, first-token times and the final timings."""
    body = {**body, "stream": True, "stream_options": {"include_usage": True}}
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json", **headers})
    t0 = time.perf_counter()
    first_any: float | None = None
    first_content: float | None = None
    text: list[str] = []
    reasoning: list[str] = []
    timings: dict[str, Any] = {}
    usage: dict[str, Any] = {}
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        for raw in resp:
            line = raw.decode().strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                break
            ev = json.loads(payload)
            timings = ev.get("timings", timings)
            usage = ev.get("usage") or usage
            for ch in ev.get("choices", []):
                delta = ch.get("delta", {})
                if delta.get("reasoning_content"):
                    first_any = first_any or time.perf_counter() - t0
                    reasoning.append(delta["reasoning_content"])
                if delta.get("content"):
                    now = time.perf_counter() - t0
                    first_any = first_any or now
                    first_content = first_content or now
                    text.append(delta["content"])
    return {
        "text": "".join(text),
        "reasoning": "".join(reasoning),
        "ttft_s": first_any,
        "ttfc_s": first_content,
        "total_s": time.perf_counter() - t0,
        "timings": timings,
        "usage": usage,
    }


def image_part(path: Path) -> dict[str, Any]:
    b64 = base64.b64encode(path.read_bytes()).decode()
    return {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64}}


def pct(values: list[float], p: float) -> float:
    if not values:
        return float("nan")
    s = sorted(values)
    k = (len(s) - 1) * p / 100
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def append_jsonl(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as fh:
        fh.write(json.dumps(row) + "\n")


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]


def strip_fence(text: str) -> str:
    t = text.strip()
    m = re.match(r"^```(?:json)?\s*(.*?)\s*```$", t, re.DOTALL)
    return m.group(1) if m else t


def validate(schema: dict[str, Any], obj: Any, path: str = "$") -> list[str]:
    """Small JSON-schema subset validator: type, enum, required, properties,
    additionalProperties=false, items, min/maxItems, min/maxLength, pattern, minimum/maximum."""
    errs: list[str] = []
    t = schema.get("type")
    types = {"object": dict, "array": list, "string": str, "boolean": bool}
    if t == "integer":
        ok = isinstance(obj, int) and not isinstance(obj, bool)
    elif t == "number":
        ok = isinstance(obj, (int, float)) and not isinstance(obj, bool)
    elif t in types:
        ok = isinstance(obj, types[t])
    else:
        ok = True
    if not ok:
        return [f"{path}: expected {t}"]
    if "enum" in schema and obj not in schema["enum"]:
        errs.append(f"{path}: {obj!r} not in enum")
    if isinstance(obj, (int, float)) and not isinstance(obj, bool):
        if "minimum" in schema and obj < schema["minimum"]:
            errs.append(f"{path}: {obj} < {schema['minimum']}")
        if "maximum" in schema and obj > schema["maximum"]:
            errs.append(f"{path}: {obj} > {schema['maximum']}")
    if isinstance(obj, str):
        if len(obj) < schema.get("minLength", 0) or len(obj) > schema.get("maxLength", 10**9):
            errs.append(f"{path}: length {len(obj)}")
        if "pattern" in schema and not re.search(schema["pattern"], obj):
            errs.append(f"{path}: {obj!r} !~ {schema['pattern']}")
    if isinstance(obj, list):
        if len(obj) < schema.get("minItems", 0) or len(obj) > schema.get("maxItems", 10**9):
            errs.append(f"{path}: {len(obj)} items")
        for i, it in enumerate(obj):
            errs += validate(schema.get("items", {}), it, f"{path}[{i}]")
    if isinstance(obj, dict):
        props = schema.get("properties", {})
        for r in schema.get("required", []):
            if r not in obj:
                errs.append(f"{path}.{r}: missing")
        for k, v in obj.items():
            if k in props:
                errs += validate(props[k], v, f"{path}.{k}")
            elif schema.get("additionalProperties") is False:
                errs.append(f"{path}.{k}: not allowed")
    return errs


def load_json(name: str) -> Any:
    return json.loads((PROMPTS / name).read_text())


def chat_url(base: str) -> str:
    return base.rstrip("/") + "/v1/chat/completions"


# ----------------------------------------------------------------- fetch


def cmd_fetch(a: argparse.Namespace) -> None:
    img_dir = Path(a.images)
    img_dir.mkdir(parents=True, exist_ok=True)
    ids = {s["coco_id"] for s in load_json("scenes.json")["scenes"]}
    for st in load_json("qa_cases.json")["sets"]:
        ids |= {n["kf"] for n in st["notes"] if "kf" in n}
    for cid in sorted(ids):
        dst = img_dir / f"{cid}.jpg"
        if not dst.exists():
            urllib.request.urlretrieve(COCO_URL.format(cid), dst)
        prev = img_dir / f"{cid}_prev.jpg"
        if not prev.exists() and shutil.which("ffmpeg"):
            # Synthetic "previous keyframe": centre 85 % crop scaled back to full size (a small zoom).
            subprocess.run(
                [
                    "ffmpeg",
                    "-loglevel",
                    "error",
                    "-y",
                    "-i",
                    str(dst),
                    "-vf",
                    "crop=trunc(iw*0.85/2)*2:trunc(ih*0.85/2)*2,scale=iw/0.85:-2",
                    str(prev),
                ],
                check=True,
            )
    print(f"{len(ids)} images in {img_dir}")


# ----------------------------------------------------------------- compile


def compile_questions() -> list[dict[str, Any]]:
    out = []
    for s in load_json("scenes.json")["scenes"]:
        for q in s["questions"]:
            out.append({**q, "coco_id": s["coco_id"]})
    return out


def judge_spec(spec: dict[str, Any], gold: dict[str, Any]) -> list[str]:
    """Automatic sense checks; the report also lists every output for a human pass."""
    bad: list[str] = []
    if spec.get("kind") != gold["kind"]:
        bad.append(f"kind {spec.get('kind')} (want {gold['kind']})")
    if spec.get("context") != gold["context"]:
        bad.append(f"context {spec.get('context')} (want {gold['context']})")
    latch = (spec.get("aggregate") or {}).get("latch")
    if latch != gold["latch"]:
        bad.append(f"latch {latch} (want {gold['latch']})")
    opts = spec.get("options") or []
    keys = [o.get("key") for o in opts if isinstance(o, dict)]
    labels = [o.get("label") for o in opts if isinstance(o, dict)]
    if labels != [chr(65 + i) for i in range(len(labels))]:
        bad.append("labels not A,B,C...")
    if len(set(keys)) != len(keys):
        bad.append("duplicate keys")
    if spec.get("kind") == "bool" and keys[:2] != ["yes", "no"]:
        bad.append(f"bool keys {keys}")
    if "abstain" not in keys:
        bad.append("no abstain option")
    agg = spec.get("aggregate") or {}
    if isinstance(agg.get("enter_p"), (int, float)) and isinstance(agg.get("exit_p"), (int, float)) and agg["exit_p"] >= agg["enter_p"]:
        bad.append("exit_p >= enter_p")
    alert_on = (spec.get("alert") or {}).get("on")
    if alert_on and alert_on not in keys:
        bad.append(f"alert.on {alert_on!r} not an option key")
    return bad


def cmd_compile(a: argparse.Namespace) -> None:
    schema = load_json("askspec.schema.json")
    system = (PROMPTS / "compile_system.txt").read_text()
    hdr = key_header(a.key_file)
    out = Path(a.out) / f"compile_{a.mode}_think{a.think}_frame{a.frame}.jsonl"
    done = {r["q"] for r in read_jsonl(out)} if out.exists() else set()
    qs = compile_questions()[: a.limit or None]
    for g in qs:
        if g["q"] in done:
            continue
        user: list[dict[str, Any]] = [{"type": "text", "text": f"Question: {g['q']}"}]
        if a.frame:
            user = [{"type": "text", "text": "Sample frame from the stream:"}, image_part(Path(a.images) / f"{g['coco_id']}.jpg"), *user]
        body: dict[str, Any] = {
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "max_tokens": 6000 if a.think else 1500,
            "temperature": 0.2,
            "chat_template_kwargs": THINK if a.think else NO_THINK,
            "cache_prompt": True,
        }
        if a.mode == "schema":
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "askspec", "schema": schema}}
        row: dict[str, Any] = {"q": g["q"], "mode": a.mode, "think": a.think, "frame": a.frame}
        try:
            with LOCK():
                resp, dt = post(chat_url(a.url), body, hdr)
        except urllib.error.HTTPError as e:
            row.update(error=f"HTTP {e.code}: {e.read()[:300]!r}")
            append_jsonl(out, row)
            print(g["q"], row["error"])
            continue
        msg = resp["choices"][0]["message"]
        content = msg.get("content") or ""
        row.update(
            latency_s=dt,
            content=content,
            reasoning_chars=len(msg.get("reasoning_content") or ""),
            finish=resp["choices"][0].get("finish_reason"),
            prompt_n=resp.get("timings", {}).get("prompt_n"),
            cache_n=resp.get("timings", {}).get("cache_n"),
            predicted_n=resp.get("timings", {}).get("predicted_n"),
        )
        try:
            spec = json.loads(strip_fence(content))
            row["json_ok"] = True
            row["fenced"] = strip_fence(content) != content.strip()
            row["schema_errors"] = validate(schema, spec)
            row["judge"] = judge_spec(spec, g) if isinstance(spec, dict) else ["not an object"]
            row["spec"] = spec
        except json.JSONDecodeError:
            row["json_ok"] = False
        append_jsonl(out, row)
        print(f"{dt:6.1f}s json={row.get('json_ok')} schema_err={len(row.get('schema_errors', []))} judge={row.get('judge')} {g['q']}")


# ----------------------------------------------------------------- notes

STATE_TEXT = {"bool": "yes (p=0.82)", "count": "3 (p=0.64)", "choice": "abstain (p=0.41)"}


def cmd_notes(a: argparse.Namespace) -> None:
    schema = load_json("note.schema.json")
    system = (PROMPTS / "note_system.txt").read_text()
    hdr = key_header(a.key_file)
    out = Path(a.out) / f"notes_frames{a.frames}_{a.mode}.jsonl"
    for s in load_json("scenes.json")["scenes"]:
        states = "\n".join(f"- {q['q']} -> {STATE_TEXT[q['kind']]}" for q in s["questions"])
        img = Path(a.images) / f"{s['coco_id']}.jpg"
        parts: list[dict[str, Any]] = []
        if a.frames == 2:
            parts += [
                {"type": "text", "text": "Previous keyframe (10 s earlier):"},
                image_part(Path(a.images) / f"{s['coco_id']}_prev.jpg"),
            ]
        parts += [
            {"type": "text", "text": "Current frame:"},
            image_part(img),
            {"type": "text", "text": f"Stream: camera. Current question states:\n{states}\nWrite the scene note."},
        ]
        body: dict[str, Any] = {
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": parts}],
            "max_tokens": 800,
            "temperature": 0.2,
            "chat_template_kwargs": NO_THINK,
        }
        if a.mode == "schema":
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "note", "schema": schema}}
        with LOCK():
            resp, dt = post(chat_url(a.url), body, hdr)
        content = resp["choices"][0]["message"].get("content") or ""
        tm = resp.get("timings", {})
        row: dict[str, Any] = {
            "coco_id": s["coco_id"],
            "frames": a.frames,
            "mode": a.mode,
            "latency_s": dt,
            "content": content,
            "prompt_n": tm.get("prompt_n"),
            "predicted_n": tm.get("predicted_n"),
            "prompt_ms": tm.get("prompt_ms"),
            "predicted_ms": tm.get("predicted_ms"),
            "finish": resp["choices"][0].get("finish_reason"),
        }
        try:
            note = json.loads(strip_fence(content))
            row.update(
                json_ok=True,
                schema_errors=validate(schema, note),
                note=note,
                words=len(str(note.get("note", "")).split()) if isinstance(note, dict) else None,
            )
        except json.JSONDecodeError:
            row["json_ok"] = False
        append_jsonl(out, row)
        print(f"{dt:5.1f}s p={row['prompt_n']} c={row['predicted_n']} json={row['json_ok']} {content[:160]}")


# ----------------------------------------------------------------- qa


def cmd_qa(a: argparse.Namespace) -> None:
    system = (PROMPTS / "qa_system.txt").read_text()
    hdr = key_header(a.key_file)
    cond = f"qa_{a.evidence}_think{a.think}"
    out = Path(a.out) / f"{cond}.jsonl"
    for st in load_json("qa_cases.json")["sets"]:
        has_kf = any("kf" in n for n in st["notes"])
        if a.evidence == "keyframes" and not has_kf:
            continue
        lines = [
            f"[{n['id']} {n['t']}] {n['text']}" + (" (keyframe attached)" if a.evidence == "keyframes" and "kf" in n else "")
            for n in st["notes"]
        ]
        ids = {n["id"] for n in st["notes"]}
        for q in st["questions"]:
            parts: list[dict[str, Any]] = [{"type": "text", "text": f"Stream: {st['stream']}\nNotes:\n" + "\n".join(lines)}]
            if a.evidence == "keyframes":
                for n in st["notes"]:
                    if "kf" in n:
                        parts += [{"type": "text", "text": f"Keyframe for {n['id']}:"}, image_part(Path(a.images) / f"{n['kf']}.jpg")]
            parts.append({"type": "text", "text": f"Question: {q['q']}"})
            body = {
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": parts}],
                "max_tokens": 4000 if a.think else 300,
                "temperature": 0.2,
                "chat_template_kwargs": THINK if a.think else NO_THINK,
            }
            with LOCK():
                r = post_stream(chat_url(a.url), body, hdr)
            text = r["text"].strip()
            refused = text.lower().startswith("no evidence")
            cited = set(re.findall(r"\bn\d{3}\b", text))
            gold = set(q["gold"])
            if gold:
                correct = (not refused) and bool(cited & gold) and cited <= ids
            else:
                correct = refused
            row = {
                "stream": st["stream"],
                "q": q["q"],
                "gold": sorted(gold),
                "answerable": bool(gold),
                "evidence": a.evidence,
                "think": a.think,
                "text": text,
                "refused": refused,
                "cited": sorted(cited),
                "correct": correct,
                "ttft_s": r["ttft_s"],
                "ttfc_s": r["ttfc_s"],
                "total_s": r["total_s"],
                "prompt_n": r["timings"].get("prompt_n"),
                "predicted_n": r["timings"].get("predicted_n"),
                "reasoning_chars": len(r["reasoning"]),
            }
            append_jsonl(out, row)
            print(f"{r['ttfc_s'] or 0:5.2f}/{r['total_s']:5.2f}s ok={correct} {q['q']} -> {text[:140]}")


# ----------------------------------------------------------------- confirm


def cmd_confirm(a: argparse.Namespace) -> None:
    """Event confirmation as one readout token: image first (cacheable prefix), question last."""
    hdr = key_header(a.key_file)
    checks = load_json("confirm_checks.json")["checks"]
    out = Path(a.out) / f"confirm_{a.label}.jsonl"
    for c in checks:
        for i, (target, truth) in enumerate(c["asks"]):
            parts = [
                image_part(Path(a.images) / f"{c['coco_id']}.jpg"),
                {"type": "text", "text": f"Question: Is there {target} in this frame?\nA. yes\nB. no\nAnswer with the letter only."},
            ]
            body = {
                "messages": [{"role": "user", "content": parts}],
                "max_tokens": 1,
                "temperature": 0,
                "logprobs": True,
                "top_logprobs": 10,
                "cache_prompt": True,
                "chat_template_kwargs": NO_THINK,
            }
            with LOCK():
                resp, dt = post(chat_url(a.url), body, hdr)
            top = resp["choices"][0]["logprobs"]["content"][0]["top_logprobs"]
            probs: dict[str, float] = {}
            for t in top:  # "A" and " A" are different tokens: add them up
                probs[t["token"].strip()] = probs.get(t["token"].strip(), 0.0) + math.exp(t["logprob"])
            pa, pb = probs.get("A", 0.0), probs.get("B", 0.0)
            p_yes = pa / (pa + pb) if pa + pb > 0 else float("nan")
            tm = resp.get("timings", {})
            row = {
                "coco_id": c["coco_id"],
                "target": target,
                "truth": truth,
                "nth_on_image": i + 1,
                "latency_s": dt,
                "p_yes": p_yes,
                "mass_ab": pa + pb,
                "correct": (p_yes >= 0.5) == truth,
                "prompt_n": tm.get("prompt_n"),
                "cache_n": tm.get("cache_n"),
                "prompt_ms": tm.get("prompt_ms"),
            }
            append_jsonl(out, row)
            print(f"{dt * 1000:7.0f} ms n={i + 1} prompt_n={row['prompt_n']} p_yes={p_yes:.3f} truth={truth} {target}")


# ----------------------------------------------------------------- lifecycle


def gpu_mem(pattern: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for f in sorted(glob.glob(pattern)):
        try:
            out[f] = int(Path(f).read_text().strip())
        except (OSError, ValueError):
            pass
    return out


def server_pid(port: int) -> int | None:
    for d in glob.glob("/proc/[0-9]*/cmdline"):
        try:
            args = Path(d).read_bytes().split(b"\0")
        except OSError:
            continue
        if args and args[0].endswith(b"llama-server") and b"--port" in args:
            i = args.index(b"--port")
            if i + 1 < len(args) and args[i + 1] == str(port).encode():
                return int(d.split("/")[2])
    return None


def rss_mib(pid: int | None) -> float | None:
    if pid is None:
        return None
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1]) / 1024
    return None


def proc_gpu_mib(pid: int | None) -> float | None:
    """GPU memory charged to one process (amdgpu fdinfo drm-memory-gtt + drm-memory-vram), deduped by client id."""
    if pid is None:
        return None
    seen: dict[str, int] = {}
    for fd in glob.glob(f"/proc/{pid}/fdinfo/*"):
        try:
            txt = Path(fd).read_text()
        except OSError:
            continue
        cid = re.search(r"drm-client-id:\s*(\d+)", txt)
        if not cid:
            continue
        kib = sum(int(m) for m in re.findall(r"drm-memory-(?:gtt|vram):\s*(\d+) KiB", txt))
        seen[cid.group(1)] = kib
    return sum(seen.values()) / 1024 if seen else None


def http_status(url: str, headers: dict[str, str]) -> int:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=2) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
        return 0


def is_sleeping(base: str, headers: dict[str, str]) -> bool | None:
    try:
        with urllib.request.urlopen(urllib.request.Request(base + "/props", headers=headers), timeout=5) as r:
            return bool(json.loads(r.read()).get("is_sleeping"))
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None


def probe_request(base: str, kind: str, headers: dict[str, str]) -> float:
    if kind == "embed":
        _, dt = post(base + "/v1/embeddings", {"input": ["A person walks past the door."]}, headers)
    else:
        _, dt = post(
            chat_url(base),
            {"messages": [{"role": "user", "content": "Say OK."}], "max_tokens": 2, "chat_template_kwargs": NO_THINK},
            headers,
        )
    return dt


def cmd_lifecycle(a: argparse.Namespace) -> None:
    hdr = key_header(a.key_file)
    base = a.url.rstrip("/")
    port = int(base.rsplit(":", 1)[1])
    gtt = a.gpu_mem_glob
    row: dict[str, Any] = {"kind": a.kind, "label": a.label}
    subprocess.run(a.stop_cmd, shell=True, check=False)
    time.sleep(3)
    m0 = gpu_mem(gtt)
    row["gpu_before_mib"] = sum(m0.values()) / 2**20
    t0 = time.perf_counter()
    proc = subprocess.Popen(a.start_cmd, shell=True)
    while http_status(base + "/health", {}) != 200:
        if time.perf_counter() - t0 > 300:
            sys.exit("not ready after 300 s")
        time.sleep(0.05)
    row["cold_start_s"] = time.perf_counter() - t0
    proc.wait()
    time.sleep(1)
    pid = server_pid(port)
    row["rss_loaded_mib"] = rss_mib(pid)
    row["gpu_loaded_delta_mib"] = (sum(gpu_mem(gtt).values()) - sum(m0.values())) / 2**20
    row["first_request_s"] = probe_request(base, a.kind, hdr)
    row["second_request_s"] = probe_request(base, a.kind, hdr)
    row["rss_after_request_mib"] = rss_mib(pid)
    row["gpu_after_request_delta_mib"] = (sum(gpu_mem(gtt).values()) - sum(m0.values())) / 2**20
    row["proc_gpu_loaded_mib"] = proc_gpu_mib(pid)
    for cyc in range(1, a.cycles + 1 if a.sleep_s else 1):
        t_idle = time.perf_counter()
        while not is_sleeping(base, hdr):
            if time.perf_counter() - t_idle > a.sleep_s + 120:
                row["sleep_error"] = "never reported is_sleeping"
                break
            time.sleep(0.25)
        else:
            row[f"c{cyc}_sleep_after_idle_s"] = time.perf_counter() - t_idle
            time.sleep(2)
            row[f"c{cyc}_rss_sleeping_mib"] = rss_mib(pid)
            row[f"c{cyc}_proc_gpu_sleeping_mib"] = proc_gpu_mib(pid)
            row[f"c{cyc}_gpu_sleeping_delta_mib"] = (sum(gpu_mem(gtt).values()) - sum(m0.values())) / 2**20
            row[f"c{cyc}_wake_request_s"] = probe_request(base, a.kind, hdr)
            row[f"c{cyc}_after_wake_request_s"] = probe_request(base, a.kind, hdr)
            row[f"c{cyc}_rss_woken_mib"] = rss_mib(pid)
            row[f"c{cyc}_proc_gpu_woken_mib"] = proc_gpu_mib(pid)
            row[f"c{cyc}_gpu_woken_delta_mib"] = (sum(gpu_mem(gtt).values()) - sum(m0.values())) / 2**20
            continue
        break
    append_jsonl(Path(a.out) / "lifecycle.jsonl", row)
    print(json.dumps(row, indent=1))


# ----------------------------------------------------------------- report


def f(x: Any, nd: int = 2) -> str:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "-"
    return f"{x:.{nd}f}" if isinstance(x, float) else str(x)


def cmd_report(a: argparse.Namespace) -> None:
    d = Path(a.out)
    print("### Ask compiling\n")
    print("| condition | n | JSON valid | schema valid | auto-judge clean | p50 s | p95 s | mean out tokens | errors |")
    print("|---|---|---|---|---|---|---|---|---|")
    for p in sorted(d.glob("compile_*.jsonl")):
        rows = read_jsonl(p)
        ok = [r for r in rows if "error" not in r]
        lat = [r["latency_s"] for r in ok]
        js = sum(bool(r.get("json_ok")) for r in ok)
        sv = sum(r.get("json_ok") and not r.get("schema_errors") for r in ok)
        clean = sum(r.get("json_ok") and not r.get("judge") for r in ok)
        toks = [r["predicted_n"] for r in ok if r.get("predicted_n")]
        print(
            f"| {p.stem[8:]} | {len(rows)} | {js}/{len(ok)} | {sv}/{len(ok)} | {clean}/{len(ok)} | {f(pct(lat, 50), 1)} | {f(pct(lat, 95), 1)} | "
            f"{f(sum(toks) / len(toks) if toks else None, 0)} | {len(rows) - len(ok)} |"
        )
    print("\n### Scene notes\n")
    print("| condition | n | JSON valid | schema valid | p50 s | p95 s | prompt tokens | output tokens | words |")
    print("|---|---|---|---|---|---|---|---|---|")
    for p in sorted(d.glob("notes_*.jsonl")):
        rows = read_jsonl(p)
        lat = [r["latency_s"] for r in rows]
        print(
            f"| {p.stem[6:]} | {len(rows)} | {sum(r['json_ok'] for r in rows)}/{len(rows)} | "
            f"{sum(r['json_ok'] and not r['schema_errors'] for r in rows)}/{len(rows)} | {f(pct(lat, 50), 1)} | {f(pct(lat, 95), 1)} | "
            f"{f(pct([r['prompt_n'] for r in rows], 50), 0)} | {f(pct([r['predicted_n'] for r in rows], 50), 0)} | "
            f"{f(pct([r.get('words') or 0 for r in rows], 50), 0)} |"
        )
    print("\n### Evidence-bound Q&A\n")
    print(
        "| condition | answerable: correct citation | unanswerable: correct refusal | TTFT p50 s | TTFT p95 s | total p50 s | total p95 s | prompt tokens p50 |"
    )
    print("|---|---|---|---|---|---|---|---|")
    for p in sorted(d.glob("qa_*.jsonl")):
        rows = read_jsonl(p)
        an = [r for r in rows if r["answerable"]]
        un = [r for r in rows if not r["answerable"]]
        tt = [r["ttfc_s"] for r in rows if r["ttfc_s"]]
        tot = [r["total_s"] for r in rows]
        print(
            f"| {p.stem[3:]} | {sum(r['correct'] for r in an)}/{len(an)} | {sum(r['correct'] for r in un)}/{len(un)} | "
            f"{f(pct(tt, 50))} | {f(pct(tt, 95))} | {f(pct(tot, 50))} | {f(pct(tot, 95))} | {f(pct([r['prompt_n'] for r in rows], 50), 0)} |"
        )
    cps = sorted(d.glob("confirm_*.jsonl"))
    if cps:
        print("\n### Event confirmation (one-token readout)\n")
        print("| server setting | ask on the image | n | p50 ms | p95 ms | prompt tokens p50 | accuracy |")
        print("|---|---|---|---|---|---|---|")
    for cp in cps:
        rows = read_jsonl(cp)
        for label, sel in (
            ("first (new image)", [r for r in rows if r["nth_on_image"] == 1]),
            ("repeat (same image)", [r for r in rows if r["nth_on_image"] > 1]),
        ):
            lat = [r["latency_s"] * 1000 for r in sel]
            print(
                f"| {cp.stem[8:]} | {label} | {len(sel)} | {f(pct(lat, 50), 0)} | {f(pct(lat, 95), 0)} | "
                f"{f(pct([r['prompt_n'] for r in sel], 50), 0)} | {sum(r['correct'] for r in sel)}/{len(sel)} |"
            )
    lp = d / "lifecycle.jsonl"
    if lp.exists():
        print("\n### Lifecycle\n")
        for r in read_jsonl(lp):
            print("- " + ", ".join(f"{k}={f(v)}" for k, v in r.items()))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default=os.environ.get("OPENSPAN03_DEEP_URL", "http://127.0.0.1:8102"))
    ap.add_argument("--key-file", default=None)
    ap.add_argument("--lock", default=os.environ.get("OPENSPAN03_GPU_LOCK"))
    ap.add_argument("--images", default="images")
    ap.add_argument("--out", default="out")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("fetch")
    c = sub.add_parser("compile")
    c.add_argument("--mode", choices=["schema", "none"], default="schema")
    c.add_argument("--think", type=int, default=0)
    c.add_argument("--frame", type=int, default=0)
    c.add_argument("--limit", type=int, default=0)
    n = sub.add_parser("notes")
    n.add_argument("--frames", type=int, choices=[1, 2], default=1)
    n.add_argument("--mode", choices=["schema", "none"], default="schema")
    q = sub.add_parser("qa")
    q.add_argument("--evidence", choices=["text", "keyframes"], default="text")
    q.add_argument("--think", type=int, default=0)
    cf = sub.add_parser("confirm")
    cf.add_argument("--label", default="default", help="server setting under test, used in the file name")
    lc = sub.add_parser("lifecycle")
    lc.add_argument("--kind", choices=["deep", "embed"], required=True)
    lc.add_argument("--label", default="")
    lc.add_argument("--start-cmd", required=True)
    lc.add_argument("--stop-cmd", required=True)
    lc.add_argument("--sleep-s", type=int, default=0, help="the server's --sleep-idle-seconds; 0 skips the sleep test")
    lc.add_argument("--cycles", type=int, default=2, help="sleep/wake cycles to run")
    lc.add_argument("--gpu-mem-glob", default="/sys/class/drm/card*/device/mem_info_gtt_used")
    sub.add_parser("report")
    a = ap.parse_args()
    LOCK.path = a.lock or None
    {
        "fetch": cmd_fetch,
        "compile": cmd_compile,
        "notes": cmd_notes,
        "qa": cmd_qa,
        "confirm": cmd_confirm,
        "lifecycle": cmd_lifecycle,
        "report": cmd_report,
    }[a.cmd](a)
    LOCK.release()


if __name__ == "__main__":
    main()
