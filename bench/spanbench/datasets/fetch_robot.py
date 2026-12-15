#!/usr/bin/env python3
"""Robot-arm scenario: DROID 1.0.1 raw episodes (CC BY 4.0).

Fetches a pinned subset of successful "put the X in the Y" episodes (about
130 MB): per episode the metadata JSON, trajectory.h5 and the MP4 of exterior
camera 1, each checked against the md5 published by the bucket.

Labels (--write-labels) come from three sources only:
  * the language instruction (aggregated-annotations-030724.json) -> object X
    and container Y;
  * the episode's success flag (all pinned episodes are in success/) ->
    "X is in Y" at the end, and not at the start (the instruction implies it);
  * the gripper state in trajectory.h5 -> gripper closed/open moments and the
    middle moment (middle of the last closed run = X is held by the gripper).
Reading trajectory.h5 needs h5py (the only non-stdlib dependency in this
directory; fetching does not need it).

The raw MP4s are timestamped at 60 fps although they hold one frame per
15 Hz control step (the camera capture timestamps in trajectory.h5 are ~67 ms
apart), so they play 4x too fast. fetch writes clips/<clip_id>.mp4 as a copy
with the timescales divided by 4 (frames untouched) so video time = real time.
Video frame i is trajectory step i (the MP4 has one frame fewer than the
trajectory; error at most one step, 67 ms).

Layout under <data-root>/robot/:
  source/aggregated-annotations-030724.json
  episodes/<clip_id>/{metadata.json,trajectory.h5,ext1.mp4}  (as downloaded)
  clips/<clip_id>.mp4  (ext1.mp4 re-timed to real time)
"""

from __future__ import annotations

import argparse
import itertools
import json
import urllib.parse
from pathlib import Path

import _common as c

SCENARIO = "robot"
CONTROL_HZ = 15  # DROID records one trajectory step (and one video frame) per 1/15 s
CLOSED = 0.15  # gripper_position above this = closed (0 = open, 1 = fully closed)
OPEN = 0.05
STABLE_S = 0.5  # gripper state must hold this long on both sides of a moment
EDGE_MS = 500  # start/end moments sit this far from the ends of the video


def fetch(root: Path, manifest: dict) -> list[str]:
    base = manifest["base"]
    a = manifest["annotations"]
    rels = ["source/aggregated-annotations-030724.json"]
    c.download(base + a["name"], root / SCENARIO / rels[0], md5=a["md5"], size=a["size"])
    for ep in manifest["episodes"]:
        for f in ep["files"]:
            fname = f["name"].rsplit("/", 1)[1]
            if fname.endswith(".mp4"):
                rel = f"episodes/{ep['clip_id']}/ext1.mp4"
            elif fname.startswith("metadata_"):
                rel = f"episodes/{ep['clip_id']}/metadata.json"
            else:
                rel = f"episodes/{ep['clip_id']}/{fname}"
            c.download(
                base + urllib.parse.quote(f["name"], safe="/"),
                root / SCENARIO / rel,
                md5=f["md5"],
                size=f["size"],
            )
            rels.append(rel)
        # The raw MP4s are stamped at 60 fps but hold one frame per 15 Hz step,
        # so they play 4x too fast. Write a copy with real-time timestamps.
        src = root / SCENARIO / f"episodes/{ep['clip_id']}/ext1.mp4"
        dst = root / SCENARIO / f"clips/{ep['clip_id']}.mp4"
        factor = round(c.mp4_info(src)["fps"] / CONTROL_HZ)
        if factor > 1 and not (dst.exists() and abs(c.mp4_info(dst)["fps"] - CONTROL_HZ) < 0.1):
            dst.parent.mkdir(parents=True, exist_ok=True)
            c.mp4_slow_down(src, dst, factor)
        rels.append(f"clips/{ep['clip_id']}.mp4")
    c.log(f"robot: {len(rels)} files present")
    return rels


def runs(values: list[float], pred) -> list[tuple[int, int]]:
    """Inclusive index runs where pred(value) holds."""
    out, start = [], None
    for i, v in enumerate(values):
        if pred(v) and start is None:
            start = i
        elif not pred(v) and start is not None:
            out.append((start, i - 1))
            start = None
    if start is not None:
        out.append((start, len(values) - 1))
    return out


