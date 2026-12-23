# ruff: noqa: PT018
"""Finding F11: frames leave the disk by age (each stream's `retention_days`) and, when free space
falls under the low-water mark, oldest first down to the high-water mark. Real files in a temp
directory, a disk of a few hundred kilobytes made up by a gauge, the in-memory repository."""

from __future__ import annotations

import asyncio
import gc
import os
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.persistence.memory_fake import InMemoryMemoryRepository
from openspan03.adapters.storage.disk_frames import DiskFrameStore
from openspan03.clock import FakeClock
from openspan03.domain.models import Event, EventKind, FrameRecord
from openspan03.services.frame_retention import FrameRetention
from openspan03.services.storage_health import DiskUsage, StorageConfig, StorageHealth
from tests.contract.suites.memory import scene, seed_stream
from tests.runtime_support import T0

SIZE = 1000  # bytes per frame
TOTAL = 200 * SIZE


class Disk:
    """A volume of TOTAL bytes whose used space is what is under the frame directory,
    plus `other` (uploads, a backup, a filler file) that retention never touches."""

    def __init__(self, root: Path, other: int = 0) -> None:
        self.root, self.other = root, other

    def usage(self, _path: Path) -> DiskUsage:
        used = sum(p.stat().st_size for p in self.root.rglob("*.jpg"))
        return DiskUsage(TOTAL, max(0, TOTAL - used - self.other))


def put_files(
    root: Path, run: str, times: list[int], *, pinned: bool = False, age_days: float = 0
) -> list[str]:
    """Frame files with modification times `age_days` ago (+ the t of each, in seconds)."""
    keys = []
    area = "pinned" if pinned else "ring"
    now = time.time()
    for t in times:
        path = root / run / area / f"{t:012d}.jpg"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * SIZE)
        mtime = now - age_days * 86400 + t
        os.utime(path, (mtime, mtime))
        keys.append(f"{run}/{t:012d}.jpg")
    return keys


class Env:
    def __init__(self, tmp_path: Path, **config: Any) -> None:
        self.root = tmp_path / "frames"
        self.clock = FakeClock(datetime.fromtimestamp(time.time(), tz=T0.tzinfo))
        self.store = DiskFrameStore(self.root, clock=self.clock)
        self.mem = InMemoryStore()
        self.repo = InMemoryMemoryRepository(self.mem)
        self.disk = Disk(self.root)
        self.active: set[str] = set()
        self.health = StorageHealth(
            self.store,
            self.clock,
            self.root,
            StorageConfig(chunk=7, **config),
            gauge=self.disk.usage,
        )
        self.retention = FrameRetention(
            self.store, self.repo, self.health, self.clock, active_runs=lambda: self.active
        )

    def files(self, run: str) -> list[str]:
        return sorted(p.name for p in (self.root / run).rglob("*.jpg")) if (self.root / run).exists() else []

    async def stream_with_run(self, *, retention_days: int | None, ended_days_ago: float | None) -> str:
        _, run_id = await seed_stream(self.mem, retention_days=retention_days)
        if ended_days_ago is not None:
            ended = self.clock.now() - timedelta(days=ended_days_ago)
            self.mem.tables["runs"][run_id] = self.mem.tables["runs"][run_id].model_copy(
                update={"started_at": ended - timedelta(hours=1), "ended_at": ended}
            )
        return run_id

    async def reference(self, run_id: str, key: str, *, event: bool = True) -> None:
        """An event (or a note's keyframe) that points to this frame."""
        stream_id = self.mem.tables["runs"][run_id].stream_id
        frame = FrameRecord(id=f"f-{key}", run_id=run_id, t_media_ms=0, wall_time=T0, path=key)
        await self.repo.put_keyframe(frame)
        if event:
            self.mem.tables["events"][f"e-{key}"] = Event(
                id=f"e-{key}", run_id=run_id, ask_id=None, kind=EventKind.ALERT, start_ms=0, frame_id=frame.id
            )
        else:
            await self.repo.add_note(scene(stream_id, "a note", T0, run_id=run_id, keyframe_id=frame.id))


# --- age -----------------------------------------------------------------------------------------


