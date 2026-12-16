"""Contract suite for retention on live runs (ports.retention, services.retention step 4,
services.frame_retention's repair, services.storage_usage).

Subclass RetentionContract and provide an `env` fixture (a RetentionEnv on an empty database):
the in-memory fake runs it in tests/contract, PostgreSQL in tests/integration. Both run the same
generated history: three streams with different settings (one keeps everything), each with a run
that ended and a run that is still live, hourly decisions, heatmaps, events (standing, rejected,
alerts), kept frames with files on disk. After every pass at several clocks the suite checks:

- safety: nothing inside a stream's window is gone, nothing of the stream without a retention is
  touched (rows and the files of its runs, byte for byte), the newest standing event of each ask
  and every event still going on are kept, and so are the frames kept events point to;
- liveness: everything older than the window that is not protected is gone once the passes have
  caught up, rows and files.
"""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.adapters.storage.disk_frames import DiskFrameStore
from openspan03.domain.asks import AskOption, AskSpec, HysteresisAggregate
from openspan03.domain.memory import RetentionPolicy
from openspan03.domain.models import (
    Decision,
    Event,
    EventKind,
    FrameRecord,
    Localization,
    Run,
    Stream,
    new_id,
)
from openspan03.domain.retention import (
    GRACE_SETTING_KEY,
    NEWEST_KEPT,
    UNACKED_SINCE_KEY,
    TrimRun,
    retention_cutoff,
)
from openspan03.ports.memory import MemoryRepository
from openspan03.ports.repositories import Store
from openspan03.ports.retention import RetentionRepository
from openspan03.services.frame_retention import FrameRetention
from openspan03.services.memory import MemoryDeps, event_history
from openspan03.services.retention import MaintenanceConfig, MaintenanceReport, MemoryMaintenance
from openspan03.services.retention_plan import RetentionPlanner
from openspan03.services.storage_health import StorageHealth
from tests.contract.suites.repositories import ask, decision, run, stream

T0 = datetime(2026, 5, 27, 0, 0, tzinfo=UTC)  # the history spans the May/June partition boundary
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
ENDED_HOURS = 36  # the first run of each stream: T0 .. T0+36 h, then it ended
LIVE_START = T0 + 2 * DAY  # the second run starts two days in and is still live
NOW = T0 + 8 * DAY


class SetClock:
    """A clock the test sets (the generator writes several streams' histories one after the
    other, so its time goes back and forth); sleep returns at once."""

    def __init__(self, at: datetime) -> None:
        self.at = at

    def set(self, at: datetime) -> None:
        self.at = at

    def now(self) -> datetime:
        return self.at

    def monotonic(self) -> float:
        return self.at.timestamp()

    async def sleep(self, seconds: float) -> None:
        return None


@dataclass
class RetentionEnv:
    store: Store
    memory: MemoryRepository
    retention: RetentionRepository
    ensure_partitions: Callable[[datetime, int], Awaitable[None]]
    root: Path


@dataclass
class Row:
    kind: str  # decisions, events, localizations, frames
    key: Any
    run_id: str
    wall: datetime  # when it happened (an event: when it ended, or started if it has no end)
    protected: bool = False  # never removed whatever its age


@dataclass
class StreamWorld:
    stream: Stream
    runs: list[Run]
    rows: list[Row] = field(default_factory=list)
    keep_events: set[str] = field(default_factory=set)
    events: list[tuple[Run, Event]] = field(default_factory=list)  # every event as stored
    asks: dict[str, str] = field(default_factory=dict)  # role (door, latch, other) -> ask id

    def compute_keep(self) -> None:
        """The newest standing change of each (ask, state): kept whatever its age."""
        best: dict[tuple[str, str], tuple[Any, ...]] = {}
        for r, e in self.events:
            if e.kind is EventKind.STATE_CHANGE and e.ask_id and e.to_state and e.confirmed is not False:
                key = (r.started_at, r.id, e.start_ms, e.id)
                slot = (e.ask_id, e.to_state)
                if slot not in best or best[slot][0] < key:
                    best[slot] = (key, e.id)
        self.keep_events = {v[1] for v in best.values()}


