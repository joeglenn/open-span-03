"""A full disk must not stop the analysis (fault-injection finding F9, `./x fault-test 6`): a frame
that cannot be written is counted and skipped, the beat goes on, and the store works again when
space is back. Other write errors still raise."""

from __future__ import annotations

import errno
from pathlib import Path

import pytest

from openspan03.adapters.storage import disk_frames
from openspan03.adapters.storage.disk_frames import DiskFrameStore
from openspan03.errors import NotFound
from openspan03.ports.storage import frame_key


def raising(code: int):
    def write(path: Path, data: bytes, mtime: float | None = None) -> None:
        raise OSError(code, "injected")

    return write


async def test_a_full_disk_skips_the_frame_and_the_store_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = DiskFrameStore(tmp_path)
    real = disk_frames._write_atomic
    monkeypatch.setattr(disk_frames, "_write_atomic", raising(errno.ENOSPC))
    key = await store.put("run1", 200, b"jpeg")
    assert key == frame_key("run1", 200)
    assert store.write_failures == 1
    assert await store.pin(key) is False
    with pytest.raises(NotFound):
        await store.get(key)
    monkeypatch.setattr(disk_frames, "_write_atomic", real)
    key = await store.put("run1", 400, b"jpeg2")
    assert await store.get(key) == b"jpeg2"
    assert store.write_failures == 1


async def test_other_write_errors_still_raise(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = DiskFrameStore(tmp_path)
    monkeypatch.setattr(disk_frames, "_write_atomic", raising(errno.EACCES))
    with pytest.raises(PermissionError):
        await store.put("run1", 200, b"jpeg")
