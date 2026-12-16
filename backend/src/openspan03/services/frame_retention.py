"""Frames leave the disk by age, and the oldest go first when the disk runs low (finding F11).

Until now nothing deleted a finished run's frames: each run leaves its 10-minute ring and its
pinned keyframes until its stream is deleted, so a monitor that restarts often could fill the
disk, and retention never relieved a full one. Two passes, both in `FrameRetention.run`:

**Age pass** (5 s after start-up, then every `age_pass_s`, default 1 hour). For each run of a
stream with `retention_days` that ended before the cutoff retention may use now (the same plan as
the maintenance pass, services.retention_plan: the setting through domain.retention's one cutoff
function, a cooling-off after it was shortened, the stream's newest day, a clock jump), a run
with no recorded end being left alone: its frames are deleted, except the
ones an event (so an alert) or a note's keyframe points to, which stay so the event keeps
its picture. Streams without `retention_days` keep their frames (as they keep their decisions).
The same pass repairs what a cut-short retention pass on a live run left behind
(services.retention, step 4): kept frames at or before a run's mark (domain.retention) whose
`frames` row is gone are removed, only for streams whose retention removes now (never while it
only counts: the grace period, the dry run, a cooling-off, a clock jump). The rows go first
there, so such a file is never one a reader can still reach; a file whose row still exists is
left to that pass.

**Emergency pass** (every `check_s`, default 30 s, when free space is under the low-water mark,
default min(5 %, 20 GB)): delete the oldest stored frames first, until the high-water mark
(min(8 %, 30 GB)) is free. The gap between the two marks keeps the pass from running again at
once. It measures first and deletes nothing when all the frames it may take could not reach the
mark (something else fills the disk: note `disk_full_other_data`, unless `delete_anyway`), keeps
frames younger than `keep_recent_hours` (24), re-reads free space after every batch, and is capped
per pass (20000 frames / 10 GB; a capped pass goes on at the next check). Never touched:

- the runs that are writing now (their ring is bounded by its own limits),
- frames an event, an alert's event or a note's keyframe points to, unless
  `OPENSPAN03_DISK_LAST_RESORT` is on: then, only when nothing else is left to delete, those
  go too, oldest first, and are counted separately,
- uploads and backups: they are not in the frame directory, and nothing here lists them.

Everything blocking (listing the directory, deleting files, reading the volume) runs in worker
threads (the frame store's I/O pool); the loop only asks the database which of a chunk of
500 files are referenced. Both passes are idempotent and cut short by cancellation without harm:
a file is deleted or it is not.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from typing import Protocol

from openspan03.adapters.storage.disk_frames import FrameFile
from openspan03.clock import Clock
from openspan03.domain.retention import retention_cutoff
from openspan03.ports.memory import MemoryRepository
from openspan03.ports.retention import RetentionRepository
from openspan03.services.retention_plan import RetentionPlanner
from openspan03.services.storage_health import (
    OTHER_DATA,
    RECENT_FLOOR,
    DiskNote,
    DiskUsage,
    StorageHealth,
    human_bytes,
)

_log = logging.getLogger(__name__)

AGE_START_DELAY_S = 5.0  # the first age pass waits for the rest of start-up
# The emergency pass stops, with the note `disk_full_other_data`, when the free space it has
# gained is under this share of the bytes it has deleted: another writer takes the space as
# fast as it is freed, and deleting more history would not cure anything. A deleted frame
# returns its whole size (plus block rounding), so a healthy pass gains about 100 %; the
# app's own writes during a batch take a few percent at most. Under one half the shortage is
# someone else's.
MIN_GAIN_SHARE = 0.5
# ... but only judged once the pass has deleted as much as it set out to free, which is all a cure
# would take: before that, a one-off write (a download finishing, a backup starting) can eat
# the first batches and the later ones still outweigh it. Bytes lost to a futile pass are thus
# bounded by one "wanted" per pass, and a held-off pass tries again only after `recheck_s`.
JUDGE_AFTER_SHARE = 1.0


class FrameFiles(Protocol):
    """The part of DiskFrameStore the passes use."""

    async def scan(
        self,
        *,
        only_runs: Collection[str] | None = ...,
        skip_runs: Collection[str] = ...,
    ) -> list[FrameFile]: ...

    async def remove_files(self, files: Sequence[FrameFile]) -> int: ...


class FrameRetention:
    def __init__(
        self,
        files: FrameFiles,
        repo: MemoryRepository,
        health: StorageHealth,
        clock: Clock,
        *,
        active_runs: Callable[[], Collection[str]] = lambda: (),
        retention: RetentionRepository | None = None,
        planner: RetentionPlanner | None = None,
    ) -> None:
        self._files = files
        self._repo = repo
        self._retention = retention
        self._planner = planner
        self._health = health
        self._clock = clock
        self._active = active_runs
        self._draining = False  # a capped pass is not finished: go on until the high-water mark
        self._hold_free = 0  # free bytes when the hold began
        self._hold_until = 0.0  # monotonic: after a pass that deleted nothing, do not scan again before this

    def _set_note(self, code: str | None, text: str = "") -> None:
        """The status note of the emergency pass; logged when the state changes, not at every check."""
        health = self._health
        before = health.note_now.code if health.note_now else None
        if code is None:
            if before is not None:
                _log.info("frame retention: the low-space state has ended (%s)", before)
            health.note_now = None
            return
        if before != code:
            _log.warning("frame retention: %s (%s)", text, code)
        health.note_now = DiskNote(code, text, self._clock.now())

    async def run(self) -> None:
        """Look at the disk every `check_s` and apply retention, until cancelled."""
        cfg = self._health.config
        next_age = self._clock.monotonic() + AGE_START_DELAY_S
        while True:
            try:
                await self._health.refresh()
                if self._clock.monotonic() >= next_age:
                    await self._counted_age_pass()
                    next_age = self._clock.monotonic() + cfg.age_pass_s
                if cfg.emergency:
                    await self.emergency_pass()
            except asyncio.CancelledError:
                raise
            except Exception:
                _log.exception("frame retention pass failed")
            await asyncio.sleep(cfg.check_s if self._health.usage is not None else 5.0)

    # --- age ------------------------------------------------------------------------------

    async def _counted_age_pass(self) -> int:
        """The age pass, with its failure kept in the status (`storage.age.last_failure`, shown on
        the System page) as well as logged; a clean pass clears it."""
        stats = self._health.age
        try:
            deleted = await self.age_pass()
        except asyncio.CancelledError:
            raise
        except Exception as err:
            stats.last_failure = f"{type(err).__name__}: {err}"[:500]
            stats.last_failure_at = self._clock.now()
            raise
        stats.last_failure = stats.last_failure_at = None
        return deleted

    async def age_pass(self) -> int:
        """Delete the unreferenced frames of runs past their stream's retention; returns the count.
        The cutoff of each stream is the one retention may use now (services.retention_plan: its
        setting through domain.retention, its cooling-off, its newest day, the clock), the same
        the maintenance pass uses; without a planner (tests), the setting's own cutoff."""
        active = set(self._active())
        plan = await self._planner.plan() if self._planner is not None else None
        now = plan.now if plan is not None else self._clock.now()  # the time the cutoffs are from
        if plan is not None:
            cutoffs = {s.stream_id: s.remove for s in plan.streams}
            live = {s.stream_id for s in plan.streams if s.trim is not None}  # not counting only
        else:
            cutoffs = {sid: retention_cutoff(days, now) for sid, days in await self._repo.stream_retention()}
            live = set(cutoffs)
        runs: list[str] = []
        for stream_id, cutoff in cutoffs.items():
            if cutoff is not None:
                runs += await self._repo.runs_past_retention(stream_id, before=cutoff, now=now)
        runs = [r for r in runs if r not in active]
        deleted = freed = 0
        for run_id in runs:
            files = await self._files.scan(only_runs=[run_id])
            n, size = await self._delete_unreferenced(files)
            deleted, freed = deleted + n, freed + size
        n, size = await self._repair_marked(live)
        deleted, freed = deleted + n, freed + size
        stats = self._health.age
        stats.passes += 1
        stats.runs += len(runs)
        stats.frames_deleted += deleted
        stats.bytes_freed += freed
        stats.last_at = self._clock.now()
        if deleted:
            _log.info(
                "frame retention: %d frame(s) of %d run(s) past their stream's retention removed (%s)",
                deleted,
                len(runs),
                human_bytes(freed),
            )
        return deleted

    async def _repair_marked(self, streams: set[str]) -> tuple[int, int]:
        """Kept frames at or before their run's mark whose row is gone (a retention pass stopped
        between removing the rows and the files): removed. Only runs of `streams` (those whose
        retention removes now: not while it only counts, in the grace period, the dry run, a
        cooling-off or after a clock jump); a file whose row exists stays."""
        if self._retention is None:
            return 0, 0
        chunk = self._health.config.chunk
        deleted = freed = 0
        for run_id, stream_id, mark in await self._retention.marked_runs():
            if stream_id not in streams:
                continue
            files = [
                f for f in await self._files.scan(only_runs=[run_id]) if f.pinned and f.t_media_ms <= mark
            ]
            for i in range(0, len(files), chunk):
                part = files[i : i + chunk]
                rows = await self._retention.existing_frame_keys([f.key for f in part])
                victims = [f for f in part if f.key not in rows and f.run_id == run_id]
                freed += await self._files.remove_files(victims)
                deleted += len(victims)
        if deleted:
            _log.info("frame retention: %d leftover frame file(s) of trimmed runs removed", deleted)
        return deleted, freed

    async def _delete_unreferenced(self, files: Sequence[FrameFile]) -> tuple[int, int]:
        chunk = self._health.config.chunk
        deleted = freed = 0
        for i in range(0, len(files), chunk):
            part = files[i : i + chunk]
            keep = await self._repo.referenced_frame_paths([f.key for f in part])
            victims = [f for f in part if f.key not in keep]
            freed += await self._files.remove_files(victims)
            deleted += len(victims)
        return deleted, freed

    # --- emergency --------------------------------------------------------------------------

    async def emergency_pass(self) -> int:
        """When free space is under the low-water mark, free the oldest frames until the
        high-water mark; returns the number of frames deleted (0: nothing to do or nothing to free).

        Measure first: what could be deleted at all (unreferenced frames of runs that are not
        writing, of any age, plus the referenced ones with `last_resort`) is summed before the
        first file goes. If even all of it would not reach the high-water mark, something else is
        filling the disk and Open-Span-03's history is not the cure: nothing is deleted (unless
        `delete_anyway`) and the status note `disk_full_other_data` says so. When all of it would
        reach the mark but the keep-recent floor holds so much back that the older frames alone
        would not, nothing is deleted either (note `disk_recent_floor`): the rule is one rule,
        history is only given up when giving it up cures the shortage."""
        cfg = self._health.config
        usage = self._health.usage
        health = self._health
        if usage is None or (usage.free >= cfg.low_bytes(usage.total) and not self._draining):
            self._set_note(None)
            self._hold_until = 0.0
            return 0
        if usage.free >= cfg.high_bytes(usage.total):
            self._draining = False  # a capped pass is finished: the high-water mark is there
            return 0
        if self._clock.monotonic() < self._hold_until and abs(usage.free - self._hold_free) <= max(
            usage.total // 200, 1_000_000
        ):
            return 0  # decided not to delete a moment ago and free space has not moved by 0.5 % since
        high = cfg.high_bytes(usage.total)
        wanted = high - usage.free
        cut = (
            self._clock.now().timestamp() - cfg.keep_recent_hours * 3600.0 if cfg.keep_recent_hours else None
        )
        plan = await self._plan(wanted, cut)
        self._note_for(plan, usage)
        if not plan.reachable and not cfg.delete_anyway:
            self._hold(cfg.recheck_s, usage.free)
            self._record_nothing(usage, plan)
            return 0
        deleted = freed = last_resort = 0
        capped = reached = futile = False
        for _round in range(4):  # other writers may take space meanwhile: plan again a few times
            capped, reached, futile, d, f, forced = await self._delete(
                plan.victims, high, deleted, freed, start_free=usage.free, wanted=wanted
            )
            deleted, freed, last_resort = deleted + d, freed + f, last_resort + forced
            if futile:
                after = health.usage
                if after is not None:
                    self._set_note(OTHER_DATA, self._futile_text(after, freed, after.free - usage.free))
            if capped or reached or futile:
                break
            now = await health.refresh()
            if now is None or now.free >= high:
                reached = now is not None
                break
            plan = await self._plan(high - now.free, cut)
            # the same rule as for the first plan: history goes only while what may still go
            # reaches the target (a re-plan after other writers took space is no exception)
            if not plan.reachable and not cfg.delete_anyway:
                self._note_for(plan, now)
                break
            if not plan.victims:
                break
        self._draining = capped and not reached and not futile
        self._record(usage, deleted, freed, last_resort, capped=capped, reached=reached)
        if deleted == 0 or futile or (not reached and not capped):
            # nothing more is going to be freed now: look again after `recheck_s`, not at the next check
            after = health.usage
            self._hold(cfg.recheck_s, after.free if after else usage.free)
        return deleted

    def _note_for(self, plan: _Plan, usage: DiskUsage) -> None:
        """The status note that goes with a plan: none when it reaches the target, else why not."""
        if plan.reachable:
            self._set_note(None)
        elif plan.total < plan.wanted:
            self._set_note(OTHER_DATA, self._other_data_text(usage, plan.total))
        else:
            self._set_note(RECENT_FLOOR, self._floor_text(usage, plan.eligible))

    @staticmethod
    def _futile(start_free: int, free_now: int, freed: int, wanted: int) -> bool:
        """Free space rose by under `MIN_GAIN_SHARE` of the bytes this pass deleted (judged once the
        pass has deleted `JUDGE_AFTER_SHARE` of the bytes it set out to free): someone else takes
        what is freed."""
        if freed < wanted * JUDGE_AFTER_SHARE:
            return False
        return (free_now - start_free) < freed * MIN_GAIN_SHARE

    @staticmethod
    def _futile_text(usage: DiskUsage, freed: int, gained: int) -> str:
        return (
            f"The disk is {100.0 - usage.free_percent:.1f} % full ({human_bytes(usage.free)} free). "
            f"Open-Span-03 deleted {human_bytes(freed)} of old frames but free space rose by only "
            f"{human_bytes(max(gained, 0))}: something else is writing to this disk as fast as space is "
            "freed, so deleting more would not help and the pass stopped. Free space on this disk or move "
            "the data directory."
        )

    def _record(
        self, usage: DiskUsage, deleted: int, freed: int, last_resort: int, *, capped: bool, reached: bool
    ) -> None:
        """Counters, the one-sentence result for the status and the log line of a pass that deleted."""
        cfg, health = self._health.config, self._health
        stats = health.emergency
        stats.passes += 1
        stats.frames_deleted += deleted
        stats.last_resort_frames += last_resort
        stats.bytes_freed += freed
        stats.last_at = self._clock.now()
        after = health.usage
        free_now = f"{after.free_percent:.1f} %" if after else "unknown"
        parts = [
            f"Free space was {usage.free_percent:.1f} % (low-water mark {cfg.low_water_percent:g} %, "
            f"{human_bytes(cfg.low_bytes(usage.total))}): {deleted} frame(s) deleted, oldest first, "
            f"{human_bytes(freed)} freed; free now {free_now}"
        ]
        if last_resort:
            parts.append(f"{last_resort} of them used by events or notes (last resort is on)")
        if capped and not reached:
            parts.append("this pass is capped, the next check continues")
        elif not reached:
            parts.append(f"target {cfg.high_water_percent:g} % not reached: nothing more that may be deleted")
        stats.last_result = "; ".join(parts) + "." + (f" {health.note_now.text}" if health.note_now else "")
        _log.warning("frame retention: %s", stats.last_result)

    def _hold(self, seconds: float, free: int) -> None:
        self._hold_until = self._clock.monotonic() + seconds
        self._hold_free = free

    async def _delete(
        self,
        victims: list[tuple[FrameFile, bool]],
        high: int,
        done: int,
        done_bytes: int,
        *,
        start_free: int,
        wanted: int,
    ) -> tuple[bool, bool, bool, int, int, int]:
        """Delete in batches, reading the volume's free space after each: (capped, reached,
        futile, frames, bytes, last-resort frames). `done` and `done_bytes` are what this pass
        has already deleted; `start_free` and `wanted` are the volume's free bytes when the pass
        began and how many it set out to free (futile: see `MIN_GAIN_SHARE`)."""
        cfg = self._health.config
        deleted = freed = forced = 0
        for i in range(0, len(victims), cfg.chunk):
            chunk = victims[i : i + cfg.chunk]
            part: list[tuple[FrameFile, bool]] = []
            size = 0
            for item in chunk:  # as many as the caps of the pass still allow
                if len(part) + done + deleted >= cfg.pass_max_frames or (
                    part and size + item[0].size > cfg.pass_max_bytes - done_bytes - freed
                ):
                    break
                part.append(item)
                size += item[0].size
            freed += await self._files.remove_files([f for f, _ in part])
            deleted += len(part)
            forced += sum(1 for _, last in part if last)
            now = await self._health.refresh()  # the volume as it is now: other writers count
            if now is not None and now.free >= high:
                return False, True, False, deleted, freed, forced
            if (
                now is not None
                and not cfg.delete_anyway  # the opt-in is about deleting whatever cannot cure
                and self._futile(start_free, now.free, done_bytes + freed, wanted)
            ):
                return False, False, True, deleted, freed, forced
            if (
                len(part) < len(chunk)
                or done + deleted >= cfg.pass_max_frames
                or done_bytes + freed >= cfg.pass_max_bytes
            ):
                return True, False, False, deleted, freed, forced
        return False, False, False, deleted, freed, forced

    async def _plan(self, wanted: int, cut: float | None) -> _Plan:
        """Which frames could go, oldest first, and whether they would be enough. Looks at as few
        frames as needed to know: it stops as soon as the eligible bytes reach `wanted`."""
        cfg = self._health.config
        active = self._active()
        files = await self._files.scan(skip_runs=active)
        victims: list[tuple[FrameFile, bool]] = []
        eligible = total = 0
        seen: set[str] = set()
        for i in range(0, len(files), cfg.chunk):
            part = files[i : i + cfg.chunk]
            keep = await self._repo.referenced_frame_paths([f.key for f in part])
            for f in part:
                if f.key in keep:
                    continue
                seen.add(f.key)
                total += f.size
                if cut is None or f.mtime < cut:
                    victims.append((f, False))
                    eligible += f.size
            if eligible >= wanted:
                return _Plan(victims, eligible, total, wanted)
        if cfg.last_resort:
            # Nothing unreferenced is left: the frames events and notes use go, oldest first.
            for f in await self._files.scan(skip_runs=active):
                if f.key in seen:
                    continue
                total += f.size
                if cut is None or f.mtime < cut:
                    victims.append((f, True))
                    eligible += f.size
                if eligible >= wanted:
                    break
        return _Plan(victims, eligible, total, wanted)

    def _other_data_text(self, usage: DiskUsage, own: int) -> str:
        used = 100.0 - usage.free_percent
        return (
            f"The disk is {used:.1f} % full ({human_bytes(usage.free)} free of {human_bytes(usage.total)}), "
            f"but the frames Open-Span-03 could free are only {human_bytes(own)} of it: freeing them would "
            f"not "
            "help. Free space on this disk or move the data directory."
        )

    def _floor_text(self, usage: DiskUsage, eligible: int) -> str:
        cfg = self._health.config
        return (
            f"The disk is {100.0 - usage.free_percent:.1f} % full ({human_bytes(usage.free)} free). Frames "
            f"younger than {cfg.keep_recent_hours:g} hours are kept (OPENSPAN03_DISK_KEEP_RECENT_HOURS), "
            "so only "
            f"{human_bytes(eligible)} of older frames could be freed: not enough to reach the target, "
            "so nothing was deleted. Free space on this disk, or lower the floor."
        )

    def _record_nothing(self, usage: DiskUsage, plan: _Plan) -> None:
        stats = self._health.emergency
        note = self._health.note_now
        stats.last_at = self._clock.now()
        stats.last_result = note.text if note else None


@dataclass(slots=True)
class _Plan:
    victims: list[tuple[FrameFile, bool]]  # oldest first; True: used by an event or a note
    eligible: int  # bytes of `victims` (the floor applied)
    total: int  # bytes that could go without the floor
    wanted: int

    @property
    def reachable(self) -> bool:
        return self.eligible >= self.wanted
