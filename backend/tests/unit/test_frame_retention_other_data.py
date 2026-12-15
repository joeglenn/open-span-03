# ruff: noqa: PT018
"""F11, second round: the emergency pass must not eat Open-Span-03's frame history when the disk is
being filled by something else. Rules under test (services/frame_retention.py): measure first and
delete nothing when the frames could not reach the high-water mark (`disk_full_other_data`, logged
once per state change, `delete_anyway` opts in); a floor of recent frames is never touched
(`disk_recent_floor`); the free space is re-read between batches and the pass stops at the mark;
one pass is capped; the marks have absolute ceilings. A volume of 200 frames: 5 % is 10 frames
free, 8 % is 16."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest

from openspan03.services.storage_health import OTHER_DATA, RECENT_FLOOR, DiskUsage, StorageConfig
from tests.unit.test_frame_retention import SIZE, TOTAL, Env, put_files

RUN_TIMES = list(range(0, 200 * 200, 200))


def frames(n: int) -> list[int]:
    return RUN_TIMES[:n]


async def own_frames(env: Env, n: int, *, age_days: float = 3) -> str:
    run = await env.stream_with_run(retention_days=None, ended_days_ago=age_days)
    put_files(env.root, run, frames(n), age_days=age_days)
    return run


# --- the disk is filled by something else ----------------------------------------------------------


async def test_when_other_data_fills_the_disk_nothing_is_deleted_and_status_says_why(
    tmp_path: Path,
) -> None:
    env = Env(tmp_path)
    run = await own_frames(env, 8)
    env.disk.other = TOTAL - 8 * SIZE - 5 * SIZE  # 5 frames free: 2.5 %, under the 5 % mark
    await env.health.refresh()
    assert await env.retention.emergency_pass() == 0  # wanted 11 frames' worth, Open-Span-03 has 8
    assert len(env.files(run)) == 8
    note = env.health.snapshot().note
    assert note is not None and note.code == OTHER_DATA
    assert "97.5 % full" in note.text and "8.0 KB" in note.text and "would not help" in note.text, note.text
    assert "move the data directory" in note.text
    assert env.health.emergency.frames_deleted == 0 and env.health.emergency.last_result == note.text


async def test_young_frames_of_another_run_do_not_make_the_old_ones_deletable(
    tmp_path: Path,
) -> None:
    """The full fault suite leaves finished runs with fresh frames beside the case's old run: the
    frames together (old 8 + young 8) would reach the 11 frames wanted, so the note is not 'other
    data' but the floor; the old ones alone (8) would not reach it, so they stay too: history is
    only given up when that cures the shortage (the full fault run once lost them here)."""
    env = Env(tmp_path)
    old = await own_frames(env, 8)
    young = await env.stream_with_run(retention_days=None, ended_days_ago=0.1)
    put_files(env.root, young, frames(8), age_days=0.1)
    env.disk.other = TOTAL - 16 * SIZE - 5 * SIZE  # 5 frames free: 11 wanted, 8 old + 8 young held
    await env.health.refresh()
    assert await env.retention.emergency_pass() == 0
    assert len(env.files(old)) == 8 and len(env.files(young)) == 8
    note = env.health.snapshot().note
    assert note is not None and note.code == RECENT_FLOOR
    # and with no young run beside them the same old frames stay (the 'other data' rule)
    env2 = Env(tmp_path / "alone")
    old2 = await own_frames(env2, 8)
    env2.disk.other = TOTAL - 8 * SIZE - 5 * SIZE
    await env2.health.refresh()
    assert await env2.retention.emergency_pass() == 0 and len(env2.files(old2)) == 8


async def test_the_note_is_logged_once_per_state_change_and_the_scan_is_not_repeated(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    env = Env(tmp_path)
    await own_frames(env, 8)
    env.disk.other = TOTAL - 13 * SIZE
    await env.health.refresh()
    with caplog.at_level(logging.WARNING, logger="openspan03.services.frame_retention"):
        for _ in range(4):
            await env.retention.emergency_pass()
            env.clock.advance(30)  # the check interval: well inside `recheck_s`
        assert [r for r in caplog.records if "frame retention" in r.getMessage()].__len__() == 1
        env.clock.advance(400)  # past `recheck_s`: looks again, the state is the same: no new line
        await env.retention.emergency_pass()
        assert len([r for r in caplog.records if "frame retention" in r.getMessage()]) == 1
    env.disk.other = 0  # the other data is gone: the note goes
    await env.health.refresh()
    await env.retention.emergency_pass()
    assert env.health.snapshot().note is None


async def test_a_big_change_of_free_space_ends_the_wait_between_scans(tmp_path: Path) -> None:
    env = Env(tmp_path)
    free = {"gb": 4.0}
    env.health._gauge = lambda _p: DiskUsage(100 * 10**9, int(free["gb"] * 10**9))
    scans = 0
    real_scan = env.store.scan

    async def counting_scan(**kw: Any) -> Any:
        nonlocal scans
        scans += 1
        return await real_scan(**kw)

    env.store.scan = counting_scan  # type: ignore[method-assign]
    await env.health.refresh()
    await env.retention.emergency_pass()  # 4 GB free of 100: under 5 GB, and nothing of ours to free
    assert scans == 1 and env.health.snapshot().note is not None
    free["gb"] = 3.9  # 0.1 GB less: inside the 0.5 % band
    await env.health.refresh()
    env.clock.advance(30)
    await env.retention.emergency_pass()
    assert scans == 1
    free["gb"] = 3.0  # 1 GB less: the picture changed, look again (and say the new number)
    await env.health.refresh()
    env.clock.advance(30)
    await env.retention.emergency_pass()
    assert scans == 2 and "3.0 GB free" in (env.health.snapshot().note or object).text  # type: ignore[union-attr]


async def test_delete_anyway_is_an_opt_in(tmp_path: Path) -> None:
    env = Env(tmp_path, delete_anyway=True)
    run = await own_frames(env, 8)
    env.disk.other = TOTAL - 13 * SIZE
    await env.health.refresh()
    assert await env.retention.emergency_pass() == 8
    assert env.files(run) == []
    assert env.health.snapshot().note is not None  # and it still says the target was not reached


async def test_the_frames_in_use_do_not_count_as_something_to_free(tmp_path: Path) -> None:
    env = Env(tmp_path)
    run = await own_frames(env, 30)
    for t in frames(30)[:25]:
        await env.reference(run, f"{run}/{t:012d}.jpg")  # 25 alert pictures stay: 5 are free to go
    env.disk.other = TOTAL - 30 * SIZE - 5 * SIZE
    await env.health.refresh()
    assert await env.retention.emergency_pass() == 0  # 5 frames of 11 wanted: not enough
    assert len(env.files(run)) == 30
    note = env.health.snapshot().note
    assert note is not None and note.code == OTHER_DATA


# --- the disk is filled by Open-Span-03's own frames --------------------------------------------------


async def test_own_frames_filling_the_disk_go_oldest_first_and_the_pass_stops_at_the_mark(
    tmp_path: Path,
) -> None:
    env = Env(tmp_path)
    older = await own_frames(env, 90, age_days=4)
    newer = await env.stream_with_run(retention_days=None, ended_days_ago=2)
    put_files(env.root, newer, frames(105), age_days=2)
    await env.health.refresh()  # 195 of 200 used
    deleted = await env.retention.emergency_pass()
    free = env.disk.usage(env.root).free
    assert free >= 16 * SIZE and free < (16 + 7) * SIZE  # at the high-water mark, not past the last batch
    assert len(env.files(newer)) == 105 and len(env.files(older)) == 90 - deleted
    assert env.health.snapshot().note is None


async def test_free_space_is_read_again_between_batches_so_other_writers_count(tmp_path: Path) -> None:
    env = Env(tmp_path)
    run = await own_frames(env, 195)
    reads = 0
    real = env.disk.usage

    def gauge(path: Path) -> DiskUsage:
        nonlocal reads
        reads += 1
        usage = real(path)
        # another writer takes 6 frames' worth as soon as the first batch is gone
        taken = 6 * SIZE if len(env.files(run)) < 195 else 0
        return DiskUsage(usage.total, max(0, usage.free - taken))

    env.health._gauge = gauge
    await env.health.refresh()
    await env.retention.emergency_pass()
    assert reads > 3  # more than before/after: once per batch
    assert gauge(env.root).free >= 16 * SIZE  # the mark holds with the other writer counted
    # a sum of sizes alone (16 - 5 = 11 frames) would have stopped 6 frames earlier
    assert 195 - len(env.files(run)) > 11 + 6 - 7


# --- the recent floor ------------------------------------------------------------------------------


async def test_frames_younger_than_the_floor_are_never_deleted(tmp_path: Path) -> None:
    env = Env(tmp_path, keep_recent_hours=24.0)
    old = await own_frames(env, 60, age_days=3)
    young = await env.stream_with_run(retention_days=None, ended_days_ago=0.1)
    put_files(env.root, young, frames(135), age_days=0.1)  # 2.4 hours old: inside the floor
    await env.health.refresh()  # 195 used
    await env.retention.emergency_pass()
    assert len(env.files(young)) == 135, "recent frames survive"
    assert env.disk.usage(env.root).free >= 16 * SIZE
    assert len(env.files(old)) < 60
    assert env.health.snapshot().note is None  # the floor did not stand in the way


async def test_when_the_floor_stops_the_pass_short_the_note_says_so(tmp_path: Path) -> None:
    env = Env(tmp_path, keep_recent_hours=24.0)
    old = await own_frames(env, 5, age_days=3)
    young = await env.stream_with_run(retention_days=None, ended_days_ago=0.1)
    put_files(env.root, young, frames(190), age_days=0.1)
    await env.health.refresh()
    await env.retention.emergency_pass()
    assert len(env.files(old)) == 5 and len(env.files(young)) == 190  # short of the target: nothing goes
    note = env.health.snapshot().note
    assert note is not None and note.code == RECENT_FLOOR
    assert "24" in note.text and "younger" in note.text and "nothing was deleted" in note.text, note.text


async def test_floor_zero_means_no_floor(tmp_path: Path) -> None:
    env = Env(tmp_path, keep_recent_hours=0)
    run = await own_frames(env, 195, age_days=0.001)
    await env.health.refresh()
    await env.retention.emergency_pass()
    assert env.disk.usage(env.root).free >= 16 * SIZE and len(env.files(run)) < 195


# --- the cap of one pass ---------------------------------------------------------------------------


async def test_one_pass_deletes_at_most_the_frame_cap_and_the_next_check_continues(tmp_path: Path) -> None:
    env = Env(tmp_path, pass_max_frames=3)
    run = await own_frames(env, 195)
    await env.health.refresh()
    assert await env.retention.emergency_pass() == 3  # free 5 -> 8 frames: still under the mark of 10
    assert len(env.files(run)) == 192
    assert env.health.emergency.last_result is not None and "capped" in env.health.emergency.last_result
    assert await env.retention.emergency_pass() == 3  # free 11: over the low-water mark, but it goes on ...
    assert await env.retention.emergency_pass() == 3  # ... until the high-water mark (16 frames free)
    assert await env.retention.emergency_pass() == 3  # 17: a batch is not cut in two
    assert await env.retention.emergency_pass() == 0
    assert env.disk.usage(env.root).free >= 16 * SIZE


async def test_one_pass_deletes_at_most_the_byte_cap(tmp_path: Path) -> None:
    env = Env(tmp_path, pass_max_bytes=4 * SIZE)
    run = await own_frames(env, 195)
    await env.health.refresh()
    assert await env.retention.emergency_pass() == 4
    assert len(env.files(run)) == 191


# --- the marks and their ceilings ------------------------------------------------------------------

GB = 10**9


@pytest.mark.parametrize(
    ("total_gb", "low_gb", "high_gb", "warn_gb"),
    [
        (100, 5, 8, 10),  # small disk: the percentages
        (400, 20, 30, 40),  # 5 % is exactly the ceiling of the low-water mark
        (500, 20, 30, 50),  # ceilings (8 % = 40 GB > 30; 10 % = 50 GB = the warn ceiling)
        (2000, 20, 30, 50),  # a 2 TB disk: the ceilings, not 100/160/200 GB
    ],
)
def test_marks_are_the_percentage_with_an_absolute_ceiling(
    total_gb: int, low_gb: int, high_gb: int, warn_gb: int
) -> None:
    cfg = StorageConfig()
    total = total_gb * GB
    assert (cfg.low_bytes(total), cfg.high_bytes(total), cfg.warn_bytes(total)) == (
        low_gb * GB,
        high_gb * GB,
        warn_gb * GB,
    )


def test_ceilings_must_keep_the_marks_in_order() -> None:
    with pytest.raises(ValueError, match="ceilings"):
        StorageConfig(low_water_max_bytes=30 * GB, high_water_max_bytes=30 * GB)
    with pytest.raises(ValueError, match="ceilings"):
        StorageConfig(high_water_max_bytes=60 * GB)
    with pytest.raises(ValueError, match="keep-recent"):
        StorageConfig(keep_recent_hours=-1)


@pytest.mark.parametrize(("free_gb", "acts"), [(19.9, True), (20.0, False), (20.1, False)])
async def test_on_a_big_disk_the_pass_starts_at_the_ceiling_not_at_5_percent(
    tmp_path: Path, free_gb: float, acts: bool
) -> None:
    env = Env(tmp_path)
    env.health._gauge = lambda _p: DiskUsage(2000 * GB, int(free_gb * GB))
    await env.health.refresh()
    await env.retention.emergency_pass()
    # nothing of Open-Span-03's to delete: at 19.9 GB free that is "other data", above it no state
    assert (env.health.snapshot().note is not None) is acts
    assert env.health.snapshot().level == ("low" if free_gb < 50 else "ok")


# --- another writer keeps filling the disk ---------------------------------------------------------


class FillingDisk:
    """Like `Disk`, but another writer takes `steal` of every byte the frames give back, at the
    next reading of the volume (a download or a log that grows as fast as space is freed)."""

    def __init__(self, root: Path, other: int, steal: float) -> None:
        self.root, self.other, self.steal = root, other, steal
        self._last_used: int | None = None

    def usage(self, _path: Path) -> DiskUsage:
        used = sum(p.stat().st_size for p in self.root.rglob("*.jpg"))
        if self._last_used is not None and used < self._last_used:
            self.other += int((self._last_used - used) * self.steal)
        self._last_used = used
        return DiskUsage(TOTAL, max(0, TOTAL - used - self.other))


async def filled_by_another_writer(tmp_path: Path, own: int, steal: float) -> tuple[Env, str]:
    """`own` old frames, 5 frames free (2.5 %, under the 5 % mark; 11 are wanted to reach 8 %)."""
    env = Env(tmp_path)
    run = await own_frames(env, own)
    disk = FillingDisk(env.root, TOTAL - own * SIZE - 5 * SIZE, steal)
    env.disk = disk  # type: ignore[assignment]
    env.health._gauge = disk.usage
    await env.health.refresh()
    return env, run


async def test_a_writer_that_takes_every_freed_byte_stops_the_pass_after_what_was_wanted(
    tmp_path: Path,
) -> None:
    """The reviewer's probe: the first plan is reachable (40 old frames, 11 wanted), but the disk is
    refilled as fast as it is emptied. The pass used to re-plan three more times without asking
    again and every check deleted up to the cap; free space never improved."""
    env, run = await filled_by_another_writer(tmp_path, own=40, steal=1.0)
    first = await env.retention.emergency_pass()
    assert 11 <= first <= 14, first  # what was wanted (one more batch at most), not everything
    assert len(env.files(run)) == 40 - first
    note = env.health.snapshot().note
    assert note is not None and note.code == OTHER_DATA
    assert "something else is writing" in note.text and "would not help" in note.text, note.text
    for _ in range(5):  # the checks that follow do not try again before `recheck_s`
        env.clock.advance(30)
        assert await env.retention.emergency_pass() == 0
    assert len(env.files(run)) == 40 - first
    assert env.health.emergency.frames_deleted == first


async def test_a_writer_that_takes_a_part_of_it_does_not_stop_a_pass_that_works(tmp_path: Path) -> None:
    env, run = await filled_by_another_writer(tmp_path, own=60, steal=0.3)
    assert await env.retention.emergency_pass() > 11
    assert env.disk.usage(env.root).free >= 16 * SIZE  # the mark was reached
    assert len(env.files(run)) > 0
    assert env.health.snapshot().note is None


async def test_every_replan_must_be_reachable_like_the_first_one(tmp_path: Path) -> None:
    """16 old frames, 11 wanted: reachable. The writer takes 40 % of what is freed: after 14 frames
    free space is 13.4 frames (2.6 wanted), only 2 old frames are left, so the target cannot be
    reached by deleting them: they stay (the re-plan used to delete them without asking)."""
    env, run = await filled_by_another_writer(tmp_path, own=16, steal=0.4)
    assert await env.retention.emergency_pass() == 14
    assert len(env.files(run)) == 2
    note = env.health.snapshot().note
    assert note is not None and note.code == OTHER_DATA
    env.clock.advance(30)
    assert await env.retention.emergency_pass() == 0 and len(env.files(run)) == 2


async def test_delete_anyway_still_deletes_what_a_replan_cannot_cure(tmp_path: Path) -> None:
    env = Env(tmp_path, delete_anyway=True)
    run = await own_frames(env, 16)
    disk = FillingDisk(env.root, TOTAL - 16 * SIZE - 5 * SIZE, 0.4)
    env.disk = disk  # type: ignore[assignment]
    env.health._gauge = disk.usage
    await env.health.refresh()
    assert await env.retention.emergency_pass() == 16  # the opt-in keeps its meaning
    assert env.files(run) == []
