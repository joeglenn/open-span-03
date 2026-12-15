"""Build the COUNT set from COCO val2017 instance annotations (stdlib only).

(image, category) pairs balanced over the true count: bins 0, 1, ..., 10 and
11+ (``--per-bin`` each, default 15, so 180 pairs). Rules:
- only images whose licence allows reuse (CC BY 2.0, CC BY-SA 2.0, "no known
  copyright restrictions"), as in H7;
- no crowd annotation for that category in the image (a crowd box has no count);
- every instance of the category at least ``--min-area`` px^2 (default 64,
  i.e. 8 x 8 px), so the truth does not hinge on a few invisible pixels;
- count 0 = a category absent from the image (COCO labels all 80 exhaustively),
  drawn from the categories used in the other bins;
- categories spread round-robin inside each bin; "dining table" excluded
  (tables are boxed as surfaces, not counted); images of the H7 set excluded.

Writes manifest.json ({"images", "counts": [{image_id, category, count}]}) and
downloads the images. Data stays outside git.

Usage: python p2_counts.py --ann instances_val2017.json --h7 H7DATA --out DIR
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

OK_LICENCES = {4, 5, 7}
EXCLUDE = {"dining table"}
CAP = 11  # bin "11+"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ann", required=True)
    ap.add_argument("--h7", required=True, help="H7 data dir: its images are not reused")
    ap.add_argument("--out", required=True)
    ap.add_argument("--per-bin", type=int, default=15)
    ap.add_argument("--min-area", type=float, default=64.0)
    ap.add_argument("--seed", type=int, default=11)
    a = ap.parse_args()
    rng = random.Random(a.seed)
    d = json.loads(Path(a.ann).read_text())
    cats = {c["id"]: c["name"] for c in d["categories"]}
    lic = {x["id"]: x for x in d["licenses"]}
    h7 = {int(k) for k in json.loads((Path(a.h7) / "manifest.json").read_text())["images"]}
    images = {i["id"]: i for i in d["images"] if i["license"] in OK_LICENCES and i["id"] not in h7}
    per: dict[int, dict[int, list[dict[str, Any]]]] = collections.defaultdict(lambda: collections.defaultdict(list))
    for x in d["annotations"]:
        if x["image_id"] in images:
            per[x["image_id"]][x["category_id"]].append(x)
    bins: dict[int, dict[str, list[int]]] = {b: collections.defaultdict(list) for b in range(1, CAP + 1)}
    for iid, by_cat in per.items():
        for cid, anns in by_cat.items():
            name = cats[cid]
            if name in EXCLUDE or any(x["iscrowd"] for x in anns):
                continue
            if any(x["area"] < a.min_area for x in anns):
                continue
            bins[min(len(anns), CAP)][name].append(iid)
    used: set[int] = set()
    picked: list[dict[str, Any]] = []
    for b in range(CAP, 0, -1):  # rare bins first so they get first pick of images
        by_cat = bins[b]
        names = sorted(by_cat)
        rng.shuffle(names)
        for n in names:
            rng.shuffle(by_cat[n])
        got = 0
        while got < a.per_bin and any(by_cat[n] for n in names):
            for n in names:
                while by_cat[n] and by_cat[n][-1] in used:
                    by_cat[n].pop()
                if by_cat[n] and got < a.per_bin:
                    iid = by_cat[n].pop()
                    used.add(iid)
                    cnt = len(per[iid][next(c for c in cats if cats[c] == n)])
                    picked.append({"image_id": iid, "category": n, "count": cnt})
                    got += 1
        print(f"bin {b}{'+' if b == CAP else ''}: {got}")
    pool = sorted({p["category"] for p in picked})
    rest = [i for i in images if i not in used and per.get(i)]
    rng.shuffle(rest)
    for iid in rest[: a.per_bin]:
        present = {cats[c] for c in per[iid]}
        name = rng.choice([c for c in pool if c not in present])
        used.add(iid)
        picked.append({"image_id": iid, "category": name, "count": 0})
    out = Path(a.out).expanduser()
    (out / "images").mkdir(parents=True, exist_ok=True)
    man = {
        "source": "COCO val2017 instances (annotations CC BY 4.0; images per-image Flickr licence)",
        "rules": {"per_bin": a.per_bin, "min_area_px2": a.min_area, "cap": f"{CAP}+",
                  "excluded_categories": sorted(EXCLUDE), "seed": a.seed},
        "images": {str(i): {"file": images[i]["file_name"], "width": images[i]["width"],
                            "height": images[i]["height"], "licence": lic[images[i]["license"]]["name"],
                            "flickr_url": images[i]["flickr_url"]} for i in sorted(used)},
        "counts": picked,
    }
    (out / "manifest.json").write_text(json.dumps(man, indent=1))

    def fetch(i: int) -> None:
        dst = out / "images" / images[i]["file_name"]
        if not dst.exists():
            urllib.request.urlretrieve(images[i]["coco_url"], dst)

    with concurrent.futures.ThreadPoolExecutor(8) as ex:
        list(ex.map(fetch, sorted(used)))
    hist = collections.Counter(min(p["count"], CAP) for p in picked)
    print(f"{len(picked)} pairs over {len({p['category'] for p in picked})} categories; "
          f"bins {dict(sorted(hist.items()))}")


if __name__ == "__main__":
    main()
