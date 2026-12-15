"""spanbench runner: extract frames and ask every label of the eval set.

    python -m spanbench.runner frames --data-root DATA --out FRAMES
    python -m spanbench.runner run --frames FRAMES --url URL --key-file KEY --run NAME --out FILE

`frames` needs ffmpeg and ffprobe on PATH (run it in a container). `run` is stdlib only:
it sends one chat request per label and condition (plan 8.3) and appends the raw
first-token logprobs to a JSONL file; `spanbench.report` turns those into tables.
Runs resume: lines already in the output file are skipped. Stdlib only.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from spanbench import prompts

HERE = Path(__file__).resolve().parent
LABELS_DIR = HERE.parent / "labels"
SCENARIOS: tuple[str, ...] = ("wildlife", "security", "robot", "general")
KINDS: tuple[str, ...] = ("bool", "choice", "count")
MAX_SIDE = 1920  # long side of extracted frames, in pixels


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def load_labels(
    labels_dir: Path = LABELS_DIR,
    scenarios: Iterable[str] = SCENARIOS,
    kinds: Iterable[str] = KINDS,
) -> list[dict[str, Any]]:
    """Label lines of the given scenarios whose ask kind is in kinds."""
    wanted = set(kinds)
    out: list[dict[str, Any]] = []
    for scenario in scenarios:
        path = labels_dir / f"{scenario}.jsonl"
        if not path.is_file():
            continue
        with path.open(encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    label = json.loads(line)
                    if label["ask"]["kind"] in wanted:
                        out.append(label)
    return out


def frame_name(label: dict[str, Any]) -> str:
    """File name of the extracted frame for a label's moment."""
    if label["media_kind"] == "frames":
        return f"{label['scenario']}_{label['clip_id']}_f{int(label['frame']):03d}.jpg"
    return f"{label['scenario']}_{label['clip_id']}_t{int(label['t_ms'])}.jpg"


def prev_frame_name(label: dict[str, Any], ms: int) -> str:
    """File name of the frame `ms` before a video label's moment (frame-pair lever)."""
    return frame_name(label).removesuffix(".jpg") + f"_prev{ms}.jpg"


def extract_prev_frames(
    labels: Sequence[dict[str, Any]],
    data_root: Path,
    out: Path,
    ms: int,
    scenarios: Iterable[str] = ("security",),
    max_side: int = MAX_SIDE,
) -> int:
    """The frame `ms` earlier for every video label of the given scenarios (clamped at 0)."""
    wanted = set(scenarios)
    n = 0
    for label in labels:
        if label["media_kind"] != "video" or label["scenario"] not in wanted:
            continue
        dest = out / prev_frame_name(label, ms)
        if dest.is_file():
            continue
        t = max(0, int(label["t_ms"]) - ms)
        _run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-ss",
                f"{t / 1000.0:.3f}",
                "-i",
                str(data_root / label["media"]),
                "-frames:v",
                "1",
                "-vf",
                scale_filter(max_side),
                "-q:v",
                "2",
                "-y",
                str(dest),
            ]
        )
        n += 1
    return n


# ---------------------------------------------------------------- frames


def _run(cmd: Sequence[str]) -> str:
    res = subprocess.run(cmd, check=True, capture_output=True, text=True)
    return res.stdout + res.stderr


def frame_stats(path: Path) -> dict[str, float]:
    """Width, height, mean luma and mean saturation (ffmpeg signalstats) of one image."""
    probe = _run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height",
            "-of",
            "json",
            str(path),
        ]
    )
    stream = json.loads(probe)["streams"][0]
    stats = _run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-i",
            str(path),
            "-vf",
            "signalstats,metadata=print:file=-",
            "-f",
            "null",
            "-",
        ]
    )
    values: dict[str, float] = {"width": float(stream["width"]), "height": float(stream["height"])}
    for line in stats.splitlines():
        for name, key in (("lavfi.signalstats.YAVG", "luma"), ("lavfi.signalstats.SATAVG", "sat")):
            if line.startswith(name + "="):
                values[key] = float(line.split("=", 1)[1])
    return values


