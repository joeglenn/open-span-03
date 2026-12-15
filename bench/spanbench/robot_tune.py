"""Score stored robot answers on one half (tune) with chosen state-machine settings (bench).

    python -m spanbench.robot_tune --frames F --split tune --ask in \\
        --run base=rows/base.jsonl --run wording=rows/w.jsonl \\
        --setting default --setting 'enter=0.3,exit=0.05' [--confirm base=deep.jsonl]

One row of the table per run x setting: the product's `AskTracker` replays the saved answers of
the ask alone in a stream (`events.replay_clip`), as `events_report` does, and the state is
scored against the interval labels (frame accuracy, balanced accuracy, incidents found, false
alarms per hour of negative footage, delay), with 95 % intervals from resampling whole clips.
`--confirm run=FILE` adds the deep model's verdicts (`spanbench.confirm`) to that run: a change
into `on` that the deep model rejects is rolled back and held for the reject cooldown.
Settings: `default`, `strict`, or `key=value,...` over enter, exit, floor, xs (exit seconds),
eb (enter beats), ma, hz (keep every n-th of 1/2 Hz rows is not offered here: full rows only).
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from spanbench import events
from spanbench.events_report import Scorer, load_run, with_ci
from spanbench.events_runner import load_labels, load_meta

KEYS = {
    "enter": "enter_p",
    "exit": "exit_p",
    "floor": "abstain_below",
    "xs": "exit_s",
    "eb": "enter_beats",
    "ma": "ma",
}


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def load_rows(spec: str) -> dict[tuple[str, int], events.Answer]:
    """One rows file, or several joined with `+` (rows of different asks of one run)."""
    answers: dict[tuple[str, int], events.Answer] = {}
    for path in spec.split("+"):
        answers |= load_run(Path(path))
    return answers


def parse_setting(text: str) -> tuple[str, events.Setting]:
    if text == "default":
        return text, events.PRODUCT
    if text == "strict":
        return text, events.Setting(sensitivity="strict")
    fields: dict[str, Any] = {}
    for part in text.split(","):
        k, v = part.split("=")
        fields[KEYS[k]] = int(v) if k in ("eb", "ma") else float(v)
    return text, replace(events.PRODUCT, **fields)


class ConfirmScorer(Scorer):
    """`Scorer` whose replays ask the deep model's stored verdicts about changes into on."""

    def __init__(self, *args: Any, verdicts: dict[tuple[str, int], bool | None], **kw: Any) -> None:
        super().__init__(*args, **kw)
        self.verdicts = verdicts

    def scores(self, setting: events.Setting | None) -> list[events.ClipScore]:
        from dataclasses import replace as rep

        out = []
        for group, t_ms, masks, ans in self.clips:

            def confirm(aid: str, i: int, state: str, t_ms: Sequence[int] = t_ms) -> bool | None:
                return self.verdicts.get((aid, t_ms[i]))

            replay = (
                None
                if setting is None
                else events.replay_clip(ans, masks, t_ms, setting, confirm=confirm)
            )
            for lb in group:
                raws = events.latest_raw(ans[lb["id"]])
                states = (
                    ["on" if r == "yes" else "off" for r in raws]
                    if replay is None
                    else replay.states[lb["id"]]
                )
                out.append(
                    rep(events.score_clip(lb, t_ms, states, raws), extra={"ask": str(lb["ask"])})
                )
        return out


def paired_diff(
    a: Sequence[events.ClipScore], b: Sequence[events.ClipScore], metric: str, n: int, seed: int = 0
) -> tuple[float, float, float]:
    """b minus a on one metric with a 95 % interval from resampling whole clips (the same
    clips for both runs): (difference, lo, hi)."""
    import random

    ids = sorted({s.clip_id for s in a})
    by_a = {c: [s for s in a if s.clip_id == c] for c in ids}
    by_b = {c: [s for s in b if s.clip_id == c] for c in ids}

    def diff(sample: Sequence[str]) -> float:
        ma = events.metrics([s for c in sample for s in by_a[c]])[metric]
        mb = events.metrics([s for c in sample for s in by_b[c]])[metric]
        return float(mb - ma)

    point = diff(ids)
    rng = random.Random(seed)
    vals = sorted(v for v in (diff([rng.choice(ids) for _ in ids]) for _ in range(n)) if v == v)
    return point, vals[int(0.025 * (len(vals) - 1))], vals[int(0.975 * (len(vals) - 1))]


