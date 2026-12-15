"""Event-level report: product state machine over the stored per-beat answers.

    python -m spanbench.events_report --frames FRAMES --results DIR --runs a,b,... \
        [--paired zwz:base] [--csv-dir docs/benchmarks/data] [--fa-run RUN]

Reads the beat plans (FRAMES/<clip>/meta.json), the raw rows of each run
(DIR/<run>.jsonl, written by spanbench.events_runner) and the interval labels; turns
each row into the product's readout (domain.readout, the server model's profile
temperature, covered-mass floor), replays the state machine (spanbench.events) and
writes one CSV per table. Settings are swept on the tune half only (`--sweep`); the
report half is scored once with the swept choice, the documented setting of the first
event round, `strict` and the product's defaults (`events.PRODUCT`, which is
`HysteresisAggregate()`: the report replays the product's own tracker).
"""

from __future__ import annotations

import argparse
import csv
import itertools
import json
import math
import multiprocessing
import random
import statistics
import sys
from collections.abc import Iterable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from openspan03.domain.readout import Readout
from spanbench import events, metrics
from spanbench.events_runner import clips_of, load_labels, load_meta

CELL_ASKS: dict[str, tuple[str, ...]] = {
    "security": ("incident", "class"),
    "robot": ("gripper", "in"),
}
# Swept on the tune half. Beyond the edges of the first round's grid: exit_p down to 0.02,
# exit durations up to 20 s (the first round's longest, 10 readings at 2 Hz, is 4.5 s), enter
# counts 1-3, a confidence floor on the yes/no pair, with and without a short moving average.
GRID: dict[str, Sequence[Any]] = {
    "enter_p": (0.5, 0.6, 0.7, 0.8),
    "abstain_below": (0.5, 0.55, 0.65),
    "exit_p": (0.02, 0.05, 0.1, 0.2, 0.3),
    "exit_s": (1.0, 2.0, 3.0, 4.5, 6.0, 8.0, 12.0, 20.0),
    "enter_beats": (1, 2, 3),
    "ma": (1, 3),
}
# The setting of the first event round (docs/benchmarks/phase0-events.md): enter on one
# reading at p(yes) >= 0.5, off after 10 readings in a row at 2 Hz (4.5 s) at p(yes) <= 0.1.
DOCUMENTED = events.Setting(enter_p=0.5, exit_p=0.1, enter_beats=1, exit_s=4.5)
STRICT = events.Setting(sensitivity="strict")
# Readings per second a stream really gets (idle GPU, one stream, Decision-4B @256: 2.6 with one
# ask per beat, 2.0 with two, 1.4 with four, 0.9 with eight; @512: 1.5 / 1.3 / 1.0 / 0.7), made
# by keeping a share of the saved 2 Hz rows: (keep, period) of the due beats.
RATES: tuple[tuple[int, int], ...] = ((1, 1), (2, 3), (1, 2), (1, 3))
# Balanced accuracies within this of the best count as tied; the tie goes to the setting
# with fewer false alarms per hour, then fewer flips.
TIE = 0.005
FAMILIES: dict[str, tuple[str, str]] = {  # name -> (cell, ask)
    "security incident": ("security", "incident"),
    "security class": ("security", "class"),
    "robot gripper": ("robot", "gripper"),
    "robot object in container": ("robot", "in"),
}
CI_METRICS = ("acc_state", "bal_state", "acc_raw", "bal_raw", "recall_any", "recall_50", "fa_per_h")


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def grid() -> list[events.Setting]:
    out = []
    for ep, floor, xp, xs, eb, ma in itertools.product(*GRID.values()):
        if xp < ep:
            out.append(
                events.Setting(
                    enter_p=ep, exit_p=xp, enter_beats=eb, exit_s=xs, ma=ma, abstain_below=floor
                )
            )
    return out


# --- rows -> answers -----------------------------------------------------------------------


def readout_of(row: dict[str, Any]) -> tuple[Readout, bool]:
    """The product's readout of a saved row (the server model's profile temperature) and
    whether too little of the probability mass was read (the covered-mass floor)."""
    from openspan03.adapters.inference.prompts import profile_for
    from openspan03.domain.readout import readout_from_logprobs

    profile = profile_for(str(row.get("model", "")))
    readout = readout_from_logprobs(
        row["tokens"], row["labels"], temperature=profile.temperature("bool")
    )
    return readout, readout.covered_mass < profile.min_covered_mass


