"""The deep model's check of every change into "on", asked once per candidate beat (bench).

    python -m spanbench.confirm --frames F --rows RUN.jsonl --url DEEP_URL --key-file K \\
        --split tune --cells robot --out FILE

The runtime asks the deep model to confirm a state change (`services/escalation.py`:
`confirm_messages`, one token, A = correct, B = not). A replay cannot know in advance which
beats will cause a change, so every beat whose reading is a positive one (p(yes) >= 0.5 and
confident enough to count) is asked, with the frame of that beat and the ask's probe; the
replay (`events.replay_clip(confirm=...)`) then looks up the verdict of the beat where its
tracker changes state. Rows resume.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from spanbench import events
from spanbench.events_report import load_run
from spanbench.events_runner import (
    ProductAsker,
    _get,
    beat_path,
    clips_of,
    load_labels,
    load_meta,
)
from spanbench.runner import post_json


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def candidates(
    labels: Sequence[dict[str, Any]], frames: Path, answers: dict[tuple[str, int], events.Answer]
) -> list[tuple[dict[str, Any], int]]:
    """(label, t_ms) of every beat whose answer is a positive reading under the defaults."""
    out: list[tuple[dict[str, Any], int]] = []
    for cid, group in clips_of(labels).items():
        for t in load_meta(frames, cid)["t_ms"]:
            for lb in group:
                a = answers.get((lb["id"], t))
                if a is None:
                    continue
                p = a.reading(events.PRODUCT.abstain_below)
                from openspan03.domain.tracker import p_on

                v = p_on(p, events.ask_spec(events.PRODUCT))
                if v is not None and v >= events.PRODUCT.enter_p:
                    out.append((lb, t))
    return out


def p_letter(resp: dict[str, Any]) -> float | None:
    """P(A) against P(B) from the first token's top candidates (None: neither is there)."""
    import math

    try:
        top = resp["choices"][0]["logprobs"]["content"][0]["top_logprobs"]
    except (KeyError, IndexError, TypeError):
        return None
    mass = {"A": 0.0, "B": 0.0}
    for item in top:
        key = str(item["token"]).strip().upper()
        if key in mass:
            mass[key] += math.exp(float(item["logprob"]))
    total = mass["A"] + mass["B"]
    return mass["A"] / total if total > 0 else None


def main(argv: Sequence[str] | None = None) -> int:
    from openspan03.adapters.inference.deep import _wire_message
    from openspan03.adapters.inference.prompts import profile_for
    from openspan03.services.escalation import ConfirmRequest, confirm_messages, parse_verdict

    parser = argparse.ArgumentParser(prog="spanbench.confirm", description=__doc__)
    parser.add_argument("--frames", required=True)
    parser.add_argument("--rows", required=True, help="the fast model's rows (events_runner)")
    parser.add_argument("--url", default=os.environ.get("OPENSPAN03_DEEP_URL"))
    parser.add_argument("--key-file", default=os.environ.get("OPENSPAN03_INFERENCE_KEY_FILE"))
    parser.add_argument("--out", required=True)
    parser.add_argument("--cells", default="robot")
    parser.add_argument("--split", default="tune", choices=("tune", "report"))
    parser.add_argument(
        "--variant", default="", help="the wording variant the rows were asked with"
    )
    parser.add_argument("--max-seconds", type=float, default=0)
    args = parser.parse_args(argv)
    import time

    key = Path(args.key_file).read_text().strip() if args.key_file else None
    url = args.url.rstrip("/")
    model = str(json.loads(_get(url + "/v1/models", key))["data"][0]["id"])
    profile = profile_for(model)
    labels = [lb for lb in load_labels(args.cells.split(",")) if lb["split"] == args.split]
    answers = load_run(Path(args.rows))
    labels = [lb for lb in labels if any(k[0] == lb["id"] for k in answers)]
    frames = Path(args.frames)
    asker = ProductAsker.__new__(ProductAsker)  # spec compiler only: no server needed
    asker._specs, asker.recompiled, asker.variant = {}, set(), args.variant
    out = Path(args.out)
    done: set[tuple[str, int]] = set()
    if out.is_file():
        done = {
            (r["label_id"], int(r["t_ms"])) for r in map(json.loads, out.read_text().splitlines())
        }
    todo = [(lb, t) for lb, t in candidates(labels, frames, answers) if (lb["id"], t) not in done]
    log(f"{len(todo)} deep checks to do ({len(done)} done)")
    t0 = time.perf_counter()
    with out.open("a", encoding="utf-8") as f:
        for lb, t in todo:
            if args.max_seconds and time.perf_counter() - t0 > args.max_seconds:
                log("chunk over, run again to resume")
                return 3
            spec = asker.spec(lb["question"])
            req = ConfirmRequest(
                image=beat_path(frames, lb["clip_id"], t).read_bytes(),
                spec=spec,
                state="on",
                reason="transition",
            )
            body = {
                "model": model,
                "messages": [_wire_message(m) for m in confirm_messages(req)],
                "max_tokens": 1,
                "temperature": 0.2,
                "logprobs": True,
                "top_logprobs": 10,
                "cache_prompt": True,
                "stream": False,
                **profile.chat_extra(),
            }
            resp = post_json(url + "/v1/chat/completions", body, key)
            text = str(resp["choices"][0]["message"]["content"])
            p_a = p_letter(resp)
            f.write(
                json.dumps(
                    {
                        "label_id": lb["id"],
                        "clip_id": lb["clip_id"],
                        "t_ms": t,
                        "text": text,
                        "verdict": parse_verdict(text),
                        "p_a": p_a,
                        "model": model,
                    },
                    sort_keys=True,
                )
                + "\n"
            )
            f.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