class World:
    """The generated history and the job under test."""

    def __init__(self, env: RetentionEnv, settings: dict[str, int | None], **cfg: Any) -> None:
        self.env = env
        self.settings = settings
        self.clock = SetClock(T0)
        self.frames = DiskFrameStore(env.root, clock=self.clock)
        self.deps = MemoryDeps(
            repo=env.memory,
            bus=InMemoryEventBus(),
            frame_store=self.frames,
            clock=self.clock,
            store=env.store,
        )
        config = {"trim_pause_s": 0.0, "grace_hours": 0.0} | cfg
        self.job = MemoryMaintenance(
            self.deps,
            MaintenanceConfig(policy=RetentionPolicy(note_days=30), **config),
            retention=env.retention,
        )
        self.streams: dict[str, StreamWorld] = {}
        self.frame_paths: dict[str, str] = {}  # every frame row ever written: id -> key
        self.event_of_frame: dict[str, str] = {}  # frame id -> the event that used it

    async def build(self) -> None:
        await self.env.ensure_partitions(datetime(2026, 4, 1, tzinfo=UTC), 4)
        for name, days in self.settings.items():
            await self._stream(name, days)

    async def _stream(self, name: str, days: int | None) -> None:
        s = stream(name=name, retention_days=days, created_at=T0)
        ended = run(s.id, started_at=T0, ended_at=T0 + ENDED_HOURS * HOUR)
        live = run(s.id, started_at=LIVE_START)
        door, latch, other = ask(s.id, position=0), ask(s.id, position=1), ask(s.id, position=2)
        async with self.env.store.unit_of_work() as u:
            await u.streams.add(s)
            for a in (door, latch, other):
                await u.asks.add(a)
            await u.runs.add(ended)
            await u.runs.add(live)
            await u.commit()
        world = StreamWorld(s, [ended, live], asks={"door": door.id, "latch": latch.id, "other": other.id})
        self.streams[name] = world
        await self._run(world, ended, door.id, other.id, ENDED_HOURS, latch_ask=latch.id)
        hours = int((NOW - LIVE_START) / HOUR)
        await self._run(world, live, door.id, other.id, hours, latch_ask=None)
        world.compute_keep()

    async def _run(  # noqa: PLR0912 - one run's history, hour by hour
        self, w: StreamWorld, r: Run, door: str, other: str, hours: int, *, latch_ask: str | None
    ) -> None:
        decisions: list[Decision] = []
        events: list[Event] = []
        locs: list[Localization] = []
        frames: list[FrameRecord] = []
        previous: Event | None = None
        for h in range(hours):
            t = h * 3_600_000
            at = r.started_at + h * HOUR
            for ask_id in (door, other):
                decisions.append(decision(r.id, ask_id, t, wall_time=at))
                w.rows.append(Row("decisions", (r.id, ask_id, t), r.id, at))
            loc = Localization(
                id=new_id(), run_id=r.id, ask_id=door, t_media_ms=t, w=2, h=2, grid=b"\x00\x01\x02\x03"
            )
            locs.append(loc)
            w.rows.append(Row("localizations", loc.id, r.id, at))
            if h % 6 == 0:  # a standing change of the door ask, with its picture
                frame = await self._frame(r.id, t, at)
                frames.append(frame)
                event = Event(
                    id=new_id(),
                    run_id=r.id,
                    ask_id=door,
                    kind=EventKind.STATE_CHANGE,
                    from_state="off" if h % 12 == 0 else "on",
                    to_state="on" if h % 12 == 0 else "off",
                    start_ms=t,
                    frame_id=frame.id,
                )
                if previous is not None:
                    closed = previous.model_copy(update={"end_ms": t})
                    events[events.index(previous)] = closed
                    self._replace(w, previous.id, at)
                events.append(event)
                previous = event
                w.rows.append(Row("events", event.id, r.id, at, protected=True))  # open until closed
                w.rows.append(Row("frames", frame.id, r.id, at))
            if h % 6 == 3:  # a change the deep model rejected, and an alert: both have no end
                for kind, confirmed in ((EventKind.STATE_CHANGE, False), (EventKind.ALERT, None)):
                    # every other alert has been acknowledged; one nobody acknowledged is kept
                    acked = kind is EventKind.ALERT and h % 12 == 3
                    e = Event(
                        id=new_id(),
                        run_id=r.id,
                        ask_id=door,
                        kind=kind,
                        from_state="off",
                        to_state="on",
                        start_ms=t,
                        confirmed=confirmed,
                        acknowledged=acked,
                    )
                    events.append(e)
                    unacked = kind is EventKind.ALERT and not acked
                    w.rows.append(Row("events", e.id, r.id, at, protected=unacked))
            if h % 4 == 1:  # a kept frame nothing points to any more (its note went)
                frame = await self._frame(r.id, t, at)
                frames.append(frame)
                w.rows.append(Row("frames", frame.id, r.id, at))
            if latch_ask is not None and h in (1, 2):
                # A latched ask turned on (h 1), then a standing OFF after it (h 2): the newest ON
                # and the newest OFF are both kept forever, so the latch still reads "on".
                latch = Event(
                    id=new_id(),
                    run_id=r.id,
                    ask_id=latch_ask,
                    kind=EventKind.STATE_CHANGE,
                    from_state="off" if h == 1 else "on",
                    to_state="on" if h == 1 else "off",
                    start_ms=t,
                    end_ms=t,
                )
                events.append(latch)
                w.rows.append(Row("events", latch.id, r.id, at))
        if previous is not None and r.ended_at is not None:
            # the ended run's last door event has no end: it lasted until the run ended
            self._replace(w, previous.id, r.ended_at)
        async with self.env.store.unit_of_work() as u:
            await u.decisions.add_many(decisions)
            for e in events:
                await u.events.put(e)
            for f in frames:
                await u.frames.put(f)
            for x in locs:
                await u.localizations.add(x)
            await u.commit()
        for f in frames:
            self.frame_paths[f.id] = f.path
        for e in events:
            w.events.append((r, e))
            if e.frame_id:
                self.event_of_frame[e.frame_id] = e.id

    def _replace(self, w: StreamWorld, event_id: str, end: datetime) -> None:
        for row in w.rows:
            if row.kind == "events" and row.key == event_id:
                row.wall, row.protected = end, False

    async def _frame(self, run_id: str, t: int, at: datetime) -> FrameRecord:
        self.clock.set(at)
        key = await self.frames.put(run_id, t, b"jpeg-" + run_id.encode() + str(t).encode())
        await self.frames.pin(key)
        return FrameRecord(id=new_id(), run_id=run_id, t_media_ms=t, wall_time=at, path=key)

    # --- what exists now ------------------------------------------------------------------

    async def existing(self) -> dict[str, set[Any]]:
        out: dict[str, set[Any]] = {
            "decisions": set(),
            "events": set(),
            "localizations": set(),
            "frames": set(),
        }
        async with self.env.store.unit_of_work() as u:
            for w in self.streams.values():
                for r in w.runs:
                    out["decisions"] |= {
                        (d.run_id, d.ask_id, d.t_media_ms)
                        for d in await u.decisions.in_range(r.id, ask_id=None, start_ms=0, end_ms=None)
                    }
                    out["events"] |= {e.id for e in await u.events.list_for_run(r.id)}
                    out["localizations"] |= {
                        x.id
                        for x in await u.localizations.list_for_run(
                            r.id, ask_id=None, start_ms=0, end_ms=None
                        )
                    }
                    out["frames"] |= {f.id for f in await u.frames.list_for_run(r.id)}
        return out

    def files(self, run_ids: set[str]) -> str:
        """A checksum of the frame files of these runs: names, sizes and contents."""
        digest = hashlib.sha256()
        for path in sorted(self.env.root.rglob("*.jpg")):
            if path.relative_to(self.env.root).parts[0] in run_ids:
                digest.update(str(path.relative_to(self.env.root)).encode())
                digest.update(path.read_bytes())
        return digest.hexdigest()

    def file_keys(self) -> set[str]:
        return {f"{p.parent.parent.name}/{p.name}" for p in self.env.root.rglob("*.jpg")}

    async def passes(self, at: datetime, *, limit: int = 50) -> list[MaintenanceReport]:
        self.clock.set(at)
        out = []
        for _ in range(limit):
            report = await self.job.run_once()
            out.append(report)
            if report.complete:
                return out
        raise AssertionError("retention did not catch up")

    async def check(self, at: datetime, before: dict[str, set[Any]], untouched: dict[str, str]) -> None:
        """Safety and liveness of every stream at `at` (after the passes caught up)."""
        now = await self.existing()
        files = self.file_keys()
        for name, w in self.streams.items():
            days = self.settings[name]
            if days is None:
                for kind in now:
                    mine = {row.key for row in w.rows if row.kind == kind}
                    assert mine & before[kind] == mine & now[kind], (
                        f"{name}: {kind} of a stream without retention"
                    )
                assert self.files({r.id for r in w.runs}) == untouched[name], (
                    f"{name}: files of a stream without retention"
                )
                continue
            cutoff = retention_cutoff(days, at)
            assert cutoff is not None
            # N days back from the stream's newest data are kept whatever the clock (services.retention_plan)
            newest = max(row.wall for row in w.rows if row.kind in ("decisions", "frames"))
            cutoff = min(cutoff, newest - timedelta(days=days), at - NEWEST_KEPT)
            for row in w.rows:
                present = row.key in now[row.kind]
                used = row.kind == "frames" and self.event_of_frame.get(row.key) in now["events"]
                if row.wall >= cutoff or row.protected or row.key in w.keep_events or used:
                    assert present, f"{name}: {row.kind} {row.key} at {row.wall} is inside the window or kept"
                elif row.wall < cutoff - HOUR:  # one hour: the mark is the last decision before the cutoff
                    assert not present, (
                        f"{name}: {row.kind} {row.key} at {row.wall} is past {cutoff}, still there"
                    )
                if row.kind == "frames":
                    key = self.frame_paths[row.key]
                    assert (key in files) == present, f"{name}: frame row and file disagree ({key})"


SETTINGS = [
    {"short": 2, "long": 5, "forever": None},
    {"short": 1, "long": 3, "forever": None},
    {"a": 6, "b": 1, "forever": None},
]


async def make_world(
    env: RetentionEnv, settings: dict[str, int | None], **cfg: Any
) -> tuple[World, dict[str, set[Any]], dict[str, str]]:
    w = World(env, settings, **cfg)
    await w.build()
    before = await w.existing()
    untouched = {
        name: w.files({r.id for r in sw.runs}) for name, sw in w.streams.items() if settings[name] is None
    }
    return w, before, untouched


