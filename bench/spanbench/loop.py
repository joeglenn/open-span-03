"""Count and choice asks through the product loop on clips (wildlife camera-trap bursts).

    python -m spanbench.loop prepare --bench-root B --work W [--hold-s 6]
    python -m spanbench.loop run  --work W --url URL --key-file K --run NAME --out FILE
    python -m spanbench.loop stills --bench-root B --work W --url URL --key-file K \\
        --run NAME --out FILE
    python -m spanbench.loop report --work W --run NAME --rows FILE[,FILE] \\
        [--stills FILE] --out-dir DIR

The wildlife set is made of bursts of 3-5 stills, not video. `prepare` plays each burst as a
slideshow (every still held `--hold-s` seconds, an assumption of the benchmark, not a property
of the footage), encodes it with the LGPL `mpeg4` encoder and decodes it again with the
product's own file source (5 fps, long side <= 448, MJPEG), so the beats are what a stream of
this clip would give the runtime. `run` asks every beat the ask's cadence makes due, with the
product's own request builder (rule-compiled ask, system prompt and task of
`adapters/inference/prompts.py`, three messages, logit-bias route). `stills` asks the same asks
on the labelled stills at up to 1920 px (single frames, no loop). `report` replays the
runtime's beat loop (cadence, change gate, carry, `AskTracker` with the median / majority
aggregators) over the stored answers and scores the state against the per-frame labels.

Truth is read from `labels/wildlife.jsonl` (species: the dataset's own image tag; count:
MegaDetector animal boxes, checked by eye in docs/benchmarks/wildlife-loop.md). No model under
test labels anything.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import random
import subprocess
import sys
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from spanbench import events
from spanbench.events_runner import ProductAsker, ask_retrying
from spanbench.report import calibration_half
from spanbench.runner import MAX_SIDE, frame_name, load_labels, post_json, scale_filter

HERE = Path(__file__).resolve().parent
HOLD_S = 6.0
BEAT_MS = 200  # 5 fps
SPECIES_QUESTION = (
    "Is it a coyote, deer, dog, raccoon, rabbit, squirrel, bobcat, cat, bird or none?"
)
COUNT_QUESTION = "How many animals are visible? People do not count."
ASKS: dict[str, str] = {"count": COUNT_QUESTION, "species": SPECIES_QUESTION}
SPECIES_KEYS = ("coyote", "deer", "dog", "raccoon", "rabbit", "squirrel", "bobcat", "cat", "bird")


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


# --- truth -------------------------------------------------------------------------------


def frame_truth(labels: Iterable[Mapping[str, Any]]) -> dict[str, dict[int, dict[str, str]]]:
    """clip -> frame index -> {"count": "1", "species": "coyote"} from the wildlife labels."""
    out: dict[str, dict[int, dict[str, str]]] = {}
    for lb in labels:
        kind = lb["ask"]["kind"]
        if lb["scenario"] != "wildlife" or kind not in ("count", "choice"):
            continue
        name = "count" if kind == "count" else "species"
        out.setdefault(lb["clip_id"], {}).setdefault(int(lb["frame"]), {})[name] = str(lb["truth"])
    return out


def is_report(clip_id: str) -> bool:
    """The wildlife report half: the clips of the evaluation half of the hash split."""
    return calibration_half(clip_id) == 1


# --- prepare: slideshow clips -> beats -----------------------------------------------------


def make_video(frames_dir: Path, n_frames: int, hold_s: float, out: Path) -> None:
    """Slideshow of frame_000..N.jpg, each held hold_s seconds, at 5 fps (LGPL mpeg4)."""
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-threads",
            "2",
            "-framerate",
            f"1/{hold_s:g}",
            "-start_number",
            "0",
            "-i",
            str(frames_dir / "frame_%03d.jpg"),
            "-frames:v",
            str(round(n_frames * hold_s * 5)),
            "-vf",
            "scale=w='min(1920,iw)':h='min(1920,ih)':force_original_aspect_ratio=decrease,"
            "fps=5,format=yuv420p",
            "-c:v",
            "mpeg4",
            "-q:v",
            "3",
            "-y",
            str(out),
        ],
        check=True,
    )


async def _decode(path: Path, max_side: int = 448) -> list[tuple[int, bytes]]:
    from openspan03.adapters.sources.ffmpeg import FfmpegFileSource, FfmpegOptions

    out: list[tuple[int, bytes]] = []
    source = FfmpegFileSource(path, options=FfmpegOptions(max_side=max_side))
    async for frame in source.frames():
        out.append((frame.t_media_ms, frame.jpeg))
    await source.close()
    return out


def prepare_clip(
    bench: Path, work: Path, clip_id: str, n_frames: int, hold_s: float, max_side: int = 448
) -> int:
    from openspan03.services.stream_runtime import default_prepare

    beats_dir = work / "beats" / clip_id
    meta_path = beats_dir / "meta.json"
    if meta_path.is_file():
        return 0
    video = work / "videos" / f"{clip_id}.mp4"
    make_video(bench / "wildlife" / "clips" / clip_id, n_frames, hold_s, video)
    beats = asyncio.run(_decode(video, max_side))
    beats_dir.mkdir(parents=True, exist_ok=True)
    for t, jpeg in beats:
        (beats_dir / f"{t:07d}.jpg").write_bytes(jpeg)
    meta = {
        "clip_id": clip_id,
        "t_ms": [t for t, _ in beats],
        "hold_ms": int(hold_s * 1000),
        "n_frames": n_frames,
        "changes": events.change_masks([default_prepare(j) for _, j in beats]),
    }
    meta_path.write_text(json.dumps(meta))
    return len(beats)


def prepare_cmd(args: argparse.Namespace) -> int:
    truth = frame_truth(load_labels(scenarios=["wildlife"]))
    for clip_id, frames in sorted(truth.items()):
        n = prepare_clip(
            Path(args.bench_root), Path(args.work), clip_id, len(frames), args.hold_s, args.max_side
        )
        if n:
            log(f"{clip_id}: {len(frames)} stills, {n} beats")
    return 0


# --- run ------------------------------------------------------------------------------------


class LoopAsker(ProductAsker):
    """ProductAsker with the rule compiler's own spec for any ask kind."""

    def spec(self, question: str) -> Any:
        from openspan03.domain.ask_rules import heuristic_spec

        if question not in self._specs:
            self._specs[question] = heuristic_spec(question)
        return self._specs[question]

    def ask_jpeg(self, question: str, jpeg: bytes, slot: int) -> dict[str, Any]:
        from openspan03.adapters.inference.llama_chat import LOGIT_BIAS, jpeg_data_url
        from openspan03.adapters.inference.prompts import decision_task, system_prompt

        spec = self.spec(question)
        labels = spec.labels()
        body = LOGIT_BIAS.build(
            model=self.model,
            system=system_prompt(),
            image_urls=[jpeg_data_url(jpeg)],
            task_json=decision_task(spec),
            slot=slot,
            extra=self.profile.chat_extra(),
            labels=labels,
            label_tokens=self.label_tokens(labels),
        )
        resp = post_json(self.url + LOGIT_BIAS.path, body, self.key)
        return {
            "tokens": LOGIT_BIAS.parse(resp),
            "labels": labels,
            "keys": [spec.key_for(x) for x in labels],
            "model": self.model,
        }


