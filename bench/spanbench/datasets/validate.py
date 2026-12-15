#!/usr/bin/env python3
"""Validate bench/labels/*.jsonl against schema.json and the media on disk.

Usage: validate.py --data-root DIR [--labels DIR] [files...]

Checks every line against bench/labels/schema.json (a small stdlib JSON
Schema subset is interpreted: type, enum, const, required, properties,
additionalProperties, items, min/maxItems, minimum/maximum, minLength,
pattern, uniqueItems, allOf, if/then, not), then:
  * ids are unique per file and scenario matches the file name;
  * choice truth is one of the options; boxes have x0 < x1 and y0 < y1;
  * the media exists under --data-root (frame file for frame sequences);
  * t_ms is inside the video (MP4 duration read from the file).
Prints per-scenario counts. Exit code 1 on any error.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

import _common as c

TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
}


def check(value: object, schema: dict, path: str, errs: list[str]) -> None:
    t = schema.get("type")
    if t:
        ok = isinstance(value, TYPES[t]) and not (
            t in ("integer", "number") and isinstance(value, bool)
        )
        if not ok:
            errs.append(f"{path}: expected {t}")
            return
    if "enum" in schema and value not in schema["enum"]:
        errs.append(f"{path}: {value!r} not in {schema['enum']}")
    if "const" in schema and value != schema["const"]:
        errs.append(f"{path}: {value!r} != {schema['const']!r}")
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            errs.append(f"{path}: too short")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            errs.append(f"{path}: {value!r} does not match {schema['pattern']}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errs.append(f"{path}: {value} < {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errs.append(f"{path}: {value} > {schema['maximum']}")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0) or len(value) > schema.get("maxItems", 1 << 30):
            errs.append(f"{path}: wrong number of items ({len(value)})")
        if schema.get("uniqueItems") and len({json.dumps(v) for v in value}) != len(value):
            errs.append(f"{path}: items not unique")
        if "items" in schema:
            for i, v in enumerate(value):
                check(v, schema["items"], f"{path}[{i}]", errs)
    if isinstance(value, dict):
        for k in schema.get("required", []):
            if k not in value:
                errs.append(f"{path}: missing {k}")
        props = schema.get("properties", {})
        for k, v in value.items():
            if k in props:
                check(v, props[k], f"{path}.{k}", errs)
            elif schema.get("additionalProperties") is False:
                errs.append(f"{path}: unexpected key {k}")
    for sub in schema.get("allOf", []):
        check(value, sub, path, errs)
    if "if" in schema:
        probe: list[str] = []
        check(value, schema["if"], path, probe)
        if not probe and "then" in schema:
            check(value, schema["then"], path, errs)
    if "not" in schema:
        probe = []
        check(value, schema["not"], path, probe)
        if not probe:
            errs.append(f"{path}: matches a forbidden form ({json.dumps(schema['not'])})")


def semantic(
    row: dict, root: Path, durations: dict[str, int | None], errs: list[str], where: str
) -> None:
    ask = row.get("ask", {})
    if ask.get("kind") == "choice" and row.get("truth") not in [*ask.get("options", []), "abstain"]:
        errs.append(f"{where}: truth {row.get('truth')!r} not in options")
    for b in row.get("boxes", []):
        if len(b) == 4 and not (b[0] < b[2] and b[1] < b[3]):
            errs.append(f"{where}: degenerate box {b}")
    media = row.get("media", "")
    if ".." in Path(media).parts:
        errs.append(f"{where}: media path escapes the data root")
        return
    mp = root / media
    if row.get("media_kind") == "frames":
        fp = mp / f"frame_{row.get('frame', 0):03d}.jpg"
        if not fp.is_file():
            errs.append(f"{where}: missing frame {fp}")
    elif row.get("media_kind") == "video":
        if not mp.is_file():
            errs.append(f"{where}: missing video {mp}")
            return
        if media not in durations:
            try:
                durations[media] = c.mp4_info(mp)["duration_ms"]
            except (RuntimeError, OSError, KeyError) as exc:
                durations[media] = None
                errs.append(f"{where}: cannot read {mp}: {exc}")
        dur = durations[media]
        if dur is not None and not 0 <= row.get("t_ms", -1) <= dur:
            errs.append(f"{where}: t_ms {row.get('t_ms')} outside 0..{dur}")


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--data-root", required=True, type=Path)
    ap.add_argument("--labels", type=Path, default=c.LABELS_DIR)
    ap.add_argument("files", nargs="*", type=Path)
    args = ap.parse_args()
    schema = json.loads((args.labels / "schema.json").read_text())
    files = args.files or sorted(args.labels.glob("*.jsonl"))
    if not files:
        print("no label files", file=sys.stderr)
        return 1
    total_err = 0
    durations: dict[str, int | None] = {}
    print(
        f"{'file':<16} {'lines':>6} {'clips':>6} {'moments':>8} {'boxes':>6} {'errors':>7}  kinds"
    )
    for f in files:
        errs: list[str] = []
        ids: set[str] = set()
        clips: set[str] = set()
        moments: set[tuple] = set()
        kinds: dict[str, int] = defaultdict(int)
        n = boxes = 0
        for i, line in enumerate(f.read_text().splitlines(), 1):
            if not line.strip():
                continue
            n += 1
            where = f"{f.name}:{i}"
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                errs.append(f"{where}: bad JSON: {exc}")
                continue
            check(row, schema, where, errs)
            if not isinstance(row, dict):
                continue
            if row.get("id") in ids:
                errs.append(f"{where}: duplicate id {row.get('id')}")
            ids.add(str(row.get("id")))
            if row.get("scenario") != f.stem:
                errs.append(f"{where}: scenario {row.get('scenario')!r} in {f.name}")
            semantic(row, args.data_root, durations, errs, where)
            clips.add(str(row.get("clip_id")))
            moments.add((row.get("clip_id"), row.get("t_ms"), row.get("frame")))
            kinds[row.get("ask", {}).get("kind", "?")] += 1
            boxes += len(row.get("boxes", []))
        for e in errs[:50]:
            print("  ERROR", e)
        if len(errs) > 50:
            print(f"  ... {len(errs) - 50} more errors")
        kinds_txt = " ".join(f"{k}={v}" for k, v in sorted(kinds.items()))
        print(
            f"{f.name:<16} {n:>6} {len(clips):>6} {len(moments):>8} {boxes:>6} "
            f"{len(errs):>7}  {kinds_txt}"
        )
        total_err += len(errs)
    print("OK" if total_err == 0 else f"FAILED: {total_err} errors")
    return 0 if total_err == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