def row_of(run: str, ask: str, name: str, m: dict[str, Any]) -> dict[str, Any]:
    def pct(key: str) -> float:
        return round(100 * m[key], 1)

    def ci(key: str, scale: float = 100) -> str:
        return f"{scale * m[key + '_lo']:.1f}-{scale * m[key + '_hi']:.1f}"

    return {
        "run": run,
        "ask": ask,
        "setting": name,
        "clips": m["clips"],
        "beats": int(m["beats"]),
        "events": int(m["events"]),
        "acc": pct("acc_state"),
        "acc_ci": ci("acc_state"),
        "balanced": pct("bal_state"),
        "balanced_ci": ci("bal_state"),
        "found": pct("recall_any"),
        "found_ci": ci("recall_any"),
        "fa_per_h": round(m["fa_per_h"], 1),
        "fa_per_h_ci": ci("fa_per_h", 1),
        "false_alarms": int(m["false_alarms"]),
        "neg_h": round(m["neg_h"], 3),
        "delay_median_s": round(m["delay_median_s"], 2),
        "raw_balanced": pct("bal_raw"),
    }


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="spanbench.robot_tune", description=__doc__)
    p.add_argument("--frames", required=True)
    p.add_argument("--split", default="tune", choices=("tune", "report"))
    p.add_argument("--ask", required=True, help="gripper, in or all (both asks in one stream)")
    p.add_argument("--run", action="append", required=True, help="name=rows.jsonl")
    p.add_argument("--setting", action="append", default=[])
    p.add_argument(
        "--confirm-threshold",
        type=float,
        default=None,
        help="reject a change when the deep model's P(A) is under this (not the product's rule)",
    )
    p.add_argument("--confirm", action="append", default=[], help="run=deep.jsonl")
    p.add_argument("--sweep", action="store_true", help="rank the events_report grid (tune half)")
    p.add_argument("--jobs", type=int, default=3)
    p.add_argument("--paired", default="", help="name of the base run: add the paired difference")
    p.add_argument("--boot", type=int, default=1000)
    p.add_argument("--csv", default="")
    args = p.parse_args(argv)
    frames = Path(args.frames)
    labels = [
        lb
        for lb in load_labels(["robot"])
        if lb["split"] == args.split and args.ask in (lb["ask"], "all")
    ]
    metas = {lb["clip_id"]: load_meta(frames, lb["clip_id"]) for lb in labels}
    confirms: dict[str, dict[tuple[str, int], bool | None]] = {}
    for spec in args.confirm:
        name, path = spec.split("=", 1)
        confirms[name] = {
            (r["label_id"], int(r["t_ms"])): (
                r["verdict"]
                if args.confirm_threshold is None or r.get("p_a") is None
                else r["p_a"] >= args.confirm_threshold
            )
            for r in map(json.loads, Path(path).read_text().splitlines())
        }
    base_scores: dict[str, list[events.ClipScore]] = {}
    settings = [parse_setting(s) for s in (args.setting or ([] if args.sweep else ["default"]))]
    out: list[dict[str, Any]] = []
    if args.sweep:
        from spanbench import events_report

        for spec in args.run:
            name, path = spec.split("=", 1)
            scorer = Scorer(labels, metas, load_rows(path))
            rows = events_report.sweep({"robot": scorer}, events_report.grid(), args.jobs)
            ranked = events_report.rank(rows, [("robot", "all")])
            default_rank = next(
                (i + 1 for i, r in enumerate(ranked) if r[0] == events.PRODUCT), None
            )
            log(f"{name} {args.ask}: default ranks {default_rank} of {len(ranked)}")
            for setting in [r[0] for r in ranked[:3]]:
                m = with_ci(scorer.scores(setting), args.boot, 0)
                out.append(row_of(name, args.ask, setting.name(), m))
    for spec in args.run:
        name, path = spec.split("=", 1)
        answers = load_rows(path)
        for sname, setting in settings:
            for conf in [False, True] if name in confirms else [False]:
                scorer: Scorer = (
                    ConfirmScorer(labels, metas, answers, verdicts=confirms[name])
                    if conf
                    else Scorer(labels, metas, answers)
                )
                scores = scorer.scores(setting)
                m = with_ci(scores, args.boot, 0)
                row = row_of(name + ("+deep" if conf else ""), args.ask, sname, m)
                if args.paired:
                    if name == args.paired and not conf:
                        base_scores[sname] = scores
                    elif sname in base_scores:
                        d, lo, hi = paired_diff(base_scores[sname], scores, "bal_state", args.boot)
                        row["d_balanced_vs_base"] = round(100 * d, 1)
                        row["d_balanced_ci"] = f"{100 * lo:.1f} to {100 * hi:.1f}"
                        d, lo, hi = paired_diff(base_scores[sname], scores, "acc_state", args.boot)
                        row["d_acc_vs_base"] = round(100 * d, 1)
                        row["d_acc_ci"] = f"{100 * lo:.1f} to {100 * hi:.1f}"
                out.append(row)
    w = csv.DictWriter(
        sys.stdout, fieldnames=list(dict.fromkeys(k for r in out for k in r)), lineterminator="\n"
    )
    w.writeheader()
    w.writerows(out)
    if args.csv:
        with Path(args.csv).open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(
                f, fieldnames=list(dict.fromkeys(k for r in out for k in r)), lineterminator="\n"
            )
            w.writeheader()
            w.writerows(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