def due_beats(meta: Mapping[str, Any], hz: float) -> list[int]:
    from openspan03.domain.scheduling import Cadence

    t_ms: list[int] = meta["t_ms"]
    cadence = Cadence(hz, start_beat=t_ms[0] // BEAT_MS)
    return [t for t in t_ms if cadence.due(t // BEAT_MS)]


def run_cmd(args: argparse.Namespace) -> int:
    from openspan03.domain.ask_rules import CADENCE_HZ

    key = Path(args.key_file).read_text().strip() if args.key_file else None
    asker = LoopAsker(args.url, key)
    work = Path(args.work)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    done: set[tuple[str, str, int]] = set()
    if out.is_file():
        for line in out.read_text().splitlines():
            r = json.loads(line)
            done.add((r["ask"], r["clip_id"], int(r["t_ms"])))
    clips = sorted(c.name for c in (work / "beats").iterdir())
    if args.report_only:
        clips = [c for c in clips if is_report(c)]
    if args.clips:
        clips = [c for c in clips if c in args.clips.split(",")]
    deadline = time.perf_counter() + args.max_seconds if args.max_seconds else 0.0
    with out.open("a", encoding="utf-8") as f:
        for cid in clips:
            meta = json.loads((work / "beats" / cid / "meta.json").read_text())
            for t in due_beats(meta, CADENCE_HZ["count"]):
                for name, question in ASKS.items():
                    if (name, cid, t) in done:
                        continue
                    if deadline and time.perf_counter() > deadline:
                        log(f"{args.run}: chunk over, run again to resume")
                        return 3
                    lb = {"question": question, "clip_id": cid, "id": f"{cid}-{name}"}
                    row = ask_retrying(asker, lb, work / "beats", t, meta["t_ms"][0], 0)
                    if row is None:
                        continue
                    row |= {"run": args.run, "ask": name, "clip_id": cid, "t_ms": t}
                    f.write(json.dumps(row, sort_keys=True) + "\n")
                    f.flush()
            log(f"{args.run}: {cid} done")
    return 0


def stills_cmd(args: argparse.Namespace) -> int:
    """The same asks on the labelled stills (long side <= 1920), one request per still and ask."""
    key = Path(args.key_file).read_text().strip() if args.key_file else None
    asker = LoopAsker(args.url, key)
    labels = load_labels(scenarios=["wildlife"], kinds=["count"])
    frames = Path(args.work) / "stills"
    frames.mkdir(parents=True, exist_ok=True)
    for lb in labels:
        dest = frames / frame_name(lb)
        if not dest.is_file():
            src = Path(args.bench_root) / lb["media"] / f"frame_{int(lb['frame']):03d}.jpg"
            subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-i",
                    str(src),
                    "-frames:v",
                    "1",
                    "-update",
                    "1",
                    "-vf",
                    scale_filter(MAX_SIDE),
                    "-q:v",
                    "2",
                    "-y",
                    str(dest),
                ],
                check=True,
            )
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as f:
        for lb in labels:
            if args.report_only and not is_report(lb["clip_id"]):
                continue
            jpeg = (frames / frame_name(lb)).read_bytes()
            for name, question in ASKS.items():
                row = asker.ask_jpeg(question, jpeg, 0)
                row |= {
                    "run": args.run,
                    "ask": name,
                    "clip_id": lb["clip_id"],
                    "frame": int(lb["frame"]),
                }
                f.write(json.dumps(row, sort_keys=True) + "\n")
                f.flush()
    return 0


# --- replay ---------------------------------------------------------------------------------


def reading_of(row: Mapping[str, Any], spec: Any) -> Any:
    """The product's `Reading` of a saved row (StreamRuntime._answer)."""
    from openspan03.adapters.inference.prompts import profile_for
    from openspan03.domain.readout import readout_from_logprobs
    from openspan03.domain.tracker import ABSTAIN_KEY, Reading

    profile = profile_for(str(row.get("model", "")))
    readout = readout_from_logprobs(
        row["tokens"], row["labels"], temperature=profile.temperature(spec.kind)
    )
    unreadable = readout.covered_mass < profile.min_covered_mass
    key: str | None = spec.key_for(readout.top)
    if unreadable or readout.confidence < spec.abstain_below or key == ABSTAIN_KEY:
        key = None
    return Reading(
        answer=key,
        confidence=readout.confidence,
        probs=spec.keyed_probs(readout),
        covered_mass=min(1.0, max(0.0, readout.covered_mass)),
        readable=not unreadable,
    )


def raw_key(row: Mapping[str, Any], spec: Any) -> str:
    """Single-frame answer: the most probable option other than "cannot tell"."""
    from openspan03.domain.readout import readout_from_logprobs
    from openspan03.domain.tracker import ABSTAIN_KEY

    readout = readout_from_logprobs(row["tokens"], row["labels"])
    probs = {
        spec.key_for(lb): p for lb, p in readout.probs.items() if spec.key_for(lb) != ABSTAIN_KEY
    }
    return max(probs, key=probs.__getitem__)


def replay_asks(
    specs: Mapping[str, Any],
    readings: Mapping[str, Sequence[Any]],
    masks: Sequence[int],
    t_ms: Sequence[int],
) -> dict[str, list[str]]:
    """The runtime's beat loop for a stream with several asks (like `events.replay_clip`, but
    each ask has its own spec: median count, majority choice). State per beat, "waiting"
    until the aggregator has one."""
    from openspan03.domain.scheduling import Cadence, plan_beat
    from openspan03.domain.tracker import AskTracker

    asks = {aid: AskTracker(aid, spec) for aid, spec in specs.items()}
    cadences = {
        aid: Cadence(spec.cadence_hz, start_beat=t_ms[0] // BEAT_MS) for aid, spec in specs.items()
    }
    states: dict[str, list[str]] = {aid: [] for aid in asks}
    ref: int | None = None
    for i, t in enumerate(t_ms):
        beat = t // BEAT_MS
        due = [aid for aid, c in cadences.items() if c.due(beat)]
        plan = plan_beat(
            beat=beat,
            due=due,
            changed=events._changed(masks, i, ref),
            last_eval_ms={
                aid: a.last_eval_ms
                for aid, a in asks.items()
                if a.last_eval_ms is not None and not a.unsettled()
            },
            now_ms=t,
            max_carry_s=events.MAX_CARRY_S,
        )
        if plan.evaluate:
            ref = i
        for ask in asks.values():
            ask.tick(t)
        for aid in plan.evaluate:
            reading = readings[aid][i]
            ask = asks[aid]
            ask.last = reading
            ask.last_eval_ms = t
            ask.feed(t, reading)
            ask.established = True
        for aid in plan.carry:
            asks[aid].carry(t)
        for aid, a in asks.items():
            states[aid].append(a.state() or "waiting")
    return states


def count_value(state: str) -> int | None:
    if state == "waiting":
        return None
    return 11 if state == "11_plus" else int(state)


@dataclass(frozen=True, slots=True)
class Obs:
    """One scored observation: a beat (or a still) of one ask."""

    clip_id: str
    frame: int
    truth: str
    got: str  # option key, or "waiting"
    last: bool = False  # the last beat of the still's hold


def exact(o: Obs) -> bool:
    return o.got == o.truth


def within_one(o: Obs) -> bool:
    t, g = count_value(o.truth), count_value(o.got)
    return t is not None and g is not None and abs(t - g) <= 1


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return math.nan, math.nan
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return c - h, c + h


def clip_bootstrap(
    obs: Sequence[Obs], pred: Any, n: int = 2000, seed: int = 0
) -> tuple[float, float, float]:
    """(accuracy, lo, hi): the share of observations with pred true, 95 % interval from
    resampling whole clips (beats of one clip are not independent)."""
    by: dict[str, list[Obs]] = {}
    for o in obs:
        by.setdefault(o.clip_id, []).append(o)
    clips = list(by.values())
    if not obs:
        return math.nan, math.nan, math.nan
    acc = sum(1 for o in obs if pred(o)) / len(obs)
    rng = random.Random(seed)
    vals: list[float] = []
    for _ in range(n):
        sample = [o for _ in clips for o in rng.choice(clips)]
        vals.append(sum(1 for o in sample if pred(o)) / len(sample))
    vals.sort()
    return acc, vals[int(0.025 * (n - 1))], vals[int(0.975 * (n - 1))]


def load_rows(paths: Sequence[Path]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for p in paths:
        rows += [json.loads(line) for line in p.read_text().splitlines() if line.strip()]
    return rows


def loop_observations(
    work: Path,
    rows: Sequence[Mapping[str, Any]],
    truth: Mapping[str, Mapping[int, Mapping[str, str]]],
    clips: Sequence[str],
) -> tuple[dict[str, list[Obs]], dict[str, list[Obs]]]:
    """(state of every beat, single-frame answer at every beat) per ask over the clips."""
    from openspan03.domain.ask_rules import heuristic_spec

    specs = {name: heuristic_spec(q) for name, q in ASKS.items()}
    by_clip: dict[tuple[str, str], dict[int, Mapping[str, Any]]] = {}
    for r in rows:
        by_clip.setdefault((r["ask"], r["clip_id"]), {})[int(r["t_ms"])] = r
    state_obs: dict[str, list[Obs]] = {n: [] for n in ASKS}
    raw_obs: dict[str, list[Obs]] = {n: [] for n in ASKS}
    for cid in clips:
        meta = json.loads((work / "beats" / cid / "meta.json").read_text())
        t_ms: list[int] = meta["t_ms"]
        hold = int(meta["hold_ms"])
        readings = {
            name: [
                reading_of(by_clip[(name, cid)][t], specs[name])
                if t in by_clip.get((name, cid), {})
                else None
                for t in t_ms
            ]
            for name in ASKS
        }
        states = replay_asks(specs, readings, meta["changes"], t_ms)
        for name in ASKS:
            last_raw = "waiting"
            for i, t in enumerate(t_ms):
                row = by_clip.get((name, cid), {}).get(t)
                if row is not None:
                    last_raw = raw_key(row, specs[name])
                frame = min(t // hold, meta["n_frames"] - 1)
                tr = truth.get(cid, {}).get(frame, {}).get(name)
                if tr is None:
                    continue
                end = i + 1 == len(t_ms) or min(t_ms[i + 1] // hold, meta["n_frames"] - 1) != frame
                state_obs[name].append(Obs(cid, frame, tr, states[name][i], end))
                raw_obs[name].append(Obs(cid, frame, tr, last_raw, end))
    return state_obs, raw_obs


def still_observations(
    rows: Sequence[Mapping[str, Any]],
    truth: Mapping[str, Mapping[int, Mapping[str, str]]],
    clips: Sequence[str],
) -> dict[str, list[Obs]]:
    from openspan03.domain.ask_rules import heuristic_spec

    specs = {name: heuristic_spec(q) for name, q in ASKS.items()}
    out: dict[str, list[Obs]] = {n: [] for n in ASKS}
    for r in rows:
        if r["clip_id"] not in clips:
            continue
        tr = truth.get(r["clip_id"], {}).get(int(r["frame"]), {}).get(r["ask"])
        if tr is not None:
            out[r["ask"]].append(
                Obs(r["clip_id"], int(r["frame"]), tr, raw_key(r, specs[r["ask"]]), True)
            )
    return out


def summarise(name: str, obs: Sequence[Obs], ask: str, scope: str, run: str) -> dict[str, Any]:
    exact_acc, e_lo, e_hi = clip_bootstrap(obs, exact)
    row: dict[str, Any] = {
        "run": run,
        "ask": ask,
        "reading": name,
        "scope": scope,
        "clips": len({o.clip_id for o in obs}),
        "n": len(obs),
        "exact": round(100 * exact_acc, 1),
        "exact_lo": round(100 * e_lo, 1),
        "exact_hi": round(100 * e_hi, 1),
    }
    if ask == "count":
        w, w_lo, w_hi = clip_bootstrap(obs, within_one)
        row |= {
            "within1": round(100 * w, 1),
            "within1_lo": round(100 * w_lo, 1),
            "within1_hi": round(100 * w_hi, 1),
        }
    return row


def report_cmd(args: argparse.Namespace) -> int:
    """Tables of one run pair (same server setting): rows are `--rows` files of `run`
    (loop) and, optionally, `--stills` files; writes the summary and per-clip CSVs."""
    import csv

    work = Path(args.work)
    truth = frame_truth(load_labels(scenarios=["wildlife"]))
    all_clips = sorted(truth)
    scopes = {"report half": [c for c in all_clips if is_report(c)], "all 33 clips": all_clips}
    rows = load_rows([Path(p) for p in args.rows.split(",")])
    stills = load_rows([Path(p) for p in args.stills.split(",")]) if args.stills else []
    summary: list[dict[str, Any]] = []
    per_clip: list[dict[str, Any]] = []
    for scope, clips in scopes.items():
        have = {r["clip_id"] for r in rows}
        use = [c for c in clips if c in have]
        state, raw = loop_observations(work, rows, truth, use)
        for ask in ASKS:
            first = [o for o in raw[ask] if o.frame >= 0]
            summary.append(
                summarise("state, every beat of the hold", state[ask], ask, scope, args.run)
            )
            summary.append(
                summarise(
                    "state, last beat of the hold",
                    [o for o in state[ask] if o.last],
                    ask,
                    scope,
                    args.run,
                )
            )
            summary.append(summarise("single answer, every beat", first, ask, scope, args.run))
        if stills:
            st = still_observations(stills, truth, use)
            for ask in ASKS:
                summary.append(summarise("single frame, full size", st[ask], ask, scope, args.run))
        if scope == "report half":
            by = {(a, o.clip_id, o.frame): o for a in ASKS for o in state[a] if o.last}
            stl = (
                {
                    (a, o.clip_id, o.frame): o
                    for a, v in still_observations(stills, truth, use).items()
                    for o in v
                }
                if stills
                else {}
            )
            for cid in use:
                for frame, tr in sorted(truth[cid].items()):
                    row: dict[str, Any] = {"run": args.run, "clip": cid, "frame": frame}
                    for a in ASKS:
                        row[f"{a}_truth"] = tr.get(a, "")
                        o = by.get((a, cid, frame))
                        row[f"{a}_state_at_end"] = o.got if o else ""
                        s1 = stl.get((a, cid, frame))
                        row[f"{a}_single_full"] = s1.got if s1 else ""
                    per_clip.append(row)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    for fname, data in (
        (f"wildlife-loop-{args.run}.csv", summary),
        (f"wildlife-loop-clips-{args.run}.csv", per_clip),
    ):
        if data:
            with (out_dir / fname).open("w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(
                    f,
                    fieldnames=list(dict.fromkeys(k for r in data for k in r)),
                    lineterminator="\n",
                )
                w.writeheader()
                w.writerows(data)
    for r in summary:
        print(r)
    return 0


# --- main -----------------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="spanbench.loop", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prepare", help="slideshow clips and their 5 fps beats (product source)")
    p.add_argument("--bench-root", required=True)
    p.add_argument("--work", required=True)
    p.add_argument("--hold-s", type=float, default=HOLD_S)
    p.add_argument(
        "--max-side", type=int, default=448, help="long side of the beats (product: 448)"
    )
    for name in ("run", "stills"):
        p = sub.add_parser(name)
        p.add_argument("--work", required=True)
        p.add_argument("--bench-root", default="")
        p.add_argument("--url", default=os.environ.get("OPENSPAN03_FAST_URL"))
        p.add_argument("--key-file", default=os.environ.get("OPENSPAN03_INFERENCE_KEY_FILE"))
        p.add_argument("--run", required=True)
        p.add_argument("--out", required=True)
        p.add_argument("--report-only", action="store_true")
        p.add_argument("--clips", default="")
        p.add_argument("--max-seconds", type=float, default=0, help="stop after this long")
    p = sub.add_parser("report", help="replay the loop over saved rows and score it")
    p.add_argument("--work", required=True)
    p.add_argument("--run", required=True, help="label of this setting, e.g. d4b256")
    p.add_argument("--rows", required=True, help="comma-separated loop row files")
    p.add_argument("--stills", default="", help="comma-separated still row files")
    p.add_argument("--out-dir", required=True)
    args = parser.parse_args(argv)
    if args.cmd == "prepare":
        return prepare_cmd(args)
    if args.cmd == "report":
        return report_cmd(args)
    if not args.url:
        parser.error("--url or OPENSPAN03_FAST_URL is required")
    return run_cmd(args) if args.cmd == "run" else stills_cmd(args)


if __name__ == "__main__":
    raise SystemExit(main())
