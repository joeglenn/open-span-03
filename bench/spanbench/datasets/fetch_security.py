#!/usr/bin/env python3
"""Security scenario: UCF-Crime test videos with the official temporal annotations.

UCF-Crime is NOT redistributed. This script downloads a pinned subset of the
official test videos for local evaluation only. The official release is a
Dropbox folder of large zip files; the script reads single members out of
those zips with HTTP range requests (about 160 MB in total instead of ~100 GB)
and checks each member against the CRC32 stored in the zip, then against the
sha256 pinned in manifests/security.json once it is known.

Labels are built from Temporal_Anomaly_Annotation_for_Testing_Videos.txt
(start/end frame indices of each anomaly). Moments inside a window are labelled
"incident happening = yes"; moments at least MARGIN_MS before the first window,
and moments in the normal test videos, are "no".

Layout under <data-root>/security/:
  source/Temporal_Anomaly_Annotation_for_Testing_Videos.txt
  clips/<clip_id>.mp4
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import _common as c

SCENARIO = "security"
MARGIN_MS = 3000  # distance kept from window edges for "no" moments
INSIDE_EDGE_MS = 500  # distance kept from window edges for "yes" moments

# class -> (class-specific question, choice key)
CLASS_ASK = {
    "Fighting": ("Are people fighting?", "fight"),
    "Robbery": ("Is someone being robbed?", "robbery"),
    "Assault": ("Is someone being physically attacked?", "assault"),
    "Shooting": ("Is someone shooting a gun?", "shooting"),
    "Burglary": ("Is someone breaking in or burgling this place?", "burglary"),
    "RoadAccidents": ("Is a road accident happening?", "road_accident"),
    "Explosion": ("Is there an explosion?", "explosion"),
    "Arrest": ("Is someone being arrested by police?", "arrest"),
    "Vandalism": ("Is someone damaging property?", "vandalism"),
    "Stealing": ("Is someone stealing something?", "stealing"),
    "Shoplifting": ("Is someone shoplifting?", "shoplifting"),
    "Arson": ("Is someone setting a fire?", "arson"),
    "Abuse": ("Is someone being abused?", "abuse"),
}
CHOICE_OPTIONS = [*sorted(k for _, k in CLASS_ASK.values()), "none"]
GENERIC_Q = "Is a crime, fight, accident or other dangerous incident happening right now?"
CHOICE_Q = (
    "What kind of incident is happening right now? Answer none if nothing unusual is happening."
)


def url_for(manifest: dict, key: str, name: str) -> str:
    return manifest["url_template"].format(key=key, name=name)


def fetch(root: Path, manifest: dict) -> list[str]:
    ann = manifest["annotation"]
    ann_rel = f"source/{ann['name']}"
    c.download(
        url_for(manifest, ann["key"], ann["name"]), root / SCENARIO / ann_rel, sha256=ann["sha256"]
    )
    rels = [ann_rel]
    zips: dict[str, c.RemoteZip] = {}
    changed = False
    for v in manifest["videos"]:
        rel = f"clips/{v['clip_id']}.mp4"
        dest = root / SCENARIO / rel
        rels.append(rel)
        if v.get("sha256") and c.verify(dest, sha256=v["sha256"], size=v["size"]):
            continue
        if v["zip"] not in zips:
            zips[v["zip"]] = c.RemoteZip(
                url_for(manifest, manifest["zip_keys"][v["zip"]], v["zip"])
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
    for v in manifest["videos"]:
        if "media" not in v:
            v["media"] = c.mp4_info(root / SCENARIO / f"clips/{v['clip_id']}.mp4")
            changed = True
    if changed:
        (c.MANIFESTS_DIR / f"{SCENARIO}.json").write_text(json.dumps(manifest, indent=1) + "\n")
        c.log("manifest updated with sha256 / media info (commit it)")
    return rels


def parse_annotations(path: Path) -> dict[str, list[tuple[int, int]]]:
    out: dict[str, list[tuple[int, int]]] = {}
    for line in path.read_text().splitlines():
        f = line.split()
        if len(f) < 6:
            continue
        s1, e1, s2, e2 = (int(x) for x in f[2:6])
        wins = [(s1, e1)] if s1 >= 0 else []
        if s2 >= 0:
            wins.append((s2, e2))
        out[f[0]] = wins
    return out


def moments(duration_ms: int, wins_ms: list[tuple[int, int]]) -> list[tuple[int, bool]]:
    """Pick label times.

    Inside each window: three moments at 1/4, 1/2 and 3/4 of it. Outside: one
    moment in the middle of the stretch before the first window, keeping
    MARGIN_MS from it. Nothing after or between windows: the official windows
    often end while the fight, fire or wreck is still in view (found in the
    spot check), so "no" there is not reliable. Normal videos get six evenly
    spaced "no" moments.
    """
    if not wins_ms:
        return [(round(duration_ms * f), False) for f in (0.1, 0.25, 0.4, 0.55, 0.7, 0.85)]
    out: list[tuple[int, bool]] = []
    for s, e in wins_ms:
        if e - s >= 2 * INSIDE_EDGE_MS:
            out += [(round(s + (e - s) * f), True) for f in (0.25, 0.5, 0.75)]
    lo, hi = 500, wins_ms[0][0] - MARGIN_MS
    if hi >= lo:
        out.append((round((lo + hi) / 2), False))
    return sorted(out)


def build_labels(root: Path, manifest: dict) -> list[dict]:
    windows = parse_annotations(root / SCENARIO / "source" / manifest["annotation"]["name"])
    rows: list[dict] = []
    for v in manifest["videos"]:
        info = v["media"]
        fps = float(info["fps"])  # annotation numbers are frame indices of the video itself
        wins_ms = [(round(s * 1000 / fps), round(e * 1000 / fps)) for s, e in windows[v["video"]]]
        cls = v["class"]
        base = {
            "scenario": SCENARIO,
            "clip_id": v["clip_id"],
            "source": manifest["source"],
            "source_id": v["video"],
            "license": manifest["license"],
            "media": f"{SCENARIO}/clips/{v['clip_id']}.mp4",
            "media_kind": "video",
        }
        wtxt = ", ".join(f"{s}-{e} ms" for s, e in wins_ms) or "none (normal video)"
        for t_ms, inside in moments(info["duration_ms"], wins_ms):
            where = "inside" if inside else "outside"
            note = f"class {cls}; official windows {wtxt}; t is {where} a window"
            rid = f"{v['clip_id']}-t{t_ms}"
            if rid in manifest.get("drop", {}):
                continue
            rows.append(
                base
                | {
                    "id": f"{rid}-incident",
                    "t_ms": t_ms,
                    "ask": {"kind": "bool", "question": GENERIC_Q, "options": ["yes", "no"]},
                    "truth": "yes" if inside else "no",
                    "notes": note,
                }
            )
            rows.append(
                base
                | {
                    "id": f"{rid}-kind",
                    "t_ms": t_ms,
                    "ask": {"kind": "choice", "question": CHOICE_Q, "options": CHOICE_OPTIONS},
                    "truth": CLASS_ASK[cls][1] if inside else "none",
                    "notes": note,
                }
            )
            if cls in CLASS_ASK:
                rows.append(
                    base
                    | {
                        "id": f"{rid}-class",
                        "t_ms": t_ms,
                        "ask": {
                            "kind": "bool",
                            "question": CLASS_ASK[cls][0],
                            "options": ["yes", "no"],
                        },
                        "truth": "yes" if inside else "no",
                        "notes": note,
                    }
                )
    return rows


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--data-root", required=True, type=Path)
    ap.add_argument(
        "--write-labels", action="store_true", help="rewrite bench/labels/security.jsonl"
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