def scale_filter(max_side: int) -> str:
    """ffmpeg filter that fits a frame into max_side x max_side, never upscaling."""
    return (
        f"scale=w='min({max_side},iw)':h='min({max_side},ih)'"
        ":force_original_aspect_ratio=decrease:flags=lanczos"
    )


def extract_frames(
    labels: Sequence[dict[str, Any]], data_root: Path, out: Path, max_side: int = MAX_SIDE
) -> dict[str, Any]:
    """One JPEG per labelled moment plus meta.json with frame stats.

    Video moments use an accurate seek to t_ms. Frames larger than max_side on the long
    side are scaled down (a 12 MP camera-trap JPEG costs the server about 0.7 s to
    receive and decode, while the model sees at most a few hundred image tokens).
    """
    out.mkdir(parents=True, exist_ok=True)
    meta_path = out / "meta.json"
    meta: dict[str, Any] = json.loads(meta_path.read_text()) if meta_path.is_file() else {}
    seen: set[str] = set()
    for label in labels:
        name = frame_name(label)
        if name in seen:
            continue
        seen.add(name)
        dest = out / name
        if not dest.is_file():
            if label["media_kind"] == "frames":
                src = data_root / label["media"] / f"frame_{int(label['frame']):03d}.jpg"
                seek: list[str] = []
            else:
                src = data_root / label["media"]
                seek = ["-ss", f"{int(label['t_ms']) / 1000.0:.3f}"]
            _run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    *seek,
                    "-i",
                    str(src),
                    "-frames:v",
                    "1",
                    "-vf",
                    scale_filter(max_side),
                    "-q:v",
                    "2",
                    "-y",
                    str(dest),
                ]
            )
            if not dest.is_file() or dest.stat().st_size == 0:
                raise RuntimeError(f"no frame for {label['id']}")
        if name not in meta:
            meta[name] = frame_stats(dest)
    meta_path.write_text(json.dumps(meta, indent=1, sort_keys=True))
    return meta


# ---------------------------------------------------------------- run


def post_json(
    url: str, body: dict[str, Any], key: str | None, timeout: float = 180.0
) -> dict[str, Any]:
    data = json.dumps(body).encode()
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    last: Exception | None = None
    for attempt in range(4):
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read())
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            last = exc
            time.sleep(2**attempt)
    raise RuntimeError(f"request failed: {last}")


def jobs(
    labels: Sequence[dict[str, Any]], conditions: Sequence[str]
) -> Iterator[tuple[dict[str, Any], str]]:
    """(label, condition) pairs grouped by frame, so asks on one frame reuse the cached image."""
    by_frame: dict[str, list[dict[str, Any]]] = {}
    for label in labels:
        by_frame.setdefault(frame_name(label), []).append(label)
    for group in by_frame.values():
        for label in group:
            for condition in conditions:
                yield label, condition


def done_keys(path: Path) -> set[tuple[str, str]]:
    if not path.is_file():
        return set()
    out: set[tuple[str, str]] = set()
    with path.open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                row = json.loads(line)
                out.add((row["id"], row["cond"]))
    return out


def ask_one(
    label: dict[str, Any],
    condition: str,
    frame: bytes,
    url: str,
    key: str | None,
    extra: dict[str, Any] | None,
    settings: Settings | None = None,
) -> dict[str, Any]:
    s = settings or Settings()
    kind = label["ask"]["kind"]
    options = prompts.build_options(label["id"], kind, label["ask"]["options"], condition)
    frames: list[bytes] = [frame]
    state = prompts.STATE
    if s.pair_applies(label):
        frames = [s.prev_frame(label), frame]
        state = prompts.PAIR_STATE.format(ms=s.pair_ms)
    task = prompts.task_json(label["ask"]["question"], options, state=state)
    fields = dict(extra or {})
    if s.route == "logit-bias":
        labels = [o.label for o in options]
        fields.update(prompts.logit_bias_fields(s.label_tokens(url, key, labels), labels))
    body = prompts.build_request(
        frames,
        task,
        system=prompts.system_for(s.system, label["scenario"]),
        extra=fields,
        layout=s.layout,
    )
    t0 = time.perf_counter()
    resp = post_json(url.rstrip("/") + "/v1/chat/completions", body, key)
    ms = (time.perf_counter() - t0) * 1000.0
    timings = resp.get("timings") or {}
    choice = resp["choices"][0]
    tokens = (
        prompts.parse_post_sampling(resp)
        if s.route == "logit-bias"
        else prompts.parse_first_token(resp)
    )
    return {
        "id": label["id"],
        "cond": condition,
        "scenario": label["scenario"],
        "clip_id": label["clip_id"],
        "kind": kind,
        "frame": frame_name(label),
        "truth": label["truth"],
        "labels": [o.label for o in options],
        "keys": [o.key for o in options],
        "tokens": tokens,
        "text": (choice.get("message") or {}).get("content"),
        "prompt_n": timings.get("prompt_n"),
        "cache_n": timings.get("cache_n"),
        "ms": round(ms, 1),
    }