async def test_frames_of_a_run_past_its_streams_retention_go_but_not_the_ones_an_event_uses(
    tmp_path: Path,
) -> None:
    env = Env(tmp_path)
    old = await env.stream_with_run(retention_days=1, ended_days_ago=3)
    keys = put_files(env.root, old, [0, 200, 400], age_days=3) + put_files(
        env.root, old, [600, 800], pinned=True, age_days=3
    )
    await env.reference(old, keys[3])  # an alert's picture
    await env.reference(old, keys[0], event=False)  # a note's keyframe
    assert await env.retention.age_pass() == 3
    assert env.files(old) == ["000000000000.jpg", "000000000600.jpg"]
    assert env.health.age.runs == 1 and env.health.age.frames_deleted == 3
    assert await env.retention.age_pass() == 0  # idempotent


async def test_a_failing_age_pass_is_in_the_status_until_a_clean_one(tmp_path: Path) -> None:
    """Fourth review L-5: an age pass whose planner fails is logged AND kept in the status
    (`storage.age.last_failure`, shown on the System page); the next clean pass clears it."""
    env = Env(tmp_path)

    class Broken:
        async def plan(self) -> Any:
            raise RuntimeError("the newest-data lookup timed out")

    env.retention._planner = Broken()  # type: ignore[assignment]
    with pytest.raises(RuntimeError):
        await env.retention._counted_age_pass()
    assert "timed out" in (env.health.age.last_failure or "")
    assert env.health.age.last_failure_at == env.clock.now()
    assert env.health.age.passes == 0
    env.retention._planner = None
    assert await env.retention._counted_age_pass() == 0
    assert env.health.age.last_failure is None
    assert env.health.age.last_failure_at is None
    assert env.health.age.passes == 1


async def test_a_young_run_a_run_without_retention_and_a_live_run_are_left_alone(tmp_path: Path) -> None:
    env = Env(tmp_path)
    young = await env.stream_with_run(retention_days=7, ended_days_ago=3)
    forever = await env.stream_with_run(retention_days=None, ended_days_ago=300)
    live = await env.stream_with_run(retention_days=1, ended_days_ago=10)
    for run in (young, forever, live):
        put_files(env.root, run, [0, 200], age_days=5)
    env.active.add(live)
    assert await env.retention.age_pass() == 0
    assert [len(env.files(r)) for r in (young, forever, live)] == [2, 2, 2]


async def test_the_old_ring_dirs_disappear_when_empty(tmp_path: Path) -> None:
    env = Env(tmp_path)
    old = await env.stream_with_run(retention_days=1, ended_days_ago=3)
    put_files(env.root, old, [0, 200], age_days=3)
    await env.retention.age_pass()
    assert not (env.root / old).exists()


# --- emergency -------------------------------------------------------------------------------------


async def test_nothing_happens_above_the_low_water_mark(tmp_path: Path) -> None:
    env = Env(tmp_path)
    run = await env.stream_with_run(retention_days=None, ended_days_ago=1)
    put_files(env.root, run, list(range(0, 100 * 200, 200)), age_days=2)  # 100 frames: 50 % full
    await env.health.refresh()
    assert await env.retention.emergency_pass() == 0
    assert len(env.files(run)) == 100


async def test_under_the_low_water_mark_the_oldest_frames_go_first_down_to_the_high_water_mark(
    tmp_path: Path,
) -> None:
    env = Env(tmp_path)
    older = await env.stream_with_run(retention_days=None, ended_days_ago=3)
    newer = await env.stream_with_run(retention_days=None, ended_days_ago=1)
    put_files(env.root, older, list(range(0, 90 * 200, 200)), age_days=3)  # 90 frames
    put_files(env.root, newer, list(range(0, 105 * 200, 200)), age_days=1)  # 105 frames
    await env.health.refresh()  # 195 of 200 used: 2.5 % free, under the 5 % mark
    assert env.health.usage is not None and env.health.usage.free_percent < 5
    deleted = await env.retention.emergency_pass()
    usage = env.disk.usage(env.root)
    assert usage.free_percent >= 8  # down to the high-water mark ...
    assert usage.free_percent < 8 + 100 * 7 * SIZE / TOTAL  # ... not further than the chunk that crossed it
    assert deleted == 195 - (TOTAL - usage.free) // SIZE
    assert len(env.files(newer)) == 105, "the older run is emptied first"
    assert len(env.files(older)) < 90
    stats = env.health.emergency
    assert (stats.passes, stats.frames_deleted, stats.last_resort_frames) == (1, deleted, 0)
    assert stats.bytes_freed == deleted * SIZE
    assert stats.last_result is not None and "oldest first" in stats.last_result
    assert await env.retention.emergency_pass() == 0  # above the mark now: nothing more