class RetentionContract:
    @pytest.mark.parametrize("settings", SETTINGS, ids=["2-5-none", "1-3-none", "6-1-none"])
    async def test_live_and_ended_runs_trimmed_only_outside_the_window(
        self, env: RetentionEnv, settings: dict[str, int | None]
    ) -> None:
        w, before, untouched = await make_world(env, settings)
        for at in (NOW, NOW + 5 * HOUR, NOW + DAY):  # several clocks: the window moves on
            await w.passes(at)
            await w.check(at, before, untouched)

    async def test_marks_are_where_the_kept_history_starts(self, env: RetentionEnv) -> None:
        w, _, _ = await make_world(env, {"short": 2, "forever": None})
        await w.passes(NOW)
        live = w.streams["short"].runs[1]
        marks = await env.retention.run_trims([live.id, w.streams["forever"].runs[1].id])
        assert set(marks) == {live.id}  # the stream without retention has no mark
        newest = max(row.wall for row in w.streams["short"].rows if row.kind in ("decisions", "frames"))
        cutoff = min(NOW, newest) - 2 * DAY  # N days back from now or from the newest data
        mark = marks[live.id]
        assert mark.trimmed_to_at < cutoff <= mark.trimmed_to_at + HOUR
        assert mark.trimmed_to_ms == int((mark.trimmed_to_at - live.started_at) / timedelta(milliseconds=1))
        async with env.store.unit_of_work() as u:
            assert (await u.runs.trims([live.id]))[live.id] == mark
        again = await w.passes(NOW)  # idempotent: a second pass at the same clock removes nothing
        assert all(not t.total for r in again for t in r.trims)

    async def test_dry_run_counts_what_a_pass_removes_and_changes_nothing(self, env: RetentionEnv) -> None:
        w, before, _ = await make_world(env, {"short": 2, "forever": None}, grace_hours=24.0)
        await w.passes(NOW)  # first run of this version: the grace period starts now
        dry = w.job.retention_stats
        assert dry.dry_run
        assert dry.grace_until == NOW + DAY
        assert dry.would_remove["events"] > 0
        assert dry.would_remove["localizations"] > 0
        assert dry.would_remove["frames"] > 0
        would = dict(dry.would_remove)  # the stats object is the job's: the next pass resets it
        after = await w.existing()
        for kind in ("events", "localizations", "frames"):
            assert after[kind] == before[kind], kind
        async with env.store.unit_of_work() as u:
            assert await u.settings.get(GRACE_SETTING_KEY) == NOW.isoformat()
        # The same history one grace period later: the real pass removes what the dry one counted
        # (the window moved on by a day, so at least that much).
        reports = await w.passes(NOW + DAY + HOUR)
        removed: dict[str, int] = {}
        for r in reports:
            for t in r.trims:
                for kind, n in t.removed.items():
                    removed[kind] = removed.get(kind, 0) + n
        assert not w.job.retention_stats.dry_run, w.job.retention_stats
        for kind in ("events", "localizations", "frames"):
            assert removed.get(kind, 0) >= would[kind], (kind, removed, would)

    async def test_dry_run_setting_never_removes(self, env: RetentionEnv) -> None:
        w, before, _ = await make_world(env, {"short": 1}, dry_run=True)
        await w.passes(NOW + 3 * DAY)
        after = await w.existing()
        for kind in ("events", "localizations", "frames"):
            assert after[kind] == before[kind], kind
        assert w.job.retention_stats.would_remove

    async def test_batches_are_bounded_and_later_passes_go_on(self, env: RetentionEnv) -> None:
        w, before, untouched = await make_world(
            env, {"short": 1, "forever": None}, trim_batch=7, trim_max_batches=2
        )
        w.clock.set(NOW)
        first = await w.job.run_once()
        trim = next(t for t in first.trims if t.stream_id == w.streams["short"].stream.id)
        assert trim.more
        assert not first.complete
        per_run = len(w.streams["short"].runs)
        assert trim.removed["localizations"] <= 7 * 2 * per_run
        assert trim.removed["frames"] <= 7 * 2
        await w.passes(NOW, limit=200)
        await w.check(NOW, before, untouched)

    async def test_crash_between_rows_and_files_is_repaired_by_the_age_pass(self, env: RetentionEnv) -> None:
        w, _, _ = await make_world(env, {"short": 2, "forever": None})
        await w.passes(NOW)
        s = w.streams["short"].stream.id
        w.clock.set(NOW + 3 * DAY)
        # A pass that died after removing frame rows, before their files: the mark moves with the
        # decisions, the rows go, the files stay.
        await env.memory.delete_decisions(s, before=NOW + DAY, limit=100_000, now=NOW + 3 * DAY)
        leftover = await env.retention.trim_frames(s, before=NOW + DAY, now=NOW + 3 * DAY, limit=100_000)
        assert leftover.count > 0
        keys = {key for _, key in leftover.files}
        assert keys
        assert keys <= w.file_keys()
        forever = w.files({r.id for r in w.streams["forever"].runs})
        health = StorageHealth(w.frames, w.clock, env.root)
        repair = FrameRetention(w.frames, env.memory, health, w.clock, retention=env.retention)
        await repair.age_pass()
        assert not (keys & w.file_keys())  # the leftovers are gone ...
        assert w.files({r.id for r in w.streams["forever"].runs}) == forever  # ... nothing else of others
        rows = await w.existing()
        files = w.file_keys()
        for frame_id in rows["frames"]:  # and no row lost its file
            assert w.frame_paths[frame_id] in files

    async def test_counting_only_leaves_marks_rows_and_files_unchanged(self, env: RetentionEnv) -> None:
        """S4: while retention only counts (the dry-run setting; the grace period and a
        cooling-off take the same path) neither the maintenance pass nor the frame age pass
        writes a mark or removes a row or a file, not even a leftover file of an earlier crash.
        Once removal runs, the leftover at or before the mark goes; a pinned file without a row
        after the mark stays (it may be a frame being written)."""
        w, _, _ = await make_world(env, {"short": 2, "forever": None})
        await w.passes(NOW)
        sw = w.streams["short"]
        s, live = sw.stream.id, sw.runs[1]
        later = NOW + 3 * DAY
        w.clock.set(later)
        # a pass that died between the rows and the files (as in the crash test) ...
        await env.memory.delete_decisions(s, before=NOW + DAY, limit=100_000, now=later)
        leftover = await env.retention.trim_frames(s, before=NOW + DAY, now=later, limit=100_000)
        gone_rows = {key for _, key in leftover.files}
        assert gone_rows
        # ... and a pinned file without a row after the mark
        mark = (await env.retention.run_trims([live.id]))[live.id]
        fresh = await w.frames.put(live.id, mark.trimmed_to_ms + 1_000, b"fresh")
        await w.frames.pin(fresh)
        all_runs = {r.id for x in w.streams.values() for r in x.runs}
        runs = [r.id for x in w.streams.values() for r in x.runs]
        marks, rows, files = await env.retention.run_trims(runs), await w.existing(), w.files(all_runs)

        dry = MemoryMaintenance(
            w.deps,
            MaintenanceConfig(
                policy=RetentionPolicy(note_days=30), trim_pause_s=0.0, grace_hours=0.0, dry_run=True
            ),
            retention=env.retention,
        )
        planner = RetentionPlanner(env.store, env.retention, w.clock, grace_hours=0.0, dry_run=True)
        health = StorageHealth(w.frames, w.clock, env.root)
        counting = FrameRetention(
            w.frames, env.memory, health, w.clock, retention=env.retention, planner=planner
        )
        for at in (later + HOUR, later + 2 * DAY):
            w.clock.set(at)
            await dry.run_once()
            await counting.age_pass()
            assert dry.retention_stats.would_remove
            assert await env.retention.run_trims(runs) == marks
            assert await w.existing() == rows
            assert w.files(all_runs) == files

        removing = FrameRetention(
            w.frames,
            env.memory,
            health,
            w.clock,
            retention=env.retention,
            planner=RetentionPlanner(env.store, env.retention, w.clock, grace_hours=0.0),
        )
        await removing.age_pass()
        keys = w.file_keys()
        assert not (gone_rows & keys)  # the leftovers at or before the mark are gone
        assert fresh in keys  # the file after the mark stays

    async def test_a_partition_drop_moves_the_marks(self, env: RetentionEnv) -> None:
        w, before, untouched = await make_world(env, {"a": 1, "b": 2})  # every stream has a retention
        reports = await w.passes(NOW)
        assert "decisions_y2026m05" in [p for r in reports for p in r.partitions_dropped]
        await w.check(NOW, before, untouched)
        ended = [sw.runs[0].id for sw in w.streams.values()]
        marks = await env.retention.run_trims(ended)
        assert set(marks) == set(ended)  # the ended runs' decisions went with the partition

    async def test_a_raised_retention_stops_trimming_until_the_new_window_passes(
        self, env: RetentionEnv
    ) -> None:
        w, _, _ = await make_world(env, {"short": 1})
        await w.passes(NOW - 3 * DAY)
        sw = w.streams["short"]
        async with env.store.unit_of_work() as u:
            await u.streams.update(sw.stream.model_copy(update={"retention_days": 30}))
            await u.commit()
        held = await w.existing()
        await w.passes(NOW)
        assert await w.existing() == held  # the marks are newer than the 30-day cutoff: nothing goes

    async def test_frames_scan_gives_a_mark_to_runs_trimmed_before_marks_existed(
        self, env: RetentionEnv
    ) -> None:
        w, _, _ = await make_world(env, {"short": 2})
        live = w.streams["short"].runs[1]
        moved = await env.retention.advance_trims_from_frames(
            w.streams["short"].stream.id, before=NOW - 2 * DAY, now=NOW
        )
        assert moved == 2
        mark = (await env.retention.run_trims([live.id]))[live.id]
        assert mark.trimmed_to_at < NOW - 2 * DAY
        assert mark.trimmed_to_at >= NOW - 2 * DAY - 6 * HOUR  # the newest kept frame before the cutoff
        again = await env.retention.advance_trims_from_frames(
            w.streams["short"].stream.id, before=NOW - 2 * DAY, now=NOW
        )
        assert again == 0  # never back, and no move without a newer frame

    async def test_wrong_stream_or_inside_window_deletes_nothing(self, env: RetentionEnv) -> None:
        """Each statement called with another stream's id, or with a cutoff before all the data,
        removes nothing: the scope is in the statement, not only in the caller."""
        w, _, _ = await make_world(env, {"short": 2, "forever": None})
        await w.passes(NOW)
        snap = await w.existing()
        short, forever = w.streams["short"], w.streams["forever"]
        far, later = NOW + 100 * DAY, NOW + 1000 * DAY
        for r in await env.retention.trim_runs(short.stream.id, before=far):
            assert (
                await env.retention.trim_events(forever.stream.id, r, before=far, now=later, limit=10_000)
            ).count == 0
            assert (
                await env.retention.trim_localizations(
                    forever.stream.id, r, before=far, now=later, limit=10_000
                )
            ).count == 0
        assert await env.retention.trim_runs(short.stream.id, before=T0) == []
        assert (await env.retention.trim_frames(short.stream.id, before=T0, now=NOW, limit=10_000)).count == 0
        assert (
            await env.memory.expire_scene_notes(T0, limit=10_000, stream_id=short.stream.id, now=NOW)
        ).deleted == 0
        assert await w.existing() == snap

    async def test_a_statement_called_for_a_keep_everything_stream_deletes_nothing(
        self, env: RetentionEnv
    ) -> None:
        """S1: the stream that keeps everything, its own runs, a cutoff after all its data and a
        `now` far later: every statement checks the stream's row itself and removes nothing."""
        w, _, untouched = await make_world(env, {"short": 2, "forever": None})
        forever = w.streams["forever"]
        sid = forever.stream.id
        far, later = NOW + 100 * DAY, NOW + 1000 * DAY
        snap = await w.existing()
        for r in forever.runs:
            whole = TrimRun(r.id, True, None)
            assert (
                await env.retention.trim_events(sid, whole, before=far, now=later, limit=10_000)
            ).count == 0
            assert (
                await env.retention.trim_localizations(sid, whole, before=far, now=later, limit=10_000)
            ).count == 0
        assert (await env.retention.trim_frames(sid, before=far, now=later, limit=10_000)).count == 0
        assert await env.retention.advance_trims_from_frames(sid, before=far, now=later) == 0
        assert await env.memory.delete_decisions(sid, before=far, limit=10_000, now=later) == 0
        assert (await env.memory.expire_scene_notes(far, limit=10_000, stream_id=sid, now=later)).deleted == 0
        assert await env.memory.runs_past_retention(sid, before=far, now=later) == []
        assert await w.existing() == snap
        assert w.files({r.id for r in forever.runs}) == untouched["forever"]
        # a cutoff later than the stream's own setting allows at `now` is refused as well
        short = w.streams["short"].stream.id
        assert await env.memory.delete_decisions(short, before=NOW - DAY, limit=10_000, now=NOW) == 0
        assert (await env.retention.trim_frames(short, before=NOW - DAY, now=NOW, limit=10_000)).count == 0

    async def test_retention_cleared_mid_pass_stops_at_the_next_statement(self, env: RetentionEnv) -> None:
        w, _, _ = await make_world(env, {"short": 1}, trim_batch=5, trim_max_batches=3)
        sw = w.streams["short"]
        w.clock.set(NOW + DAY)
        await w.job.run_once()  # marks set, a first few batches gone: a backlog remains
        before = await w.existing()
        calls = {"n": 0}
        original = env.retention.trim_localizations

        async def clear_after_first(*args: Any, **kw: Any) -> Any:
            out = await original(*args, **kw)
            calls["n"] += 1
            if (
                out.count and not kw.get("dry_run") and not calls.get("cleared")
            ):  # the user clears the field while the pass runs
                calls["cleared"] = calls["n"]
                async with env.store.unit_of_work() as u:
                    current = await u.streams.get(sw.stream.id)
                    assert current is not None
                    await u.streams.update(current.model_copy(update={"retention_days": None}))
                    await u.commit()
            return out

        env.retention.trim_localizations = clear_after_first  # type: ignore[method-assign]
        try:
            w.clock.set(NOW + DAY + timedelta(minutes=5))
            await w.job.run_once()
        finally:
            env.retention.trim_localizations = original  # type: ignore[method-assign]
        after = await w.existing()
        gone = before["localizations"] - after["localizations"]
        assert 0 < len(gone) <= 5, (len(gone), calls)  # one batch: the later ones checked the row
        assert calls["n"] > calls["cleared"]  # the pass did go on calling; the statements removed nothing
        assert after["frames"] == before["frames"]  # frames go last: none after the clearing


