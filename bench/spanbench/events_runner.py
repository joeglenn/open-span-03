"""Event-level runner: 5 fps beats of whole clips, one product decision per beat and ask.

    python -m spanbench.events_runner frames --bench-root B --events-root E --out FRAMES
    python -m spanbench.events_runner run --frames FRAMES --url URL --key-file KEY \
        --run NAME --out FILE [--mode product|zwz-lever] [--cells security,robot] [--only-new]

`frames` decodes every clip of bench/labels/events-*.jsonl with the product's own file
source (adapters/sources/ffmpeg.py: 5 fps, long side <= 448, MJPEG q 5), keeps the JPEG
of every beat and the change gate's verdict of each beat against the 10 beats before it
(spanbench.events.change_masks), from which the report replays the runtime's beat loop.
Clips are cut TAIL_MS after the last scored interval.

`run` asks every beat due at the ask cadence (`--due-hz`, default the compiler's 2 Hz
for bool asks; which due beats the product actually sends depends on the answers and
is replayed by the report) and appends the raw first-token probabilities to a JSONL
file; runs resume.
  * mode product: the product's request, built by the backend's own code: the ask is
    compiled from the question by the rule compiler (ask_rules.heuristic_spec), system
    prompt and task from adapters/inference/prompts.py, three messages, logit-bias route
    (adapters/inference/llama_chat.LOGIT_BIAS), the server model's profile.
  * mode zwz-lever: round 2's ZwZ2-4B lever exactly (spanbench.prompts): task system line,
    frame pair (the beat 1000 ms earlier first, PAIR_STATE), yes/no in listed order,
    split layout, logprobs route.
Every worker keeps one clip on one server slot (`id_slot`), asks in beat order.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import threading
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from spanbench import events, prompts
from spanbench.runner import PROFILES, post_json

HERE = Path(__file__).resolve().parent
LABELS_DIR = HERE.parent / "labels"
CELLS: tuple[str, ...] = ("security", "robot")
TAIL_MS = 10_000
PAIR_MS = 1000
BOOL_TEMPLATE_QUESTION = "Is a person visible?"  # compiles to the rule compiler's bool spec


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def load_labels(
    cells: Sequence[str] = CELLS, labels_dir: Path = LABELS_DIR
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for cell in cells:
        path = labels_dir / f"events-{cell}.jsonl"
        with path.open(encoding="utf-8") as f:
            out += [json.loads(line) for line in f if line.strip()]
    return out


def clips_of(labels: Sequence[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    by: dict[str, list[dict[str, Any]]] = {}
    for lb in labels:
        by.setdefault(lb["clip_id"], []).append(lb)
    return by


def cut_ms(group: Sequence[dict[str, Any]], tail_ms: int = TAIL_MS) -> int:
    """Last beat time kept: TAIL_MS after the end of the last scored interval."""
    ends = [e for lb in group for _, e in (*lb["positives"], *lb["negatives"])]
    return min(int(group[0]["duration_ms"]), max(ends, default=0) + tail_ms)


# --- frames ----------------------------------------------------------------------------------


def beat_dir(frames: Path, clip_id: str) -> Path:
    return frames / clip_id


def beat_path(frames: Path, clip_id: str, t_ms: int) -> Path:
    return beat_dir(frames, clip_id) / f"{t_ms:07d}.jpg"


async def _decode(path: Path, limit_ms: int, max_side: int = 448) -> list[tuple[int, bytes]]:
    from openspan03.adapters.sources.ffmpeg import FfmpegFileSource, FfmpegOptions

    out: list[tuple[int, bytes]] = []
    source = FfmpegFileSource(path, options=FfmpegOptions(max_side=max_side))
    async for frame in source.frames():
        if frame.t_media_ms > limit_ms:
            break
        out.append((frame.t_media_ms, frame.jpeg))
    await source.close()
    return out


def extract_clip(
    group: Sequence[dict[str, Any]], roots: dict[str, Path], out: Path, max_side: int = 448
) -> int:
    """Beat JPEGs (product file source) and the change-gate masks of one clip. A clip
    whose JPEGs exist already only gets its masks (re)computed from them."""
    from openspan03.services.stream_runtime import default_prepare

    first = group[0]
    cid = first["clip_id"]
    meta_path = beat_dir(out, cid) / "meta.json"
    meta: dict[str, Any] = json.loads(meta_path.read_text()) if meta_path.is_file() else {}
    if "changes" in meta:
        return 0
    if meta:
        beats = [(t, beat_path(out, cid, t).read_bytes()) for t in meta["t_ms"]]
    else:
        limit = cut_ms(group)
        beats = asyncio.run(_decode(roots[first["root"]] / first["media"], limit, max_side))
        beat_dir(out, cid).mkdir(parents=True, exist_ok=True)
        for t, jpeg in beats:
            beat_path(out, cid, t).write_bytes(jpeg)
        meta = {"clip_id": cid, "t_ms": [t for t, _ in beats], "cut_ms": limit}
    meta.pop("plans", None)  # an earlier format: plans precomputed without the answers
    meta["changes"] = events.change_masks([default_prepare(jpeg) for _, jpeg in beats])
    meta_path.write_text(json.dumps(meta))
    return len(beats)


def frames_cmd(args: argparse.Namespace) -> int:
    labels = load_labels(args.cells.split(","))
    roots = {"bench": Path(args.bench_root), "events": Path(args.events_root)}
    out = Path(args.out)
    groups = list(clips_of(labels).values())
    with ThreadPoolExecutor(max_workers=args.workers, thread_name_prefix="frames") as pool:
        for n, group in zip(
            pool.map(lambda g: extract_clip(g, roots, out, args.max_side), groups),
            groups,
            strict=True,
        ):
            if n:
                log(f"{group[0]['clip_id']}: {n} beats")
    return 0


def load_meta(frames: Path, clip_id: str) -> dict[str, Any]:
    meta: dict[str, Any] = json.loads((beat_dir(frames, clip_id) / "meta.json").read_text())
    return meta


def due_beats(meta: dict[str, Any], hz: float) -> list[int]:
    """Beats an ask with cadence `hz` is due on (the schedule starts at the first beat).

    The product evaluates a due beat unless the frame is unchanged, the last answer is
    fresh and the ask is settled; which of them it evaluates depends on the answers
    (an unsettled ask is asked again), so every due beat is asked and the report replays
    the choice."""
    from openspan03.domain.scheduling import BEAT_MS, Cadence

    t_ms: list[int] = meta["t_ms"]
    if not t_ms:
        return []
    cadence = Cadence(hz, start_beat=t_ms[0] // BEAT_MS)
    return [t for t in t_ms if cadence.due(t // BEAT_MS)]


# --- requests ------------------------------------------------------------------------------


class ProductAsker:
    """The product's decision request for one compiled ask (backend code throughout)."""

    def __init__(self, url: str, key: str | None, variant: str = "") -> None:
        from openspan03.adapters.inference.prompts import profile_for

        self.url = url.rstrip("/")
        self.key = key
        models = json.loads(_get(self.url + "/v1/models", key))
        self.model = str(models["data"][0]["id"])
        self.profile = profile_for(self.model)
        self._tokens: dict[str, int] = {}
        self._lock = threading.Lock()
        self._specs: dict[str, Any] = {}
        self.recompiled: set[str] = set()
        self.variant = variant

    def spec(self, question: str) -> Any:
        """The rule compiler's spec. Two of the security questions ("X, Y or Z
        happening?", "breaking in or burgling?") compile as choice asks; for those the
        compiler's own bool spec of a plain question is reused with the question as the
        probe (same options, aggregate, cadence and abstain threshold)."""
        from openspan03.domain.ask_rules import heuristic_spec

        if question not in self._specs:
            spec = heuristic_spec(question)
            if spec.kind != "bool":
                template = heuristic_spec(BOOL_TEMPLATE_QUESTION)
                spec = template.model_copy(update={"probe": question, "target": None})
                self.recompiled.add(question)
            if self.variant:
                from spanbench.variants import VARIANTS

                spec = VARIANTS[self.variant](spec)
            self._specs[question] = spec
        return self._specs[question]

    def label_tokens(self, labels: Sequence[str]) -> dict[str, int]:
        with self._lock:
            for label in labels:
                if label not in self._tokens:
                    resp = post_json(
                        self.url + "/tokenize", {"content": label, "add_special": False}, self.key
                    )
                    toks = resp.get("tokens") or []
                    if len(toks) != 1:
                        raise RuntimeError(f"option letter {label!r} is not one token")
                    self._tokens[label] = int(toks[0])
            return {label: self._tokens[label] for label in labels}

    def ask(
        self, label: dict[str, Any], frames: Path, t_ms: int, first_t: int, slot: int
    ) -> dict[str, Any]:
        from openspan03.adapters.inference.llama_chat import (
            LOGIT_BIAS,
            jpeg_data_url,
        )
        from openspan03.adapters.inference.prompts import (
            decision_task,
            system_prompt,
        )

        spec = self.spec(label["question"])
        labels = spec.labels()
        body = LOGIT_BIAS.build(
            model=self.model,
            system=system_prompt(),
            image_urls=[jpeg_data_url(beat_path(frames, label["clip_id"], t_ms).read_bytes())],
            task_json=decision_task(spec),
            slot=slot,
            extra=self.profile.chat_extra(),
            labels=labels,
            label_tokens=self.label_tokens(labels),
        )
        t0 = time.perf_counter()
        resp = post_json(self.url + LOGIT_BIAS.path, body, self.key)
        ms = (time.perf_counter() - t0) * 1000.0
        timings = resp.get("timings") or {}
        return {
            "tokens": LOGIT_BIAS.parse(resp),
            "labels": labels,
            "keys": [spec.key_for(x) for x in labels],
            "prompt_n": timings.get("prompt_n"),
            "cache_n": timings.get("cache_n"),
            "ms": round(ms, 1),
            "model": self.model,
            "profile": self.profile.family,
            "recompiled": label["question"] in self.recompiled,
        }


