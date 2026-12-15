"""The one-time clean-up of what guide mode left in the data directory (docs/upgrade.md)."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.storage.guide_leftovers import remove_guide_leftovers
from tests.unit.api_support import make_api


def _put(path: Path, data: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _old_install(data: Path) -> dict[str, Path]:
    """What an install that ran guide mode holds, and what must survive the clean-up."""
    return {
        "pinned": _put(data / "frames" / "guide-0a1b2c" / "pinned" / "000000001200.jpg"),
        "ring": _put(data / "frames" / "guide-0a1b2d" / "ring" / "000000000000.jpg"),
        "spool": _put(data / "guide-spool" / "guide-xyz" / "a.jpg"),
        "run": _put(data / "frames" / "0f0e0d" / "ring" / "000000000000.jpg"),
        "pinned_run": _put(data / "frames" / "0f0e0d" / "pinned" / "000000000600.jpg"),
        "upload": _put(data / "uploads" / "aa.video"),
        "other": _put(data / "webcams.d" / "guide-notes.json"),
    }


def test_only_the_guide_directories_go(tmp_path: Path) -> None:
    files = _old_install(tmp_path)
    assert remove_guide_leftovers(tmp_path) == 3
    for name in ("pinned", "ring", "spool"):
        assert not files[name].exists(), name
    assert not (tmp_path / "frames" / "guide-0a1b2c").exists()
    assert not (tmp_path / "guide-spool").exists()
    for name in ("run", "pinned_run", "upload", "other"):
        assert files[name].exists(), name


def test_a_second_call_finds_nothing(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    _old_install(tmp_path)
    with caplog.at_level(logging.INFO, logger="openspan03.adapters.storage.guide_leftovers"):
        assert remove_guide_leftovers(tmp_path) == 3
        assert "removed 3 directories" in caplog.text  # logged with a count
        caplog.clear()
        assert remove_guide_leftovers(tmp_path) == 0
    assert caplog.text == ""


def test_a_fresh_install_has_nothing_to_remove(tmp_path: Path) -> None:
    assert remove_guide_leftovers(tmp_path) == 0
    (tmp_path / "frames").mkdir()
    assert remove_guide_leftovers(tmp_path) == 0


def test_links_and_plain_files_are_never_followed_or_removed(tmp_path: Path) -> None:
    outside = _put(tmp_path / "elsewhere" / "keep.jpg")
    frames = tmp_path / "data" / "frames"
    frames.mkdir(parents=True)
    (frames / "guide-link").symlink_to(outside.parent, target_is_directory=True)
    plain = _put(frames / "guide-file")
    assert remove_guide_leftovers(tmp_path / "data") == 0
    assert outside.exists()
    assert plain.exists()
    assert (frames / "guide-link").is_symlink()


def test_a_frames_directory_that_is_a_link_is_logged_and_left(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    real = _put(tmp_path / "elsewhere" / "guide-0a1b2c" / "pinned" / "a.jpg")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "frames").symlink_to(real.parent.parent, target_is_directory=True)
    with caplog.at_level(logging.INFO, logger="openspan03.adapters.storage.guide_leftovers"):
        assert remove_guide_leftovers(tmp_path / "data") == 0
    assert real.exists()
    lines = [r.getMessage() for r in caplog.records if "symbolic link" in r.getMessage()]
    assert len(lines) == 1
    assert str(tmp_path / "data" / "frames") in lines[0]


def test_a_run_whose_name_only_starts_alike_stays(tmp_path: Path) -> None:
    kept = [
        _put(tmp_path / "frames" / name / "ring" / "000000000000.jpg") for name in ("guidebook", "my-guide-1")
    ]
    assert remove_guide_leftovers(tmp_path) == 0
    assert all(p.exists() for p in kept)


def test_one_call_is_bounded_and_the_next_continues(tmp_path: Path) -> None:
    for n in range(5):
        _put(tmp_path / "frames" / f"guide-{n}" / "ring" / "000000000000.jpg")
    assert remove_guide_leftovers(tmp_path, max_dirs=2) == 2
    assert remove_guide_leftovers(tmp_path, max_dirs=2) == 2
    assert remove_guide_leftovers(tmp_path, max_dirs=2) == 1
    assert remove_guide_leftovers(tmp_path, max_dirs=2) == 0


def test_the_app_removes_them_once_at_start(tmp_path: Path) -> None:
    files = _old_install(tmp_path)
    client, _ = make_api(tmp_path, InMemoryStore())
    with client:
        assert not files["pinned"].exists()
        assert not files["spool"].exists()
        assert files["run"].exists()
        assert files["upload"].exists()