def ask_systemone(
    group: Sequence[dict[str, Any]],
    condition: str,
    frame: bytes,
    url: str,
    key: str | None,
    settings: Settings,
) -> list[dict[str, Any]]:
    """Every label of one frame and condition in one `/v1/systemone` request.

    The questions of a request are answered independently by the server; for a
    non-causal model (vllm-d3) each question is one full pass over image + state.
    """
    opts = {
        lb["id"]: prompts.build_options(
            lb["id"], lb["ask"]["kind"], lb["ask"]["options"], condition
        )
        for lb in group
    }
    questions = {
        lb["id"]: prompts.systemone_question(lb["ask"]["question"], opts[lb["id"]]) for lb in group
    }
    frames = [frame]
    state = prompts.STATE
    if group and settings.pair_applies(group[0]):
        frames = [settings.prev_frame(group[0]), frame]
        state = prompts.PAIR_STATE.format(ms=settings.pair_ms)
    body = prompts.build_systemone(frames, questions, state=state)
    t0 = time.perf_counter()
    resp = post_json(url.rstrip("/") + "/v1/systemone", body, key, timeout=600.0)
    ms = (time.perf_counter() - t0) * 1000.0
    usage = resp.get("usage") or {}
    rows = []
    for lb in group:
        answer = resp["answers"][lb["id"]]
        options = opts[lb["id"]]
        rows.append(
            {
                "id": lb["id"],
                "cond": condition,
                "scenario": lb["scenario"],
                "clip_id": lb["clip_id"],
                "kind": lb["ask"]["kind"],
                "frame": frame_name(lb),
                "truth": lb["truth"],
                "labels": [o.label for o in options],
                "keys": [o.key for o in options],
                "tokens": prompts.parse_systemone(answer, options),
                "text": answer.get("choice"),
                "so_confidence": answer.get("confidence"),
                "prompt_n": usage.get("input_tokens"),
                "n_questions": len(group),
                "ms": round(ms, 1),
            }
        )
    return rows


class Settings:
    """How a run asks: readout route, message layout, system line, optional frame pair."""

    def __init__(
        self,
        route: str = "logprobs",
        layout: str = "one",
        system: str = "generic",
        pair_ms: int = 0,
        pair_scenarios: Sequence[str] = ("security",),
        pair_kinds: Sequence[str] = ("bool",),
        frames_dir: Path | None = None,
    ) -> None:
        if route not in ROUTES:
            raise ValueError(f"unknown route: {route}")
        self.route = route
        self.layout = layout
        self.system = system
        self.pair_ms = pair_ms
        self.pair_scenarios = frozenset(pair_scenarios)
        self.pair_kinds = frozenset(pair_kinds)
        self.frames_dir = frames_dir or Path(".")
        self._tokens: dict[str, int] = {}
        self._lock = threading.Lock()

    def pair_applies(self, label: dict[str, Any]) -> bool:
        return (
            self.pair_ms > 0
            and label["media_kind"] == "video"
            and label["scenario"] in self.pair_scenarios
            and label["ask"]["kind"] in self.pair_kinds
        )

    def prev_frame(self, label: dict[str, Any]) -> bytes:
        return (self.frames_dir / prev_frame_name(label, self.pair_ms)).read_bytes()

    def label_tokens(self, url: str, key: str | None, labels: Sequence[str]) -> dict[str, int]:
        """Token id of each option letter (llama.cpp `/tokenize`), cached per run."""
        with self._lock:
            for label in labels:
                if label not in self._tokens:
                    resp = post_json(
                        url.rstrip("/") + "/tokenize", {"content": label, "add_special": False}, key
                    )
                    toks = resp.get("tokens") or []
                    if len(toks) != 1:
                        raise RuntimeError(f"option letter {label!r} is not one token: {toks}")
                    self._tokens[label] = int(toks[0])
            return {label: self._tokens[label] for label in labels}


