"""Test helper: make a fake model directory count as a pinned snapshot (encoder.PINS)."""

from __future__ import annotations

import hashlib
from pathlib import Path

from openspan03_perception import encoder

REV = "e" * 40


def pin_snapshot(path: Path, repo: str, revision: str = REV) -> Path:
    """Pin every file now in `path` (size and sha256) under `repo`, so read_snapshot accepts it.

    Pins are appended to the per-test copy of encoder.PINS made by the autouse fixture in conftest.
    """
    files = {
        f.relative_to(path).as_posix(): {
            "size": f.stat().st_size,
            "sha256": hashlib.sha256(f.read_bytes()).hexdigest(),
        }
        for f in sorted(path.rglob("*"))
        if f.is_file()
    }
    encoder.PINS.append(
        {"name": repo, "repo": repo, "revision": revision, "licence": "test", "gated": False, "files": files}
    )
    return path
