#!/usr/bin/env python3
"""Wildlife scenario: Seattle(ish) Camera Traps (LILA BC, CDLA-Permissive 1.0).

Steps (all re-runnable):
  1. Download the dataset metadata (COCO Camera Traps JSON) and the published
     MegaDetector v1000-redwood results (with repeat-detection elimination).
  2. Download the image sequences pinned in manifests/wildlife.json and check
     each image against the md5 published by the bucket.
  3. With --write-labels, rebuild bench/labels/wildlife.jsonl from the two
     source files.

--reselect re-runs the sequence selection and rewrites the manifest (only
needed when changing the selection rules; the committed manifest is pinned).

Layout under <data-root>/wildlife/:
  source/                      metadata zips
  clips/<clip_id>/frame_NNN.jpg  frames of one camera-trap sequence
"""

from __future__ import annotations

import argparse
import json
import random
import urllib.parse
import zipfile
from collections import defaultdict
from pathlib import Path

import _common as c

SCENARIO = "wildlife"
SOURCE = "Seattle(ish) Camera Traps (LILA BC)"
LICENSE = "CDLA-Permissive-1.0"
IMAGE_BASE = "https://storage.googleapis.com/public-datasets-lila/seattleish-camera-traps/"
GCS_API = "https://storage.googleapis.com/storage/v1/b/public-datasets-lila/o/"
METADATA = {
    "cct": {
        "url": "https://storage.googleapis.com/public-datasets-lila/seattleish-camera-traps/seattleish_camera_traps.json.zip",
        "file": "seattleish_camera_traps.json.zip",
        "member": "seattleish_camera_traps.json",
        "sha256": "6cb53b8146995840f6a7244096855acff67aeeb1ac0db859c133c42254e9ee14",
    },
    "md": {
        "url": "https://lila.science/public/lila-md-results/seattleish-camera-traps-2025-03-23-v1000.0.0-redwood_detections.filtered.json.zip",
        "file": "seattleish-camera-traps-md1000-redwood-rde.json.zip",
        "member": "seattleish-camera-traps-2025-03-23-v1000.0.0-redwood_detections.filtered.json",
        "sha256": "dee73cde4bb1dd429aa09a9d86f3f98a0f3bd5dcd3a021bea0c464bef1ca4135",
    },
}

# Dataset category -> answer key of the species question.
SPECIES_KEY = {
    "coyote": "coyote",
    "deer": "deer",
    "dog": "dog",
    "raccoon": "raccoon",
    "rabbit": "rabbit",
    "squirrel": "squirrel",
    "bobcat": "bobcat",
    "cat": "cat",
    "bear": "other",
    "otter": "other",
    "possum": "other",
    "heron": "bird",
    "owl": "bird",
    "crow": "bird",
    "junco": "bird",
    "robin": "bird",
    "sparrow": "bird",
    "spotted_towhee": "bird",
    "varied_thrush": "bird",
    "northern_flicker": "bird",
    "goose": "bird",
    "chicken": "bird",
    "bird": "bird",
}
SPECIES_OPTIONS = [
    "coyote",
    "deer",
    "dog",
    "raccoon",
    "rabbit",
    "squirrel",
    "bobcat",
    "cat",
    "bird",
    "other",
    "none",
]
NOT_ANIMAL = {"empty", "dan", "vehicle", "unknown", "bee", "insect"}

ANIMAL_CONF = 0.5  # MegaDetector boxes at or above this count as an animal/person
GRAY_LOW = (
    0.2  # a detection between GRAY_LOW and ANIMAL_CONF makes the frame ambiguous: frame skipped
)

# Sequences to pick per group when reselecting.
QUOTA = {
    "coyote": 3,
    "squirrel": 3,
    "deer": 3,
    "raccoon": 2,
    "rabbit": 2,
    "dog": 2,
    "bird": 2,
    "bobcat": 1,
    "dan": 2,
    "dan+dog": 2,
    "mixed_empty": 3,
    "empty": 3,
    "multi": 5,
}


def src_dir(root: Path) -> Path:
    return root / SCENARIO / "source"


def fetch_metadata(root: Path) -> tuple[dict, dict]:
    out = []
    for meta in METADATA.values():
        dest = src_dir(root) / meta["file"]
        c.download(meta["url"], dest, sha256=meta["sha256"])
        with zipfile.ZipFile(dest) as z:
            out.append(json.loads(z.read(meta["member"])))
    return out[0], out[1]