async def many_old_runs(env: RetentionEnv, runs: int, *, per_run: int = 3) -> tuple[World, str, list[str]]:
    """A stream (1 day) with `runs` short runs that all ended long ago (a scheduled camera, one run
    a day), each with `per_run` rejected changes and heatmap rows, all past the cutoff."""
    w = World(env, {}, trim_batch=7, trim_max_batches=2)
    await env.ensure_partitions(datetime(2026, 4, 1, tzinfo=UTC), 4)
    s = stream(name="scheduled", retention_days=1, created_at=T0)
    a = ask(s.id)
    ids = []
    async with env.store.unit_of_work() as u:
        await u.streams.add(s)
        await u.asks.add(a)
        for i in range(runs):
            r = run(s.id, started_at=T0 + i * HOUR, ended_at=T0 + i * HOUR + 30 * timedelta(minutes=1))
            ids.append(r.id)
            await u.runs.add(r)
            for k in range(per_run):
                await u.events.put(
                    Event(
                        id=new_id(),
                        run_id=r.id,
                        ask_id=a.id,
                        kind=EventKind.STATE_CHANGE,
                        from_state="off",
                        to_state="on",
                        start_ms=k * 1000,
                        confirmed=False,
                    )
                )
                await u.localizations.add(
                    Localization(
                        id=new_id(), run_id=r.id, ask_id=a.id, t_media_ms=k * 1000, w=1, h=1, grid=b"\x00"
                    )
                )
        today = run(s.id, started_at=NOW - HOUR)  # the camera's data of today: the stream has data
        await u.runs.add(today)
        await u.decisions.add_many([decision(today.id, a.id, 0, wall_time=NOW - HOUR)])
        await u.commit()
    return w, s.id, ids


class RetentionBudgetContract:
    """B3: one budget per kind and stream in a pass, shared by its runs; emptied runs are not visited."""

    async def test_the_budget_is_per_stream_across_many_runs(self, env: RetentionEnv) -> None:
        w, sid, run_ids = await many_old_runs(env, 50)
        w.clock.set(NOW)
        first = await w.job.run_once()
        trim = next(t for t in first.trims if t.stream_id == sid)
        assert trim.removed["events"] <= 7 * 2
        assert trim.removed["localizations"] <= 7 * 2
        assert trim.more
        assert not first.complete
        reports = await w.passes(NOW, limit=100)
        total = {"events": 0, "localizations": 0}
        for r in [first, *reports]:
            for t in r.trims:
                for kind in total:
                    total[kind] += t.removed.get(kind, 0)
                    assert t.removed.get(kind, 0) <= 14
        assert total == {"events": 150, "localizations": 150}
        # everything is gone: no run is listed any more, so a pass issues no statement for them
        assert await env.retention.trim_runs(sid, before=NOW - DAY) == []
        async with env.store.unit_of_work() as u:
            for rid in run_ids:
                assert await u.events.list_for_run(rid) == []


def _bool_spec(*, latch: bool) -> AskSpec:
    return AskSpec(
        kind="bool",
        probe="Is the door open?",
        options=[AskOption(label="A", key="yes"), AskOption(label="B", key="no")],
        aggregate=HysteresisAggregate(latch=latch),
    )


class RetentionReadersContract:
    """What the state readers read (domain.memory.history_state through services.memory.event_history:
    resume, a latch across runs, priming an ask that joins the current run) is the same before and
    after retention removed old events, on every stream and at every clock."""

    async def test_the_state_readers_read_the_same_after_trimming(self, env: RetentionEnv) -> None:
        w, _, _ = await make_world(env, {"short": 1, "long": 3, "forever": None})
        specs = {}
        for sw in w.streams.values():
            specs[sw.stream.id] = [
                (sw.asks["door"], _bool_spec(latch=False)),
                (sw.asks["latch"], _bool_spec(latch=True)),
                (sw.asks["other"], _bool_spec(latch=False)),
            ]

        async def read() -> dict[str, Any]:
            out: dict[str, Any] = {}
            for sw in w.streams.values():
                sid = sw.stream.id
                out[sid] = (
                    await event_history(env.store, sid, specs[sid]),
                    await event_history(env.store, sid, specs[sid], latched_only=True),
                    await event_history(env.store, sid, specs[sid], run_id=sw.runs[1].id),
                )
            return out

        before = await read()
        # the latch turned on, then a standing OFF came after it: still "on" for a latch
        for sw in w.streams.values():
            assert before[sw.stream.id][1] == {sw.asks["latch"]: "on"}
        for at in (NOW, NOW + DAY, NOW + 10 * DAY):
            await w.passes(at)
            assert await read() == before, at
        # and the old latch events really were past the cutoff (kept by the rule, not by luck)
        async with env.store.unit_of_work() as u:
            left = await u.events.list_for_run(w.streams["short"].runs[0].id)
        assert {e.ask_id for e in left if e.acknowledged is False and e.kind is EventKind.STATE_CHANGE} >= {
            w.streams["short"].asks["latch"]
        }