def to_answer(row: dict[str, Any]) -> events.Answer:
    readout, low_mass = readout_of(row)
    keyed = {k: readout.probs[lb] for lb, k in zip(row["labels"], row["keys"], strict=True)}
    return events.answer_from_probs(keyed, low_mass=low_mass)


def load_run(path: Path) -> dict[tuple[str, int], events.Answer]:
    out: dict[tuple[str, int], events.Answer] = {}
    with path.open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                row = json.loads(line)
                out[(row["label_id"], int(row["t_ms"]))] = to_answer(row)
    return out


def load_tokens(path: Path) -> list[dict[str, Any]]:
    """prompt_n / cache_n of every row, with the ask's position within its beat."""
    with path.open(encoding="utf-8") as f:
        rows = [json.loads(line) for line in f if line.strip()]
    first: dict[tuple[str, int], str] = {}
    for r in rows:
        first.setdefault((r["clip_id"], int(r["t_ms"])), r["label_id"])
    return [
        {
            "pos": "first" if first[(r["clip_id"], int(r["t_ms"]))] == r["label_id"] else "later",
            "prompt_n": r.get("prompt_n"),
            "cache_n": r.get("cache_n"),
        }
        for r in rows
    ]


# --- scoring -------------------------------------------------------------------------------


class Scorer:
    """Labels of one cell grouped by clip, with their beats and one run's answers."""

    def __init__(
        self,
        labels: Sequence[dict[str, Any]],
        metas: dict[str, dict[str, Any]],
        answers: dict[tuple[str, int], events.Answer],
    ) -> None:
        self.clips: list[
            tuple[list[dict[str, Any]], list[int], list[int], dict[str, list[events.Answer | None]]]
        ] = []
        self.missing = 0
        for cid, group in clips_of(labels).items():
            meta = metas[cid]
            t_ms = meta["t_ms"]
            ans = {lb["id"]: [answers.get((lb["id"], t)) for t in t_ms] for lb in group}
            if all(a is None for v in ans.values() for a in v):
                continue
            self.clips.append((list(group), t_ms, meta["changes"], ans))

    @property
    def items(self) -> list[Any]:
        return self.clips

    def abstain_rate(self, setting: events.Setting) -> float:
        """Share of the asked beats' answers with no information for the product."""
        got = [a for _, _, _, ans in self.clips for v in ans.values() for a in v if a is not None]
        if not got:
            return math.nan
        return sum(1 for a in got if not events.informative(a, setting)) / len(got)

    def scores(self, setting: events.Setting | None) -> list[events.ClipScore]:
        """setting None: the raw single-frame answer as the state (no debouncing).

        The asks of a clip run in one replayed stream (they are evaluated together).
        The raw answer of a beat is the model's answer on the latest asked beat."""
        out = []
        missing = 0
        for group, t_ms, masks, ans in self.clips:
            replay = None if setting is None else events.replay_clip(ans, masks, t_ms, setting)
            if replay is not None:
                missing += replay.missing
            for lb in group:
                raws = events.latest_raw(ans[lb["id"]])
                if replay is None:
                    states = ["on" if r == "yes" else "off" for r in raws]
                else:
                    states = replay.states[lb["id"]]
                out.append(
                    replace(
                        events.score_clip(lb, t_ms, states, raws), extra={"ask": str(lb["ask"])}
                    )
                )
        self.missing = missing
        return out


Group = tuple[str, str]  # (cell, ask or "all")
SweepRow = tuple[events.Setting, dict[Group, dict[str, float]]]
_SCORERS: dict[str, Scorer] = {}  # set before the pool forks


def _evaluate(setting: events.Setting) -> SweepRow:
    out: dict[Group, dict[str, float]] = {}
    for cell, scorer in _SCORERS.items():
        scores = scorer.scores(setting)
        out[(cell, "all")] = events.metrics(scores)
        for ask in CELL_ASKS[cell]:
            out[(cell, ask)] = events.metrics([x for x in scores if x.extra.get("ask") == ask])
    return setting, out


