from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from openspan03.adapters.storage.disk_frames import DiskFrameStore, RingLimits
from openspan03.clock import FakeClock
from openspan03.errors import NotFound, ValidationFailed

JPEG = b"\xff\xd8" + b"x" * 98  # 100 bytes


def ring_files(root: Path, run: str) -> list[str]:
    return sorted(p.name for p in (root / run / "ring").glob("*.jpg"))


async def test_ring_is_bounded_by_duration(tmp_path: Path) -> None:
    store = DiskFrameStore(tmp_path, limits=RingLimits(duration_ms=1000, max_bytes=10**9))
    for t in range(0, 3000, 200):
        await store.put("run1", t, JPEG)
        assert store.ring_span_ms("run1") <= 1000
    assert ring_files(tmp_path, "run1") == [f"{t:012d}.jpg" for t in range(1800, 3000, 200)]
    with pytest.raises(NotFound):
        await store.get("run1/000000000000.jpg")


async def test_ring_is_bounded_by_bytes(tmp_path: Path) -> None:
    store = DiskFrameStore(tmp_path, limits=RingLimits(duration_ms=10**9, max_bytes=550))
    for t in range(0, 2000, 200):
        await store.put("run1", t, JPEG)
        assert store.ring_bytes("run1") <= 550
        assert sum(p.stat().st_size for p in (tmp_path / "run1" / "ring").glob("*.jpg")) <= 550
    assert len(ring_files(tmp_path, "run1")) == 5


async def test_pinned_frames_survive_eviction(tmp_path: Path) -> None:
    store = DiskFrameStore(tmp_path, limits=RingLimits(duration_ms=400, max_bytes=10**9))
    key = await store.put("run1", 0, JPEG)
    assert await store.pin(key) is True
    for t in range(200, 4000, 200):
        await store.put("run1", t, JPEG)
    assert await store.get(key) == JPEG
    assert (tmp_path / "run1" / "pinned" / "000000000000.jpg").exists()
    assert "000000000000.jpg" not in ring_files(tmp_path, "run1")
    # Pinned bytes do not count against the ring.
    assert store.ring_bytes("run1") == 3 * len(JPEG)
    assert await store.pin(key) is True  # idempotent
    assert await store.pin("run1/000000000200.jpg") is False  # already evicted
    # Writing the same time again updates the pinned copy.
    await store.put("run1", 0, b"\xff\xd8new")
    assert await store.get(key) == b"\xff\xd8new"
    await store.delete(key)
    with pytest.raises(NotFound):
        await store.get(key)


async def test_restart_recovers_ring_state(tmp_path: Path) -> None:
    limits = RingLimits(duration_ms=1000, max_bytes=10**9)
    store = DiskFrameStore(tmp_path, limits=limits)
    for t in range(0, 1000, 200):
        await store.put("run1", t, JPEG)
    pinned = await store.put("run1", 200, JPEG)
    await store.pin(pinned)
    # A crash mid-write leaves a temp file behind.
    (tmp_path / "run1" / "ring" / ".000000001000.jpg.tmp-dead").write_bytes(b"partial")

    again = DiskFrameStore(tmp_path, limits=limits)
    assert again.ring_bytes("run1") == 4 * len(JPEG)
    assert again.ring_span_ms("run1") == 800
    assert not list((tmp_path / "run1" / "ring").glob(".*tmp*"))
    await again.put("run1", 2000, JPEG)  # evicts everything older than 1000 ms
    assert ring_files(tmp_path, "run1") == ["000000002000.jpg"]
    assert await again.get(pinned) == JPEG


async def test_restart_with_smaller_limits_trims(tmp_path: Path) -> None:
    store = DiskFrameStore(tmp_path, limits=RingLimits(duration_ms=10**9, max_bytes=10**9))
    for t in range(0, 2000, 200):
        await store.put("run1", t, JPEG)
    small = DiskFrameStore(tmp_path, limits=RingLimits(duration_ms=10**9, max_bytes=300))
    assert small.ring_bytes("run1") <= 300
    assert len(ring_files(tmp_path, "run1")) == 3