async def hourly_stream(
    env: RetentionEnv,
    name: str,
    days_setting: int | None,
    *,
    start: datetime,
    hours: int,
    ended: bool = False,
    empty_runs: int = 0,
    held: int | None = None,
    hold_until: datetime | None = None,
    pictures: bool = False,
) -> tuple[Stream, Run]:
    """A stream whose one run has a decision, a heatmap row and a kept frame row every hour from
    `start` for `hours` hours (`ended`: the run ended an hour after its last row), then
    `empty_runs` later runs with no rows at all (a monitor retrying a dead camera). `pictures`:
    every frame row has its file on disk, and every 6 hours a standing change starts (closed by
    the next one) with that hour's picture."""
    s = stream(name=name, retention_days=days_setting, created_at=start).model_copy(
        update={"retention_held_days": held, "retention_hold_until": hold_until}
    )
    a = ask(s.id)
    end = start + (hours + 1) * HOUR
    r = run(s.id, started_at=start, ended_at=end if ended else None)
    async with env.store.unit_of_work() as u:
        await u.streams.add(s)
        await u.asks.add(a)
        await u.runs.add(r)
        await u.decisions.add_many(
            [decision(r.id, a.id, h * 3_600_000, wall_time=start + h * HOUR) for h in range(hours + 1)]
        )
        for h in range(hours + 1):
            await u.localizations.add(
                Localization(
                    id=new_id(), run_id=r.id, ask_id=a.id, t_media_ms=h * 3_600_000, w=1, h=1, grid=b"\x00"
                )
            )
            frame = FrameRecord(
                id=new_id(),
                run_id=r.id,
                t_media_ms=h * 3_600_000,
                wall_time=start + h * HOUR,
                path=f"{r.id}/{h * 3_600_000:012d}.jpg",
            )
            if pictures:
                disk = DiskFrameStore(env.root, clock=SetClock(start + h * HOUR))
                key = await disk.put(r.id, h * 3_600_000, b"jpeg-" + str(h).encode())
                await disk.pin(key)
                frame = frame.model_copy(update={"path": key})
            await u.frames.put(frame)
            if pictures and h % 6 == 0:
                await u.events.add(
                    Event(
                        id=new_id(),
                        run_id=r.id,
                        ask_id=a.id,
                        kind=EventKind.STATE_CHANGE,
                        from_state="off" if h % 12 == 0 else "on",
                        to_state="on" if h % 12 == 0 else "off",
                        start_ms=h * 3_600_000,
                        end_ms=(h + 6) * 3_600_000 if h + 6 <= hours else None,
                        frame_id=frame.id,
                    )
                )
        for i in range(empty_runs):
            at = end + (i + 1) * HOUR
            await u.runs.add(run(s.id, started_at=at, ended_at=at + 10 * timedelta(minutes=1)))
        await u.commit()
    return s, r


async def kept(env: RetentionEnv, r: Run) -> dict[str, list[datetime]]:
    """Wall times of the run's rows of each kind, oldest first."""
    async with env.store.unit_of_work() as u:
        ds = await u.decisions.in_range(r.id, ask_id=None, start_ms=0, end_ms=None)
        ls = await u.localizations.list_for_run(r.id, ask_id=None, start_ms=0, end_ms=None)
        fs = await u.frames.list_for_run(r.id)
    return {
        "decisions": sorted(d.wall_time for d in ds),
        "localizations": sorted(r.started_at + timedelta(milliseconds=x.t_media_ms) for x in ls),
        "frames": sorted(f.wall_time for f in fs),
    }


async def kept_all(env: RetentionEnv, r: Run) -> dict[str, list[datetime]]:
    """As `kept`, plus the run's events (by when they started) and its frame files on disk (by
    their media time)."""
    out = await kept(env, r)
    async with env.store.unit_of_work() as u:
        es = await u.events.list_for_run(r.id)
    out["events"] = sorted(r.started_at + timedelta(milliseconds=e.start_ms) for e in es)
    out["files"] = sorted(
        r.started_at + timedelta(milliseconds=int(p.stem)) for p in (env.root / r.id).rglob("*.jpg")
    )
    return out


def job_for(env: RetentionEnv, clock: SetClock, **cfg: Any) -> MemoryMaintenance:
    """A maintenance job with its own planner (a fresh process: no clock history)."""
    deps = MemoryDeps(
        repo=env.memory,
        bus=InMemoryEventBus(),
        frame_store=DiskFrameStore(env.root, clock=clock),
        clock=clock,
        store=env.store,
    )
    config = {"trim_pause_s": 0.0, "grace_hours": 0.0, "trim_max_batches": 1000, "max_batches": 1000} | cfg
    return MemoryMaintenance(
        deps, MaintenanceConfig(policy=RetentionPolicy(note_days=30), **config), retention=env.retention
    )


async def caught_up(job: MemoryMaintenance) -> None:
    for _ in range(50):
        if (await job.run_once()).complete:
            return
    raise AssertionError("retention did not catch up")


