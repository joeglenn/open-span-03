#!/usr/bin/env python3
"""Prints the results of `./x fault-test` as one table and writes them as JSON.

    report.py <results.jsonl> [--timings <timings.json>] [--json <out.json>] [--wall <seconds>] [--long]

`results.jsonl` has one JSON object per case (scenario, case, expected, observed, verdict,
recovery_s); `timings.json` is written by tests/fault/conftest.py (seconds per scenario file and
case, and how many tests passed, failed, were xfail ...). Cases that hold are one line each; a
defect also prints what was observed. `--long` prints expected and observed for every case.
"""

from __future__ import annotations

import argparse
import json
import re
import textwrap
from typing import Any


def scenario_number(label: str) -> str:
    match = re.match(r"\d+", label)
    return match.group(0) if match else label


def case_seconds(timings: dict[str, Any], scenario: str, case: str) -> float | None:
    for module, times in timings.get("scenarios", {}).items():
        if module.startswith(f"test_s{scenario}_"):
            value = times.get(case)
            return None if value is None else round(float(value), 1)
    return None


def scenario_seconds(timings: dict[str, Any], scenario: str) -> float | None:
    for module, times in timings.get("scenarios", {}).items():
        if module.startswith(f"test_s{scenario}_"):
            return round(float(times.get("total", 0.0)), 1)
    return None


def build(rows: list[dict[str, Any]], timings: dict[str, Any], wall_s: float | None, long: bool) -> dict[str, Any]:
    cases = []
    for r in sorted(rows, key=lambda r: (r["scenario"], r["case"])):
        n = scenario_number(r["scenario"])
        cases.append({**r, "took_s": case_seconds(timings, n, r["case"])})
    scenarios = {
        n: scenario_seconds(timings, n) for n in sorted({scenario_number(r["scenario"]) for r in rows})
    }
    return {
        "mode": "long" if long else "short",
        "wall_s": wall_s,
        "cases": cases,
        "scenario_seconds": scenarios,
        "tests": timings.get("outcomes", {}),
        "defects": sum(1 for c in cases if c["verdict"] == "defect"),
    }


def render(summary: dict[str, Any], verbose: bool) -> str:
    out = ["", f"fault-test results ({summary['mode']} durations)"]
    out.append(f"{'scenario':<22} {'case':<30} {'verdict':<8} {'recovery':>9} {'took':>8}")
    for c in summary["cases"]:
        rec = "-" if c["recovery_s"] is None else f"{c['recovery_s']} s"
        took = "-" if c["took_s"] is None else f"{c['took_s']:.0f} s"
        out.append(f"{c['scenario']:<22} {c['case']:<30} {c['verdict']:<8} {rec:>9} {took:>8}")
        if verbose or c["verdict"] == "defect":
            out.append(textwrap.indent(textwrap.fill(f"expected: {c['expected']}", 100), " " * 8))
            out.append(textwrap.indent(textwrap.fill(f"observed: {c['observed']}", 100), " " * 8))
    tests = ", ".join(f"{n} {k}" for k, n in sorted(summary["tests"].items()))
    out.append("")
    out.append(f"{len(summary['cases'])} cases, {summary['defects']} defect(s); tests: {tests or 'n/a'}")
    seconds = ", ".join(f"{k}: {v:.0f} s" for k, v in summary["scenario_seconds"].items() if v is not None)
    if seconds:
        out.append(f"seconds per scenario file (pytest): {seconds}")
    if summary["wall_s"] is not None:
        out.append(f"wall time of the tests: {summary['wall_s']:.0f} s ({summary['wall_s'] / 60:.1f} min)")
    return "\n".join(out)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("results")
    parser.add_argument("--timings")
    parser.add_argument("--json", dest="json_out")
    parser.add_argument("--wall", type=float)
    parser.add_argument("--long", action="store_true", help="the run used FAULT_LONG=1")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    with open(args.results, encoding="utf-8") as fh:
        rows = [json.loads(line) for line in fh if line.strip()]
    timings: dict[str, Any] = {}
    if args.timings:
        try:
            with open(args.timings, encoding="utf-8") as fh:
                timings = json.load(fh)
        except OSError:
            timings = {}
    summary = build(rows, timings, args.wall, args.long)
    print(render(summary, args.verbose))
    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as fh:
            json.dump(summary, fh, indent=1)
        print(f"result file: {args.json_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
