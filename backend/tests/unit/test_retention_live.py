"""Retention on live runs, the parts the contract suite does not cover: the rules in one place
(domain.retention), the disk-use figures and their cache (services.storage_usage), the API fields
and the readers of a run whose beginning was trimmed."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.persistence.memory_fake import InMemoryMemoryRepository
from openspan03.adapters.persistence.retention_fake import FAKE_ROW_BYTES, InMemoryRetentionRepository
from openspan03.adapters.storage.fake import InMemoryFrameStore
from openspan03.clock import FakeClock
from openspan03.domain.asks import AskOption, AskSpec, HysteresisAggregate
from openspan03.domain.memory import RetentionPolicy
from openspan03.domain.models import Event, EventKind, FrameRecord, Localization, new_id
from openspan03.domain.retention import (
    MIN_RETENTION_DAYS,
    RemovalLedger,
    RunTrim,
    StreamTrimReport,
    TrimBatch,
    TrimRun,
    in_grace,
    note_cutoff,
    retention_cutoff,
)
from openspan03.ports.retention import CountedTable
from openspan03.services.memory import MemoryDeps, event_history
from openspan03.services.retention import MaintenanceConfig, MemoryMaintenance
from openspan03.services.storage_usage import StorageUsage
from tests.contract.suites.repositories import ask, decision, run, stream
from tests.unit.api_support import Api, make_api

NOW = datetime(2026, 6, 10, 12, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)


# --- the rules ------------------------------------------------------------------------------


def test_the_cutoff_is_computed_in_one_place_with_a_floor() -> None:
    assert retention_cutoff(None, NOW) is None
    assert retention_cutoff(7, NOW) == NOW - 7 * DAY
    # a value under the floor (the API refuses it; an old row might hold one) is raised to it
    assert retention_cutoff(0, NOW) == NOW - MIN_RETENTION_DAYS * DAY
    assert retention_cutoff(-3, NOW) == NOW - DAY


def test_scene_notes_follow_the_shorter_of_memory_and_the_stream() -> None:
    assert note_cutoff(30, None, NOW) == NOW - 30 * DAY
    assert note_cutoff(30, 7, NOW) == NOW - 7 * DAY
    assert note_cutoff(5, 7, NOW) == NOW - 5 * DAY


def test_the_grace_period() -> None:
    assert in_grace(None, 24, NOW)  # not recorded yet: it starts now
    assert in_grace(NOW - 23 * HOUR, 24, NOW)
    assert not in_grace(NOW - 25 * HOUR, 24, NOW)
    assert not in_grace(None, 0, NOW)


def test_the_log_sentence() -> None:
    report = StreamTrimReport("s1", NOW - DAY, dry_run=True)
    report.add("events", 3)
    report.add("frames", 0)
    report.files = 2
    report.more = True
    assert report.sentence() == (
        "stream s1: would remove 3 events, 2 frame files older than 2026-06-09T12:00:00+00:00; "
        "more left, the next pass goes on"
    )
    assert report.total == 5


@pytest.mark.parametrize(
    "bad",
    [
        {"trim_batch": 0},
        {"trim_max_batches": 0},
        {"frames_mark_every": 0},
        {"trim_pause_s": -1},
        {"grace_hours": -1},
    ],
)
def test_the_maintenance_limits_are_checked(bad: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="must"):
        MaintenanceConfig(**bad)


# --- disk use per stream ------------------------------------------------------------------------


class CountingRepo(InMemoryRetentionRepository):
    """Records each count_rows call: the cache must avoid recounting."""

    def __init__(self, store: InMemoryStore) -> None:
        super().__init__(store)
        self.calls: list[tuple[str, str, int | None, int | None]] = []

    async def count_rows(
        self, table: CountedTable, run_id: str, *, after_ms: int | None, upto_ms: int | None
    ) -> int:
        self.calls.append((table, run_id, after_ms, upto_ms))
        return await super().count_rows(table, run_id, after_ms=after_ms, upto_ms=upto_ms)


async def _history(
    store: InMemoryStore, frames: InMemoryFrameStore, clock: FakeClock, *, hours: int, **kw: Any
) -> tuple[str, str]:
    """A stream with one run of `hours` hourly beats ending now: two decisions and one heatmap an
    hour, a kept frame every 6 hours (1000 bytes each)."""
    s = stream(created_at=NOW - hours * HOUR, **kw)
    r = run(s.id, started_at=NOW - hours * HOUR, stats={"last_t_media_ms": (hours - 1) * 3_600_000})
    a, b = ask(s.id), ask(s.id)
    async with store.unit_of_work() as u:
        await u.streams.add(s)
        await u.asks.add(a)
        await u.asks.add(b)
        await u.runs.add(r)
        rows = []
        for h in range(hours):
            t = h * 3_600_000
            rows += [
                decision(r.id, a.id, t, wall_time=r.started_at + h * HOUR),
                decision(r.id, b.id, t, wall_time=r.started_at + h * HOUR),
            ]
            await u.localizations.add(
                Localization(id=new_id(), run_id=r.id, ask_id=a.id, t_media_ms=t, w=1, h=1, grid=b"\x00")
            )
            if h % 6 == 0:
                await u.frames.put(
                    FrameRecord(
                        id=new_id(),
                        run_id=r.id,
                        t_media_ms=t,
                        wall_time=r.started_at + h * HOUR,
                        path=f"{r.id}/{t:012d}.jpg",
                    )
                )
        await u.decisions.add_many(rows)
        await u.commit()
    for h in range(0, hours, 6):  # each file written at its own time (the clock only goes forward)
        clock.advance(max(0.0, (r.started_at + h * HOUR - clock.now()).total_seconds()))
        key = await frames.put(r.id, h * 3_600_000, b"x" * 1000)
        await frames.pin(key)
    return s.id, r.id


async def test_the_figures_per_stream_and_their_cache() -> None:
    store = InMemoryStore()
    clock = FakeClock(NOW - 100 * HOUR)
    frames = InMemoryFrameStore(clock=clock)
    old, old_run = await _history(store, frames, clock, hours=72, name="old")
    young, _ = await _history(store, frames, clock, hours=6, name="young", retention_days=3)
    baby, _ = await _history(store, frames, clock, hours=0, name="baby")
    clock.advance((NOW - clock.now()).total_seconds())
    repo = CountingRepo(store)
    usage = StorageUsage(repo, store, clock, files=frames, first_delay_s=0)
    snap = await usage.refresh()
    by = {s.name: s for s in snap.streams}
    o = by["old"]
    # a live run's newest minute (media time) may still sit in the writer: it is counted next time
    assert o.rows["decisions"] == 142
    assert o.rows["localizations"] == 71
    assert o.rows["frames"] == 12
    expected_db = (
        142 * FAKE_ROW_BYTES["decisions"]
        + 71 * FAKE_ROW_BYTES["localizations"]
        + 12 * FAKE_ROW_BYTES["frames"]
    )
    assert o.database_bytes == expected_db
    assert o.frames_bytes == 12 * 1000
    assert o.frame_files == 12
    # the last 24 hours: 24 beats of rows, 4 kept frames written in that day
    day = (
        48 * FAKE_ROW_BYTES["decisions"] + 24 * FAKE_ROW_BYTES["localizations"] + 4 * FAKE_ROW_BYTES["frames"]
    )
    assert o.per_day_bytes == day + 4 * 1000
    assert o.measured_hours == 24.0
    assert o.oldest_at == NOW - 72 * HOUR
    y = by["young"]  # six hours of history: scaled up to a day
    assert y.measured_hours == 6.0
    assert y.per_day_bytes is not None
    y_day = (
        12 * FAKE_ROW_BYTES["decisions"]
        + 6 * FAKE_ROW_BYTES["localizations"]
        + 1 * FAKE_ROW_BYTES["frames"]
        + 1000
    )
    assert y.per_day_bytes == y_day * 4
    assert y.retention_days == 3
    assert by["baby"].per_day_bytes is None
    assert by["baby"].measured_hours is None  # under an hour: no rate
    assert [s.name for s in snap.streams] == ["old", "young", "baby"]  # largest first
    assert snap.frames_bytes == 13 * 1000
    assert snap.unattributed_frames_bytes == 0
    assert usage.per_stream()[old].name == "old"
    assert {young, baby} <= set(usage.per_stream())

    # A second refresh with nothing new: the live run is counted from where the last count stopped,
    # nothing is recounted in full.
    repo.calls.clear()
    await usage.refresh()
    assert not [c for c in repo.calls if c[2] is None]
    # Retention trimmed the old run (its mark moved): nothing is counted in full again (S5).
    store.tables["run_trims"][old_run] = RunTrim(old_run, 10 * 3_600_000, NOW - 62 * HOUR)
    repo.calls.clear()
    await usage.refresh()
    assert not [c for c in repo.calls if c[2] is None]


async def test_the_figures_follow_removals_without_counting_again_and_survive_a_restart() -> None:
    """S5: what retention removes is subtracted per run (also from an ended run trimmed after it
    was counted); a restart reads the counts back instead of counting every run again; a dropped
    decision partition makes the decisions be counted once more."""
    store = InMemoryStore()
    clock = FakeClock(NOW - 100 * HOUR)
    frames = InMemoryFrameStore(clock=clock)
    sid, run_id = await _history(store, frames, clock, hours=72, name="old", retention_days=1)
    async with store.unit_of_work() as u:  # the run ended an hour ago
        r = await u.runs.get(run_id)
        assert r is not None
        await u.runs.update(r.model_copy(update={"ended_at": NOW - HOUR}))
        await u.commit()
    clock.advance((NOW - clock.now()).total_seconds())
    repo = CountingRepo(store)
    usage = StorageUsage(repo, store, clock, files=frames, first_delay_s=0)
    first = usage.per_stream() or {s.stream_id: s for s in (await usage.refresh()).streams}
    assert first[sid].rows["decisions"] == 144
    ledger = RemovalLedger()
    usage.attach(ledger)
    # a retention pass removed 100 decisions and 20 heatmap rows of the ended run
    async with store.unit_of_work() as u:
        doomed = sorted(store.tables["decisions"], key=str)[:100]
        for k in doomed:
            del store.tables["decisions"][k]
        await u.commit()
    for k in sorted(store.tables["localizations"], key=str)[:20]:
        del store.tables["localizations"][k]
    ledger.add("decisions", run_id, 100)
    ledger.add("localizations", run_id, 20)
    await usage.settle()
    repo.calls.clear()
    snap = await usage.refresh()
    figures = {s.stream_id: s for s in snap.streams}[sid]
    assert figures.rows["decisions"] == 44
    assert figures.rows["localizations"] == 52
    # an ended run is never counted again (only its last day, for the growth figure)
    assert not [c for c in repo.calls if c[2] is None]
    # a restart: a new instance reads the counts back
    again = CountingRepo(store)
    restarted = StorageUsage(again, store, clock, files=frames, first_delay_s=0)
    snap = await restarted.refresh()
    assert not [c for c in again.calls if c[2] is None]
    assert {s.stream_id: s for s in snap.streams}[sid].rows["decisions"] == 44
    # a dropped partition: rows of unknown runs went, the decisions are counted once more
    restarted.attach(ledger)
    ledger.recount_decisions = True
    await restarted.settle()
    again.calls.clear()
    await restarted.refresh()
    assert {c[0] for c in again.calls if c[2] is None} == {"decisions"}


# --- the job and the readers --------------------------------------------------------------------


LATCH = AskSpec(
    kind="bool",
    probe="Has the gate been opened?",
    options=[AskOption(label="A", key="yes"), AskOption(label="B", key="no")],
    aggregate=HysteresisAggregate(latch=True),
)


async def test_a_latch_survives_retention_and_the_state_readers_see_it() -> None:
    """The latch event is weeks old but it is the newest standing event of its ask: retention
    keeps it, so a resumed run (and a new run of the monitor) still knows the gate was opened."""
    store = InMemoryStore()
    clock = FakeClock(NOW)
    memory = InMemoryMemoryRepository(store)
    s = stream(retention_days=2, created_at=NOW - 30 * DAY)
    latch = ask(s.id, spec=LATCH)
    r = run(s.id, started_at=NOW - 20 * DAY)
    events = [
        Event(
            id=new_id(),
            run_id=r.id,
            ask_id=latch.id,
            kind=EventKind.STATE_CHANGE,
            from_state="off",
            to_state="on",
            start_ms=1000,
        ),
        Event(
            id=new_id(),
            run_id=r.id,
            ask_id=latch.id,
            kind=EventKind.STATE_CHANGE,
            from_state="on",
            to_state="on",
            start_ms=2000,
            confirmed=False,
        ),
    ]
    async with store.unit_of_work() as u:
        await u.streams.add(s)
        await u.asks.add(latch)
        await u.runs.add(r)
        await u.decisions.add_many(
            [
                decision(r.id, latch.id, h * 3_600_000, wall_time=r.started_at + h * HOUR)
                for h in range(20 * 24)
            ]
        )
        for e in events:
            await u.events.put(e)
        await u.commit()
    deps = MemoryDeps(
        repo=memory, bus=InMemoryEventBus(), frame_store=InMemoryFrameStore(), clock=clock, store=store
    )
    job = MemoryMaintenance(
        deps,
        MaintenanceConfig(policy=RetentionPolicy(), trim_pause_s=0, grace_hours=0),
        retention=InMemoryRetentionRepository(store),
    )
    report = await job.run_once()
    assert report.trims[0].removed["events"] == 1  # the rejected one went
    async with store.unit_of_work() as u:
        left = await u.events.list_for_run(r.id)
    assert [e.id for e in left] == [events[0].id]
    assert await event_history(store, s.id, [(latch.id, LATCH)]) == {latch.id: "on"}


async def test_a_stream_without_retention_is_never_passed_to_a_statement() -> None:
    store = InMemoryStore()

    class Watch(InMemoryRetentionRepository):
        def __init__(self) -> None:
            super().__init__(store)
            self.streams: set[str] = set()

        async def trim_runs(
            self, stream_id: str, *, before: datetime, alerts_before: datetime | None = None
        ) -> list[TrimRun]:
            self.streams.add(stream_id)
            return await super().trim_runs(stream_id, before=before, alerts_before=alerts_before)

        async def trim_frames(
            self, stream_id: str, *, before: datetime, now: datetime, limit: int, dry_run: bool = False
        ) -> TrimBatch:
            self.streams.add(stream_id)
            return await super().trim_frames(stream_id, before=before, now=now, limit=limit, dry_run=dry_run)

    keeps, forever = stream(retention_days=1), stream()
    async with store.unit_of_work() as u:
        await u.streams.add(keeps)
        await u.streams.add(forever)
        for s in (keeps, forever):  # both have data (a stream with none has nothing to remove)
            a, r = ask(s.id), run(s.id, started_at=NOW - 3 * DAY)
            await u.asks.add(a)
            await u.runs.add(r)
            await u.decisions.add_many([decision(r.id, a.id, 0, wall_time=NOW - HOUR)])
        await u.commit()
    watch = Watch()
    deps = MemoryDeps(
        repo=InMemoryMemoryRepository(store),
        bus=InMemoryEventBus(),
        frame_store=InMemoryFrameStore(),
        clock=FakeClock(NOW),
        store=store,
    )
    job = MemoryMaintenance(deps, MaintenanceConfig(trim_pause_s=0, grace_hours=0), retention=watch)
    await job.run_once()
    assert watch.streams == {keeps.id}


def test_the_api_says_where_a_trimmed_run_starts_and_shows_disk_use(tmp_path: Path) -> None:
    store = InMemoryStore()
    client, backend = make_api(tmp_path, store)
    with client:
        api = Api(client, store, tmp_path, backend)
        api.login()
        sid = client.post(
            "/api/v1/streams",
            json={"name": "yard", "kind": "rtsp", "uri": "rtsp://cam.example/1", "retention_days": 2},
        ).json()["id"]
        r = run(sid, started_at=datetime.now(UTC) - 5 * DAY)
        at = datetime.now(UTC) - 3 * DAY

        async def seed(u: Any) -> None:
            await u.runs.add(r)

        api.write(seed)
        store.tables["run_trims"][r.id] = RunTrim(r.id, 7_200_000, at)
        run_body = client.get(f"/api/v1/runs/{r.id}").json()
        assert (run_body["kept_from_ms"], run_body["kept_from"][:16]) == (7_200_000, at.isoformat()[:16])
        listed = client.get(f"/api/v1/streams/{sid}/runs").json()
        assert listed[0]["kept_from_ms"] == 7_200_000
        status = client.get(f"/api/v1/streams/{sid}/status").json()
        assert status["kept_from_ms"] == 7_200_000
        assert status["run_id"] == r.id
        # disk use: null until the first refresh, then per stream, for a read-only token too
        assert client.get("/api/v1/system/status").json()["storage"]["usage"] is None
        app: Any = client.app
        portal = client.portal
        assert portal is not None
        portal.call(app.state.storage_usage.refresh)
        token = client.post("/api/v1/tokens", json={"name": "r", "scope": "read"}).json()["token"]
        body = client.get("/api/v1/system/status", headers={"Authorization": f"Bearer {token}"}).json()
        usage = body["storage"]["usage"]
        assert [s["name"] for s in usage["streams"]] == ["yard"]
        assert usage["streams"][0]["retention_days"] == 2
        assert usage["as_of"]
        assert body["storage"]["retention"]["passes"] == 0
        # a run that keeps everything says so with null
        r2 = run(sid, started_at=datetime.now(UTC) - DAY)

        async def seed2(u: Any) -> None:
            await u.runs.add(r2)

        api.write(seed2)
        assert client.get(f"/api/v1/runs/{r2.id}").json()["kept_from_ms"] is None
        assert client.get("/api/v1/system/status").status_code == 200


def test_row_bytes_come_from_the_statistics_when_known() -> None:
    from openspan03.adapters.persistence.retention_repo import row_bytes_estimate  # noqa: PLC0415
    from openspan03.ports.retention import TableSize  # noqa: PLC0415
    from openspan03.services.storage_usage import _average  # noqa: PLC0415

    # 100 bytes of columns and one 20-byte index: row, header and padding, index entry at 90 % fill
    assert row_bytes_estimate(100, [20]) == pytest.approx(100 + 40 + 32 / 0.9)
    assert row_bytes_estimate(100, []) == 140
    # the free space retention leaves in the files is not charged to the rows that stay
    assert _average(TableSize(10_000_000, 1000, row_bytes=250.0)) == 250.0
    assert _average(TableSize(10_000, 40)) == 250.0  # no statistics yet: the file size per row
    assert _average(TableSize(0, 0)) == 0.0


async def test_a_caught_up_pass_issues_no_statement_for_emptied_runs() -> None:
    """B3: after the backlog of many old runs is gone, a pass makes no per-run call at all."""
    store = InMemoryStore()

    class Calls(InMemoryRetentionRepository):
        def __init__(self) -> None:
            super().__init__(store)
            self.per_run: list[str] = []

        async def trim_events(self, stream_id: str, run: TrimRun, **kw: Any) -> TrimBatch:
            if not kw.get("dry_run"):  # the fake's own trim_runs probes with dry counts
                self.per_run.append(run.run_id)
            return await super().trim_events(stream_id, run, **kw)

        async def trim_localizations(self, stream_id: str, run: TrimRun, **kw: Any) -> TrimBatch:
            if not kw.get("dry_run"):
                self.per_run.append(run.run_id)
            return await super().trim_localizations(stream_id, run, **kw)

    s = stream(retention_days=1, created_at=NOW - 400 * DAY)
    a = ask(s.id)
    async with store.unit_of_work() as u:
        await u.streams.add(s)
        await u.asks.add(a)
        for i in range(365):
            r = run(s.id, started_at=NOW - (400 - i) * DAY, ended_at=NOW - (400 - i) * DAY + HOUR)
            await u.runs.add(r)
            await u.localizations.add(
                Localization(id=new_id(), run_id=r.id, ask_id=a.id, t_media_ms=0, w=1, h=1, grid=b"\x00")
            )
        live = run(s.id, started_at=NOW - HOUR)  # the camera's data of today
        await u.runs.add(live)
        await u.decisions.add_many([decision(live.id, a.id, 0, wall_time=NOW - HOUR)])
        await u.commit()
    calls = Calls()
    deps = MemoryDeps(
        repo=InMemoryMemoryRepository(store),
        bus=InMemoryEventBus(),
        frame_store=InMemoryFrameStore(),
        clock=FakeClock(NOW),
        store=store,
    )
    job = MemoryMaintenance(
        deps,
        MaintenanceConfig(trim_pause_s=0, grace_hours=0, trim_batch=50, trim_max_batches=40),
        retention=calls,
    )
    statements = []
    for _ in range(30):
        calls.per_run.clear()
        report = await job.run_once()
        statements.append(len(calls.per_run))
        # 40 statements for the stream's heatmap rows in a pass, whatever the number of runs; none
        # for events (no run has any)
        assert len(calls.per_run) <= 40
        if report.complete:
            break
    assert not store.tables["localizations"]
    calls.per_run.clear()
    await job.run_once()
    assert calls.per_run == []  # 365 emptied runs, no statement for any of them