class RetentionSafetyContract:
    """The newest-data cap (S-B) and the waiting period checked inside the statements (S-D)."""

    async def test_a_jump_across_a_restart_keeps_n_days_back_from_the_newest_data(
        self, env: RetentionEnv
    ) -> None:
        """Real data in the first run, three later runs without rows, then the clock 30 days
        ahead in a new process: N days counted back from the newest data stay."""
        await env.ensure_partitions(datetime(2026, 4, 1, tzinfo=UTC), 4)
        s, r = await hourly_stream(env, "dead camera", 7, start=T0, hours=20 * 24, ended=True, empty_runs=3)
        nodata = stream(name="never saw a frame", retention_days=1, created_at=T0)
        async with env.store.unit_of_work() as u:
            await u.streams.add(nodata)
            await u.runs.add(run(nodata.id, started_at=T0, ended_at=T0 + HOUR))
            await u.commit()
        newest = T0 + 20 * 24 * HOUR
        clock = SetClock(newest + 30 * DAY)
        job = job_for(env, clock)
        plan = await job._planner.plan()  # type: ignore[union-attr]  # the job's own planner
        sp = plan.of(s.id)
        assert sp is not None
        assert sp.remove == newest - 7 * DAY
        empty = plan.of(nodata.id)
        assert empty is not None
        assert (empty.remove, empty.target) == (None, None)  # no data: nothing to remove
        await caught_up(job)
        left = await kept(env, r)
        for kind, times in left.items():
            assert times[0] == newest - 7 * DAY, kind  # exactly N days back from the newest data
            assert times[-1] == newest, kind
            assert len(times) == 7 * 24 + 1, kind

    async def test_the_statements_refuse_the_shorter_cutoff_during_a_wait(self, env: RetentionEnv) -> None:
        """Held 30, new 7, the wait not over: a statement called with the 7-day cutoff removes
        nothing, with the 30-day cutoff it removes; empty -> 7: nothing at any cutoff; once the
        wait is over, the 7-day cutoff removes."""
        await env.ensure_partitions(datetime(2026, 4, 1, tzinfo=UTC), 4)
        now = T0 + 41 * DAY
        held, _ = await hourly_stream(
            env, "held 30", 7, start=T0, hours=40 * 24, held=30, hold_until=now + 12 * HOUR
        )
        fresh, _ = await hourly_stream(
            env, "was empty", 7, start=T0, hours=40 * 24, hold_until=now + 12 * HOUR
        )
        over, _ = await hourly_stream(
            env, "wait over", 7, start=T0, hours=40 * 24, held=30, hold_until=now - HOUR
        )
        seven, thirty = now - 7 * DAY, now - 30 * DAY

        async def remove(sid: str, before: datetime) -> dict[str, int]:
            frames = await env.retention.trim_frames(sid, before=before, now=now, limit=10_000)
            return {
                "frames": frames.count,
                "decisions": await env.memory.delete_decisions(sid, before=before, limit=10_000, now=now),
                "marks": await env.retention.advance_trims_from_frames(sid, before=before, now=now),
            }

        assert await remove(held.id, seven) == {"frames": 0, "decisions": 0, "marks": 0}
        got = await remove(held.id, thirty)
        assert got["frames"] > 0
        assert got["decisions"] > 0
        for before in (seven, thirty, now - 400 * DAY):
            assert await remove(fresh.id, before) == {"frames": 0, "decisions": 0, "marks": 0}
        got = await remove(over.id, seven)
        assert got["frames"] > 0
        assert got["decisions"] > 0

    async def test_a_full_pass_during_a_wait(self, env: RetentionEnv) -> None:
        """Through the planner: held 30 / new 7 removes at 30 days only; empty -> 7 removes
        nothing at all, decisions included; after the wait, removal at 7 days."""
        await env.ensure_partitions(datetime(2026, 4, 1, tzinfo=UTC), 4)
        now = T0 + 41 * DAY
        _, held_run = await hourly_stream(
            env, "held 30", 7, start=T0, hours=40 * 24, held=30, hold_until=now + 12 * HOUR
        )
        _, fresh_run = await hourly_stream(
            env, "was empty", 7, start=T0, hours=40 * 24, hold_until=now + 12 * HOUR
        )
        before = await kept(env, fresh_run)
        clock = SetClock(now)
        job = job_for(env, clock)
        await caught_up(job)
        left = await kept(env, held_run)
        newest = T0 + 40 * DAY  # the data ends a day before `now`
        for kind in ("decisions", "frames"):  # the held 30 days, counted back from the newest data too
            assert left[kind][0] == newest - 30 * DAY, kind
        assert await kept(env, fresh_run) == before  # nothing, decisions included
        assert job.retention_stats.would_remove  # what the new setting would remove is counted
        clock.set(now + DAY)  # both waits are over
        await caught_up(job)  # N days back from the newest data stay
        for r in (held_run, fresh_run):
            left = await kept(env, r)
            for kind in ("decisions", "frames"):
                assert left[kind][0] == newest - 7 * DAY, kind

    async def test_the_dry_run_setting_removes_nothing_not_even_decisions(self, env: RetentionEnv) -> None:
        """S-F: OPENSPAN03_RETENTION_DRY_RUN=true is the careful user's switch: nothing at all goes,
        decisions in the window included, and no mark moves; what would go is counted."""
        await env.ensure_partitions(datetime(2026, 4, 1, tzinfo=UTC), 4)
        now = T0 + 41 * DAY
        _, r = await hourly_stream(env, "dry", 7, start=T0, hours=40 * 24)
        before = await kept(env, r)
        clock = SetClock(now)
        job = job_for(env, clock, dry_run=True)
        for at in (now, now + DAY, now + 10 * DAY):
            clock.set(at)
            await caught_up(job)
            assert await kept(env, r) == before
            assert await env.retention.run_trims([r.id]) == {}
        assert job.retention_stats.would_remove["decisions"] > 0
        assert job.retention_stats.dry_run

    async def test_the_upgrade_grace_removes_nothing_and_moves_no_mark(self, env: RetentionEnv) -> None:
        """S-F: during the grace period after the upgrade nothing is removed (for that one day the
        decisions an older version removed wait too), so no mark moves and the Watch view hides
        nothing that is kept. Once removal starts, the mark is set on the first pass."""
        await env.ensure_partitions(datetime(2026, 4, 1, tzinfo=UTC), 4)
        now = T0 + 41 * DAY
        _, r = await hourly_stream(env, "had retention", 7, start=T0, hours=40 * 24)
        before = await kept(env, r)
        clock = SetClock(now)
        job = job_for(env, clock, grace_hours=24.0)
        await caught_up(job)
        assert await kept(env, r) == before
        assert await env.retention.run_trims([r.id]) == {}  # no mark: nothing looks removed
        assert job.retention_stats.would_remove["decisions"] > 0
        clock.set(now + DAY + HOUR)  # the grace is over
        await job.run_once()
        marks = await env.retention.run_trims([r.id])
        assert r.id in marks  # set on the first pass that removes from the stream
        await caught_up(job)
        left = await kept(env, r)
        newest = T0 + 40 * DAY  # N days back from the newest data (the clock is a day further)
        for kind in ("decisions", "localizations", "frames"):
            assert left[kind][0] == newest - 7 * DAY, kind

    async def test_a_failing_stream_does_not_stop_the_others(self, env: RetentionEnv) -> None:
        """LATER a: one stream's statement fails; the streams after it are trimmed, the failure is
        logged and counted in the status."""
        await env.ensure_partitions(datetime(2026, 4, 1, tzinfo=UTC), 4)
        now = T0 + 41 * DAY
        bad, _ = await hourly_stream(env, "a broken one", 7, start=T0, hours=40 * 24)
        _, good_run = await hourly_stream(env, "b fine", 7, start=T0, hours=40 * 24)
        original = env.retention.trim_localizations

        async def broken(stream_id: str, *args: Any, **kw: Any) -> Any:
            if stream_id == bad.id:
                raise RuntimeError("a statement failed")
            return await original(stream_id, *args, **kw)

        env.retention.trim_localizations = broken  # type: ignore[method-assign]
        try:
            job = job_for(env, SetClock(now))
            for _ in range(5):
                await job.run_once()
        finally:
            env.retention.trim_localizations = original  # type: ignore[method-assign]
        left = await kept(env, good_run)
        assert left["localizations"][0] == T0 + 40 * DAY - 7 * DAY
        assert job.retention_stats.failures >= 1
        assert "a statement failed" in (job.retention_stats.last_failure or "")
        assert job.retention_stats.passes == 5  # every pass finished

    async def test_a_stream_that_fails_every_pass_shows_while_the_next_pass_runs(
        self, env: RetentionEnv
    ) -> None:
        """Fourth review S-2: the failure count is published at the end of a pass, so a reader during
        the next pass (here at its rollups, which can take minutes) still sees the last finished
        pass's failure instead of 0."""
        await env.ensure_partitions(datetime(2026, 4, 1, tzinfo=UTC), 4)
        now = T0 + 41 * DAY
        bad, _ = await hourly_stream(env, "always broken", 7, start=T0, hours=40 * 24)
        original = env.retention.trim_localizations
        rollups = env.memory.rollup_candidates
        seen: list[int] = []
        job = job_for(env, SetClock(now))

        async def broken(stream_id: str, *args: Any, **kw: Any) -> Any:
            if stream_id == bad.id:
                raise RuntimeError("a statement failed")
            return await original(stream_id, *args, **kw)

        async def reading(*args: Any, **kw: Any) -> Any:
            seen.append(job.retention_stats.failures)  # what the System page reads meanwhile
            return await rollups(*args, **kw)

        env.retention.trim_localizations = broken  # type: ignore[method-assign]
        env.memory.rollup_candidates = reading  # type: ignore[method-assign]
        try:
            await job.run_once()
            first = len(seen)
            await job.run_once()
        finally:
            env.retention.trim_localizations = original  # type: ignore[method-assign]
            env.memory.rollup_candidates = rollups  # type: ignore[method-assign]
        assert first > 0
        assert set(seen[:first]) == {0}  # the first pass: nothing finished yet
        assert len(seen) > first
        assert set(seen[first:]) == {1}, seen  # the second: the first pass's failure
        assert job.retention_stats.failures == 1
        assert f"stream {bad.id}" in (job.retention_stats.last_failure or "")
        assert job.retention_stats.plan_failure is None


class RetentionWaitStoppedContract:
    """B-1 (third review): during a stream's waiting period EVERY term of the removal cutoff uses
    the effective days (the held setting; none after empty -> N), the newest-data cap included.
    A stopped camera with 60 days of data ending at T, clock at T + 20 days."""

    START = datetime(2026, 5, 2, tzinfo=UTC)
    HOURS = 60 * 24
    T = START + HOURS * HOUR  # the newest data
    NOW = T + 20 * DAY

    async def _stopped(self, env: RetentionEnv, name: str, *, held: int | None) -> Run:
        await env.ensure_partitions(datetime(2026, 5, 1, tzinfo=UTC), 4)
        _, r = await hourly_stream(
            env,
            name,
            7,
            start=self.START,
            hours=self.HOURS,
            ended=True,
            held=held,
            hold_until=self.NOW + 12 * HOUR,
            pictures=True,
        )
        return r

    async def test_held_30_new_7_keeps_30_days_back_from_the_newest_data(self, env: RetentionEnv) -> None:
        r = await self._stopped(env, "stopped, 30 lowered to 7", held=30)
        clock = SetClock(self.NOW)
        job = job_for(env, clock, frames_mark_every=1)
        plan = await job._planner.plan()  # type: ignore[union-attr]  # the job's own planner
        sp = plan.of(r.stream_id)
        assert sp is not None
        assert sp.remove == self.T - 30 * DAY  # the held setting, counted back from the newest data
        assert sp.target == self.T - 7 * DAY  # the new one: only counted
        await caught_up(job)
        left = await kept_all(env, r)
        self._cut_at(left, self.T - 30 * DAY)
        # the wait is over: removal at the new setting, counted back from the newest data
        clock.set(self.NOW + DAY)
        await caught_up(job)
        self._cut_at(await kept_all(env, r), self.T - 7 * DAY)

    @staticmethod
    def _cut_at(left: dict[str, list[datetime]], cut: datetime) -> None:
        for kind in ("decisions", "localizations"):
            assert left[kind][0] == cut, kind  # cut there: not later, and not earlier
        # an event that ends at or after the cutoff is kept with its picture (one starts every
        # 6 hours); every other frame and file older than the cutoff goes
        for kind in ("events", "frames", "files"):
            older = [t for t in left[kind] if t < cut]
            assert left[kind][0] >= cut - 6 * HOUR, (kind, left[kind][0])
            assert len(older) <= 1, (kind, older)

    async def test_empty_to_7_on_a_stopped_stream_removes_nothing(self, env: RetentionEnv) -> None:
        r = await self._stopped(env, "stopped, empty set to 7", held=None)
        before = await kept_all(env, r)
        job = job_for(env, SetClock(self.NOW), frames_mark_every=1)
        plan = await job._planner.plan()  # type: ignore[union-attr]
        sp = plan.of(r.stream_id)
        assert sp is not None
        assert (sp.remove, sp.trim) == (None, None)
        await caught_up(job)
        assert await kept_all(env, r) == before
        assert await env.retention.run_trims([r.id]) == {}


