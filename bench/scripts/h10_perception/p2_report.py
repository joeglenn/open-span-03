"""Tables for the perception round 2 from the result JSONL files (stdlib only).

Reads RESULTS/*.jsonl written by p2_tips.py, p2_wevisone.py, p2_detectors.py,
p2_falcon.py, p2_molmo.py, p2_vlmcount.py, p2_retrieval.py, p2_track.py and
latency.jsonl, prints markdown tables and writes one CSV per table to --csv-dir.

Definitions
- point hit: the predicted point (heatmap argmax / centre of the top box /
  first point) lies inside the ground-truth box
- IoU >= 0.3 / >= 0.5: the top (or first) box against the ground truth
- dark frames: presence score = grid maximum / top box score / 1 - P(none);
  threshold = max over 50 calibration negatives, false positives counted on
  the 50 test negatives; "own" = the model's own rejection (no box at all, or
  no box above its usual threshold)
- counts: COCO count of the category, bin 11+ = 11; exact and within 1 after
  capping at 11. Thresholded detectors pick their score threshold on the
  even-indexed half of the count set and are scored on the odd half; every
  model is scored on that odd half (n = 88), models without a threshold also
  on all 176

Usage: python p2_report.py --results DIR --csv-dir docs/benchmarks/data
"""

from __future__ import annotations

import argparse
import csv
import glob
import json
from pathlib import Path
from typing import Any

import p2_common as pc

SIZES = ("all", "small", "medium", "large")
DEFAULT_THR = {"owlv2": 0.1, "llmdet": 0.3, "omdet": 0.3, "yolo": 0.25, "wedetect": 0.3, "sam3": 0.5}


def default_thr(kind: str) -> float | None:
    return next((v for k, v in DEFAULT_THR.items() if kind.startswith(k)), None)


def rate(xs: list[bool]) -> float:
    return sum(xs) / len(xs) if xs else float("nan")


def f2(x: float) -> str:
    return "" if x != x else f"{x:.2f}"  # noqa: PLR0124 - NaN check