class ZwzLeverAsker:
    """Round 2's ZwZ2-4B lever: task system line + frame pair, spanbench.prompts."""

    def __init__(self, url: str, key: str | None) -> None:
        self.url = url.rstrip("/")
        self.key = key
        self.extra = PROFILES["qwen"]["extra"]

    def ask(
        self, label: dict[str, Any], frames: Path, t_ms: int, first_t: int, slot: int
    ) -> dict[str, Any]:
        options = prompts.build_options(label["id"], "bool", ["yes", "no"], "base")
        prev_t = max(first_t, t_ms - PAIR_MS)
        images = [
            beat_path(frames, label["clip_id"], prev_t).read_bytes(),
            beat_path(frames, label["clip_id"], t_ms).read_bytes(),
        ]
        task = prompts.task_json(
            label["question"], options, state=prompts.PAIR_STATE.format(ms=PAIR_MS)
        )
        body = prompts.build_request(
            images,
            task,
            system=prompts.system_for("task", label["cell"]),
            extra={**self.extra, "id_slot": slot},
            layout="split",
        )
        t0 = time.perf_counter()
        resp = post_json(self.url + "/v1/chat/completions", body, self.key)
        ms = (time.perf_counter() - t0) * 1000.0
        timings = resp.get("timings") or {}
        return {
            "tokens": prompts.parse_first_token(resp),
            "labels": [o.label for o in options],
            "keys": [o.key for o in options],
            "prompt_n": timings.get("prompt_n"),
            "cache_n": timings.get("cache_n"),
            "ms": round(ms, 1),
            "prev_t_ms": prev_t,
        }


