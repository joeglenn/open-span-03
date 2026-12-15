"""One-time clean-up after the removal of guide mode (docs/upgrade.md).

Releases before the removal kept the pictures of guide steps in the frame directory, in runs
named `guide-<id>`, and the pictures of a recording being analysed in `guide-spool/` next to
the uploads. Nothing reads them any more. This removes exactly those directories and nothing
else; it is idempotent (a second call finds nothing) and bounded (`MAX_DIRS` per call).
The guides' own rows are dropped by migration 0012; their uploaded recordings become
ordinary unattached uploads, which the unattached-upload sweep deletes.
"""

from __future__ import annotations

import logging
import re
import shutil
from pathlib import Path
from typing import Final

_log = logging.getLogger(__name__)

MAX_DIRS: Final = 10_000
_GUIDE_RUN: Final = re.compile(r"guide-[A-Za-z0-9_-]{1,57}")
_SPOOL: Final = "guide-spool"


def remove_guide_leftovers(data_dir: Path, *, max_dirs: int = MAX_DIRS) -> int:
    """Remove `<data_dir>/frames/guide-*` and `<data_dir>/guide-spool`; returns how many
    directories went. Blocking: call it in a worker thread. Symlinks and plain files are left."""
    found: list[Path] = []
    frames = data_dir / "frames"
    if frames.is_symlink():
        _log.info("guide leftovers: %s is a symbolic link; its guide runs are left in place", frames)
    elif frames.is_dir():
        for entry in frames.iterdir():
            if len(found) >= max_dirs:
                break
            if _GUIDE_RUN.fullmatch(entry.name) and entry.is_dir() and not entry.is_symlink():
                found.append(entry)
    spool = data_dir / _SPOOL
    if spool.is_dir() and not spool.is_symlink():
        found.append(spool)
    removed = 0
    for path in found:
        try:
            shutil.rmtree(path)
            removed += 1
        except OSError as exc:
            _log.warning("guide leftovers: could not remove %s (%s)", path.name, exc)
    if removed:
        _log.info(
            "guide leftovers: removed %d director%s of the removed guide mode",
            removed,
            "y" if removed == 1 else "ies",
        )
    if len(found) >= max_dirs:
        _log.info("guide leftovers: stopped at %d directories; the next start continues", max_dirs)
    return removed