def table(title: str, head: list[str], rows: list[list[Any]], csv_path: Path | None) -> None:
    print(f"\n### {title}\n")
    print("| " + " | ".join(head) + " |")
    print("|" + "---|" * len(head))
    for r in rows:
        print("| " + " | ".join(str(v) for v in r) + " |")
    if csv_path:
        csv_path.parent.mkdir(parents=True, exist_ok=True)
        with csv_path.open("w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(head)
            w.writerows(rows)


def pointing_rows(name: str, pos: list[dict[str, Any]], get: Any) -> list[Any]:
    """get(row) -> (point_hit, iou or None)."""
    out: list[Any] = [name]
    for s in SIZES:
        sel = [get(r) for r in pos if s == "all" or r["size"] == s]
        out.append(f2(rate([p for p, _ in sel])))
    for s in SIZES:
        sel = [get(r)[1] for r in pos if s == "all" or r["size"] == s]
        out.append(f2(rate([i >= 0.3 for i in sel if i is not None])) if any(i is not None for i in sel) else "")
    for s in SIZES:
        sel = [get(r)[1] for r in pos if s == "all" or r["size"] == s]
        out.append(f2(rate([i >= 0.5 for i in sel if i is not None])) if any(i is not None for i in sel) else "")
    return out


def neg_row(name: str, rows: list[dict[str, Any]], score: Any, own: Any = None) -> list[Any]:
    pos = [score(r) for r in rows if r["split"] == "pos"]
    cal = [score(r) for r in rows if r["split"] == "neg_calib"]
    tst = [score(r) for r in rows if r["split"] == "neg_test"]
    st = pc.presence_stats(pos, cal, tst)
    r_own: list[Any] = ["", ""]
    if own is not None:
        negs = [r for r in rows if r["split"] != "pos"]
        poss = [r for r in rows if r["split"] == "pos"]
        r_own = [f2(rate([own(r) for r in negs])), f2(rate([own(r) for r in poss]))]
    return [name, len(pos), len(cal) + len(tst), *r_own, f2(st.get("auc", float("nan"))),
            f2(st.get("fp_test", float("nan"))), f2(st.get("pos_lit", float("nan")))]


def count_eval(pairs: list[tuple[int, int | None]]) -> list[Any]:
    cap = [(min(g, 11), None if p is None else min(p, 11)) for g, p in pairs]
    ex = rate([p == g for g, p in cap])
    w1 = rate([p is not None and abs(p - g) <= 1 for g, p in cap])
    mae = sum(abs((p if p is not None else 0) - g) for g, p in cap) / len(cap)
    zero = [p == 0 for g, p in cap if g == 0]
    small = [p == g for g, p in cap if 1 <= g <= 3]
    mid = [p == g for g, p in cap if 4 <= g <= 6]
    big = [p == g for g, p in cap if 7 <= g <= 10]
    many = [p == g for g, p in cap if g == 11]
    return [len(cap), f2(ex), f2(w1), f2(mae), f2(rate(zero)), f2(rate(small)), f2(rate(mid)),
            f2(rate(big)), f2(rate(many))]


def main() -> None:  # noqa: C901, PLR0912, PLR0915 - one report, many tables
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", required=True)
    ap.add_argument("--csv-dir")
    a = ap.parse_args()
    res = Path(a.results).expanduser()
    cdir = Path(a.csv_dir) if a.csv_dir else None

    def csvp(n: str) -> Path | None:
        return cdir / f"perception2-{n}.csv" if cdir else None

    head = ["model / setting"] + [f"point {s}" for s in SIZES] + [f"IoU>=0.3 {s}" for s in SIZES] + \
           [f"IoU>=0.5 {s}" for s in SIZES]
    prow: list[list[Any]] = []
    nrow: list[list[Any]] = []
    for f in sorted(res.glob("tips_*.jsonl")):
        rows = pc.read_jsonl(f)
        pos = [r for r in rows if r["split"] == "pos"]
        m = f.stem.replace("tips_", "")
        keys = [k for k in pos[0] if k.startswith(("r", "zoom")) and isinstance(pos[0][k], dict)] if pos else []
        for k in keys:
            label = f"{m} {k[1:]} px" if k.startswith("r") else f"{m} 448 + crop-zoom x{k[4:]}"
            prow.append(pointing_rows(label, pos, lambda r, k=k: (r[k]["point"], r[k]["iou"])))
            if k.startswith("r"):
                nrow.append(neg_row(label, rows, lambda r, k=k: r[k]["max"]))
    for f in sorted(res.glob("wv_*_pointing.jsonl")):
        rows = pc.read_jsonl(f)
        pos = [r for r in rows if r["split"] == "pos"]
        tag = rows[0]["tag"] if rows else ""
        prow.append(pointing_rows(f"wevisone-vl-2b {tag} (first box)", pos, lambda r: (r["point"], r["iou"])))
        nrow.append(neg_row(f"wevisone-vl-2b {tag}", rows, lambda r: r["presence"] if r["presence"] is not None else 0.0,
                            own=lambda r: r["n_boxes"] > 0))
    for f in sorted(res.glob("wv_*_point.jsonl")):
        rows = pc.read_jsonl(f)
        tag = rows[0]["tag"] if rows else ""
        prow.append(pointing_rows(f"wevisone-vl-2b {tag} (point prompt)", rows, lambda r: (r["point"], None)))
    for f in sorted(res.glob("det_*_pointing.jsonl")) + sorted(res.glob("falcon_*_pointing.jsonl")) + \
            sorted(res.glob("molmo_*_pointing.jsonl")):
        rows = pc.read_jsonl(f)
        pos = [r for r in rows if r["split"] == "pos"]
        name = f.stem.replace("_pointing", "")
        kind = name.split("_")[-1]
        if "ious" in (pos[0] if pos else {}):
            prow.append(pointing_rows(f"{name} (top box)", pos,
                                      lambda r: (bool(r["points"] and r["points"][0]), r["ious"][0] if r["ious"] else 0.0)))
        else:
            prow.append(pointing_rows(f"{name} (first point)", pos, lambda r: (r["point"], r.get("iou"))))
        thr = default_thr(kind)
        own = (lambda r, t=thr: bool(r["scores"] and r["scores"][0] >= t)) if thr else (lambda r: r.get("n_boxes", 0) > 0)
        nrow.append(neg_row(name + (f" (own: score >= {thr})" if thr else ""), rows,
                            lambda r: float(r.get("presence") or 0.0), own=own))
    table("Pointing and boxes by COCO size class (300 positives, 100 per class)", head, prow, csvp("pointing"))
    table("Frames without the target (100 negatives)",
          ["model / setting", "positives", "negatives", "own rule: negatives with a box",
           "own rule: positives with a box", "AUC (presence score)",
           "false positives on 50 test negatives (threshold = max of 50 calib.)", "positives lit"],
          nrow, csvp("negatives"))

    # counts
    crow: list[list[Any]] = []
    for f in sorted(res.glob("*_counts.jsonl")):
        rows = pc.read_jsonl(f)
        if not rows:
            continue
        name = f.stem.replace("_counts", "")
        half_b = [r for i, r in enumerate(rows) if i % 2 == 1]
        half_a = [r for i, r in enumerate(rows) if i % 2 == 0]
        if "scores" in rows[0]:
            grid = [round(0.05 * k, 2) for k in range(1, 17)]

            def acc(rs: list[dict[str, Any]], t: float) -> float:
                return rate([min(sum(s >= t for s in r["scores"]), 11) == min(r["count"], 11) for r in rs])

            t_best = max(grid, key=lambda t: acc(half_a, t))
            crow.append([f"{name} (score >= {t_best}, chosen on half A)", "B",
                         *count_eval([(r["count"], sum(s >= t_best for s in r["scores"])) for r in half_b])])
        else:
            key = "pred" if "pred" in rows[0] else "n_boxes"
            crow.append([name, "B", *count_eval([(r["count"], r[key]) for r in half_b])])
            crow.append([name, "all", *count_eval([(r["count"], r[key]) for r in rows])])
    table("Counts (COCO count set, 176 pairs, 15 per count 0-9, 11 for 10, 15 for 11+)",
          ["model", "half", "n", "exact", "within 1", "MAE (capped at 11)", "exact @0", "exact @1-3",
           "exact @4-6", "exact @7-10", "exact @11+"], crow, csvp("counts"))

    # latency
    lat = pc.read_jsonl(res / "latency.jsonl")
    if lat:
        lrow = []
        for r in lat:
            busy = max(r.get("busy_before", [0]) + r.get("busy_locked", [0]) or [0])
            lrow.append([r.get("model", ""), r.get("setting", r.get("tag", r.get("res", ""))),
                         r["n"], r["p50_ms"], r["p95_ms"], r.get("torch_peak_mb", ""),
                         r.get("gtt_used_mb", ""), busy,
                         "idle" if busy <= 5 else "upper bound, GPU shared"])
        table("Latency per call (under the GPU lock)",
              ["model", "setting", "n", "p50 ms", "p95 ms", "torch peak MB", "GTT used MB (whole GPU)",
               "GPU busy % before (others)", "note"], lrow, csvp("latency"))
    for extra in ("retrieval", "track"):
        rows = pc.read_jsonl(res / f"{extra}.jsonl")
        if rows:
            hd = list(rows[0])
            table(extra, hd, [[r.get(k, "") for k in hd] for r in rows], csvp(extra))
    _ = glob, json


if __name__ == "__main__":
    main()