async def test_frames_that_events_and_notes_use_are_never_taken(tmp_path: Path) -> None:
    env = Env(tmp_path)
    run = await env.stream_with_run(retention_days=None, ended_days_ago=3)
    keys = put_files(env.root, run, list(range(0, 150 * 200, 200)), age_days=3)
    await env.reference(run, keys[0])  # the very oldest frame is an alert's picture
    await env.reference(run, keys[1], event=False)
    env.disk.other = 45 * SIZE  # data that retention never touches, as full as the disk was
    await env.health.refresh()
    assert env.health.usage is not None and env.health.usage.free_percent < 5
    await env.retention.emergency_pass()
    assert "000000000000.jpg" in env.files(run) and "000000000200.jpg" in env.files(run)
    assert env.disk.usage(env.root).free_percent >= 8


async def test_a_run_that_is_writing_now_is_not_touched(tmp_path: Path) -> None:
    env = Env(tmp_path)
    live = await env.stream_with_run(retention_days=None, ended_days_ago=None)
    put_files(env.root, live, list(range(0, 197 * 200, 200)), age_days=5)
    env.active.add(live)
    await env.health.refresh()
    assert await env.retention.emergency_pass() == 0
    assert len(env.files(live)) == 197
    assert env.health.emergency.last_result is not None
    assert "would not help" in env.health.emergency.last_result  # nothing it may delete: said, not deleted


async def test_uploads_and_backups_are_not_in_the_frame_directory_and_stay(tmp_path: Path) -> None:
    env = Env(tmp_path)
    upload, backup = tmp_path / "uploads" / "clip.mp4", tmp_path / "backups" / "b.tar"
    for path in (upload, backup):
        path.parent.mkdir()
        path.write_bytes(b"v" * 5000)
    run = await env.stream_with_run(retention_days=None, ended_days_ago=3)
    put_files(env.root, run, list(range(0, 190 * 200, 200)), age_days=3)
    env.disk.other = 5000  # what uploads and backups take
    await env.health.refresh()
    await env.retention.emergency_pass()
    assert upload.exists() and backup.exists()
    assert env.disk.usage(env.root).free_percent >= 8


async def test_the_last_resort_setting_may_take_referenced_frames_only_when_nothing_else_is_left(
    tmp_path: Path,
) -> None:
    env = Env(tmp_path, last_resort=True)
    run = await env.stream_with_run(retention_days=None, ended_days_ago=3)
    keys = put_files(env.root, run, list(range(0, 197 * 200, 200)), age_days=3)
    for key in keys[:190]:
        await env.reference(run, key)  # 190 frames of alerts, the oldest; 7 plain frames, the newest
    await env.health.refresh()
    await env.retention.emergency_pass()
    stats = env.health.emergency
    assert stats.last_resort_frames > 0
    assert env.disk.usage(env.root).free_percent >= 8
    assert stats.last_result is not None and "last resort is on" in stats.last_result
    # the unreferenced frames went first: none of them is left while a referenced one was taken
    left = set(env.files(run))
    assert all(f"{t:012d}.jpg" not in left for t in range(190 * 200, 197 * 200, 200))
    assert "000000000000.jpg" not in left  # then the oldest alert frames, oldest first
    assert f"{189 * 200:012d}.jpg" in left


