#!/usr/bin/env python3
"""General scenario: 16 everyday stock clips from Pexels, labelled by hand.

One question per clip (the demo-wall questions: looking at the camera, what is
below, which vehicle, holding food, motorbike, person, street lights, how many
people, hands on keyboard, eating, crowded street, camera in view, how many
animals). Labels were set by looking at frames extracted at the listed times;
they live in manifests/general.json next to each clip's creator and licence.

Downloads an HD rendition of each clip (1280x720 if Pexels has it, else the
next listed size), records the file URL and sha256 in the manifest on the first
run, and verifies them later.

Layout under <data-root>/general/:
  clips/<clip_id>.mp4
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import _common as c

SCENARIO = "general"


RENDITIONS = ["?h=720&w=1280", "?h=1280&w=720", "?h=1080&w=1920", "?h=1920&w=1080", ""]


def resolve(base: str) -> str:
    """Final file URL of the smallest listed rendition that exists (HD first)."""
    for q in RENDITIONS:
        try:
            with c.open_url(base + q, tries=1) as resp:
                return resp.geturl()
        except RuntimeError:
            continue
    raise RuntimeError(f"no rendition found for {base}")


def fetch(root: Path, manifest: dict) -> list[str]:
    rels, changed = [], False
    for clip in manifest["clips"]:
        rel = f"clips/{clip['clip_id']}.mp4"
        dest = root / SCENARIO / rel
        if not clip.get("file_url"):
            clip["file_url"] = resolve(manifest["download"].format(id=clip["pexels_id"]))
            changed = True
        sha = c.download(clip["file_url"], dest, sha256=clip.get("sha256"), size=clip.get("size"))
        if not clip.get("sha256"):
            clip["sha256"], clip["size"] = sha, dest.stat().st_size
            changed = True
        if "media" not in clip:
            clip["media"] = c.mp4_info(dest)
            changed = True
        rels.append(rel)
    if changed:
        (c.MANIFESTS_DIR / f"{SCENARIO}.json").write_text(
            json.dumps(manifest, indent=1, ensure_ascii=False) + "\n"
        )
        c.log("manifest updated with sha256 / media info (commit it)")
    return rels


def build_labels(manifest: dict) -> list[dict]:
    rows: list[dict] = []
    for clip in manifest["clips"]:
        ask = clip.get("ask")
        if not ask:
            continue
        for m in clip.get("moments", []):
            rows.append(
                {
                    "id": f"{clip['clip_id']}-t{m['t_ms']}",
                    "scenario": SCENARIO,
                    "clip_id": clip["clip_id"],
                    "source": f"Pexels: '{clip['title']}' by {clip['creator']}",
                    "source_id": clip["page"],
                    "license": "Pexels License",
                    "media": f"{SCENARIO}/clips/{clip['clip_id']}.mp4",
                    "media_kind": "video",
                    "t_ms": m["t_ms"],
                    "ask": ask,
                    "truth": m["truth"],
                    "notes": "hand label from the frame at t_ms"
                    + (f"; {m['note']}" if m.get("note") else ""),
                }
            )
    return rows


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--data-root", required=True, type=Path)
    ap.add_argument(
        "--write-labels", action="store_true", help="rewrite bench/labels/general.jsonl"
    )
    args = ap.parse_args()
    manifest = c.load_manifest(SCENARIO)
    rels = fetch(args.data_root, manifest)
    c.write_sha256sums(args.data_root / SCENARIO, rels)
    if args.write_labels:
        rows = build_labels(manifest)
        c.write_jsonl(c.LABELS_DIR / f"{SCENARIO}.jsonl", rows)
        c.log(f"wrote {len(rows)} label lines")


if __name__ == "__main__":
    main()