def _get(url: str, key: str | None) -> str:
    import urllib.request

    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}"} if key else {})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return str(resp.read().decode())


def ask_retrying(
    asker: ProductAsker | ZwzLeverAsker,
    lb: dict[str, Any],
    frames: Path,
    t: int,
    first_t: int,
    slot: int,
    tries: int = 3,
) -> dict[str, Any] | None:
    """One answer; a response without probabilities is asked again, then skipped."""
    from openspan03.errors import InferenceProtocolError

    for attempt in range(tries):
        try:
            return asker.ask(lb, frames, t, first_t, slot)
        except (InferenceProtocolError, ValueError, KeyError) as exc:
            log(f"{lb['id']} at {t} ms: {exc!r} (attempt {attempt + 1}/{tries})")
        time.sleep(1.0)
    return None


def done_keys(path: Path) -> set[tuple[str, int]]:
    if not path.is_file():
        return set()
    with path.open(encoding="utf-8") as f:
        return {(r["label_id"], int(r["t_ms"])) for r in map(json.loads, filter(str.strip, f))}


def run_cmd(args: argparse.Namespace) -> int:
    labels = load_labels(args.cells.split(","))
    if args.only_new:
        labels = [lb for lb in labels if not lb["in_frame_labels"]]
    if args.split:
        labels = [lb for lb in labels if lb["split"] == args.split]
    if args.clips:
        labels = [lb for lb in labels if lb["clip_id"] in args.clips.split(",")]
    if args.only_cell_asks:
        labels = [lb for lb in labels if lb["ask"] in args.only_cell_asks.split(",")]
    key = Path(args.key_file).read_text().strip() if args.key_file else None
    asker: ProductAsker | ZwzLeverAsker = (
        ProductAsker(args.url, key, args.variant)
        if args.mode == "product"
        else ZwzLeverAsker(args.url, key)
    )
    frames = Path(args.frames)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    done = done_keys(out)
    groups = clips_of(labels)
    todo = 0
    for cid, group in groups.items():
        t_ms = due_beats(load_meta(frames, cid), args.due_hz)[: args.max_beats or None]
        todo += sum(1 for t in t_ms for lb in group if (lb["id"], t) not in done)
    log(f"{args.run}: {todo} requests to do ({len(done)} done), {args.workers} workers")
    lock = threading.Lock()
    count = 0
    t_start = time.perf_counter()
    free_slots = list(range(args.workers))
    deadline = t_start + args.max_seconds if args.max_seconds else 0.0

    def do_clip(cid: str, group: list[dict[str, Any]], f: Any) -> None:
        nonlocal count
        with lock:
            slot = free_slots.pop()
        try:
            meta = load_meta(frames, cid)
            first_t = meta["t_ms"][0]
            for t in due_beats(meta, args.due_hz)[: args.max_beats or None]:
                if deadline and time.perf_counter() > deadline:
                    return  # chunk over: the next call resumes from the file
                for lb in group:  # asks of one beat in a row: the image prefix is reused
                    if (lb["id"], t) in done:
                        continue
                    row = ask_retrying(asker, lb, frames, t, first_t, slot)
                    if row is None:
                        continue  # left out; the report counts it as a missing answer
                    row |= {
                        "run": args.run,
                        "label_id": lb["id"],
                        "clip_id": cid,
                        "cell": lb["cell"],
                        "t_ms": t,
                    }
                    with lock:
                        f.write(json.dumps(row, sort_keys=True) + "\n")
                        f.flush()
                        count += 1
                        if count % 500 == 0 or count == todo:
                            rate = count / (time.perf_counter() - t_start)
                            log(f"{args.run}: {count}/{todo} ({rate:.2f} answers/s)")
        finally:
            with lock:
                free_slots.append(slot)

    with (
        out.open("a", encoding="utf-8") as f,
        ThreadPoolExecutor(max_workers=args.workers, thread_name_prefix="ask") as pool,
    ):
        futures = [pool.submit(do_clip, cid, g, f) for cid, g in groups.items()]
        try:
            for fut in futures:
                fut.result()
        except BaseException:
            pool.shutdown(wait=True, cancel_futures=True)
            raise
    rate = count / max(1e-9, time.perf_counter() - t_start)
    log(f"{args.run}: done, {count} answers, {rate:.2f} answers/s")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="spanbench.events_runner", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_f = sub.add_parser("frames", help="5 fps beats and beat plans (product file source)")
    p_f.add_argument("--bench-root", required=True)
    p_f.add_argument("--events-root", required=True)
    p_f.add_argument("--out", required=True)
    p_f.add_argument("--cells", default=",".join(CELLS))
    p_f.add_argument("--workers", type=int, default=2)
    p_f.add_argument(
        "--max-side", type=int, default=448, help="long side of the beats (the product's is 448)"
    )
    p_r = sub.add_parser("run", help="ask every beat, append raw probabilities")
    p_r.add_argument("--frames", required=True)
    p_r.add_argument("--url", default=os.environ.get("OPENSPAN03_FAST_URL"))
    p_r.add_argument("--key-file", default=os.environ.get("OPENSPAN03_INFERENCE_KEY_FILE"))
    p_r.add_argument("--run", required=True)
    p_r.add_argument("--out", required=True)
    p_r.add_argument("--mode", choices=("product", "zwz-lever"), default="product")
    p_r.add_argument("--cells", default=",".join(CELLS))
    p_r.add_argument("--only-new", action="store_true", help="clips not in the frame labels")
    p_r.add_argument("--only-cell-asks", default="", help="e.g. incident,class")
    p_r.add_argument("--workers", type=int, default=4, help="parallel clips (server -np)")
    p_r.add_argument("--variant", default="", help="ask-wording variant (spanbench.variants)")
    p_r.add_argument("--clips", default="", help="only these clip ids (smoke test)")
    p_r.add_argument(
        "--max-seconds", type=float, default=0, help="stop asking after this long (one chunk)"
    )
    p_r.add_argument("--split", default="", choices=("", "tune", "report"), help="one half only")
    p_r.add_argument("--due-hz", type=float, default=2.0, help="ask every beat due at this cadence")
    p_r.add_argument("--max-beats", type=int, default=0, help="only the first N beats per clip")
    args = parser.parse_args(argv)
    if args.cmd == "frames":
        return frames_cmd(args)
    if not args.url:
        parser.error("--url or OPENSPAN03_FAST_URL is required")
    return run_cmd(args)


if __name__ == "__main__":
    raise SystemExit(main())
