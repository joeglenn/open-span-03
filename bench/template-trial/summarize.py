#!/usr/bin/env python3
"""Print the table of docs/templates.md ("What was tried on real pictures") from a trial log.

    python3 bench/template-trial/summarize.py docs/benchmarks/data/template-trial-front-door.json 6 84
    python3 bench/template-trial/summarize.py docs/benchmarks/data/template-trial-yard.json 3 39

The log is the output of frontend/e2e/template-trial.spec.ts: the asks of one built-in template
and their decisions (`/runs/{id}/decisions`) over the whole run. For each ask and each sample
second (every STEP s from FIRST to LAST) the row nearest in time is shown: the model's answer with
its confidence, and the debounced `state` the app shows (the state needs a few readings to change,
so it lags the answer). No number is computed here beyond picking that row.
"""

import json
import sys


def main(path: str, first: int, last: int, step: int | None = None) -> None:
    log = json.load(open(path, encoding="utf-8"))
    step = step or first
    questions = {a["id"]: a["question"] for a in log["asks"]}
    series = {s["ask_id"]: s for s in log["decisions"]["series"]}
    order = [a["id"] for a in log["asks"]]
    print("| t (s) | " + " | ".join(questions[i] for i in order) + " |")
    print("|---|" + "---|" * len(order))
    for t in range(first, last + 1, step):
        cells = []
        for i in order:
            s = series[i]
            k = min(range(len(s["t_ms"])), key=lambda j: abs(s["t_ms"][j] - t * 1000))
            answer = s["answer"][k] if s["answer"][k] is not None else "no clear answer"
            cells.append(f"{answer} ({s['confidence'][k]:.2f}), state {s['state'][k]}")
        print(f"| {t} | " + " | ".join(cells) + " |")


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]) if len(sys.argv) > 4 else None)
