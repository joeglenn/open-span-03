"""Build the H7 evaluation subset from COCO val2017 (stdlib only).

Reads instances_val2017.json, keeps only images whose licence allows reuse
(CC BY 2.0, CC BY-SA 2.0, "no known copyright restrictions"), and writes
manifest.json with:

- pointing: (image, category) pairs where the category has exactly one
  non-crowd instance in the image, balanced over COCO size classes
  (small < 32^2 px area, medium < 96^2, large) and spread over categories.
- negatives_test / negatives_calib: (image, category) pairs where the category
  is absent from the image (COCO labels all 80 categories exhaustively).

Then downloads the needed images. Data stays outside git.

Usage: python h7_data.py --ann instances_val2017.json --out DIR [--per-size 100]
"""

from __future__ import annotations

import argparse
import collections
import concurrent.futures
import json
import random
import urllib.request
from pathlib import Path
from typing import Any

OK_LICENCES = {4, 5, 7}  # CC BY 2.0, CC BY-SA 2.0, no known copyright restrictions


def size_class(area: float) -> str:
    if area < 32**2:
        return "small"
    if area < 96**2:
        return "medium"
    return "large"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ann", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--per-size", type=int, default=100)
    ap.add_argument("--negatives", type=int, default=50)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()
    rng = random.Random(args.seed)
    d = json.loads(Path(args.ann).read_text())
    cats = {c["id"]: c["name"] for c in d["categories"]}
    lic = {x["id"]: x for x in d["licenses"]}
    images = {i["id"]: i for i in d["images"] if i["license"] in OK_LICENCES}
    by_img: dict[int, list[dict[str, Any]]] = collections.defaultdict(list)
    for a in d["annotations"]:
        if a["image_id"] in images:
            by_img[a["image_id"]].append(a)

    # candidate pointing pairs, bucketed by size then category
    buckets: dict[str, dict[int, list[dict[str, Any]]]] = {
        s: collections.defaultdict(list) for s in ("small", "medium", "large")
    }
    for iid, anns in by_img.items():
        per_cat: dict[int, list[dict[str, Any]]] = collections.defaultdict(list)
        for a in anns:
            per_cat[a["category_id"]].append(a)
        for cid, lst in per_cat.items():
            if len(lst) == 1 and not lst[0]["iscrowd"]:
                a = lst[0]
                buckets[size_class(a["area"])][cid].append(
                    {
                        "image_id": iid,
                        "category": cats[cid],
                        "bbox": a["bbox"],
                        "area": a["area"],
                        "size": size_class(a["area"]),
                    }
                )
    used: set[int] = set()
    pointing: list[dict[str, Any]] = []
    for by_cat in buckets.values():
        for lst in by_cat.values():
            rng.shuffle(lst)
        order = list(by_cat)
        rng.shuffle(order)
        picked = 0
        while picked < args.per_size and any(by_cat[c] for c in order):
            for cid in order:
                while by_cat[cid] and by_cat[cid][-1]["image_id"] in used:
                    by_cat[cid].pop()
                if by_cat[cid] and picked < args.per_size:
                    item = by_cat[cid].pop()
                    used.add(item["image_id"])
                    pointing.append(item)
                    picked += 1
    # negatives: images not used above, with a category absent from the image
    rest = [i for i in images if i not in used and by_img.get(i)]
    rng.shuffle(rest)
    negs: list[dict[str, Any]] = []
    for iid in rest[: 2 * args.negatives]:
        present = {a["category_id"] for a in by_img[iid]}
        cid = rng.choice([c for c in cats if c not in present])
        negs.append({"image_id": iid, "category": cats[cid]})
        used.add(iid)

    out = Path(args.out).expanduser()
    (out / "images").mkdir(parents=True, exist_ok=True)
    manifest = {
        "source": "COCO val2017 (annotations CC BY 4.0; images per-image Flickr licence)",
        "licences_kept": {k: lic[k]["name"] for k in sorted(OK_LICENCES)},
        "images": {
            str(i): {
                "file": images[i]["file_name"],
                "width": images[i]["width"],
                "height": images[i]["height"],
                "licence": lic[images[i]["license"]]["name"],
                "flickr_url": images[i]["flickr_url"],
            }
            for i in sorted(used)
        },
        "pointing": pointing,
        "negatives_test": negs[: args.negatives],
        "negatives_calib": negs[args.negatives :],
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1))

    def fetch(i: int) -> str:
        dst = out / "images" / images[i]["file_name"]
        if not dst.exists():
            urllib.request.urlretrieve(images[i]["coco_url"], dst)
        return dst.name

    with concurrent.futures.ThreadPoolExecutor(8) as ex:
        n = sum(1 for _ in ex.map(fetch, sorted(used)))
    sizes = collections.Counter(p["size"] for p in pointing)
    ncat = len({p["category"] for p in pointing})
    print(f"pointing pairs {len(pointing)} {dict(sizes)} over {ncat} categories")
    print(f"negatives test {len(manifest['negatives_test'])} calib "
          f"{len(manifest['negatives_calib'])}; images downloaded {n}")


if __name__ == "__main__":
    main()