ROUTES: tuple[str, ...] = ("logprobs", "logit-bias", "systemone")


def run(args: argparse.Namespace) -> int:
    labels = load_labels(Path(args.labels_dir), args.scenarios.split(","), args.kinds.split(","))
    if args.limit:
        labels = labels[: args.limit]
    conditions = args.conditions.split(",")
    key = Path(args.key_file).read_text().strip() if args.key_file else None
    extra = json.loads(args.extra) if args.extra else None
    frames_dir = Path(args.frames)
    settings = Settings(
        route=args.route,
        layout=args.layout,
        system=args.system,
        pair_ms=args.pair_ms,
        frames_dir=frames_dir,
    )
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    done = done_keys(out)
    groups: dict[str, list[tuple[dict[str, Any], str]]] = {}
    for label, condition in jobs(labels, conditions):
        if (label["id"], condition) not in done:
            groups.setdefault(frame_name(label), []).append((label, condition))
    total = sum(len(g) for g in groups.values())
    log(f"{args.run}: {total} requests to do ({len(done)} already done), {args.workers} workers")
    lock = threading.Lock()
    count = 0
    t_start = time.perf_counter()

    def write(rows: Sequence[dict[str, Any]]) -> None:
        nonlocal count
        with lock:
            for row in rows:
                row["run"] = args.run
                f.write(json.dumps(row, sort_keys=True) + "\n")
            f.flush()
            before = count
            count += len(rows)
            if count // 100 != before // 100 or count == total:
                rate = count / (time.perf_counter() - t_start)
                log(f"{args.run}: {count}/{total} ({rate:.2f} answers/s)")

    def ask_frame(name: str, group: list[tuple[dict[str, Any], str]]) -> None:
        # One worker asks every question on one frame, in order.
        frame = (frames_dir / name).read_bytes()
        if settings.route == "systemone":
            for condition in dict.fromkeys(c for _, c in group):
                sel = [lb for lb, c in group if c == condition]
                # a frame pair goes only to the labels it applies to: two requests then
                paired = [lb for lb in sel if settings.pair_applies(lb)]
                single = [lb for lb in sel if not settings.pair_applies(lb)]
                for part in (paired, single):
                    if part:
                        write(ask_systemone(part, condition, frame, args.url, key, settings))
            return
        for label, condition in group:
            write([ask_one(label, condition, frame, args.url, key, extra, settings)])

    with out.open("a", encoding="utf-8") as f, ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(ask_frame, name, group) for name, group in groups.items()]
        try:
            for fut in futures:
                fut.result()
        except BaseException:
            # a dead server fails every frame after the retries: stop at the first error
            pool.shutdown(wait=True, cancel_futures=True)
            raise
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="spanbench.runner", description="Open-Span-03 accuracy runner"
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_frames = sub.add_parser("frames", help="extract one frame per labelled moment (needs ffmpeg)")
    p_frames.add_argument("--data-root", required=True)
    p_frames.add_argument("--out", required=True)
    p_frames.add_argument("--labels-dir", default=str(LABELS_DIR))
    p_frames.add_argument("--max-side", type=int, default=MAX_SIDE)
    p_frames.add_argument(
        "--prev-ms", type=int, default=0, help="only extract the frames N ms earlier (pair lever)"
    )
    p_frames.add_argument("--prev-scenarios", default="security")

    p_run = sub.add_parser("run", help="ask every label and append raw logprobs to a JSONL file")
    p_run.add_argument("--frames", required=True, help="directory written by `frames`")
    p_run.add_argument("--url", default=os.environ.get("OPENSPAN03_FAST_URL"), help="server base "
    "URL")
    p_run.add_argument("--key-file", default=os.environ.get("OPENSPAN03_INFERENCE_KEY_FILE"))
    p_run.add_argument("--run", required=True, help="run name stored in every row")
    p_run.add_argument("--out", required=True)
    p_run.add_argument("--labels-dir", default=str(LABELS_DIR))
    p_run.add_argument("--scenarios", default="wildlife,security,robot,general")
    p_run.add_argument("--kinds", default=",".join(KINDS))
    p_run.add_argument("--conditions", default=",".join(prompts.CONDITIONS))
    p_run.add_argument("--extra", help="JSON merged into each request, e.g. chat_template_kwargs")
    p_run.add_argument("--workers", type=int, default=1, help="parallel requests (server -np)")
    p_run.add_argument("--limit", type=int, default=0, help="only the first N labels (smoke test)")
    p_run.add_argument(
        "--profile",
        choices=sorted(PROFILES),
        help="per-model request preset (extra fields and route); explicit flags win",
    )
    p_run.add_argument("--route", choices=ROUTES, help="readout route (default logprobs)")
    p_run.add_argument("--layout", choices=("one", "split"), default="one")
    p_run.add_argument("--system", choices=("generic", "task"), default="generic")
    p_run.add_argument(
        "--pair-ms", type=int, default=0, help="security yes/no: send the frame N ms earlier too"
    )

    args = parser.parse_args(argv)
    if args.cmd == "frames":
        labels = load_labels(Path(args.labels_dir))
        if args.prev_ms:
            n = extract_prev_frames(
                labels,
                Path(args.data_root),
                Path(args.out),
                args.prev_ms,
                args.prev_scenarios.split(","),
                args.max_side,
            )
            log(f"{n} earlier frames in {args.out}")
            return 0
        meta = extract_frames(labels, Path(args.data_root), Path(args.out), args.max_side)
        log(f"{len(meta)} frames in {args.out}")
        return 0
    if not args.url:
        parser.error("--url or OPENSPAN03_FAST_URL is required")
    apply_profile(args)
    return run(args)