def sweep(scorers: dict[str, Scorer], settings: Sequence[events.Setting], jobs: int) -> list[SweepRow]:
    """Every setting's tune-half metrics per cell and per ask (the asks of a clip replay in
    one stream, as in the product). `jobs` worker processes (forked: they share the rows)."""
    _SCORERS.clear()
    _SCORERS.update(scorers)
    if jobs <= 1:
        return [_evaluate(s) for s in settings]
    with multiprocessing.get_context("fork").Pool(jobs) as pool:
        return pool.map(_evaluate, settings, chunksize=8)


def _mean(values: Iterable[float]) -> float:
    vals = [v for v in values if not math.isnan(v)]
    return sum(vals) / len(vals) if vals else math.nan


def objective(row: SweepRow, groups: Sequence[Group]) -> tuple[float, float, float]:
    """(balanced frame accuracy of the state, false alarms per hour, flips per hour), each
    the mean over the groups (cells or asks), the groups weighing the same."""
    m = row[1]
    return (
        _mean(m[g]["bal_state"] for g in groups),
        _mean(m[g]["fa_per_h"] for g in groups),
        _mean(m[g]["flips_per_h"] for g in groups),
    )


def rank(rows: Sequence[SweepRow], groups: Sequence[Group]) -> list[SweepRow]:
    """Best first: the highest balanced accuracy; settings within TIE of it are tied and
    ordered by fewer false alarms per hour, then fewer flips; the rest by balanced accuracy."""
    scored = [(r, objective(r, groups)) for r in rows]
    best = max(o[0] for _, o in scored if not math.isnan(o[0]))
    tied = sorted((x for x in scored if x[1][0] >= best - TIE), key=lambda x: (x[1][1], x[1][2], -x[1][0]))
    rest = sorted((x for x in scored if x[1][0] < best - TIE), key=lambda x: -x[1][0])
    return [r for r, _ in (*tied, *rest)]


def with_ci(scores: Sequence[events.ClipScore], n_boot: int, seed: int) -> dict[str, Any]:
    m: dict[str, Any] = dict(events.metrics(scores))
    m["clips"] = len({s.clip_id for s in scores})
    for name in CI_METRICS:
        lo, hi = events.bootstrap(scores, name, n=n_boot, seed=seed)
        m[f"{name}_lo"], m[f"{name}_hi"] = lo, hi
    return m


# --- paired comparison on the same beats -------------------------------------------------


def paired_raw(
    labels: Sequence[dict[str, Any]],
    metas: dict[str, dict[str, Any]],
    a: dict[tuple[str, int], events.Answer],
    b: dict[tuple[str, int], events.Answer],
    n_boot: int,
    seed: int,
) -> dict[str, Any]:
    """Single-frame correctness of two runs on the beats both answered (frame truth from
    the intervals). McNemar treats beats as independent (they are not at 5 fps); the
    clip bootstrap of the difference is the honest interval."""
    per_clip: dict[str, list[tuple[bool, bool]]] = {}
    for lb in labels:
        for t in metas[lb["clip_id"]]["t_ms"]:
            truth = events.truth_at(lb, t)
            ka = a.get((lb["id"], t))
            kb = b.get((lb["id"], t))
            if truth is None or ka is None or kb is None:
                continue
            per_clip.setdefault(lb["clip_id"], []).append((ka.raw() == truth, kb.raw() == truth))
    pairs = [p for v in per_clip.values() for p in v]
    if not pairs:
        return {}
    only_a = sum(1 for x, y in pairs if x and not y)
    only_b = sum(1 for x, y in pairs if y and not x)
    acc_a = sum(x for x, _ in pairs) / len(pairs)
    acc_b = sum(y for _, y in pairs) / len(pairs)
    rng = random.Random(seed)
    clips = list(per_clip.values())
    diffs = []
    for _ in range(n_boot):
        sample = [p for _ in clips for p in rng.choice(clips)]
        diffs.append((sum(y for _, y in sample) - sum(x for x, _ in sample)) / len(sample))
    diffs.sort()
    return {
        "clips": len(per_clip),
        "beats": len(pairs),
        "acc_a": acc_a,
        "acc_b": acc_b,
        "diff_b_minus_a": acc_b - acc_a,
        "diff_lo": diffs[int(0.025 * (n_boot - 1))],
        "diff_hi": diffs[int(0.975 * (n_boot - 1))],
        "only_a": only_a,
        "only_b": only_b,
        "mcnemar_p_beats": metrics.mcnemar_p(only_a, only_b),
    }