class RetentionPartitionDropContract:
    """S-1 (third review): the month partition drop reads the streams' settings again in its own
    transaction; a setting cleared or raised after the plan keeps the month."""

    async def _world(self, env: RetentionEnv) -> tuple[Stream, Run, datetime]:
        await env.ensure_partitions(datetime(2026, 4, 1, tzinfo=UTC), 4)
        s, r = await hourly_stream(env, "one camera", 1, start=T0, hours=40 * 24)
        return s, r, T0 + 41 * DAY  # May is past every cutoff: droppable

    async def _set(self, env: RetentionEnv, s: Stream, days: int | None) -> None:
        async with env.store.unit_of_work() as u:
            cur = await u.streams.get(s.id)
            assert cur is not None
            await u.streams.update(cur.model_copy(update={"retention_days": days}))
            await u.commit()

    async def _may_rows(self, env: RetentionEnv, r: Run) -> int:
        june = datetime(2026, 6, 1, tzinfo=UTC)
        return len([t for t in (await kept(env, r))["decisions"] if t < june])

    async def test_a_setting_changed_between_plan_and_drop_keeps_the_month(self, env: RetentionEnv) -> None:
        for change in (None, 365):  # cleared, then raised
            s, r, now = await self._world(env)
            may = await self._may_rows(env, r)
            assert may > 0
            job = job_for(env, SetClock(now))
            listed = env.memory.decision_partitions

            async def change_then_list(
                s: Stream = s, change: int | None = change, listed: Any = listed
            ) -> Any:
                await self._set(env, s, change)  # the owner saves while the pass is under way
                return await listed()

            env.memory.decision_partitions = change_then_list  # type: ignore[method-assign]
            try:
                report = await job.run_once()
            finally:
                env.memory.decision_partitions = listed  # type: ignore[method-assign]
            # May holds the stream's rows: kept (an empty month nobody has rows in may still go)
            assert "decisions_y2026m05" not in report.partitions_dropped, change
            assert await self._may_rows(env, r) == may, change
            async with env.store.unit_of_work() as u:
                await u.streams.delete(s.id)
                await u.commit()

    async def test_a_failing_partition_drop_is_counted_and_the_pass_goes_on(self, env: RetentionEnv) -> None:
        """Fourth review S-2: a month partition drop that raises is logged and counted in the status
        (with what failed); the pass goes on and removes the month's rows one batch at a time."""
        _, r, now = await self._world(env)
        assert await self._may_rows(env, r) > 0
        job = job_for(env, SetClock(now))
        dropping = env.memory.drop_decision_partition

        async def broken(name: str, *, now: datetime | None = None) -> bool:
            raise RuntimeError(f"lock timeout on {name}")

        env.memory.drop_decision_partition = broken  # type: ignore[method-assign]
        try:
            report = await job.run_once()
        finally:
            env.memory.drop_decision_partition = dropping  # type: ignore[method-assign]
        assert report.partitions_dropped == []
        assert not report.complete
        stats = job.retention_stats
        assert stats.failures >= 1
        assert "the month partition drop decisions_y2026m0" in (stats.last_failure or "")
        assert "lock timeout" in (stats.last_failure or "")
        assert stats.plan_failure is None
        assert report.decisions_deleted > 0  # the rows of the month went row by row instead
        assert await self._may_rows(env, r) == 0
        assert stats.passes == 1  # the rest of the pass (step 4) ran too

    async def test_the_drop_itself_checks_the_settings(self, env: RetentionEnv) -> None:
        s, r, now = await self._world(env)
        name = "decisions_y2026m05"
        await self._set(env, s, None)
        assert await env.memory.drop_decision_partition(name, now=now) is False
        await self._set(env, s, 40)  # 40 days back from now is in May
        assert await env.memory.drop_decision_partition(name, now=now) is False
        assert await self._may_rows(env, r) > 0
        await self._set(env, s, 1)
        assert await env.memory.drop_decision_partition(name, now=now) is True
        assert await self._may_rows(env, r) == 0


