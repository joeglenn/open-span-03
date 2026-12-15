#!/usr/bin/env python3
"""Event-level set: interval labels on whole clips for the security and robot cells.

The frame labels of bench/labels/{security,robot}.jsonl ask about single moments.
The product reports a debounced state over consecutive beats, so this set labels
time intervals instead: when the asked condition holds (positives), when it
certainly does not (negatives), and stretches that are not scored (ignore).

Clips: every clip of manifests/security.json and manifests/robot.json (under the
bench data root) plus the extra clips of manifests/events-security.json and
manifests/events-robot.json (fetched by this script into the events data root;
the same sources and licences: UCF-Crime is not redistributed, DROID is CC BY 4.0).

Where the intervals come from (no interval is drawn by hand):
  * security: the official temporal annotation of UCF-Crime
    (Temporal_Anomaly_Annotation_for_Testing_Videos.txt, frame indices). Inside an
    official window = positive. Before the first window, up to GUARD_MS before it =
    negative. The GUARD_MS before the first window, the stretches between windows
    and everything after the last window = ignore: the official windows are coarse
    and the fight, fire or wreck is often still in view after a window (spot check
    of round 1). Normal test videos: the whole clip is negative. Two asks per
    anomaly clip (generic incident question and the class question of
    fetch_security.py), the generic one only on normal clips.
  * robot: trajectory.h5 of each DROID episode (15 Hz). "Is the robot's gripper
    closed?": gripper_position > 0.15 = positive, < 0.05 = negative, in between and
    EDGE_MS around every change = ignore. "Is the X in the Y?" (X, Y from the
    instruction, the episode is marked success): negative from the start until
    RELEASE_BEFORE_MS before the gripper first closes, positive from RELEASE_AFTER_MS
    after it opens for the last time to the end, ignore between (grasp, carry and
    placement: the object can be in the container while still held, or placed by an
    earlier grasp than the last one). Episodes that end within RELEASE_AFTER_MS of the
    last release have no positive interval for this ask.
Each clip goes to the tune or the report half by a hash of its source id
(whole clips only).

    python fetch_events.py --data-root EVENTS --bench-root BENCH [--write-labels]

Layout under EVENTS: security/clips/<clip_id>.mp4, robot/{episodes,clips,source}/
as in fetch_robot.py. `--write-labels` needs h5py (robot trajectories).
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
from pathlib import Path
from typing import Any

import _common as c
import fetch_robot
import fetch_security

GUARD_MS = 1000  # security: not scored just before the first official window
EDGE_MS = 250  # robot gripper: not scored around each open/closed change
RELEASE_BEFORE_MS = 500  # robot in-container: not scored around the release
RELEASE_AFTER_MS = 1500
SEC_MANIFEST = "events-security"
ROBOT_MANIFEST = "events-robot"

Interval = list[int]


def split_of(source_id: str) -> str:
    """tune or report; whole clips go to one side (hash of the source id)."""
    return "tune" if hashlib.sha256(source_id.encode()).digest()[0] % 2 == 0 else "report"


def fetch_security_clips(root: Path, manifest: dict[str, Any]) -> list[str]:
    ann = manifest["annotation"]
    ann_rel = f"security/source/{ann['name']}"
    c.download(
        fetch_security.url_for(manifest, ann["key"], ann["name"]),
        root / ann_rel,
        sha256=ann["sha256"],
    )
    rels = [ann_rel]
    zips: dict[str, c.RemoteZip] = {}
    changed = False
    for v in manifest["videos"]:
        rel = f"security/clips/{v['clip_id']}.mp4"
        dest = root / rel
        rels.append(rel)
        if not (v.get("sha256") and c.verify(dest, sha256=v["sha256"], size=v["size"])):
            if v["zip"] not in zips:
                zips[v["zip"]] = c.RemoteZip(
                    fetch_security.url_for(manifest, manifest["zip_keys"][v["zip"]], v["zip"])
                )
            zm = zips[v["zip"]].members[v["member"]]
            if zm.crc32 != v["crc32"] or zm.usize != v["size"]:
                raise RuntimeError(f"upstream zip changed for {v['video']}")
            c.log(f"extracting {v['video']} ({v['size'] / 1e6:.1f} MB)")
            sha = zips[v["zip"]].extract(v["member"], dest)
            if v.get("sha256") and sha != v["sha256"]:
                raise RuntimeError(f"sha256 mismatch for {v['video']}")
            if not v.get("sha256"):
                v["sha256"] = sha
                changed = True
        if "media" not in v:
            v["media"] = c.mp4_info(dest)
            changed = True
    if changed:
        path = c.MANIFESTS_DIR / f"{SEC_MANIFEST}.json"
        path.write_text(json.dumps(manifest, indent=1) + "\n")
        c.log(f"{path.name} updated with sha256 / media info (commit it)")
    return rels


def security_intervals(
    duration_ms: int, wins_ms: list[tuple[int, int]]
) -> tuple[list[Interval], list[Interval], list[Interval]]:
    """(positives, negatives, ignore) of one clip from its official windows."""
    if not wins_ms:
        return [], [[0, duration_ms]], []
    pos = [[s, min(e, duration_ms)] for s, e in wins_ms]
    first = wins_ms[0][0]
    neg = [[0, first - GUARD_MS]] if first - GUARD_MS > 0 else []
    ignore = [[max(0, first - GUARD_MS), first]] if first > 0 else []
    for (_, e1), (s2, _) in itertools.pairwise(wins_ms):
        if s2 > e1:
            ignore.append([e1, s2])
    if wins_ms[-1][1] < duration_ms:
        ignore.append([wins_ms[-1][1], duration_ms])
    return pos, neg, ignore


def security_lines(
    manifest: dict[str, Any], windows: dict[str, list[tuple[int, int]]], root_name: str, new: bool
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for v in manifest["videos"]:
        info = v["media"]
        fps = float(info["fps"])
        wins = [(round(s * 1000 / fps), round(e * 1000 / fps)) for s, e in windows[v["video"]]]
        pos, neg, ignore = security_intervals(int(info["duration_ms"]), wins)
        cls = v["class"]
        asks = [("incident", fetch_security.GENERIC_Q)]
        if cls in fetch_security.CLASS_ASK:
            asks.append(("class", fetch_security.CLASS_ASK[cls][0]))
        for key, question in asks:
            rows.append(
                {
                    "id": f"{v['clip_id']}-{key}",
                    "cell": "security",
                    "clip_id": v["clip_id"],
                    "source": manifest["source"],
                    "source_id": v["video"],
                    "license": manifest["license"],
                    "root": root_name,
                    "media": f"security/clips/{v['clip_id']}.mp4",
                    "duration_ms": int(info["duration_ms"]),
                    "question": question,
                    "ask": key,
                    "positives": pos,
                    "negatives": neg,
                    "ignore": ignore,
                    "split": split_of(v["video"]),
                    "in_frame_labels": not new,
                    "provenance": (
                        f"class {cls}; UCF-Crime official temporal annotation "
                        f"(windows {', '.join(f'{s}-{e} ms' for s, e in wins) or 'none'})"
                    ),
                }
            )
    return rows


def runs_ms(grip: list[float], fps: float, pred: Any) -> list[Interval]:
    """[start_ms, end_ms) of each run of trajectory steps where pred holds."""
    return [
        [round(s * 1000 / fps), round((e + 1) * 1000 / fps)]
        for s, e in fetch_robot.runs(grip, pred)
    ]


def subtract(spans: list[Interval], cut: list[Interval]) -> list[Interval]:
    """spans minus the union of cut (all half-open, in ms)."""
    out = [list(s) for s in spans]
    for a, b in cut:
        nxt: list[Interval] = []
        for s, e in out:
            if b <= s or a >= e:
                nxt.append([s, e])
                continue
            if s < a:
                nxt.append([s, a])
            if b < e:
                nxt.append([b, e])
        out = nxt
    return [s for s in out if s[1] > s[0]]


def robot_intervals(
    grip: list[float], fps: float, duration_ms: int
) -> dict[str, tuple[list[Interval], list[Interval], list[Interval]]]:
    closed = runs_ms(grip, fps, lambda g: g > fetch_robot.CLOSED)
    opened = runs_ms(grip, fps, lambda g: g < fetch_robot.OPEN)
    edges = sorted({t for s, e in closed + opened for t in (s, e) if 0 < t < duration_ms})
    cut = [[max(0, t - EDGE_MS), t + EDGE_MS] for t in edges]
    pos_g = subtract([[s, min(e, duration_ms)] for s, e in closed], cut)
    neg_g = subtract([[s, min(e, duration_ms)] for s, e in opened], cut)
    ign_g = subtract([[0, duration_ms]], pos_g + neg_g)
    out = {"gripper": (pos_g, neg_g, ign_g)}
    long_closed = [r for r in closed if r[1] - r[0] >= 2 * fetch_robot.STABLE_S * 1000]
    if long_closed:
        # Not in the container before the first grasp; in it once the gripper has let go
        # for the last time and stays open to the end. Grasp, carry and placement (and any
        # re-grasp) are not scored: the object can sit in the container while still held,
        # or be placed by an earlier grasp than the last one.
        grasp = closed[0][0]
        release = closed[-1][1]
        a = max(0, grasp - RELEASE_BEFORE_MS)
        b = min(duration_ms, release + RELEASE_AFTER_MS)
        pos_i = [[b, duration_ms]] if b < duration_ms else []
        neg_i = [[0, a]] if a > 0 else []
        out["in"] = (pos_i, neg_i, [[a, b]])
    return out


def robot_lines(
    manifest: dict[str, Any], root: Path, root_name: str, new: bool
) -> list[dict[str, Any]]:
    import h5py

    rows: list[dict[str, Any]] = []
    for ep in manifest["episodes"]:
        cid = ep["clip_id"]
        meta = json.loads((root / f"robot/episodes/{cid}/metadata.json").read_text())
        if not meta.get("success"):
            raise RuntimeError(f"{cid} is not a success episode")
        with h5py.File(root / f"robot/episodes/{cid}/trajectory.h5", "r") as h:
            grip = [float(x) for x in h["observation/robot_state/gripper_position"][:]]
        info = c.mp4_info(root / f"robot/clips/{cid}.mp4")
        fps = float(info["fps"])
        if abs(info["frames"] - len(grip)) > 2:
            raise RuntimeError(f"{cid}: {info['frames']} video frames vs {len(grip)} steps")
        duration = int(info["duration_ms"])
        questions = {
            "gripper": "Is the robot's gripper closed?",
            "in": f"Is the {ep['obj']} in the {ep['container']}?",
        }
        why = {
            "gripper": "DROID trajectory.h5 gripper_position (> 0.15 closed, < 0.05 open)",
            "in": (
                f"instruction '{ep['instruction']}', episode marked success; release = end of "
                "the last closed-gripper run in trajectory.h5"
            ),
        }
        for key, (pos, neg, ign) in robot_intervals(grip, fps, duration).items():
            rows.append(
                {
                    "id": f"{cid}-{key}",
                    "cell": "robot",
                    "clip_id": cid,
                    "source": manifest["source"],
                    "source_id": ep["uuid"],
                    "license": manifest["license"],
                    "root": root_name,
                    "media": f"robot/clips/{cid}.mp4",
                    "duration_ms": duration,
                    "question": questions[key],
                    "ask": key,
                    "positives": pos,
                    "negatives": neg,
                    "ignore": ign,
                    "split": split_of(ep["uuid"]),
                    "in_frame_labels": not new,
                    "provenance": why[key],
                }
            )
    return rows


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--data-root", required=True, type=Path, help="where the extra clips go")
    ap.add_argument("--bench-root", required=True, type=Path, help="data root of the frame set")
    ap.add_argument("--write-labels", action="store_true", help="write bench/labels/events-*.jsonl")
    args = ap.parse_args()
    root: Path = args.data_root
    sec = c.load_manifest(SEC_MANIFEST)
    rob = c.load_manifest(ROBOT_MANIFEST)
    rels = fetch_security_clips(root, sec)
    rels += robot_fetch(root, rob)
    c.write_sha256sums(root, rels)
    if not args.write_labels:
        return
    old_sec = c.load_manifest("security")
    old_rob = c.load_manifest("robot")
    windows = fetch_security.parse_annotations(
        args.bench_root / "security" / "source" / old_sec["annotation"]["name"]
    )
    sec_rows = security_lines(old_sec, windows, "bench", new=False)
    sec_rows += security_lines(sec, windows, "events", new=True)
    rob_rows = robot_lines(old_rob, args.bench_root, "bench", new=False)
    rob_rows += robot_lines(rob, root, "events", new=True)
    c.write_jsonl(c.LABELS_DIR / "events-security.jsonl", sec_rows)
    c.write_jsonl(c.LABELS_DIR / "events-robot.jsonl", rob_rows)
    c.log(f"wrote {len(sec_rows)} security and {len(rob_rows)} robot interval lines")


def robot_fetch(root: Path, manifest: dict[str, Any]) -> list[str]:
    """fetch_robot.fetch writes under <root>/robot/; paths returned relative to root."""
    return [f"robot/{r}" for r in fetch_robot.fetch(root, manifest)]


if __name__ == "__main__":
    main()