def index_sources(cct: dict, md: dict) -> tuple[dict, dict, dict]:
    cats = {x["id"]: x["name"] for x in cct["categories"]}
    labels: dict[str, set[str]] = defaultdict(set)
    for a in cct["annotations"]:
        labels[a["image_id"]].add(cats[a["category_id"]])
    dets = {x["file"]: x.get("detections") or [] for x in md["images"]}
    seqs: dict[str, list[dict]] = defaultdict(list)
    for im in cct["images"]:
        if "seq_id" in im:
            seqs[im["seq_id"]].append(im)
    for v in seqs.values():
        v.sort(key=lambda x: x["frame_num"])
    return labels, dets, seqs


def frame_truth(labels: set[str], dets: list[dict]) -> dict | None:
    """Derive per-frame truth from the image-level tags and MegaDetector boxes.

    Returns None when tags and detector disagree or are ambiguous: such frames
    are not used.
    """
    if labels & {"unknown", "vehicle", "bee", "insect"}:
        return None
    if any(GRAY_LOW <= d["conf"] < ANIMAL_CONF for d in dets):
        return None
    animals = [d for d in dets if d["category"] == "1" and d["conf"] >= ANIMAL_CONF]
    people = [d for d in dets if d["category"] == "2" and d["conf"] >= ANIMAL_CONF]
    vehicles = [d for d in dets if d["category"] == "3" and d["conf"] >= ANIMAL_CONF]
    species = labels - NOT_ANIMAL
    has_person = "dan" in labels
    if vehicles:
        return None
    if labels == {"empty"}:
        if animals or people:
            return None
        return {
            "species": "none",
            "count": 0,
            "person": False,
            "animal_boxes": [],
            "person_boxes": [],
        }
    if "empty" in labels or len(species) > 1:
        return None
    if bool(species) != bool(animals) or has_person != bool(people):
        return None
    sp = SPECIES_KEY.get(next(iter(species)), "other") if species else "none"
    return {
        "species": sp,
        "count": len(animals),
        "person": has_person,
        "animal_boxes": [xywh_to_xyxy(d["bbox"]) for d in animals],
        "person_boxes": [xywh_to_xyxy(d["bbox"]) for d in people],
    }


def xywh_to_xyxy(b: list[float]) -> list[float]:
    x, y, w, h = b
    return [round(x, 4), round(y, 4), round(min(1.0, x + w), 4), round(min(1.0, y + h), 4)]


def seq_group(frame_labels: list[set[str]]) -> str | None:
    allx = set().union(*frame_labels)
    species = allx - NOT_ANIMAL
    if allx == {"empty"}:
        return "empty"
    if "empty" in allx and len(species) == 1 and "dan" not in allx:
        return "mixed_empty"
    if allx == {"dan"}:
        return "dan"
    if allx == {"dan", "dog"}:
        return "dan+dog"
    if len(species) == 1 and not (allx - species):
        sp = next(iter(species))
        key = SPECIES_KEY.get(sp, "other")
        return key if key in QUOTA else None
    return None


def reselect(cct: dict, md: dict, seed: int = 20261208) -> dict:
    labels, dets, seqs = index_sources(cct, md)
    rng = random.Random(seed)
    by_group: dict[str, list[str]] = defaultdict(list)
    for sid in sorted(seqs):
        ims = seqs[sid]
        if not 3 <= len(ims) <= 5:
            continue
        fl = [labels[i["id"]] for i in ims]
        g = seq_group(fl)
        if g is None:
            continue
        truths = [frame_truth(labels[i["id"]], dets.get(i["file_name"], [])) for i in ims]
        if any(t is None for t in truths):
            continue
        if g == "mixed_empty" and not any(t and t["count"] == 0 for t in truths):
            continue
        if g not in ("dan", "empty") and any(t and t["count"] >= 2 for t in truths):
            g = "multi"  # sequences with two or more animals in a frame
        by_group[g].append(sid)
    picked: list[str] = []
    for g, n in QUOTA.items():
        pool = by_group.get(g, [])
        rng.shuffle(pool)
        # prefer different camera locations within a group
        seen_loc: set[str] = set()
        chosen: list[str] = []
        for sid in pool:
            loc = seqs[sid][0]["location"]
            if loc in seen_loc:
                continue
            seen_loc.add(loc)
            chosen.append(sid)
            if len(chosen) == n:
                break
        for sid in pool:
            if len(chosen) == n:
                break
            if sid not in chosen:
                chosen.append(sid)
        c.log(f"group {g}: {len(pool)} eligible, picked {len(chosen)}")
        picked.extend(chosen)
    clips = []
    for i, sid in enumerate(picked):
        frames = []
        for im in seqs[sid]:
            name = "seattleish-camera-traps/" + im["file_name"]
            meta = json.loads(c.read_url(GCS_API + urllib.parse.quote(name, safe="")))
            frames.append(
                {
                    "file_name": im["file_name"],
                    "size": int(meta["size"]),
                    "md5": c.gcs_md5_hex(meta["md5Hash"]),
                }
            )
        clips.append(
            {
                "clip_id": f"wl{i:03d}",
                "seq_id": sid,
                "location": seqs[sid][0]["location"],
                "frames": frames,
            }
        )
    return {
        "source": SOURCE,
        "license": LICENSE,
        "image_base": IMAGE_BASE,
        "seed": seed,
        "clips": clips,
    }