class RetentionUnackedAlertsContract:
    """Unacknowledged alerts are kept `unacked_extra_days` (30) past the stream's effective cutoff,
    with their event row and picture, then removed like the rest; acknowledged ones follow N. Every
    term uses the effective days (the planner's cutoff moved back by the extra days), the statements
    check it against the stream's row, and streams that keep everything keep every alert.

    One live run of 100 days (a decision and a kept frame row every 6 hours up to an hour before
    `NOW`), alerts at chosen ages, each with its own picture (a file on disk) and a heatmap row at
    its moment."""

    # own names: the test classes inherit several contracts, and another one has NOW and START
    ALERT_NOW = datetime(2026, 9, 10, tzinfo=UTC)
    ALERT_START = ALERT_NOW - 100 * DAY

    async def _stream(
        self,
        env: RetentionEnv,
        name: str,
        days: int | None,
        alerts: list[tuple[str, float, bool]],
        *,
        held: int | None = None,
        hold_until: datetime | None = None,
        open_change_at: float | None = None,
    ) -> tuple[Stream, Run, dict[str, Event]]:
        """`alerts`: (label, age in days, acknowledged). `open_change_at`: an age in days at which a
        standing change starts that has not ended (still going on), with an unacknowledged alert
        (label "open") on the same picture."""
        await env.ensure_partitions(datetime(2026, 5, 1, tzinfo=UTC), 6)
        s = stream(name=name, retention_days=days, created_at=self.ALERT_START).model_copy(
            update={"retention_held_days": held, "retention_hold_until": hold_until}
        )
        door = ask(s.id)
        r = run(s.id, started_at=self.ALERT_START)
        steps = int((self.ALERT_NOW - HOUR - self.ALERT_START) / (6 * HOUR))
        disk = DiskFrameStore(env.root, clock=SetClock(self.ALERT_START))
        out: dict[str, Event] = {}
        async with env.store.unit_of_work() as u:
            await u.streams.add(s)
            await u.asks.add(door)
            await u.runs.add(r)
            await u.decisions.add_many(
                [
                    decision(r.id, door.id, i * 6 * 3_600_000, wall_time=self.ALERT_START + i * 6 * HOUR)
                    for i in range(steps + 1)
                ]
            )
            for i in range(steps + 1):
                t = i * 6 * 3_600_000
                await u.frames.put(
                    FrameRecord(
                        id=new_id(),
                        run_id=r.id,
                        t_media_ms=t,
                        wall_time=self.ALERT_START + i * 6 * HOUR,
                        path=f"{r.id}/{t:012d}.jpg",
                    )
                )
            marks = [(label, age, acked) for label, age, acked in alerts]
            if open_change_at is not None:
                marks.append(("open", open_change_at, False))
            for label, age, acked in marks:
                at = self.ALERT_NOW - timedelta(days=age)
                t = int((at - self.ALERT_START) / timedelta(milliseconds=1)) + 1000  # beside the 6-hour rows
                wall = self.ALERT_START + timedelta(milliseconds=t)
                key = await disk.put(r.id, t, b"alert-" + label.encode())
                await disk.pin(key)
                frame = FrameRecord(id=new_id(), run_id=r.id, t_media_ms=t, wall_time=wall, path=key)
                await u.frames.put(frame)
                await u.localizations.add(
                    Localization(
                        id=new_id(), run_id=r.id, ask_id=door.id, t_media_ms=t, w=1, h=1, grid=b"\x00"
                    )
                )
                alert = Event(
                    id=new_id(),
                    run_id=r.id,
                    ask_id=door.id,
                    kind=EventKind.ALERT,
                    to_state="on",
                    start_ms=t,
                    frame_id=frame.id,
                    acknowledged=acked,
                )
                await u.events.put(alert)
                out[label] = alert
                if label == "open":
                    change = Event(
                        id=new_id(),
                        run_id=r.id,
                        ask_id=door.id,
                        kind=EventKind.STATE_CHANGE,
                        from_state="off",
                        to_state="on",
                        start_ms=t,
                        frame_id=frame.id,
                    )
                    await u.events.put(change)
                    out["open change"] = change
            await u.commit()
        return s, r, out

    async def _left(
        self, env: RetentionEnv, r: Run, events: dict[str, Event]
    ) -> dict[str, tuple[bool, bool, bool]]:
        """Per label: (event row, picture row, picture file)."""
        async with env.store.unit_of_work() as u:
            ids = {e.id for e in await u.events.list_for_run(r.id)}
            frames = {f.id: f for f in await u.frames.list_for_run(r.id)}
        files = {f"{p.parent.parent.name}/{p.name}" for p in env.root.rglob("*.jpg")}
        out: dict[str, tuple[bool, bool, bool]] = {}
        frame_keys = {}
        for e in events.values():
            frame_keys[e.frame_id] = f"{r.id}/{e.start_ms:012d}.jpg"
        for label, e in events.items():
            key = frame_keys[e.frame_id]
            out[label] = (e.id in ids, e.frame_id in frames, key in files)
        return out

    async def _locs_at(self, env: RetentionEnv, r: Run, t: int) -> int:
        async with env.store.unit_of_work() as u:
            return len(await u.localizations.list_for_run(r.id, ask_id=None, start_ms=t, end_ms=t + 1))

    async def test_kept_30_more_days_then_removed_with_the_picture(self, env: RetentionEnv) -> None:
        _, r, ev = await self._stream(
            env,
            "keeps 7",
            7,
            [("n+29", 7 + 29, False), ("n+31", 7 + 31, False), ("acked n+1", 7 + 1, True)],
            open_change_at=7 + 32,
        )
        _, fr, fev = await self._stream(
            env, "keeps everything", None, [("old", 90, False), ("acked", 60, True)]
        )
        untouched = await self._left(env, fr, fev)
        forever_files = sorted(p.name for p in (env.root / fr.id).rglob("*.jpg"))
        job = job_for(env, SetClock(self.ALERT_NOW))
        await caught_up(job)
        left = await self._left(env, r, ev)
        assert left["n+29"] == (True, True, True)  # kept: the alert, its picture row and file
        assert left["n+31"] == (False, False, False)  # gone with its picture
        assert left["acked n+1"] == (False, False, False)  # acknowledged: follows N
        assert left["open change"] == (True, True, True)  # still going on: kept, with its picture
        assert left["open"][0] is False  # its old alert went (the picture stays: the change uses it)
        # heatmaps and boxes follow N, alert or not (they are not part of an alert)
        assert await self._locs_at(env, r, ev["n+29"].start_ms) == 0
        assert await self._left(env, fr, fev) == untouched
        assert sorted(p.name for p in (env.root / fr.id).rglob("*.jpg")) == forever_files
        assert job.retention_stats.unacked_extra_days == 30

    async def test_a_waiting_period_keeps_the_held_setting_for_alerts_too(self, env: RetentionEnv) -> None:
        """30 lowered to 7, the wait not over: the held 30 governs, so unacknowledged alerts stay
        until 60 days; empty -> 7 waiting: no alert goes at all."""
        until = self.ALERT_NOW + 12 * HOUR
        _, r, ev = await self._stream(
            env,
            "30 lowered to 7",
            7,
            [("59", 59, False), ("61", 61, False), ("acked 29", 29, True), ("acked 31", 31, True)],
            held=30,
            hold_until=until,
        )
        _, er, eev = await self._stream(
            env, "empty set to 7", 7, [("61", 61, False), ("acked 31", 31, True)], hold_until=until
        )
        job = job_for(env, SetClock(self.ALERT_NOW))
        await caught_up(job)
        left = await self._left(env, r, ev)
        assert left["59"] == (True, True, True)
        assert left["61"] == (False, False, False)
        assert left["acked 29"] == (True, True, True)
        assert left["acked 31"] == (False, False, False)
        assert await self._left(env, er, eev) == dict.fromkeys(eev, (True, True, True))

    async def test_no_extra_days(self, env: RetentionEnv) -> None:
        _, r, ev = await self._stream(env, "keeps 7", 7, [("8", 8, False), ("6", 6, False)])
        job = job_for(env, SetClock(self.ALERT_NOW), unacked_extra_days=0)
        await caught_up(job)
        left = await self._left(env, r, ev)
        assert left["8"] == (False, False, False)
        assert left["6"] == (True, True, True)  # inside the window

    async def test_the_dry_run_setting_removes_no_alert(self, env: RetentionEnv) -> None:
        _, r, ev = await self._stream(env, "dry", 7, [("n+31", 38, False), ("acked", 8, True)])
        job = job_for(env, SetClock(self.ALERT_NOW), dry_run=True)
        await caught_up(job)
        assert await self._left(env, r, ev) == dict.fromkeys(ev, (True, True, True))
        assert await env.retention.run_trims([r.id]) == {}  # no mark moved
        assert job.retention_stats.would_remove.get("events", 0) >= 2  # both counted

    async def test_the_one_time_grace_of_the_rule_removes_no_alert(self, env: RetentionEnv) -> None:
        """An install that ran 1.2.0: its upgrade grace is long over, this rule is new on it. For a
        day unacknowledged alerts are only counted; everything else is removed as before; the day is
        stored, so a restart does not start it again."""
        _, r, ev = await self._stream(env, "grace", 7, [("n+31", 38, False), ("acked", 8, True)])
        async with env.store.unit_of_work() as u:
            await u.settings.set(GRACE_SETTING_KEY, (self.ALERT_NOW - 10 * DAY).isoformat())
            await u.commit()
        clock = SetClock(self.ALERT_NOW)
        job = job_for(env, clock, grace_hours=24.0)
        await caught_up(job)
        left = await self._left(env, r, ev)
        assert left["n+31"] == (True, True, True)  # kept for now
        assert left["acked"] == (False, False, False)  # retention itself goes on
        stats = job.retention_stats
        assert not stats.dry_run
        assert stats.unacked_grace_until == self.ALERT_NOW + DAY
        assert stats.unacked_would_remove == 1
        async with env.store.unit_of_work() as u:
            assert await u.settings.get(UNACKED_SINCE_KEY) == self.ALERT_NOW.isoformat()
        clock.set(self.ALERT_NOW + DAY + HOUR)  # the grace is over; a new process reads the stored day
        job = job_for(env, clock, grace_hours=24.0)
        await caught_up(job)
        assert (await self._left(env, r, ev))["n+31"] == (False, False, False)
        assert job.retention_stats.unacked_grace_until is None
        assert job.retention_stats.unacked_would_remove == 0

    async def test_the_statements_check_the_alert_cutoff_themselves(self, env: RetentionEnv) -> None:
        """A statement called with an alert cutoff for a stream that keeps everything removes nothing;
        one whose alert cutoff plus the extra days is later than the stream allows removes no
        unacknowledged alert either."""
        fs, fr, fev = await self._stream(env, "keeps everything", None, [("old", 90, False)])
        far, later = self.ALERT_NOW + 100 * DAY, self.ALERT_NOW + 1000 * DAY
        whole = TrimRun(fr.id, True, None)
        n = await env.retention.trim_events(
            fs.id, whole, before=far, now=later, limit=10_000, alerts_before=far, alert_extra_days=0
        )
        assert n.count == 0
        assert (await self._left(env, fr, fev))["old"] == (True, True, True)

        s, r, ev = await self._stream(env, "keeps 7", 7, [("38", 38, False)])
        before = self.ALERT_NOW - 7 * DAY
        await env.retention.advance_trims_from_frames(s.id, before=before, now=self.ALERT_NOW)
        [tr] = await env.retention.trim_runs(s.id, before=before, alerts_before=self.ALERT_NOW - 20 * DAY)
        refused = await env.retention.trim_events(
            s.id,
            tr,
            before=before,
            now=self.ALERT_NOW,
            limit=10_000,
            alerts_before=self.ALERT_NOW - 20 * DAY,
            alert_extra_days=30,
        )
        assert refused.count == 0  # 20 + 30 days is later than the 7-day setting allows: no alert goes
        assert (await self._left(env, r, ev))["38"] == (True, True, True)
        allowed = await env.retention.trim_events(
            s.id,
            tr,
            before=before,
            now=self.ALERT_NOW,
            limit=10_000,
            alerts_before=self.ALERT_NOW - 37 * DAY,
            alert_extra_days=30,
        )
        assert allowed.count == 1
        assert (await self._left(env, r, ev))["38"][0] is False

    async def test_an_alert_without_a_picture_on_an_ended_run(self, env: RetentionEnv) -> None:
        """Its age comes from the run's end: removed once the run ended more than N + 30 days ago."""
        await env.ensure_partitions(datetime(2026, 5, 1, tzinfo=UTC), 6)
        s, _, _ = await self._stream(env, "keeps 7", 7, [])
        ids = {}
        async with env.store.unit_of_work() as u:
            for label, ended_days in (("ended 40", 40), ("ended 35", 35)):
                end = self.ALERT_NOW - ended_days * DAY
                r = run(s.id, started_at=end - HOUR, ended_at=end)
                await u.runs.add(r)
                e = Event(
                    id=new_id(), run_id=r.id, ask_id=None, kind=EventKind.ALERT, to_state="on", start_ms=0
                )
                await u.events.put(e)
                ids[label] = (r.id, e.id)
            await u.commit()
        await caught_up(job_for(env, SetClock(self.ALERT_NOW)))
        async with env.store.unit_of_work() as u:
            gone = [
                label
                for label, (rid, eid) in ids.items()
                if eid not in {e.id for e in await u.events.list_for_run(rid)}
            ]
        assert gone == ["ended 40"]
