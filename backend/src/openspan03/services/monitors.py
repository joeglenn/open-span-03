"""Monitors (task 5.4): camera streams that run by themselves.

A monitor is a camera stream (`rtsp`, `http`) with its monitor switched on. Its settings
live on the stream: `schedule` (stored JSON: `enabled`, `mode`, `timezone`, `windows`),
`cadence_preset` and `retention_days`.

`MonitorService.reconcile()` makes the engine match the monitors, once per `tick_s` and
right after a monitor changes:

- enabled and inside its schedule, not running -> resume the latest unfinished live run
  (after an app restart or crash: the run goes on with its history) or start a new live
  run; after a run that ended by itself (failed, source gone) it waits a jittered
  exponential backoff (5 s doubling to 5 minutes) first;
- enabled and outside its schedule, running -> stopped (reason OUTSIDE_SCHEDULE); it
  starts again at the next window;
- stopped by the user (POST /streams/{id}/stop) -> left alone until the next window
  starts, the monitor is switched off and on, or the app restarts;
- switched off -> the monitor no longer starts or stops anything (PATCH stops a running
  stream when it switches the monitor off).

Schedules: `always`, or daily time windows in a time zone (`days` of the week, `start`
and `end` as HH:MM local time; an `end` at or before `start` ends the next day, the day
names the day it starts). Daylight-saving changes follow the zone.

Health per monitor (`health()`): the stream's state and reason, the newest analysis
frame's age, source restarts (`reconnects`, the runtime's count) and outages seen on the
stream's status (`source_outages`), the measured rate and what the asks want.

Concurrency: reconcile takes the same per-stream lock as the routers' start/stop/ask
changes, so a monitor and a user never start one stream twice. All of it is async I/O
on the event loop; nothing blocks.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Any, Final, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from openspan03.clock import Clock, backoff_s
from openspan03.domain.models import Ask, Run, RunMode, Stream, StreamKind
from openspan03.errors import Conflict, NotFound, OpenSpan03Error, ValidationFailed
from openspan03.ports.eventbus import EventBus, Subscription
from openspan03.ports.repositories import Store
from openspan03.services.health_cause import NO_CAUSE, Cause, HealthNote, trim_raw
from openspan03.services.preview import PreviewTap
from openspan03.services.stream_manager import StreamManager
from openspan03.services.stream_runtime import (
    STATUS_TOPIC,
    Lifecycle,
    SourceFactory,
    StreamRuntime,
    StreamStatus,
)

_log = logging.getLogger(__name__)

MONITOR_KINDS: Final = frozenset({StreamKind.RTSP, StreamKind.HTTP})
OUTSIDE_SCHEDULE: Final = "outside the monitor's schedule"
MONITOR_OFF: Final = "monitor switched off"
USER_STOP: Final = "stopped by user"  # StreamManager.stop's default reason (the stop route)
_QUIET_STOPS: Final = frozenset({OUTSIDE_SCHEDULE, MONITOR_OFF, USER_STOP, "app shutting down"})
Day = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DAYS: Final[tuple[Day, ...]] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
HHMM = Annotated[str, Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]


# --- schedule (pure) -----------------------------------------------------------------------


class TimeWindow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    days: Annotated[list[Day], Field(min_length=1, max_length=7)] = Field(
        default_factory=lambda: list(DAYS), description="Days the window opens on (mon..sun)."
    )
    start: HHMM = Field(description="Local time HH:MM the window opens.")
    end: HHMM = Field(description="Local time HH:MM it closes; at or before `start`: the next day.")


class MonitorSchedule(BaseModel):
    """When a monitor watches: `always`, or the daily `windows` in `timezone` (IANA name)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: Literal["always", "windows"] = "always"
    timezone: Annotated[str, Field(min_length=1, max_length=64)] = "UTC"
    windows: Annotated[list[TimeWindow], Field(max_length=32)] = []

    @field_validator("timezone")
    @classmethod
    def _zone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError, ValueError:
            raise ValueError(f"unknown time zone {value!r}") from None
        return value

    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