def fetch_images(root: Path, manifest: dict) -> list[str]:
    rels = []
    for clip in manifest["clips"]:
        for k, fr in enumerate(clip["frames"]):
            rel = f"{SCENARIO}/clips/{clip['clip_id']}/frame_{k:03d}.jpg"
            url = manifest["image_base"] + urllib.parse.quote(fr["file_name"])
            c.download(url, root / rel, md5=fr["md5"], size=fr["size"])
            rels.append(rel)
    c.log(f"wildlife: {len(rels)} frames present")
    return rels


def build_labels(cct: dict, md: dict, manifest: dict) -> list[dict]:
    labels, dets, _ = index_sources(cct, md)
    rows: list[dict] = []
    for clip in manifest["clips"]:
        media = f"{SCENARIO}/clips/{clip['clip_id']}"
        for k, fr in enumerate(clip["frames"]):
            t = frame_truth(labels[fr["file_name"]], dets.get(fr["file_name"], []))
            if t is None:
                continue
            base = {
                "scenario": SCENARIO,
                "clip_id": clip["clip_id"],
                "source": SOURCE,
                "source_id": fr["file_name"],
                "license": LICENSE,
                "media": media,
                "media_kind": "frames",
                "frame": k,
            }
            tags = ",".join(sorted(labels[fr["file_name"]]))
            rows.append(
                base
                | {
                    "id": f"{clip['clip_id']}-f{k}-species",
                    "ask": {
                        "kind": "choice",
                        "question": (
                            "Which animal is in this image? Answer none if there is no animal."
                        ),
                        "options": SPECIES_OPTIONS,
                    },
                    "truth": t["species"],
                    "notes": f"species from dataset tag(s): {tags}",
                }
            )
            cnt = t["count"]
            rows.append(
                base
                | {
                    "id": f"{clip['clip_id']}-f{k}-count",
                    "ask": {
                        "kind": "count",
                        "question": "How many animals are visible? People do not count.",
                        "options": [],
                    },
                    "truth": str(cnt) if cnt <= 10 else "more",
                    "boxes": t["animal_boxes"],
                    "notes": (
                        "count and boxes = MegaDetector v1000-redwood (RDE) animal boxes "
                        f"with conf >= {ANIMAL_CONF}, "
                        f"frame kept only where they agree with dataset tag(s): {tags}"
                    ),
                }
            )
            rows.append(
                base
                | {
                    "id": f"{clip['clip_id']}-f{k}-person",
                    "ask": {
                        "kind": "bool",
                        "question": "Is a person visible?",
                        "options": ["yes", "no"],
                    },
                    "truth": "yes" if t["person"] else "no",
                    "boxes": t["person_boxes"],
                    "notes": (
                        "from dataset tag 'dan' (the only person in this dataset); "
                        f"boxes = MegaDetector person boxes conf >= {ANIMAL_CONF}"
                    ),
                }
            )
    return rows


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--data-root", required=True, type=Path)
    ap.add_argument(
        "--reselect",
        action="store_true",
        help="re-run selection and rewrite manifests/wildlife.json",
    )
    ap.add_argument(
        "--write-labels", action="store_true", help="rewrite bench/labels/wildlife.jsonl"
    )
    args = ap.parse_args()
    root: Path = args.data_root
    cct, md = fetch_metadata(root)
    mpath = c.MANIFESTS_DIR / f"{SCENARIO}.json"
    if args.reselect or not mpath.exists():
        manifest = reselect(cct, md)
        mpath.write_text(json.dumps(manifest, indent=1) + "\n")
    manifest = json.loads(mpath.read_text())
    rels = fetch_images(root, manifest)
    srcs = [f"{SCENARIO}/source/{m['file']}" for m in METADATA.values()]
    c.write_sha256sums(root / SCENARIO, [r.split("/", 1)[1] for r in rels + srcs])
    if args.write_labels:
        rows = build_labels(cct, md, manifest)
        c.write_jsonl(c.LABELS_DIR / f"{SCENARIO}.jsonl", rows)
        c.log(f"wrote {len(rows)} label lines")


if __name__ == "__main__":
    main()