async def test_writes_are_atomic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = DiskFrameStore(tmp_path)
    key = await store.put("run1", 0, JPEG)

    def broken_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", broken_replace)
    with pytest.raises(OSError, match="disk full"):
        await store.put("run1", 0, b"\xff\xd8half")
    monkeypatch.undo()
    assert await store.get(key) == JPEG  # the old frame is intact
    assert not [p for p in (tmp_path / "run1" / "ring").iterdir() if p.name.startswith(".")]


@pytest.mark.parametrize("run_id", ["../etc", "a/b", "", ".hidden", "x" * 65, "run\x00", "ring/.."])
async def test_bad_run_ids_are_rejected(tmp_path: Path, run_id: str) -> None:
    store = DiskFrameStore(tmp_path)
    with pytest.raises(ValidationFailed):
        await store.put(run_id, 0, JPEG)
    with pytest.raises(ValidationFailed):
        await store.delete_run(run_id)


@pytest.mark.parametrize(
    "key", ["../run1/000000000000.jpg", "run1/../../x.jpg", "/abs/000000000000.jpg", "run1/0.jpg", "run1"]
)
async def test_bad_keys_are_not_found(tmp_path: Path, key: str) -> None:
    store = DiskFrameStore(tmp_path)
    with pytest.raises(NotFound):
        await store.get(key)
    await store.delete(key)  # ignored
    assert await store.pin(key) is False


async def test_negative_time_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValidationFailed):
        await DiskFrameStore(tmp_path).put("run1", -1, JPEG)


def test_limits_validate() -> None:
    with pytest.raises(ValueError, match="duration_ms"):
        RingLimits(duration_ms=0)
    with pytest.raises(ValueError, match="max_bytes"):
        RingLimits(max_bytes=0)
    assert RingLimits().duration_ms == 10 * 60 * 1000


async def test_retention_sweep(tmp_path: Path) -> None:
    clock = FakeClock(datetime(2026, 6, 1, tzinfo=UTC))
    store = DiskFrameStore(tmp_path, clock=clock)
    old_key = await store.put("old", 0, JPEG)
    await store.pin(old_key)
    await store.put("old", 200, JPEG)
    await store.put("new", 0, JPEG)
    new_pin = await store.put("new", 200, JPEG)
    await store.pin(new_pin)
    long_ago = (clock.now() - timedelta(days=10)).timestamp()
    for path in (tmp_path / "old").rglob("*.jpg"):
        os.utime(path, (long_ago, long_ago))

    removed = await store.sweep(max_age_s=7 * 86400)
    assert removed == 2
    assert not (tmp_path / "old").exists()
    assert await store.get(new_pin) == JPEG
    assert store.ring_bytes("old") == 0
    # Keep-list: runs still in use are never swept.
    for path in (tmp_path / "new").rglob("*.jpg"):
        os.utime(path, (long_ago, long_ago))
    assert await store.sweep(max_age_s=86400, keep={"new"}) == 0
    assert await store.sweep(max_age_s=86400) == 2


async def test_delete_run_counts_ring_and_pinned(tmp_path: Path) -> None:
    store = DiskFrameStore(tmp_path)
    k = await store.put("run1", 0, JPEG)
    await store.put("run1", 200, JPEG)
    await store.pin(k)
    assert await store.delete_run("run1") == 2
    assert not (tmp_path / "run1").exists()
    assert store.ring_bytes("run1") == 0
    assert await store.delete_run("run1") == 0


async def test_close_stops_the_disk_use_walk_thread(tmp_path: Path) -> None:
    store = DiskFrameStore(tmp_path)
    await store.usage(since=0.0)
    walker = store._walker
    assert walker is not None
    store.close()
    assert store._walker is None
    assert walker._shutdown
    store.close()  # twice is fine
    await store.usage(since=0.0)  # a later walk starts a new one
    store.close()