def _hm(text: str) -> time:
    hours, minutes = text.split(":")
    return time(int(hours), int(minutes))


def _opens(day: date, start: time, zone: ZoneInfo) -> datetime:
    """`start` on `day` in UTC; one in the hour the clocks skip is the first local time after it."""
    local = datetime.combine(day, start, zone)
    while (utc := local.astimezone(UTC)).astimezone(zone).replace(tzinfo=None) != local.replace(tzinfo=None):
        local += timedelta(minutes=1)
    return utc


def _intervals(schedule: MonitorSchedule, around: datetime) -> list[tuple[datetime, datetime]]:
    """The windows' open intervals (aware, UTC) for the local days around `around`, sorted."""
    zone = schedule.zone()
    today = around.astimezone(zone).date()
    out: list[tuple[datetime, datetime]] = []
    for offset in range(-1, 9):
        day: date = today + timedelta(days=offset)
        name = DAYS[day.weekday()]
        for w in schedule.windows:
            if name not in w.days:
                continue
            start, end = _hm(w.start), _hm(w.end)
            closes = datetime.combine(day + timedelta(days=1 if end <= start else 0), end, zone)
            out.append((_opens(day, start, zone), closes.astimezone(UTC)))
    return sorted(out)


def in_schedule(schedule: MonitorSchedule, now: datetime) -> bool:
    if schedule.mode == "always":
        return True
    return any(opens <= now < closes for opens, closes in _intervals(schedule, now))


def next_change(schedule: MonitorSchedule, now: datetime) -> datetime | None:
    """The next instant after `now` at which in_schedule flips (None: never, `always`)."""
    if schedule.mode == "always" or not schedule.windows:
        return None
    inside = in_schedule(schedule, now)
    edges = sorted({t for pair in _intervals(schedule, now) for t in pair if t > now})
    for edge in edges:
        if in_schedule(schedule, edge) != inside:
            return edge
    return None  # pragma: no cover  # windows on some day always produce a change within 8 days


