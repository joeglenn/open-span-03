"""Where retention may cut each stream now (services.retention_plan): the cooling-off after a
shortened setting (stored on the stream, so it survives a restart), the stream's newest day, a
clock that jumps forward, the grace period across a restart; and the API that starts and cancels a
cooling-off (PATCH of a stream and of its monitor: absent leaves the setting alone, null clears it)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.persistence.memory_fake import InMemoryMemoryRepository
from openspan03.adapters.persistence.retention_fake import InMemoryRetentionRepository
from openspan03.adapters.storage.fake import InMemoryFrameStore
from openspan03.domain.memory import RetentionPolicy
from openspan03.domain.models import Event, EventKind, Localization, Stream, new_id
from openspan03.domain.retention import (
    CLOCK_HOLD_KEY,
    GRACE_SETTING_KEY,
    clamp_days,
    effective_days,
    next_hold,
    retention_cutoff,
)
from openspan03.services.memory import MemoryDeps
from openspan03.services.retention import MaintenanceConfig, MemoryMaintenance
from openspan03.services.retention_plan import RetentionPlanner
from tests.contract.suites.repositories import ask, decision, run, stream
from tests.unit.api_support import Api, make_api

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)


class JumpClock:
    """Wall time and monotonic time move separately: `jump` moves only the wall clock."""

    def __init__(self, at: datetime) -> None:
        self.at = at
        self.mono = 1000.0

    def now(self) -> datetime:
        return self.at

    def monotonic(self) -> float:
        return self.mono

    def advance(self, seconds: float) -> None:
        self.at += timedelta(seconds=seconds)
        self.mono += seconds

    def jump(self, seconds: float) -> None:
        self.at += timedelta(seconds=seconds)

    async def sleep(self, seconds: float) -> None:
        return None


# --- the rules ---------------------------------------------------------------------------------


def test_the_cooling_off_rules() -> None:
    later = NOW + DAY
    # shortened, or set where it was empty: a cooling-off of the configured length
    assert next_hold(
        old_days=30, held_days=None, hold_until=None, new_days=2, now=NOW, cooling_off_hours=24
    ) == (
        30,
        later,
    )
    assert next_hold(
        old_days=None, held_days=None, hold_until=None, new_days=7, now=NOW, cooling_off_hours=24
    ) == (
        None,
        later,
    )
    # raised or cleared: none
    assert next_hold(
        old_days=7, held_days=None, hold_until=None, new_days=30, now=NOW, cooling_off_hours=24
    ) == (
        None,
        None,
    )
    assert next_hold(
        old_days=7, held_days=None, hold_until=None, new_days=None, now=NOW, cooling_off_hours=24
    ) == (
        None,
        None,
    )
    # during one: compared with the held setting; back to it (or more) ends it
    assert next_hold(
        old_days=2, held_days=30, hold_until=later, new_days=10, now=NOW + HOUR, cooling_off_hours=24
    ) == (30, later)  # raised, still shorter than the held setting: the wait keeps its end
    assert next_hold(
        old_days=2, held_days=30, hold_until=later, new_days=30, now=NOW + HOUR, cooling_off_hours=24
    ) == (
        None,
        None,
    )
    assert next_hold(
        old_days=2, held_days=None, hold_until=later, new_days=None, now=NOW, cooling_off_hours=24
    ) == (
        None,
        None,
    )
    # raised during a wait, still shorter than the held setting: the wait keeps its end
    assert next_hold(
        old_days=7, held_days=30, hold_until=later, new_days=14, now=NOW + HOUR, cooling_off_hours=24
    ) == (
        30,
        later,
    )
    # lowered again during a wait: it starts again
    assert next_hold(
        old_days=7, held_days=30, hold_until=later, new_days=3, now=NOW + HOUR, cooling_off_hours=24
    ) == (
        30,
        NOW + HOUR + DAY,
    )
    # no cooling-off configured
    assert next_hold(
        old_days=30, held_days=None, hold_until=None, new_days=2, now=NOW, cooling_off_hours=0
    ) == (
        None,
        None,
    )
    # removal during one: the held setting (never shorter than the new one); none if it kept all
    assert effective_days(2, 30, later, NOW) == 30
    assert effective_days(2, None, later, NOW) is None
    assert effective_days(2, 30, later, later) == 2  # over
    # a huge or tiny stored value is read within the bounds, never an error
    assert clamp_days(10**9) == 36500
    assert clamp_days(0) == 1
    assert retention_cutoff(10**9, NOW) == NOW - timedelta(days=36500)


# --- the job -----------------------------------------------------------------------------------


async def _world(
    clock: Any, *, retention_days: int | None, hold: tuple[int | None, datetime] | None = None, days: int = 40
) -> tuple[InMemoryStore, Stream, str]:
    """A stream with one live run of `days` days: hourly decisions, heatmap rows and acknowledged
    alerts (nothing protected), ending now."""
    store = InMemoryStore()
    s = stream(retention_days=retention_days, created_at=NOW - days * DAY)
    if hold is not None:
        s = s.model_copy(update={"retention_held_days": hold[0], "retention_hold_until": hold[1]})
    a = ask(s.id)
    r = run(s.id, started_at=NOW - days * DAY)
    async with store.unit_of_work() as u:
        await u.streams.add(s)
        await u.asks.add(a)
        await u.runs.add(r)
        ds = []
        for h in range(days * 24):
            t = h * 3_600_000
            ds.append(decision(r.id, a.id, t, wall_time=r.started_at + h * HOUR))
            await u.localizations.add(
                Localization(id=new_id(), run_id=r.id, ask_id=a.id, t_media_ms=t, w=1, h=1, grid=b"\x00")
            )
            await u.events.put(
                Event(
                    id=new_id(),
                    run_id=r.id,
                    ask_id=a.id,
                    kind=EventKind.ALERT,
                    to_state="on",
                    start_ms=t,
                    acknowledged=True,
                )
            )
        await u.decisions.add_many(ds)
        await u.commit()
    return store, s, r.id


def _job(store: InMemoryStore, clock: Any, **cfg: Any) -> MemoryMaintenance:
    deps = MemoryDeps(
        repo=InMemoryMemoryRepository(store),
        bus=InMemoryEventBus(),
        frame_store=InMemoryFrameStore(),
        clock=clock,
        store=store,
    )
    config = {"trim_pause_s": 0.0, "grace_hours": 0.0, "trim_max_batches": 1000, "max_batches": 1000} | cfg
    return MemoryMaintenance(
        deps,
        MaintenanceConfig(policy=RetentionPolicy(), **config),
        retention=InMemoryRetentionRepository(store),
    )


def _oldest(store: InMemoryStore, table: str) -> datetime | None:
    rows = list(store.tables[table].values())
    if not rows:
        return None
    if table == "decisions":
        oldest: datetime = min(d.wall_time for d in rows if hasattr(d, "wall_time"))
        return oldest
    start = NOW - 40 * DAY
    key = "start_ms" if table == "events" else "t_media_ms"
    return start + timedelta(milliseconds=min(getattr(x, key) for x in rows))


async def test_a_cooling_off_from_keep_everything_removes_nothing_and_counts_then_removes() -> None:
    clock = JumpClock(NOW)
    store, _, _ = await _world(clock, retention_days=2, hold=(None, NOW + 12 * HOUR))
    job = _job(store, clock, grace_hours=24.0)
    async with store.unit_of_work() as u:
        await u.settings.set(GRACE_SETTING_KEY, (NOW - 30 * DAY).isoformat())  # the upgrade is long past
        await u.commit()
    before = {t: len(store.tables[t]) for t in ("decisions", "events", "localizations")}
    report = await job.run_once()
    assert {t: len(store.tables[t]) for t in before} == before  # nothing, not even decisions
    would = job.retention_stats.would_remove
    assert would["decisions"] > 0
    assert would["localizations"] > 0
    assert not job.retention_stats.removed
    assert any("would remove" in t.sentence() for t in report.trims)
    # a restart: a new job reads the cooling-off from the stream itself
    clock.advance(6 * 3600)
    again = _job(store, clock, grace_hours=24.0)
    await again.run_once()
    assert {t: len(store.tables[t]) for t in before} == before
    # once it is over, the setting applies
    clock.advance(7 * 3600)
    third = _job(store, clock, grace_hours=24.0)
    await third.run_once()
    cutoff = min(clock.now(), NOW - HOUR) - 2 * DAY  # N days back from now, or from the newest data
    for table in before:
        oldest = _oldest(store, table)
        assert oldest is not None
        assert oldest >= cutoff - HOUR, table


async def test_a_shortened_setting_keeps_removing_at_the_old_one_during_its_cooling_off() -> None:
    clock = JumpClock(NOW)
    store, _, _ = await _world(clock, retention_days=2, hold=(30, NOW + DAY))
    job = _job(store, clock)
    await job.run_once()
    for table in ("decisions", "events", "localizations"):
        oldest = _oldest(store, table)
        assert oldest is not None
        assert NOW - 30 * DAY - HOUR <= oldest < NOW - 29 * DAY, table  # 30 days kept, not 2
    assert job.retention_stats.would_remove["decisions"] > 0  # what 2 days would remove


async def test_the_newest_day_of_a_stopped_stream_is_kept() -> None:
    clock = JumpClock(NOW + 10 * DAY)  # the stream's data ended ten days ago
    store, _, _ = await _world(clock, retention_days=1)
    job = _job(store, clock)
    await job.run_once()
    newest = NOW - HOUR
    oldest = _oldest(store, "decisions")
    assert oldest is not None
    assert newest - DAY - HOUR <= oldest <= newest - DAY + HOUR  # its last 24 hours stay


async def test_a_clock_that_jumps_forward_pauses_removal(caplog: pytest.LogCaptureFixture) -> None:
    clock = JumpClock(NOW)
    store, _, _ = await _world(clock, retention_days=7)
    job = _job(store, clock)
    await job.run_once()  # the first pass: 7 days kept
    kept = {t: len(store.tables[t]) for t in ("decisions", "events", "localizations")}
    clock.advance(300)
    clock.jump(3 * 86400)  # three days on the wall clock in five real minutes
    with caplog.at_level(logging.WARNING, logger="openspan03.services.retention_plan"):
        report = await job.run_once()
    assert "the clock moved" in caplog.text
    assert {t: len(store.tables[t]) for t in kept} == kept  # nothing of the last days went
    assert report.decisions_deleted == 0
    paused = job.retention_stats.paused_until
    assert paused == clock.now() + DAY
    async with store.unit_of_work() as u:
        assert await u.settings.get(CLOCK_HOLD_KEY) == paused.isoformat()
    # a restart does not lift it
    clock.advance(3600)
    await _job(store, clock).run_once()
    assert {t: len(store.tables[t]) for t in kept} == kept
    # a day on a steady clock, and the camera's data of that day: removal goes on, with the new time
    clock.advance(24 * 3600)
    async with store.unit_of_work() as u:
        r = next(iter(store.tables["runs"].values()))
        a = next(iter(store.tables["asks"].values()))
        await u.decisions.add_many([decision(r.id, a.id, 60 * 86_400_000, wall_time=clock.now())])
        await u.commit()
    after = _job(store, clock)
    await after.run_once()
    assert after.retention_stats.paused_until is None
    assert len(store.tables["decisions"]) < kept["decisions"] + 1


async def test_a_clock_put_back_after_a_jump_waits_a_day_from_then() -> None:
    clock = JumpClock(NOW)
    store, _, _ = await _world(clock, retention_days=7, days=10)
    job = _job(store, clock)
    await job.run_once()
    clock.advance(300)
    clock.jump(5 * 86400)
    await job.run_once()
    clock.jump(-5 * 86400)  # NTP puts it right
    clock.advance(300)
    await job.run_once()
    paused = job.retention_stats.paused_until
    assert paused is not None
    assert paused <= clock.now() + DAY


async def test_the_grace_period_survives_a_restart_and_does_not_start_again() -> None:
    clock = JumpClock(NOW)
    store, _, _ = await _world(clock, retention_days=2, days=5)
    first = _job(store, clock, grace_hours=24.0)
    await first.run_once()
    assert first.retention_stats.dry_run
    assert first.retention_stats.grace_until == NOW + DAY
    clock.advance(6 * 3600)
    second = _job(store, clock, grace_hours=24.0)  # a restart
    await second.run_once()
    assert second.retention_stats.dry_run
    assert second.retention_stats.grace_until == NOW + DAY
    clock.advance(19 * 3600)
    third = _job(store, clock, grace_hours=24.0)  # after it ended: no new one
    await third.run_once()
    assert not third.retention_stats.dry_run
    assert third.retention_stats.grace_until == NOW + DAY
    assert third.retention_stats.removed


async def test_the_planner_gives_the_frame_age_pass_the_same_cutoffs() -> None:
    clock = JumpClock(NOW)
    store, s, _ = await _world(clock, retention_days=2, hold=(30, NOW + DAY), days=3)
    planner = RetentionPlanner(store, InMemoryRetentionRepository(store), clock, grace_hours=0)
    plan = await planner.plan()
    sp = plan.of(s.id)
    assert sp is not None
    # the held setting in every term: 30 days back from now and from the newest data (NOW - 1 h)
    assert sp.remove == NOW - HOUR - 30 * DAY
    assert sp.target is not None
    assert sp.target <= NOW - 2 * DAY
    assert sp.counting


# --- the API -----------------------------------------------------------------------------------


def test_patch_starts_and_cancels_a_cooling_off_on_both_routes(tmp_path: Path) -> None:
    store = InMemoryStore()
    client, backend = make_api(tmp_path, store)
    with client:
        api = Api(client, store, tmp_path, backend)
        api.login()
        sid = client.post(
            "/api/v1/streams", json={"name": "yard", "kind": "rtsp", "uri": "rtsp://cam.example/1"}
        ).json()["id"]
        body = client.patch(f"/api/v1/streams/{sid}", json={"retention_days": 7}).json()
        assert body["retention_days"] == 7
        assert body["retention_held_days"] is None
        assert body["retention_hold_until"] is not None  # set where it was empty: a cooling-off
        # PATCH {} changes nothing; the same value again does not start it again
        same = client.patch(f"/api/v1/streams/{sid}", json={}).json()
        assert (same["retention_days"], same["retention_hold_until"]) == (7, body["retention_hold_until"])
        again = client.patch(f"/api/v1/streams/{sid}", json={"retention_days": 7}).json()
        assert again["retention_hold_until"] == body["retention_hold_until"]
        # cleared: the cooling-off ends, the stream keeps everything
        cleared = client.patch(f"/api/v1/streams/{sid}", json={"retention_days": None}).json()
        assert (cleared["retention_days"], cleared["retention_hold_until"]) == (None, None)
        # the monitor route: the same rules
        mon = client.patch(f"/api/v1/streams/{sid}/monitor", json={"retention_days": 30}).json()
        assert mon["retention_days"] == 30
        assert mon["retention_hold_until"] is not None
        untouched = client.patch(f"/api/v1/streams/{sid}/monitor", json={"enabled": False}).json()
        assert untouched["retention_days"] == 30
        assert untouched["retention_hold_until"] == mon["retention_hold_until"]
        raised = client.patch(f"/api/v1/streams/{sid}/monitor", json={"retention_days": None}).json()
        assert (raised["retention_days"], raised["retention_hold_until"]) == (None, None)
        # an empty body keeps the setting on both routes
        assert client.patch(f"/api/v1/streams/{sid}/monitor", json={}).json()["retention_days"] is None
        client.patch(f"/api/v1/streams/{sid}", json={"retention_days": 3})
        assert client.patch(f"/api/v1/streams/{sid}/monitor", json={}).json()["retention_days"] == 3
        assert client.get(f"/api/v1/streams/{sid}").json()["retention_days"] == 3
        # out of range is refused by both
        assert client.patch(f"/api/v1/streams/{sid}", json={"retention_days": 0}).status_code == 422
        assert (
            client.patch(f"/api/v1/streams/{sid}/monitor", json={"retention_days": 36501}).status_code == 422
        )
        # the disk-use figures take each pass's removals (app wiring)
        state = client.app.state  # type: ignore[attr-defined]
        usage = getattr(state, "storage_usage", None)
        maintenance = getattr(state, "memory_maintenance", None)
        if usage is not None and maintenance is not None:
            assert usage.settle in maintenance.after_pass
            assert usage._ledger is maintenance.ledger
        status = client.get("/api/v1/system/status").json()["storage"]
        if status is not None and status["retention"] is not None:
            assert status["retention"]["cooling_off_hours"] == 24.0  # OPENSPAN03_RETENTION_HOLD_HOURS


class TickingClock(JumpClock):
    """Every reading is a millisecond later, as on a real clock."""

    def now(self) -> datetime:
        self.advance(0.001)
        return self.at


async def test_a_clock_that_moves_between_readings_still_removes() -> None:
    """The cutoffs and the `now` each statement checks them against are one reading: with a later
    `now` per statement, a cutoff of exactly "now minus N days" was refused and nothing was ever
    removed for a stream whose newest data is recent (found on real data)."""
    clock = TickingClock(NOW)
    store, _, _ = await _world(clock, retention_days=7)
    async with (
        store.unit_of_work() as u
    ):  # the run's newest data is now: the newest-day cap is later than the cutoff
        r = next(iter(store.tables["runs"].values()))
        a = next(iter(store.tables["asks"].values()))
        await u.decisions.add_many([decision(r.id, a.id, 40 * 86_400_000, wall_time=NOW)])
        await u.commit()
    before = {t: len(store.tables[t]) for t in ("decisions", "events", "localizations")}
    job = _job(store, clock)
    for _ in range(3):
        await job.run_once()
    for table, n in before.items():
        assert len(store.tables[table]) < n, table
    oldest = _oldest(store, "decisions")
    assert oldest is not None
    assert oldest >= NOW - 7 * DAY - HOUR


async def test_a_jump_while_the_app_was_off_keeps_n_days_back_from_the_newest_data() -> None:
    """S-B: a new process cannot tell a jump from the time it was off: the cap does it."""
    clock = JumpClock(NOW)
    store, _, _ = await _world(clock, retention_days=7, days=20)
    clock.jump(60 * 86400)  # the app comes back two months later on the wall clock
    await _job(store, clock).run_once()
    oldest = _oldest(store, "decisions")
    assert oldest == NOW - HOUR - 7 * DAY  # 7 days back from the newest decision (NOW - 1 h)


# --- unacknowledged alerts: kept 30 more days, every term from the cutoff in use ---------------


@pytest.mark.parametrize(
    ("days", "hold", "extra", "planner_cfg", "back"),
    [
        (7, None, 30, {}, 30),  # the stream's cutoff in use, 30 days further back
        (7, (30, NOW + DAY), 30, {}, 30),  # a waiting period: from the held 30 days
        (7, None, 0, {}, 0),  # no extra time
        (7, (None, NOW + DAY), 30, {}, None),  # empty -> 7 waiting: nothing goes
        (None, None, 30, {}, None),  # keeps everything
        (7, None, 30, {"dry_run": True}, None),  # the dry-run setting
    ],
    ids=["plain", "held-30", "extra-0", "empty-to-7", "keeps-everything", "dry-run"],
)
async def test_the_alert_cutoff_is_the_cutoff_in_use_moved_back(
    days: int | None,
    hold: tuple[int | None, datetime] | None,
    extra: int,
    planner_cfg: dict[str, Any],
    back: int | None,
) -> None:
    clock = JumpClock(NOW)
    store, s, _ = await _world(clock, retention_days=days, hold=hold, days=3)
    repo = InMemoryRetentionRepository(store)
    plan = await RetentionPlanner(
        store, repo, clock, grace_hours=0.0, unacked_extra_days=extra, **planner_cfg
    ).plan()
    sp = plan.of(s.id)
    assert sp is not None
    if back is None:
        assert sp.alerts is None
    else:
        assert sp.trim is not None
        assert sp.alerts == sp.trim - back * DAY
    assert sp.alerts_would is None
    assert plan.unacked_extra_days == extra


async def test_a_clock_pause_and_the_upgrade_grace_stop_the_alert_cutoff_too() -> None:
    clock = JumpClock(NOW)
    store, s, _ = await _world(clock, retention_days=7, days=3)
    repo = InMemoryRetentionRepository(store)
    planner = RetentionPlanner(store, repo, clock, grace_hours=24.0)
    plan = await planner.plan()  # the first run of this version: the upgrade grace
    sp = plan.of(s.id)
    assert sp is not None
    assert (sp.trim, sp.alerts, sp.alerts_would) == (None, None, None)
    clock.advance(25 * 3600)
    plan = await planner.plan()
    sp = plan.of(s.id)
    assert sp is not None
    assert sp.trim is not None
    assert sp.alerts == sp.trim - 30 * DAY  # both graces were the same day: both are over
    assert plan.unacked_grace_until is None
    clock.jump(3 * 86400)  # the clock jumps forward: removal pauses, the alert cutoff with it
    plan = await planner.plan()
    sp = plan.of(s.id)
    assert sp is not None
    assert plan.clock_hold_until is not None
    assert (sp.trim, sp.alerts) == (None, None)