# --- output --------------------------------------------------------------------------------


def write_csv(path: Path, rows: Sequence[dict[str, Any]]) -> None:
    if not rows:
        return
    keys: list[str] = []
    for r in rows:
        keys += [k for k in r if k not in keys]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=keys, lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow({k: (f"{v:.4f}" if isinstance(v, float) else v) for k, v in r.items()})


def label_summary(
    labels: Sequence[dict[str, Any]], metas: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    rows = []
    for cell, half in itertools.product(CELL_ASKS, ("tune", "report", "all")):
        sel = [lb for lb in labels if lb["cell"] == cell and (half == "all" or lb["split"] == half)]
        for ask in ("all", *CELL_ASKS[cell]):
            s2 = [lb for lb in sel if ask == "all" or lb["ask"] == ask]
            if not s2:
                continue

            def beats_in(lb: dict[str, Any], key: str) -> int:
                return sum(1 for t in metas[lb["clip_id"]]["t_ms"] if events._inside(lb[key], t))

            rows.append(
                {
                    "cell": cell,
                    "half": half,
                    "ask": ask,
                    "clips": len({lb["clip_id"] for lb in s2}),
                    "new_clips": len({lb["clip_id"] for lb in s2 if not lb["in_frame_labels"]}),
                    "positive_intervals": sum(len(lb["positives"]) for lb in s2),
                    "positive_min": sum(beats_in(lb, "positives") for lb in s2)
                    * events.BEAT_MS
                    / 60000,
                    "negative_min": sum(beats_in(lb, "negatives") for lb in s2)
                    * events.BEAT_MS
                    / 60000,
                    "beats": sum(len(metas[lb["clip_id"]]["t_ms"]) for lb in s2),
                }
            )
    return rows


def _pct(v: float) -> str:
    return "-" if v is None or (isinstance(v, float) and math.isnan(v)) else f"{100 * v:.1f}"


def _ci(r: dict[str, Any], k: str, pct: bool = True) -> str:
    f = _pct if pct else (lambda v: "-" if math.isnan(v) else f"{v:.1f}")
    lo, hi = r.get(f"{k}_lo", math.nan), r.get(f"{k}_hi", math.nan)
    if math.isnan(lo):
        return f(r[k])
    return f"{f(r[k])} ({f(lo)}-{f(hi)})"


def md_cells(rows: Sequence[dict[str, Any]], cell: str) -> str:
    head = (
        "| run | ask | half | state | frame acc (95% CI) | balanced acc | events found, any "
        "(95% CI) | found, >= 50 % | delay median / p90 s | false alarms / h (95% CI) | "
        "flips / h | events | negative h | abstained % |\n"
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"
    )
    out = [head]
    for r in rows:
        if r["cell"] != cell:
            continue
        out.append(
            f"| {r['run']} | {r['ask']} | {r['half']} | {r['state']} | {_ci(r, 'acc_state')} | "
            f"{_ci(r, 'bal_state')} | {_ci(r, 'recall_any')} | {_ci(r, 'recall_50')} | "
            f"{r['delay_median_s']:.1f} / {r['delay_p90_s']:.1f} | {_ci(r, 'fa_per_h', False)} | "
            f"{r['flips_per_h']:.0f} | {int(r['events'])} | {r['neg_h']:.2f} | "
            f"{_pct(r['abstain_rate'])} |"
        )
    return "\n".join(out)


def md_families(rows: Sequence[dict[str, Any]]) -> str:
    out = [
        "| family | state: setting | frame acc | balanced | incidents found | false alarms / h |",
        "|---|---|---|---|---|---|",
    ]
    for r in rows:
        out.append(
            f"| {r['family']} | {r['state']}: {r['setting']} | {_ci(r, 'acc_state')} | "
            f"{_ci(r, 'bal_state')} | {_ci(r, 'recall_any')} % | {_ci(r, 'fa_per_h', False)} |"
        )
    return "\n".join(out)


def md_table(rows: Sequence[dict[str, Any]]) -> str:
    if not rows:
        return ""
    keys = list(rows[0])
    out = ["| " + " | ".join(keys) + " |", "|" + "---|" * len(keys)]
    for r in rows:
        cells = [f"{v:.3f}" if isinstance(v, float) else str(v) for v in r.values()]
        out.append("| " + " | ".join(cells) + " |")
    return "\n".join(out)


def fill_doc(path: Path, tables: dict[str, str]) -> None:
    text = path.read_text(encoding="utf-8")
    for name, body in tables.items():
        start, end = f"<!-- T:{name} -->", "<!-- /T -->"
        i = text.find(start)
        if i < 0:
            continue
        j = text.find(end, i)
        text = text[: i + len(start)] + "\n" + body + "\n" + text[j:]
    path.write_text(text, encoding="utf-8")


TEXT_COLUMNS = ("run", "cell", "ask", "half", "state", "setting")


def read_legacy(path: Path) -> list[dict[str, Any]]:
    """The rows of the first event round that the product tracker can no longer reproduce
    (the old defaults and the old choice), kept as they were measured."""
    rows = []
    with path.open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["state"] not in ("product default", "chosen") or r["ask"].endswith("new clips"):
                continue
            row: dict[str, Any] = {}
            for k, v in r.items():
                try:
                    row[k] = v if k in TEXT_COLUMNS else float(v)
                except ValueError:
                    row[k] = v
            row["state"] = (
                "before fix: product default" if r["state"] == "product default" else "before fix: chosen"
            )
            rows.append(row)
    return rows


def candidates(chosen: events.Setting | None) -> list[tuple[str, events.Setting | None]]:
    out: list[tuple[str, events.Setting | None]] = [("single-frame", None)]
    if DOCUMENTED != events.PRODUCT:
        out.append(("documented setting", DOCUMENTED))
    out += [("product default (after fix)", events.PRODUCT), ("strict", STRICT)]
    if chosen is not None and chosen not in (DOCUMENTED, events.PRODUCT):
        out.append(("swept choice", chosen))
    return out


def metric_row(m: dict[str, Any]) -> dict[str, Any]:
    keys = ("bal_state", "acc_state", "recall_any", "fa_per_h", "flips_per_h", "delay_median_s")
    return {k: m[k] for k in keys}


def sweep_tables(
    rows: Sequence[SweepRow], run: str
) -> tuple[list[dict[str, Any]], dict[str, events.Setting]]:
    """Top settings pooled over the cells, per cell and per ask family; and each family's
    best setting."""
    out: list[dict[str, Any]] = []
    cells = [(c, "all") for c in CELL_ASKS]
    scopes: dict[str, list[Group]] = {"both cells": cells}
    scopes.update({c: [(c, "all")] for c in CELL_ASKS})
    scopes.update({fam: [g] for fam, g in FAMILIES.items()})
    best: dict[str, events.Setting] = {}
    for scope, groups in scopes.items():
        ranked = rank(rows, groups)
        if scope in FAMILIES:
            best[scope] = ranked[0][0]
        position = {r[0]: i + 1 for i, r in enumerate(ranked)}
        for i, r in enumerate(ranked[:5]):
            bal, fa, flips = objective(r, groups)
            out.append(
                {"run": run, "scope": scope, "rank": i + 1, "setting": r[0].name(), "bal_state": bal,
                 "fa_per_h": fa, "flips_per_h": flips, "recall_any": _mean(r[1][g]["recall_any"] for g in groups),
                 "acc_state": _mean(r[1][g]["acc_state"] for g in groups)}
            )  # fmt: skip
        for name, setting in (("documented", DOCUMENTED), ("product default", events.PRODUCT)):
            if setting in position:
                bal, fa, flips = objective(next(r for r in ranked if r[0] == setting), groups)
                out.append(
                    {"run": run, "scope": scope, "rank": position[setting], "setting": f"{name}: {setting.name()}",
                     "bal_state": bal, "fa_per_h": fa, "flips_per_h": flips, "recall_any": math.nan, "acc_state": math.nan}
                )  # fmt: skip
    return out, best


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="spanbench.events_report", description=__doc__)
    ap.add_argument("--frames", required=True)
    ap.add_argument("--results", required=True)
    ap.add_argument("--runs", required=True, help="run names (files DIR/<run>.jsonl)")
    ap.add_argument("--paired", default="", help="B:A pairs, comma separated (B vs A)")
    ap.add_argument("--csv-dir", default="")
    ap.add_argument("--boot", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--fa-run", default="", help="list the false alarms of this run (report half)")
    ap.add_argument("--sweep", action="store_true", help="sweep the grid on the tune half")
    ap.add_argument("--sweep-run", default="", help="run to sweep and score families on (first run)")
    ap.add_argument("--jobs", type=int, default=3, help="worker processes for the sweep")
    ap.add_argument("--legacy-csv", default="", help="events-cells.csv of the first round")
    ap.add_argument("--doc", default="", help="markdown file whose <!-- T:name --> blocks to fill")
    args = ap.parse_args(argv)
    frames, results = Path(args.frames), Path(args.results)
    labels = load_labels()
    metas = {cid: load_meta(frames, cid) for cid in clips_of(labels)}
    runs = args.runs.split(",")
    answers = {r: load_run(results / f"{r}.jsonl") for r in runs}
    main_run = args.sweep_run or runs[0]
    legacy = read_legacy(Path(args.legacy_csv)) if args.legacy_csv else []
    cells_rows: list[dict[str, Any]] = []
    sweep_rows: list[dict[str, Any]] = []
    family_rows: list[dict[str, Any]] = []
    fa_rows: list[dict[str, Any]] = []
    chosen: events.Setting | None = None
    family_best: dict[str, events.Setting] = {}
    if args.sweep:
        tune = {
            cell: Scorer(
                [lb for lb in labels if lb["cell"] == cell and lb["split"] == "tune"],
                metas,
                answers[main_run],
            )
            for cell in CELL_ASKS
        }
        settings = grid()
        log(f"{len(settings)} settings in the grid, {args.jobs} jobs")
        rows = sweep(tune, settings, args.jobs)
        sweep_rows, family_best = sweep_tables(rows, main_run)
        chosen = rank(rows, [(c, "all") for c in CELL_ASKS])[0][0]
        log(f"swept choice (both cells, tune half): {chosen.name()}")
        for fam, st in family_best.items():
            log(f"  best for {fam}: {st.name()}")
    cands = candidates(chosen)
    for run, cell in itertools.product(runs, CELL_ASKS):
        cell_labels = [lb for lb in labels if lb["cell"] == cell]
        for half, ask in itertools.product(("tune", "report"), ("all", *CELL_ASKS[cell])):
            if run != main_run and half == "tune":
                continue
            sel = [
                lb
                for lb in cell_labels
                if lb["split"] == half and (ask == "all" or lb["ask"] == ask)
            ]
            sc = Scorer(sel, metas, answers[run])
            if not sc.items:
                continue
            for kind, setting in cands:
                scores = sc.scores(setting)
                m = with_ci(scores, args.boot, args.seed)
                cells_rows.append(
                    {
                        "run": run,
                        "cell": cell,
                        "ask": ask,
                        "half": half,
                        "state": kind,
                        "setting": "-" if setting is None else setting.name(),
                        "missing_beats": sc.missing,
                        "abstain_rate": sc.abstain_rate(setting or events.PRODUCT),
                        **m,
                    }
                )
                if run == args.fa_run and half == "report" and ask == "all":
                    for x in scores:
                        fa_rows += [
                            {"run": run, "state": kind, "label_id": x.label_id, "t_start_ms": t}
                            for t in x.fa_starts
                        ]
        log(f"{run} {cell}: done")
    for run, cell in itertools.product([r for r in runs if r in ("d4b256", "d4b512")], CELL_ASKS):
        sel = [lb for lb in labels if lb["cell"] == cell and lb["split"] == "report"]
        sc = Scorer(sel, metas, answers[run])
        for keep, period in RATES:
            setting = replace(events.PRODUCT, keep=keep, period=period)
            cells_rows.append(
                {
                    "run": run,
                    "cell": cell,
                    "ask": "all",
                    "half": "report",
                    "state": f"product default (after fix) @{setting.rate_hz:.2f} Hz",
                    "setting": setting.name(),
                    "missing_beats": sc.missing,
                    "abstain_rate": sc.abstain_rate(setting),
                    **with_ci(sc.scores(setting), args.boot, args.seed),
                }
            )
    if family_best:  # per family: the default against the family's own best, report half
        for fam, (cell, ask) in FAMILIES.items():
            sc = Scorer(
                [lb for lb in labels if lb["cell"] == cell and lb["split"] == "report"],
                metas,
                answers[main_run],
            )
            for kind, setting in (
                ("product default (after fix)", events.PRODUCT),
                ("swept choice (both cells)", chosen),
                ("tuned on this family alone", family_best[fam]),
            ):
                if setting is None or (kind != "product default (after fix)" and setting == events.PRODUCT):
                    continue
                sub = [x for x in sc.scores(setting) if x.extra.get("ask") == ask]
                family_rows.append(
                    {"family": fam, "state": kind, "setting": setting.name(),
                     **with_ci(sub, args.boot, args.seed)}
                )  # fmt: skip
    paired_rows: list[dict[str, Any]] = []
    for spec in filter(None, args.paired.split(",")):
        b, a = spec.split(":", 1)
        for cell in CELL_ASKS:
            sel = [
                lb
                for lb in labels
                if lb["cell"] == cell and not lb["in_frame_labels"] and lb["split"] == "report"
            ]
            res = paired_raw(sel, metas, answers[a], answers[b], args.boot, args.seed)
            if res:
                paired_rows.append(
                    {"b": b, "a": a, "cell": cell, "half": "report", "clips_new_only": True, **res}
                )
                for run in (a, b):  # the two runs as the product would use them, same new clips
                    sc = Scorer(sel, metas, answers[run])
                    for kind, setting in (
                        ("single-frame", None),
                        ("product default (after fix)", events.PRODUCT),
                    ):
                        cells_rows.append(
                            {
                                "run": run,
                                "cell": cell,
                                "ask": "all, new clips",
                                "half": "report",
                                "state": kind,
                                "setting": "-" if setting is None else setting.name(),
                                "missing_beats": sc.missing,
                                "abstain_rate": sc.abstain_rate(setting or events.PRODUCT),
                                **with_ci(sc.scores(setting), args.boot, args.seed),
                            }
                        )
    token_rows = []
    for r in runs:
        toks = load_tokens(results / f"{r}.jsonl")
        for pos in ("first", "later"):
            vals = [t["prompt_n"] for t in toks if t["pos"] == pos and t["prompt_n"] is not None]
            cache = [t["cache_n"] for t in toks if t["pos"] == pos and t["cache_n"] is not None]
            if vals:
                token_rows.append(
                    {
                        "run": r,
                        "ask_in_beat": pos,
                        "n": len(vals),
                        "prompt_n_median": statistics.median(vals),
                        "prompt_n_p90": events._quantile(vals, 0.9),
                        "cache_n_median": statistics.median(cache) if cache else math.nan,
                    }
                )
    shown_rows = [*legacy, *cells_rows]
    if args.csv_dir:
        d = Path(args.csv_dir)
        write_csv(d / "events-labels.csv", label_summary(labels, metas))
        write_csv(d / "events-cells.csv", shown_rows)
        write_csv(d / "events-sweep.csv", sweep_rows)
        write_csv(d / "events-families.csv", family_rows)
        write_csv(d / "events-paired.csv", paired_rows)
        write_csv(d / "events-tokens.csv", token_rows)
        write_csv(d / "events-false-alarms.csv", fa_rows)
    if args.doc:
        fill_doc(
            Path(args.doc),
            {
                "labels": md_table(label_summary(labels, metas)),
                "security": md_cells(shown_rows, "security"),
                "robot": md_cells(shown_rows, "robot"),
                "sweep": md_table(sweep_rows),
                "families": md_families(family_rows),
                "paired": md_table(paired_rows),
                "tokens": md_table(token_rows),
            },
        )
    json.dump(
        {
            "chosen": None if chosen is None else chosen.name(),
            "families": {k: v.name() for k, v in family_best.items()},
            "cells": cells_rows,
            "paired": paired_rows,
            "tokens": token_rows,
            "false_alarms": fa_rows,
        },
        sys.stdout,
        indent=1,
        default=str,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