async def test_the_off_switch_keeps_the_run_loop_from_deleting(tmp_path: Path) -> None:
    env = Env(tmp_path, emergency=False, check_s=0.01)
    run = await env.stream_with_run(retention_days=None, ended_days_ago=3)
    put_files(env.root, run, list(range(0, 197 * 200, 200)), age_days=3)
    task = asyncio.create_task(env.retention.run())
    await asyncio.sleep(0.2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(env.files(run)) == 197
    assert env.health.usage is not None  # it looked, it did not delete


async def test_the_run_loop_frees_frames_by_itself(tmp_path: Path) -> None:
    env = Env(tmp_path, check_s=0.01)
    run = await env.stream_with_run(retention_days=None, ended_days_ago=3)
    put_files(env.root, run, list(range(0, 197 * 200, 200)), age_days=3)
    task = asyncio.create_task(env.retention.run())
    for _ in range(100):
        await asyncio.sleep(0.02)
        if env.health.emergency.passes:
            break
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert env.health.emergency.passes == 1
    assert env.disk.usage(env.root).free_percent >= 8


async def test_the_scan_runs_in_a_worker_thread_and_the_loop_stays_responsive(tmp_path: Path) -> None:
    env = Env(tmp_path)
    run = await env.stream_with_run(retention_days=None, ended_days_ago=3)
    put_files(env.root, run, list(range(0, 3000 * 200, 200)), age_days=3)
    gaps: list[float] = []

    async def ticker() -> None:
        last = time.perf_counter()
        while True:
            await asyncio.sleep(0.005)
            now = time.perf_counter()
            gaps.append(now - last)
            last = now

    # A full garbage collection walks every object the whole test session left behind and
    # stops the loop for as long as that takes (100-140 ms measured in the first third of the
    # suite, 274 ms in this test on a 4-core runner after all of it): the test process's heap,
    # not the scan. Collect and freeze it first (as the loop_timing marker does, tests/conftest.py)
    # so the bound below measures what the scan does to the loop.
    gc.collect()
    gc.freeze()
    task = asyncio.create_task(ticker())
    try:
        files = await env.store.scan()
        await env.store.remove_files(files[:1500])
    finally:
        task.cancel()
        gc.unfreeze()
    assert len(files) == 3000 and len(env.files(run)) == 1500
    assert max(gaps) < 0.1, max(gaps)


def test_the_frame_store_scan_skips_what_it_is_told_to(tmp_path: Path) -> None:
    store = DiskFrameStore(tmp_path / "f")
    for run in ("a", "b"):
        put_files(tmp_path / "f", run, [0, 200])

    async def go() -> None:
        assert {f.run_id for f in await store.scan(skip_runs={"a"})} == {"b"}
        assert {f.run_id for f in await store.scan(only_runs=["a"])} == {"a"}
        files = await store.scan()
        assert files == sorted(files, key=lambda f: (f.mtime, f.key))

    asyncio.run(go())


def test_the_frame_store_scan_of_named_runs_does_not_list_every_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Retention scans one run at a time: listing every run dir per call is O(runs^2).
    store = DiskFrameStore(tmp_path / "f")
    for run in ("a", "b"):
        put_files(tmp_path / "f", run, [0, 200])
    (tmp_path / "f" / "c").write_bytes(b"not a dir")
    monkeypatch.setattr(Path, "iterdir", lambda self: pytest.fail("listed the root"))

    async def go() -> None:
        assert {f.run_id for f in await store.scan(only_runs=["a", "gone", "c", "..", "../f/a"])} == {"a"}
        assert await store.scan(only_runs=["a"], skip_runs={"a"}) == []

    asyncio.run(go())


@pytest.mark.parametrize("area", ["ring", "pinned"])
async def test_remove_files_updates_the_ring_index(tmp_path: Path, area: str) -> None:
    store = DiskFrameStore(tmp_path)
    for t in (0, 200):
        await store.put("r1", t, b"x" * SIZE)
    assert store.ring_bytes("r1") == 2 * SIZE
    if area == "pinned":
        await store.pin("r1/000000000000.jpg")
    files = await store.scan()
    freed = await store.remove_files(files)
    assert freed == 2 * SIZE
    assert store.ring_bytes("r1") == 0
    assert not (tmp_path / "r1").exists()
    await store.put("r1", 400, b"y")  # the run can write again
    assert await store.get("r1/000000000400.jpg") == b"y"