class MonitorConfig(BaseModel):
    """What `Stream.schedule` holds for a monitor."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    enabled: bool = False
    schedule: MonitorSchedule = MonitorSchedule()

    @classmethod
    def of(cls, stream: Stream) -> MonitorConfig:
        raw = stream.schedule or {}
        try:
            schedule = MonitorSchedule.model_validate({k: v for k, v in raw.items() if k != "enabled"})
        except ValidationError:
            _log.warning("stream %s: stored monitor schedule is invalid; using always", stream.id)
            schedule = MonitorSchedule()
        return cls(enabled=bool(raw.get("enabled", False)), schedule=schedule)

    def stored(self) -> dict[str, Any]:
        return {"enabled": self.enabled, **self.schedule.model_dump(mode="json")}


# --- service -------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MonitorHealth:
    state: str  # off, scheduled, waiting, or the stream's lifecycle state
    reason: str | None  # a short stable code (auth_failed, unreachable, outside_schedule, ...)
    detail: str | None
    raw: str | None
    notes: tuple[HealthNote, ...]
    in_schedule: bool
    next_change: datetime | None
    run_id: str | None
    last_frame_age_s: float | None
    reconnects: int
    source_outages: int
    restarts: int  # runs the monitor started or resumed since the app started
    effective_hz: float
    demand_hz: float
    retry_in_s: float | None


@dataclass(slots=True)
class _State:
    restarts: int = 0
    failures: int = 0
    retry_at: float = 0.0  # monotonic
    held_by_user: bool = False
    last_inside: bool | None = None
    # The last ended runtime already accounted for (not its run id: a resumed run keeps that).
    seen_done: StreamRuntime | None = None
    last_error: str | None = None
    outage_run: str | None = None
    outages: int = 0
    in_outage: bool = False


@dataclass(slots=True)
class MonitorService:
    store: Store
    streams: StreamManager
    bus: EventBus
    clock: Clock
    locks: dict[str, asyncio.Lock]
    tap: PreviewTap | None = None
    tick_s: float = 5.0
    backoff_base_s: float = 5.0
    backoff_max_s: float = 300.0
    # Tests: the source of a monitored stream (None: the app's source factories).
    source_factory: Callable[[Stream], SourceFactory | None] | None = None
    sleep: Callable[[float], Any] = asyncio.sleep
    rng: random.Random = field(default_factory=random.Random)
    _states: dict[str, _State] = field(default_factory=dict)
    _tasks: list[asyncio.Task[None]] = field(default_factory=list)
    _subs: list[Subscription] = field(default_factory=list)
    _orphans_closed: bool = False

    # --- lifecycle -----------------------------------------------------------------------------

    async def close_orphaned_runs(self) -> int:
        """At app start: end every open run that will not be resumed. A graceful shutdown (a deploy)
        and a crash both leave a live run open so that a stream whose monitor is on resumes it. A
        run of a stream that is not set to keep watching (started by hand), a batch run, and a live
        run that is not the monitor's latest are never resumed: without this they stay open for
        ever (status `interrupted`, a stop that answers 409). Returns how many were ended."""
        closed = 0
        async with self.store.unit_of_work() as uow:
            streams = await uow.streams.list_all()
            for stream in streams:
                runtime = self.streams.runtime(stream.id)
                if runtime is not None and not runtime.done:
                    continue  # running now (the database came back after the app started): not an orphan
                watching = stream.kind in MONITOR_KINDS and MonitorConfig.of(stream).enabled
                runs = await uow.runs.list_for_stream(stream.id)  # newest first
                head = runs[0] if runs else None  # the one the monitor resumes, when it is on
                resumed = (
                    head.id
                    if watching and head and head.ended_at is None and head.mode is RunMode.LIVE
                    else None
                )
                for run in runs:
                    if run.ended_at is not None or run.id == resumed:
                        continue
                    ended_at = max(self.clock.now(), run.started_at)
                    stats = {**run.stats, "ended_by_restart": 1}
                    await uow.runs.update(run.model_copy(update={"ended_at": ended_at, "stats": stats}))
                    closed += 1
            await uow.commit()
        if closed:
            _log.info("monitor: ended %d run(s) left open that will not be resumed", closed)
        return closed

    async def _close_orphans_once(self) -> None:
        """`close_orphaned_runs` until it has worked once: the app starts without its database too
        (it is retried on every pass of the loop), and a failure here never stops the start."""
        if self._orphans_closed:
            return
        try:
            await self.close_orphaned_runs()
            self._orphans_closed = True
        except (OpenSpan03Error, OSError) as exc:
            _log.warning("monitor: could not end runs left open yet (%s); will try again", exc)

    async def start(self) -> None:
        """Bring enabled monitors back now (app start, also after a crash), then every tick."""
        if self._tasks:
            return
        await self._close_orphans_once()
        status = self.bus.subscribe(STATUS_TOPIC, maxsize=4096)
        self._subs = [status]
        self._tasks = [
            asyncio.create_task(self._watch(status), name="openspan03-monitors-status"),
            asyncio.create_task(self._loop(), name="openspan03-monitors"),
        ]

    async def stop(self) -> None:
        for sub in self._subs:
            sub.close()
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._tasks, self._subs = [], []

    async def _loop(self) -> None:
        while True:
            try:
                await self._close_orphans_once()
                await self.reconcile()
            except Exception:
                _log.exception("monitor pass failed")
            await self.sleep(self.tick_s)

    async def _watch(self, sub: Subscription) -> None:
        async for message in sub:
            if isinstance(message, StreamStatus):
                self.observe(message)

    def observe(self, status: StreamStatus) -> None:
        """Count source outages: each time a run's state turns degraded by its source."""
        st = self._state(status.stream_id)
        if st.outage_run != status.run_id:
            st.outage_run, st.outages, st.in_outage = status.run_id, 0, False
        source_down = status.state is Lifecycle.DEGRADED and "source " in (status.reason or "")
        if source_down and not st.in_outage:
            st.outages += 1
        st.in_outage = source_down

    def _state(self, stream_id: str) -> _State:
        return self._states.setdefault(stream_id, _State())

    def forget(self, stream_id: str) -> None:
        self._states.pop(stream_id, None)

    def changed(self, stream_id: str) -> None:
        """The monitor's settings changed: a user hold ends, a pending backoff is dropped."""
        st = self._state(stream_id)
        st.held_by_user, st.retry_at, st.failures = False, 0.0, 0
        runtime = self.streams.runtime(stream_id)
        if runtime is not None and runtime.done:
            st.seen_done = runtime  # how it ended was before the change: it holds nothing back

    # --- reconcile -----------------------------------------------------------------------------

    async def reconcile(self, stream_ids: Iterable[str] | None = None) -> None:
        async with self.store.unit_of_work() as uow:
            streams = await uow.streams.list_all()
        wanted = None if stream_ids is None else set(stream_ids)
        for stream in streams:
            if stream.kind not in MONITOR_KINDS or (wanted is not None and stream.id not in wanted):
                continue
            lock = self.locks.get(stream.id)
            if wanted is None and lock is not None and lock.locked():
                continue  # its question is being deleted, say: the next pass sees to it
            try:
                await self._reconcile(stream)
            except Exception as exc:  # one stream's trouble never stops the others
                _log.exception("monitor of stream %s failed", stream.id)
                self._state(stream.id).last_error = f"{type(exc).__name__}: {exc}"[:300]

    async def _reconcile(self, stream: Stream) -> None:
        config = MonitorConfig.of(stream)
        if not config.enabled:
            return
        st = self._state(stream.id)
        inside = in_schedule(config.schedule, self.clock.now())
        if inside and st.last_inside is False:
            st.held_by_user = False  # a new window starts
        st.last_inside = inside
        runtime = self.streams.runtime(stream.id)
        running = runtime is not None and not runtime.done
        if not inside:
            if running:
                await self._stop(stream.id, OUTSIDE_SCHEDULE)
            return
        if running:
            st.seen_done = None  # do not keep the old runtime in memory
            if runtime is not None and runtime.state is Lifecycle.RUNNING:
                st.failures = 0
            return
        if runtime is not None and runtime.done and st.seen_done is not runtime:
            st.seen_done = runtime
            if runtime.reason == USER_STOP:
                st.held_by_user = True
            elif runtime.reason not in _QUIET_STOPS:  # failed or ended by itself: back off
                st.failures += 1
                delay = backoff_s(self.backoff_base_s, self.backoff_max_s, st.failures - 1)
                st.retry_at = self.clock.monotonic() + delay * (0.5 + self.rng.random() / 2)
                st.last_error = f"{runtime.state.value}: {runtime.reason}"
        if st.held_by_user or self.clock.monotonic() < st.retry_at:
            return
        await self._launch(stream, st)

    async def _stop(self, stream_id: str, reason: str) -> None:
        async with self.locks.setdefault(stream_id, asyncio.Lock()):
            runtime = self.streams.runtime(stream_id)
            if runtime is not None and not runtime.done:
                _log.info("monitor: stopping stream %s (%s)", stream_id, reason)
                with contextlib.suppress(NotFound):
                    await self.streams.stop(stream_id, reason=reason)
            self._state(stream_id).seen_done = runtime

    async def stop_stream(self, stream_id: str) -> None:
        """The monitor was switched off: stop what it runs."""
        await self._stop(stream_id, MONITOR_OFF)

    async def _launch(self, stream: Stream, st: _State) -> None:
        async with self.locks.setdefault(stream.id, asyncio.Lock()):
            runtime = self.streams.runtime(stream.id)
            if runtime is not None and not runtime.done:
                return
            async with self.store.unit_of_work() as uow:
                fresh = await uow.streams.get(stream.id)
                asks: list[Ask] = await uow.asks.list_for_stream(stream.id)
                runs: list[Run] = await uow.runs.list_for_stream(stream.id)
            if fresh is None:  # deleted meanwhile: leave nothing of it behind
                self.forget(stream.id)
                self.locks.pop(stream.id, None)
                return
            if not MonitorConfig.of(fresh).enabled:
                return
            if not any(a.enabled and a.spec is not None for a in asks):
                st.last_error = "no enabled asks"
                return
            factory = self.source_factory(fresh) if self.source_factory is not None else None
            latest = runs[0] if runs else None
            try:
                if latest is not None and latest.ended_at is None and latest.mode is RunMode.LIVE:
                    _log.info("monitor: resuming run %s of stream %s", latest.id, stream.id)
                    await self.streams.resume(fresh, asks, latest.id, source_factory=factory)
                else:
                    _log.info("monitor: starting stream %s", stream.id)
                    await self.streams.start(fresh, asks, mode=RunMode.LIVE, source_factory=factory)
            except (OpenSpan03Error, Conflict, ValidationFailed) as exc:
                st.failures += 1
                delay = backoff_s(self.backoff_base_s, self.backoff_max_s, st.failures - 1)
                st.retry_at = self.clock.monotonic() + delay
                st.last_error = str(exc)[:300]
                _log.warning("monitor: stream %s did not start: %s", stream.id, exc)
                return
            st.restarts += 1
            st.last_error = None

    # --- health --------------------------------------------------------------------------------

    def health(self, stream: Stream, latest: Run | None, asks: list[Ask]) -> MonitorHealth:  # noqa: PLR0911
        config = MonitorConfig.of(stream)
        now = self.clock.now()
        inside = in_schedule(config.schedule, now)
        change = next_change(config.schedule, now)
        st = self._states.get(stream.id) or _State()
        runtime = self.streams.runtime(stream.id)
        status = runtime.status() if runtime is not None else None
        run_id = status.run_id if status is not None else (latest.id if latest is not None else None)
        age = self.tap.last_frame_age_s(run_id) if self.tap is not None and run_id else None
        stats = status.stats if status is not None else (latest.stats if latest is not None else {})
        retry = st.retry_at - self.clock.monotonic()
        live = runtime is not None and not runtime.done

        def make(state: str, cause: Cause) -> MonitorHealth:
            return MonitorHealth(
                state=state,
                reason=cause.code,
                detail=cause.detail,
                raw=cause.raw,
                notes=cause.notes,
                in_schedule=inside,
                next_change=change,
                run_id=run_id,
                last_frame_age_s=round(age, 3) if age is not None else None,
                reconnects=int(stats.get("reconnects", 0) or 0),
                source_outages=st.outages if st.outage_run == run_id else 0,
                restarts=st.restarts,
                effective_hz=status.effective_hz if live and status is not None else 0.0,
                demand_hz=status.demand_hz if status is not None else 0.0,
                retry_in_s=round(retry, 1) if retry > 0 and config.enabled else None,
            )

        if live and status is not None:
            return make(status.state.value, status.cause)
        if not config.enabled:
            return make("off", NO_CAUSE)
        if not inside:
            when = f" Next window at {change.isoformat()}." if change is not None else ""
            return make("scheduled", Cause("outside_schedule", f"Outside the schedule.{when}"))
        if st.held_by_user:
            return make(
                "stopped",
                Cause(
                    "stopped_by_user",
                    "Stopped by the user; starts again with the next window or when switched on again.",
                ),
            )
        if not any(a.enabled and a.spec is not None for a in asks):
            return make("waiting", Cause("no_asks", "No enabled asks."))
        if retry > 0:
            last = st.last_error or (status.reason if status is not None else None)
            detail = f"Restarting in {retry:.0f} s after the last run ended."
            return make("waiting", Cause("restarting", detail, trim_raw(last)))
        return make("waiting", Cause("starting", "Starting."))
