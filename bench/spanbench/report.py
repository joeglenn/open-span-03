"""spanbench report: tables from the raw JSONL rows written by spanbench.runner.

    PYTHONPATH=backend/src:bench python -m spanbench.report --results DIR [--frames-meta FILE]
        [--csv-dir DIR] [--failures N]

Reads every `<run>.jsonl` in DIR. A run name is `<model>` (default image tokens) or
`<model>@<setting>` (e.g. `qwen3.5-4b@it64`). Prints markdown tables; with --csv-dir also
writes one CSV per table. The answer of each row is read with the product's own
`openspan03.domain.readout.readout_from_logprobs` over the option letters only.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from openspan03.domain.readout import readout_from_logprobs
from spanbench import metrics
from spanbench.prompts import ABSTAIN_KEY
from spanbench.runner import LABELS_DIR, frame_name, load_labels

# Licence of each candidate's weights (from its model card / Hub record). This project allows
# any open-weights licence; this is an information column, not a filter.
LICENCES: dict[str, str] = {
    "qwen3.5-0.8b": "Apache-2.0",
    "qwen3.5-2b": "Apache-2.0",
    "qwen3.5-4b": "Apache-2.0",
    "qwen3.5-2b-pinned": "Apache-2.0",
    "qwen3.5-4b-pinned": "Apache-2.0",
    "qwen3.5-4b-heretic": "Apache-2.0",
    "decision-0.8b": "Apache-2.0",
    "decision-4b": "Apache-2.0",
    "decision-4b-q8": "Apache-2.0",
    "gemma-4-e2b": "Apache-2.0",
    "gemma-4-e4b": "Apache-2.0",
    "gemma-4-26b-a4b": "Apache-2.0",
    "qwen4-35b-a3b": "Apache-2.0",
    "lfm3-vl-2b": "LFM Open License v1.0",
    "h2o-lightning-4b": "Apache-2.0",
    "h2o-native": "Apache-2.0",
    "minicpm-v-4.7-1b": "Apache-2.0",
    "d3-mini": "Apache-2.0",
    "clef-flash": "Apache-2.0",
    "zoomgain-4b": "none stated",
    "zwz2-4b": "Apache-2.0 (GGUF card)",
    "zwz-2b": "Apache-2.0 (GGUF card)",
}

# The three Gate G0 cells: (scenario, ask kind, bar).
GATE_CELLS: tuple[tuple[str, str, float], ...] = (
    ("security", "bool", 0.80),
    ("robot", "bool", 0.80),
    ("wildlife", "choice", 0.60),
)

NIGHT_SAT_MAX = 2.0  # mean saturation (signalstats SATAVG) below this = night IR frame
SMALL_BOX_AREA = 0.0025  # largest animal box under 0.25 % of the frame = small target
# General clips whose people are small in the frame (drone shot, crowded street).
GENERAL_PEOPLE_QUESTIONS = frozenset({"Is there a person?", "How many people are there?"})


@dataclass(slots=True)
class Row:
    run: str
    model: str
    setting: str
    cond: str
    id: str
    scenario: str
    clip_id: str
    kind: str
    frame: str
    question: str
    truth: str
    keys: list[str]
    pred: str
    confidence: float
    covered_mass: float
    probs: list[float]  # in option order
    text: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def correct(self) -> bool:
        return self.pred == self.truth

    @property
    def truth_idx(self) -> int:
        return self.keys.index(self.truth)

    @property
    def pred_idx(self) -> int:
        return self.keys.index(self.pred)


def split_model(run: str) -> tuple[str, str]:
    model, _, setting = run.partition("@")
    return model, setting or "default"


def to_row(raw: dict[str, Any], question: str = "") -> Row:
    readout = readout_from_logprobs(raw["tokens"], raw["labels"])
    keys: list[str] = list(raw["keys"])
    pred = keys[raw["labels"].index(readout.top)]
    model, setting = split_model(raw["run"])
    return Row(
        run=raw["run"],
        model=model,
        setting=setting,
        cond=raw["cond"],
        id=raw["id"],
        scenario=raw["scenario"],
        clip_id=raw["clip_id"],
        kind=raw["kind"],
        frame=raw["frame"],
        question=question,
        truth=raw["truth"],
        keys=keys,
        pred=pred,
        confidence=readout.confidence,
        covered_mass=readout.covered_mass,
        probs=[readout.probs[label] for label in raw["labels"]],
        text=raw.get("text"),
    )


def load_rows(results: Path, questions: dict[str, str] | None = None) -> list[Row]:
    rows: list[Row] = []
    for path in sorted(results.glob("*.jsonl")):
        with path.open(encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    raw = json.loads(line)
                    rows.append(to_row(raw, (questions or {}).get(raw["id"], "")))
    return rows


def calibration_half(clip_id: str) -> int:
    """0 = fit half, 1 = evaluation half; whole clips go to one side."""
    return hashlib.sha256(clip_id.encode()).digest()[0] % 2


def select(rows: Iterable[Row], **where: str) -> list[Row]:
    return [r for r in rows if all(getattr(r, k) == v for k, v in where.items())]


def fit_temperatures(rows: Sequence[Row]) -> dict[tuple[str, str], float]:
    """One temperature per (run, kind), fitted on the fit half of the base condition."""
    out: dict[tuple[str, str], float] = {}
    groups: dict[tuple[str, str], list[Row]] = {}
    for r in rows:
        if r.cond == "base" and calibration_half(r.clip_id) == 0:
            groups.setdefault((r.run, r.kind), []).append(r)
    for key, group in groups.items():
        out[key] = metrics.fit_temperature(
            [metrics.log_row(r.probs) for r in group], [r.truth_idx for r in group]
        )
    return out


def ece_at(rows: Sequence[Row], temperature: float) -> float:
    confs: list[float] = []
    oks: list[bool] = []
    for r in rows:
        p = metrics.softmax_at(metrics.log_row(r.probs), temperature)
        top = max(range(len(p)), key=p.__getitem__)
        confs.append(p[top])
        oks.append(r.keys[top] == r.truth)
    return metrics.expected_calibration_error(confs, oks)


def acc(rows: Sequence[Row]) -> float:
    return metrics.accuracy([r.truth for r in rows], [r.pred for r in rows])


def f1(rows: Sequence[Row]) -> float:
    return metrics.macro_f1([r.truth for r in rows], [r.pred for r in rows])


def cells(rows: Sequence[Row], temps: dict[tuple[str, str], float]) -> list[dict[str, Any]]:
    """Per run x scenario x kind: base accuracy/F1, abstain condition, ECE before/after T."""
    out: list[dict[str, Any]] = []
    keys = sorted({(r.run, r.scenario, r.kind) for r in rows})
    for run, scenario, kind in keys:
        base = select(rows, run=run, scenario=scenario, kind=kind, cond="base")
        if not base:
            continue
        abst = select(rows, run=run, scenario=scenario, kind=kind, cond="abstain")
        held = [r for r in base if calibration_half(r.clip_id) == 1]
        t = temps.get((run, kind), 1.0)
        answered = [r for r in abst if r.pred != ABSTAIN_KEY]
        out.append(
            {
                "run": run,
                "scenario": scenario,
                "kind": kind,
                "n": len(base),
                "accuracy": acc(base),
                "macro_f1": f1(base),
                "n_abstain_cond": len(abst),
                "accuracy_abstain_cond": acc(abst) if abst else math.nan,
                "abstain_rate": metrics.rate([r.pred for r in abst], ABSTAIN_KEY)
                if abst
                else math.nan,
                "accuracy_answered": acc(answered) if answered else math.nan,
                "n_ece": len(held),
                "ece_before": ece_at(held, 1.0) if held else math.nan,
                "temperature": t,
                "ece_after": ece_at(held, t) if held else math.nan,
            }
        )
    return out


def calibration(rows: Sequence[Row], temps: dict[tuple[str, str], float]) -> list[dict[str, Any]]:
    """Per run and ask kind: the fitted temperature and ECE on the held-out half."""
    out: list[dict[str, Any]] = []
    for run, kind in sorted({(r.run, r.kind) for r in rows if r.cond == "base"}):
        base = select(rows, run=run, kind=kind, cond="base")
        held = [r for r in base if calibration_half(r.clip_id) == 1]
        t = temps.get((run, kind), 1.0)
        out.append(
            {
                "run": run,
                "kind": kind,
                "n_fit": len(base) - len(held),
                "n_eval": len(held),
                "temperature": t,
                "ece_before": ece_at(held, 1.0) if held else math.nan,
                "ece_after": ece_at(held, t) if held else math.nan,
                "mean_confidence": sum(r.confidence for r in held) / len(held)
                if held
                else math.nan,
                "accuracy_eval": acc(held) if held else math.nan,
            }
        )
    return out


def paired(rows: Sequence[Row], run_a: str, run_b: str) -> list[dict[str, Any]]:
    """Same labels answered by two runs (base condition): where they differ, per scenario."""
    out: list[dict[str, Any]] = []
    a = {r.id: r for r in select(rows, run=run_a, cond="base")}
    b = {r.id: r for r in select(rows, run=run_b, cond="base")}
    ids = sorted(a.keys() & b.keys())
    for scenario in sorted({a[i].scenario for i in ids}):
        sel = [i for i in ids if a[i].scenario == scenario]
        out.append(
            {
                "scenario": scenario,
                "n": len(sel),
                f"accuracy_{run_a}": acc([a[i] for i in sel]),
                f"accuracy_{run_b}": acc([b[i] for i in sel]),
                "both_right": sum(a[i].correct and b[i].correct for i in sel),
                f"only_{run_a}": sum(a[i].correct and not b[i].correct for i in sel),
                f"only_{run_b}": sum(b[i].correct and not a[i].correct for i in sel),
                "both_wrong": sum(not a[i].correct and not b[i].correct for i in sel),
            }
        )
    return out


def gate_values(rows: Sequence[Row], run: str) -> dict[str, float]:
    sec = select(rows, run=run, scenario="security", kind="bool", cond="base")
    rob = select(rows, run=run, scenario="robot", kind="bool", cond="base")
    wl = select(rows, run=run, scenario="wildlife", kind="choice", cond="base")
    return {
        "security_bool": acc(sec) if sec else math.nan,
        "robot_bool": acc(rob) if rob else math.nan,
        "wildlife_species": acc(wl) if wl else math.nan,
    }


def gate_pass(g: dict[str, float]) -> bool:
    return g["security_bool"] >= 0.80 and g["robot_bool"] >= 0.80 and g["wildlife_species"] >= 0.60


def ranking(rows: Sequence[Row]) -> list[dict[str, Any]]:
    """Runs ranked by the mean of cell accuracies (base condition)."""
    out: list[dict[str, Any]] = []
    for run in sorted({r.run for r in rows}):
        base = select(rows, run=run, cond="base")
        if not base:
            continue
        cell_acc = [
            acc(select(base, scenario=s, kind=k))
            for s, k in sorted({(r.scenario, r.kind) for r in base})
        ]
        g = gate_values(rows, run)
        masses = [r.covered_mass for r in base]
        q05, q50, q95 = metrics.quantiles(masses, [0.05, 0.5, 0.95])
        model, setting = split_model(run)
        out.append(
            {
                "run": run,
                "model": model,
                "setting": setting,
                "licence": LICENCES.get(model, "?"),
                "n": len(base),
                "accuracy_all": acc(base),
                "accuracy_cell_mean": sum(cell_acc) / len(cell_acc),
                **g,
                "gate_g0": gate_pass(g),
                "covered_mass_p05": q05,
                "covered_mass_p50": q50,
                "covered_mass_p95": q95,
                "covered_mass_below_0_5": sum(m < 0.5 for m in masses) / len(masses),
            }
        )
    out.sort(key=lambda d: -d["accuracy_cell_mean"])
    return out


def both_orders_answer(a: Row, b: Row) -> str:
    """Answer key after averaging the key probabilities of two option orders."""
    pa = dict(zip(a.keys, a.probs, strict=True))
    pb = dict(zip(b.keys, b.probs, strict=True))
    return max(pa, key=lambda k: pa[k] + pb.get(k, 0.0))


def position_bias(rows: Sequence[Row]) -> list[dict[str, Any]]:
    """Per run and ask kind: listed order vs a seeded shuffle (no abstain option in either).

    letter_a_excess = share of answers on letter A minus share of truths on letter A;
    for yes/no asks a negative value means the model favours B. both_orders averages
    the key probabilities of the two orders (two requests per answer).
    """
    out: list[dict[str, Any]] = []
    for run, kind in sorted({(r.run, r.kind) for r in rows}):
        base = {r.id: r for r in select(rows, run=run, kind=kind, cond="base")}
        shuf = {r.id: r for r in select(rows, run=run, kind=kind, cond="shuffle")}
        ids = sorted(base.keys() & shuf.keys())
        if not ids:
            continue
        b = [base[i] for i in ids]
        s = [shuf[i] for i in ids]
        both = [both_orders_answer(x, y) for x, y in zip(b, s, strict=True)]
        out.append(
            {
                "run": run,
                "kind": kind,
                "n": len(ids),
                "accuracy_base": acc(b),
                "accuracy_shuffled": acc(s),
                "accuracy_both_orders": metrics.accuracy([r.truth for r in b], both),
                "answer_flip_rate": metrics.flip_rate([r.pred for r in b], [r.pred for r in s]),
                "letter_a_excess_base": metrics.position_pick_excess(
                    [r.pred_idx for r in b], [r.truth_idx for r in b]
                ),
                "letter_a_excess_shuffled": metrics.position_pick_excess(
                    [r.pred_idx for r in s], [r.truth_idx for r in s]
                ),
            }
        )
    return out


def subset_accuracy(
    rows: Sequence[Row], name: str, pred: Callable[[Row], bool]
) -> list[dict[str, Any]]:
    """Base-condition accuracy per run and ask kind on the rows that pred selects."""
    out = []
    for run in sorted({r.run for r in rows}):
        sel = [r for r in select(rows, run=run, cond="base") if pred(r)]
        for kind in sorted({r.kind for r in sel}):
            part = [r for r in sel if r.kind == kind]
            out.append(
                {"run": run, "subset": name, "kind": kind, "n": len(part), "accuracy": acc(part)}
            )
    return out


def frame_subsets(
    labels: Sequence[dict[str, Any]], meta: dict[str, dict[str, float]]
) -> dict[str, set[str]]:
    """Label ids of the small-target subsets: night wildlife, small animals, tiny people."""
    box_area: dict[str, float] = {}
    for lb in labels:
        for x0, y0, x1, y1 in lb.get("boxes") or []:
            name = frame_name(lb)
            box_area[name] = max(box_area.get(name, 0.0), (x1 - x0) * (y1 - y0))
    out: dict[str, set[str]] = {
        "wildlife_night": set(),
        "wildlife_small": set(),
        "general_people": set(),
    }
    for lb in labels:
        name = frame_name(lb)
        if lb["scenario"] == "wildlife":
            if meta.get(name, {}).get("sat", 99.0) < NIGHT_SAT_MAX:
                out["wildlife_night"].add(lb["id"])
            if 0.0 < box_area.get(name, 0.0) < SMALL_BOX_AREA:
                out["wildlife_small"].add(lb["id"])
        if lb["scenario"] == "general" and lb["ask"]["question"] in GENERAL_PEOPLE_QUESTIONS:
            out["general_people"].add(lb["id"])
    return out


def cell_rows(
    rows: Iterable[Row], run: str, scenario: str, kind: str, cond: str = "base"
) -> list[Row]:
    return select(rows, run=run, scenario=scenario, kind=kind, cond=cond)


def gate_table(rows: Sequence[Row], exclude: frozenset[str] = frozenset()) -> list[dict[str, Any]]:
    """Per run: each gate cell with n, accuracy and its 95 % Wilson interval (base condition).

    `exclude` drops label ids (the audited 'label wrong' set) for the adjusted figure.
    """
    out: list[dict[str, Any]] = []
    for run in sorted({r.run for r in rows if r.cond == "base"}):
        model, _ = split_model(run)
        row: dict[str, Any] = {"run": run, "licence": LICENCES.get(model, "?")}
        passes = True
        for scenario, kind, bar in GATE_CELLS:
            sel = [r for r in cell_rows(rows, run, scenario, kind) if r.id not in exclude]
            k = sum(r.correct for r in sel)
            lo, hi = metrics.wilson_interval(k, len(sel))
            name = f"{scenario}_{kind}"
            row[f"{name}_n"] = len(sel)
            row[name] = k / len(sel) if sel else math.nan
            row[f"{name}_ci_lo"] = lo
            row[f"{name}_ci_hi"] = hi
            passes = passes and bool(sel) and k / len(sel) >= bar
        row["gate_g0"] = passes
        out.append(row)
    return out


def _paired_counts(a: Sequence[bool], b: Sequence[bool]) -> dict[str, Any]:
    only_a = sum(x and not y for x, y in zip(a, b, strict=True))
    only_b = sum(y and not x for x, y in zip(a, b, strict=True))
    n = len(a)
    return {
        "n": n,
        "accuracy_a": sum(a) / n if n else math.nan,
        "accuracy_b": sum(b) / n if n else math.nan,
        "delta": (sum(b) - sum(a)) / n if n else math.nan,
        "only_a": only_a,
        "only_b": only_b,
        "p_mcnemar": metrics.mcnemar_p(only_a, only_b),
    }


def paired_cells(rows: Sequence[Row], run_a: str, run_b: str) -> list[dict[str, Any]]:
    """Two runs on the same labels (base): the gate cells and all labels, exact McNemar test."""
    a = {r.id: r for r in select(rows, run=run_a, cond="base")}
    b = {r.id: r for r in select(rows, run=run_b, cond="base")}
    ids = sorted(a.keys() & b.keys())
    cells_: list[tuple[str, list[str]]] = [("all", ids)]
    for scenario, kind, _ in GATE_CELLS:
        cells_.append(
            (
                f"{scenario}_{kind}",
                [i for i in ids if a[i].scenario == scenario and a[i].kind == kind],
            )
        )
    out = []
    for name, sel in cells_:
        out.append(
            {
                "run_a": run_a,
                "run_b": run_b,
                "cell": name,
                **_paired_counts([a[i].correct for i in sel], [b[i].correct for i in sel]),
            }
        )
    return out


def lever_rows(
    rows: Sequence[Row], base_run: str, lever: str, lever_run: str | None = None
) -> list[dict[str, Any]]:
    """Effect of a prompt lever per gate cell, decided on one half and reported on the other.

    lever `both_orders`: base vs the average of the listed and the swapped order (same run,
    `shuffle` condition). Any other lever: base_run vs lever_run on the same labels (base).
    Whole clips go to one half (`calibration_half`): on the fit half the lever is kept for a
    cell only if it does not lower accuracy there; the eval-half numbers are the result.
    """
    base = {r.id: r for r in select(rows, run=base_run, cond="base")}
    if lever == "both_orders":
        shuf = {r.id: r for r in select(rows, run=base_run, cond="shuffle")}
        with_lever = {
            i: both_orders_answer(base[i], shuf[i]) == base[i].truth
            for i in base.keys() & shuf.keys()
        }
        name = lever
    else:
        if lever_run is None:
            raise ValueError("this lever needs a lever run")
        other = {r.id: r for r in select(rows, run=lever_run, cond="base")}
        with_lever = {i: other[i].correct for i in base.keys() & other.keys()}
        name = lever
    out = []
    for scenario, kind, _ in GATE_CELLS:
        ids = sorted(i for i in with_lever if base[i].scenario == scenario and base[i].kind == kind)
        if not ids:
            continue
        halves = {h: [i for i in ids if calibration_half(base[i].clip_id) == h] for h in (0, 1)}
        fit = _paired_counts(
            [base[i].correct for i in halves[0]], [with_lever[i] for i in halves[0]]
        )
        ev = _paired_counts(
            [base[i].correct for i in halves[1]], [with_lever[i] for i in halves[1]]
        )
        whole = _paired_counts([base[i].correct for i in ids], [with_lever[i] for i in ids])
        keep = fit["n"] > 0 and fit["delta"] >= 0.0
        out.append(
            {
                "run": base_run,
                "lever": name,
                "cell": f"{scenario}_{kind}",
                "fit_n": fit["n"],
                "fit_delta": fit["delta"],
                "kept_on_fit": keep,
                "eval_n": ev["n"],
                "eval_without": ev["accuracy_a"],
                "eval_with": ev["accuracy_b"],
                "eval_delta": ev["delta"],
                "eval_only_without": ev["only_a"],
                "eval_only_with": ev["only_b"],
                "eval_p": ev["p_mcnemar"],
                "eval_applied": ev["accuracy_b"] if keep else ev["accuracy_a"],
                "all_n": whole["n"],
                "all_delta": whole["delta"],
                "all_p": whole["p_mcnemar"],
            }
        )
    return out


def label_audit(
    rows: Sequence[Row],
    runs: Sequence[str],
    min_confidence: float = 0.8,
    scenarios: Iterable[str] = ("security", "robot"),
) -> list[dict[str, Any]]:
    """Labels that every one of `runs` answers wrongly with at least min_confidence (base)."""
    wanted = set(scenarios)
    by_run = {run: {r.id: r for r in select(rows, run=run, cond="base")} for run in runs}
    ids = set.intersection(*(set(d) for d in by_run.values())) if by_run else set()
    out = []
    for i in sorted(ids):
        first = by_run[runs[0]][i]
        if first.scenario not in wanted:
            continue
        answers = [by_run[run][i] for run in runs]
        if all(not r.correct and r.confidence >= min_confidence for r in answers):
            out.append(
                {
                    "id": i,
                    "frame": first.frame,
                    "question": first.question,
                    "truth": first.truth,
                    "answers": " / ".join(f"{r.pred} {r.confidence:.2f}" for r in answers),
                }
            )
    return out


def read_ids(path: Path, verdict: str = "label wrong") -> frozenset[str]:
    """Label ids of a CSV with an `id` column; with a `verdict` column only the given verdict."""
    with path.open(encoding="utf-8") as f:
        return frozenset(
            row["id"] for row in csv.DictReader(f) if row.get("verdict", verdict) == verdict
        )


def confusion_table(rows: Sequence[Row]) -> str:
    truths = [r.truth for r in rows]
    preds = [r.pred for r in rows]
    cm = metrics.confusion(truths, preds)
    cols = sorted(set(preds) | set(truths))
    lines = ["| truth \\ answer | " + " | ".join(cols) + " |", "|---" * (len(cols) + 1) + "|"]
    for t in sorted(cm):
        lines.append(f"| {t} | " + " | ".join(str(cm[t].get(c, "")) for c in cols) + " |")
    return "\n".join(lines)


def fmt(v: Any) -> str:
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, float):
        return "-" if math.isnan(v) else f"{v:.3f}"
    return str(v)


def markdown(table: Sequence[dict[str, Any]]) -> str:
    if not table:
        return "(no rows)"
    cols = list(table[0].keys())
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    lines += ["| " + " | ".join(fmt(row[c]) for c in cols) + " |" for row in table]
    return "\n".join(lines)


def write_csv(path: Path, table: Sequence[dict[str, Any]]) -> None:
    if not table:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(table[0].keys()), lineterminator="\n")
        w.writeheader()
        for row in table:
            w.writerow({k: fmt(v) for k, v in row.items()})


def failures(rows: Sequence[Row], run: str, n: int) -> list[dict[str, Any]]:
    """Most confident wrong answers of one run (base condition)."""
    wrong = [r for r in select(rows, run=run, cond="base") if not r.correct]
    wrong.sort(key=lambda r: -r.confidence)
    return [
        {
            "id": r.id,
            "frame": r.frame,
            "question": r.question,
            "truth": r.truth,
            "answer": r.pred,
            "confidence": r.confidence,
        }
        for r in wrong[:n]
    ]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="spanbench.report")
    parser.add_argument("--results", required=True)
    parser.add_argument("--labels-dir", default=str(LABELS_DIR))
    parser.add_argument("--frames-meta", help="meta.json written by `runner frames`")
    parser.add_argument("--csv-dir")
    parser.add_argument("--failures", type=int, default=0, help="list N failures of the best run")
    parser.add_argument("--confusion", help="run whose confusion tables to print")
    parser.add_argument("--paired", nargs=2, metavar=("RUN_A", "RUN_B"), help="compare two runs")
    parser.add_argument("--csv-prefix", default="accuracy-", help="file name prefix of the CSVs")
    parser.add_argument(
        "--paired-list", help="A:B,C:D paired McNemar tests per gate cell (writes `paired`)"
    )
    parser.add_argument(
        "--levers",
        help="BASE:both_orders or BASE:NAME:LEVER_RUN, comma separated (writes `levers`)",
    )
    parser.add_argument("--audit", help="RUN1,RUN2,RUN3: labels all of them get confidently wrong")
    parser.add_argument("--audit-min-conf", type=float, default=0.8)
    parser.add_argument("--exclude", help="CSV of label ids to drop for the adjusted gate table")
    args = parser.parse_args(argv)

    labels = load_labels(Path(args.labels_dir))
    questions = {lb["id"]: lb["ask"]["question"] for lb in labels}
    rows = load_rows(Path(args.results), questions)
    temps = fit_temperatures(rows)
    tables: dict[str, list[dict[str, Any]]] = {
        "ranking": ranking(rows),
        "cells": cells(rows, temps),
        "position": position_bias(rows),
        "calibration": calibration(rows, temps),
        "gate": gate_table(rows),
    }
    if args.exclude:
        tables["gate-adjusted"] = gate_table(rows, read_ids(Path(args.exclude)))
    if args.paired_list:
        tables["paired"] = [
            row
            for pair in args.paired_list.split(",")
            for row in paired_cells(rows, *pair.split(":", 1))
        ]
    if args.levers:
        lever_table: list[dict[str, Any]] = []
        for spec in args.levers.split(","):
            parts = spec.split(":")
            lever_table += lever_rows(
                rows, parts[0], parts[1], parts[2] if len(parts) > 2 else None
            )
        tables["levers"] = lever_table
    if args.audit:
        tables["audit"] = label_audit(rows, args.audit.split(","), args.audit_min_conf)
    if args.frames_meta:
        meta = json.loads(Path(args.frames_meta).read_text())
        subsets = frame_subsets(labels, meta)
        small: list[dict[str, Any]] = []
        for name, ids in subsets.items():
            small += subset_accuracy(rows, name, lambda r, ids=ids: r.id in ids)
        tables["subsets"] = small
    for name, table in tables.items():
        print(f"\n## {name}\n\n{markdown(table)}")
        if args.csv_dir:
            write_csv(Path(args.csv_dir) / f"{args.csv_prefix}{name}.csv", table)
    if args.confusion:
        for scenario, kind in sorted({(r.scenario, r.kind) for r in rows}):
            sel = select(rows, run=args.confusion, scenario=scenario, kind=kind, cond="base")
            if sel and kind != "bool":
                print(
                    f"\n### confusion {args.confusion} {scenario} {kind}\n\n{confusion_table(sel)}"
                )
    if args.paired:
        table = paired(rows, *args.paired)
        print(f"\n## paired {args.paired[0]} vs {args.paired[1]}\n\n{markdown(table)}")
        if args.csv_dir:
            write_csv(Path(args.csv_dir) / "accuracy-paired.csv", table)
    if args.failures and tables["ranking"]:
        best = tables["ranking"][0]["run"]
        print(f"\n## failures of {best}\n\n{markdown(failures(rows, best, args.failures))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
