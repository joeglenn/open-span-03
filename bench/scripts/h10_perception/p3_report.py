"""Tables for the SAM 3 round (stdlib only): timing, accuracy by input size, tracking.

Reads RESULTS/latency.jsonl (p3_sam3.py --task latency), RESULTS/det_sam3-<size>-<dtype>_
{pointing,counts}.jsonl (p3_sam3.py accuracy runs) and RESULTS/track/track_eval.jsonl
(p3_track.py --stage eval); prints markdown and writes docs/benchmarks/data/sam3-*.csv.
Pointing, negatives and count rules are round 2's (p2_report.py), so the rows compare.

Usage: python p3_report.py --results DIR --csv-dir docs/benchmarks/data
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

import p2_common as pc
import p2_report as pr

PARTS = ["vision", "text_uncached", *[f"heads{q}{m}" for q in (1, 2, 4) for m in ("", "_masks")],
         *[f"detect{q}{m}" for q in (1, 2, 4) for m in ("", "_masks")]]


def timing(res: Path, csv_dir: Path | None) -> None:
    rows: list[list[Any]] = []
    for r in pc.read_jsonl(res / "latency.jsonl"):
        busy = max(r.get("busy_before", [0]) + r.get("busy_locked", [0]))
        rows.append([r["model"], r["size"], r["n"], *[f"{r[p + '_ms']['p50']} / {r[p + '_ms']['p95']}" for p in PARTS],
                     r["torch_peak_mb"], r["load_s"], busy])
    head = ["dtype", "input px", "n", *[f"{p} p50/p95 ms" for p in PARTS], "torch peak MB", "load s",
            "GPU busy % before"]
    pr.table("SAM 3 timing by part (GPU lock held; upper bounds)", head, rows,
             csv_dir / "sam3-timing.csv" if csv_dir else None)


def accuracy(res: Path, csv_dir: Path | None) -> None:
    prow, nrow, crow = [], [], []
    for f in sorted(res.glob("det_sam3-*_pointing.jsonl")):
        rows = pc.read_jsonl(f)
        pos = [r for r in rows if r["split"] == "pos"]
        name = f.stem.replace("_pointing", "")
        prow.append(pr.pointing_rows(name, pos, lambda r: (bool(r["points"] and r["points"][0]),
                                                            r["ious"][0] if r["ious"] else 0.0)))
        nrow.append(pr.neg_row(f"{name} (own: score >= 0.5)", rows, lambda r: float(r.get("presence") or 0.0),
                               own=lambda r: bool(r["scores"] and r["scores"][0] >= 0.5)))
        nrow.append(pr.neg_row(f"{name} presence head", rows, lambda r: float(r.get("presence_model") or 0.0)))
    for f in sorted(res.glob("det_sam3-*_counts.jsonl")):
        rows = pc.read_jsonl(f)
        name = f.stem.replace("_counts", "")
        half_a = [r for i, r in enumerate(rows) if i % 2 == 0]
        half_b = [r for i, r in enumerate(rows) if i % 2 == 1]
        grid = [round(0.05 * k, 2) for k in range(1, 17)]

        def acc(rs: list[dict[str, Any]], t: float) -> float:
            return pr.rate([min(sum(s >= t for s in r["scores"]), 11) == min(r["count"], 11) for r in rs])

        t_best = max(grid, key=lambda t: acc(half_a, t))
        for t, label in ((t_best, "chosen on half A"), (0.6, "service default")):
            crow.append([f"{name} (score >= {t}, {label})", "B",
                         *pr.count_eval([(r["count"], sum(s >= t for s in r["scores"])) for r in half_b])])
    head = ["model / setting"] + [f"point {s}" for s in pr.SIZES] + [f"IoU>=0.3 {s}" for s in pr.SIZES] + \
           [f"IoU>=0.5 {s}" for s in pr.SIZES]
    pr.table("Pointing by input size", head, prow, csv_dir / "sam3-pointing.csv" if csv_dir else None)
    pr.table("Absent targets by input size",
             ["model / setting", "positives", "negatives", "own rule: negatives with a box",
              "own rule: positives with a box", "AUC", "FP on 50 test negatives", "positives lit"],
             nrow, csv_dir / "sam3-negatives.csv" if csv_dir else None)
    pr.table("Counts by input size (half B, n 88)",
             ["model", "half", "n", "exact", "within 1", "MAE", "exact @0", "exact @1-3", "exact @4-6",
              "exact @7-10", "exact @11+"], crow, csv_dir / "sam3-counts.csv" if csv_dir else None)


def tracking(res: Path, csv_dir: Path | None) -> None:
    rows = pc.read_jsonl(res / "track" / "track_eval.jsonl")
    if not rows:
        return
    head = ["clip", "prompt", "tracker", "ref_per_frame", "tracks_per_frame", "box_iou_mean", "box_iou_ge07",
            "id_kept", "ids_created", "survive_10s", "jumps", "det_ms_p50", "frame_ms_p50", "frame_ms_p95",
            "objects_mean", "torch_peak_mb", "busy_before"]
    pr.table("Tracking on real clips (5 fps, 12 s)", head, [[r.get(k, "") for k in head] for r in rows],
             csv_dir / "sam3-track.csv" if csv_dir else None)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", required=True)
    ap.add_argument("--csv-dir")
    a = ap.parse_args()
    res = Path(a.results).expanduser()
    cdir = Path(a.csv_dir) if a.csv_dir else None
    timing(res, cdir)
    accuracy(res, cdir)
    tracking(res, cdir)


if __name__ == "__main__":
    main()