def build_labels(root: Path, manifest: dict) -> list[dict]:
    import h5py

    ann = json.loads((root / SCENARIO / "source/aggregated-annotations-030724.json").read_text())
    rows: list[dict] = []
    for ep in manifest["episodes"]:
        cid = ep["clip_id"]
        meta = json.loads((root / SCENARIO / f"episodes/{cid}/metadata.json").read_text())
        if not meta.get("success"):
            raise RuntimeError(f"{cid} is not a success episode")
        instr = ann[ep["uuid"]]["language_instruction1"].strip()
        if instr != ep["instruction"]:
            raise RuntimeError(f"instruction changed for {cid}")
        with h5py.File(root / SCENARIO / f"episodes/{cid}/trajectory.h5", "r") as h:
            grip = [float(x) for x in h["observation/robot_state/gripper_position"][:]]
            cap = h[f"observation/timestamp/cameras/{meta['ext1_cam_serial']}_estimated_capture"][:]
        steps_ms = sorted(float(b - a) for a, b in itertools.pairwise(cap))
        if not 55 <= steps_ms[len(steps_ms) // 2] <= 80:
            raise RuntimeError(
                f"{cid}: camera step {steps_ms[len(steps_ms) // 2]} ms, expected ~67 ms (15 Hz)"
            )
        info = c.mp4_info(root / SCENARIO / f"clips/{cid}.mp4")
        fps = float(info["fps"])
        if abs(info["frames"] - len(grip)) > 2:
            raise RuntimeError(
                f"{cid}: {info['frames']} video frames vs {len(grip)} trajectory steps"
            )
        stable = round(STABLE_S * fps)

        def ms(i: int) -> int:
            return round(i * 1000 / fps)  # noqa: B023

        def step(t: int) -> int:
            return min(len(grip) - 1, round(t * fps / 1000))  # noqa: B023

        def gripper_state(i: int) -> str | None:
            win = grip[max(0, i - stable) : i + stable + 1]  # noqa: B023
            if all(g > CLOSED for g in win):
                return "yes"
            if all(g < OPEN for g in win):
                return "no"
            return None

        closed = [r for r in runs(grip, lambda g: g > CLOSED) if r[1] - r[0] >= 2 * stable + 1]
        if not closed:
            raise RuntimeError(f"{cid}: no stable grasp in trajectory")
        mid = (closed[-1][0] + closed[-1][1]) // 2
        obj, cont = ep["obj"], ep["container"]
        q_in = {
            "kind": "bool",
            "question": f"Is the {obj} in the {cont}?",
            "options": ["yes", "no"],
        }
        q_where = {
            "kind": "choice",
            "question": (
                f"Where is the {obj}? in_container = in the {cont}, "
                "in_gripper = held by the robot, elsewhere = anywhere else."
            ),
            "options": ["in_container", "in_gripper", "elsewhere"],
        }
        q_grip = {
            "kind": "bool",
            "question": "Is the robot's gripper closed?",
            "options": ["yes", "no"],
        }
        base = {
            "scenario": SCENARIO,
            "clip_id": cid,
            "source": manifest["source"],
            "source_id": ep["uuid"],
            "license": manifest["license"],
            "media": f"{SCENARIO}/clips/{cid}.mp4",
            "media_kind": "video",
        }
        note0 = f"instruction: '{instr}'; episode marked success"
        t_start, t_end, t_mid = EDGE_MS, info["duration_ms"] - EDGE_MS, ms(mid)
        plan = [
            (
                "start",
                t_start,
                q_in,
                "no",
                "start: instruction implies the object is not yet in the container",
            ),
            ("start", t_start, q_where, "elsewhere", "start: before the first grasp"),
            (
                "middle",
                t_mid,
                q_where,
                "in_gripper",
                "middle of the last closed-gripper run (the grasp that ends in success)",
            ),
            ("end", t_end, q_in, "yes", "end: episode marked success"),
            ("end", t_end, q_where, "in_container", "end: episode marked success"),
        ]
        if closed[0][0] <= step(t_start):
            plan = [p for p in plan if p[0] != "start"]  # gripper already closed at the start: skip
        for name, t in (("start", t_start), ("middle", t_mid), ("end", t_end)):
            g = gripper_state(step(t))
            if g is not None:
                plan.append(
                    (
                        name,
                        t,
                        q_grip,
                        g,
                        f"gripper_position over +/-{STABLE_S}s is "
                        f"{'> ' + str(CLOSED) if g == 'yes' else '< ' + str(OPEN)}",
                    )
                )
        for name, t, ask, truth, why in plan:
            key = "in" if ask is q_in else "where" if ask is q_where else "gripper"
            if f"{cid}-{name}-{key}" in manifest.get("drop", {}):
                continue
            rows.append(
                base
                | {
                    "id": f"{cid}-{name}-{key}",
                    "t_ms": t,
                    "ask": ask,
                    "truth": truth,
                    "notes": f"{note0}; {why}",
                }
            )
    return rows


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--data-root", required=True, type=Path)
    ap.add_argument(
        "--write-labels", action="store_true", help="rewrite bench/labels/robot.jsonl (needs h5py)"
    )
    args = ap.parse_args()
    root: Path = args.data_root
    manifest = c.load_manifest(SCENARIO)
    rels = fetch(root, manifest)
    c.write_sha256sums(root / SCENARIO, rels)
    if args.write_labels:
        rows = build_labels(root, manifest)
        c.write_jsonl(c.LABELS_DIR / f"{SCENARIO}.jsonl", rows)
        c.log(f"wrote {len(rows)} label lines")


if __name__ == "__main__":
    main()
