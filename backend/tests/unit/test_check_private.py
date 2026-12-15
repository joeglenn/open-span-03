"""tools/check-private outside a git checkout (a synced sandbox) walks the tree: it skips the
generated outputs that .gitignore keeps out of the repository (`./x mcp int --pull`)."""

from __future__ import annotations

import types
from pathlib import Path

import pytest

from tests.unit.templates_support import REPO


def _load() -> types.ModuleType:
    path = REPO / "tools" / "check-private"
    module = types.ModuleType("check_private")
    module.__file__ = str(path)
    exec(compile(path.read_text(), str(path), "exec"), module.__dict__)  # noqa: S102  # our own tool, loaded by path
    return module


def test_the_walk_skips_what_gitignore_keeps_out_and_still_reads_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _load()
    addr = ".".join(["192", "168", "1", "5"])  # not written out, so this file stays clean itself
    for rel in ("clients/mcp/.out/answers.json", "clients/mcp/src/leak.py", "docs/leak.md"):
        f = tmp_path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(f"http://{addr}:8600/\n")
    monkeypatch.setattr(module, "ROOT", tmp_path)
    found = {p.relative_to(tmp_path).as_posix() for p in module.tracked_files()}
    assert found == {"clients/mcp/src/leak.py", "docs/leak.md"}


def test_every_generated_directory_in_gitignore_is_skipped_by_the_walk() -> None:
    module = _load()
    ignored = (REPO / ".gitignore").read_text()
    for path in module.SKIP_PATHS:
        assert f"{path}/" in ignored, f"{path} is skipped by check-private but not in .gitignore"