# Per-model request presets. `extra` is merged into every chat request; every chat
# template checked through `/props` and `/apply-template` (docs/benchmarks/
# phase0-accuracy-round2.md, "Request profiles").
PROFILES: dict[str, dict[str, Any]] = {
    # Qwen3.5 / Qwen4 family and their fine-tunes (decision-4b, ZoomGain, ZwZ): the
    # template's switch; with thinking on the first token is reasoning text.
    "qwen": {"extra": {"chat_template_kwargs": {"enable_thinking": False}}, "route": "logprobs"},
    # Same switch, read on the logit-bias route (only the option letters are candidates).
    "qwen-bias": {
        "extra": {"chat_template_kwargs": {"enable_thinking": False}},
        "route": "logit-bias",
    },
    # Gemma 4: thinking is off unless the template is asked for it; same kwarg is harmless.
    "gemma": {"extra": {"chat_template_kwargs": {"enable_thinking": False}}, "route": "logprobs"},
    # MiniCPM-V 4.7 root GGUF: thinking is disabled inside the embedded template.
    "minicpm": {"extra": {"chat_template_kwargs": {"enable_thinking": False}}, "route": "logprobs"},
    # LFM3-VL: the template opens <think> unless enable_thinking is false; it often starts
    # with `{"` on our JSON task, so the letters are forced with logit bias.
    "lfm3": {
        "extra": {"chat_template_kwargs": {"enable_thinking": False}},
        "route": "logit-bias",
    },
    # Native decision models (decision.type in the GGUF) on llama.cpp's own endpoint.
    "systemone": {"extra": {}, "route": "systemone"},
}


def apply_profile(args: argparse.Namespace) -> None:
    preset = PROFILES.get(args.profile or "", {})
    if args.extra is None and preset.get("extra"):
        args.extra = json.dumps(preset["extra"])
    if args.route is None:
        args.route = preset.get("route", "logprobs")


if __name__ == "__main__":
    raise SystemExit(main())
