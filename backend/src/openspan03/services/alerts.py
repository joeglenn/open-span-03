"""Alerts and webhook delivery (task 5.5).

AlertService
    Listens to the event bus (`EVENTS_TOPIC`: state changes of every stream) and applies
    each ask's alert rule (`AskSpec.alert`: `on`, `min_duration_s`, `cooldown_s`):

    - An incident starts when the ask's state becomes `on`. It stays the same incident
      while the state flaps: it ends only once the state has been away from `on` for
      `cooldown_s` (checked when `on` comes back). So a flapping state gives ONE alert.
    - The alert fires once per incident, when the incident has lasted `min_duration_s`
      and the state is `on`: a timer for live streams, or the media time of the next
      state change (files analysed faster than real time).
    - Incidents live in memory. When a run goes on in a new process (or its first change
      arrives), each ask's incident is read back from the stored state changes: how long the
      state has been on, and whether it has alerted.
    - An alert is an `events` row (kind `alert`, id derived from run, ask and incident
      start, so a replayed run does not alert twice). In the same transaction one
      outbox item per matching webhook is written (transactional outbox). Then it is
      published on `ALERTS_TOPIC` and the run's events topic, and the dispatcher is woken.

    All of it runs in the service's own task: a stream only publishes to the bus, which
    never blocks.

WebhookDispatcher
    Delivers outbox items at least once: claims due items (moves `next_attempt_at` one
    lease ahead, so a crash mid-delivery means a retry after the lease, never a loss),
    signs and sends them (adapters.notify.webhooks), and records the result: delivered;
    retry with jittered exponential backoff (or the receiver's Retry-After); or `failed`
    (the dead letter) after `max_attempts` or a permanent error (4xx, URL blocked,
    webhook deleted or disabled). One circuit breaker per webhook: after
    `breaker_failures` failures in a row its items wait `breaker_reset_s` without using
    attempts. The outbox is in the database, so pending items survive a restart.
    `send_test(webhook)` sends one signed test request at once (the test button).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import random
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, Final, Literal

from openspan03.adapters.inference.breaker import CircuitBreaker
from openspan03.adapters.notify.webhooks import signed_headers
from openspan03.adapters.sources.url_policy import display_url
from openspan03.clock import Clock
from openspan03.domain.asks import Alert
from openspan03.domain.models import (
    Ask,
    Event,
    EventKind,
    OutboxItem,
    OutboxStatus,
    Webhook,
    new_id,
)
from openspan03.errors import NotFound
from openspan03.metrics import BreakerState, Metrics
from openspan03.ports.eventbus import EventBus, Subscription
from openspan03.ports.notify import DeliveryResult, WebhookSender
from openspan03.ports.repositories import Store, UnitOfWork
from openspan03.services.stream_runtime import (
    ASKS_CHANGED,
    EVENTS_TOPIC,
    STATUS_TOPIC,
    TERMINAL,
    RunEvent,
    StreamStatus,
    events_topic,
    stable_id,
)

_log = logging.getLogger(__name__)

ALERTS_TOPIC: Final = "alerts"  # RunEvent with an `alert` event, every stream
ALERT_EVENT: Final = "alert"
TEST_EVENT: Final = "test"


# --- incident rules (pure) ------------------------------------------------------------------

Action = Literal["none", "fire", "wait", "cancel"]


@dataclass(slots=True)
class IncidentTracker:
    """The alert rule of one ask in one run, fed with the ask's state changes in media time."""

    rule: Alert
    in_on: bool = False
    incident_start_ms: int | None = None
    last_off_ms: int | None = None
    fired: bool = False
    frame_id: str | None = None
    confirmed: bool | None = None
    due_at: float = 0.0  # clock.monotonic() when the timer that is set runs out

    @property
    def min_ms(self) -> int:
        return round(self.rule.min_duration_s * 1000)

    @property
    def cooldown_ms(self) -> int:
        return round(self.rule.cooldown_s * 1000)

    def observe(  # noqa: PLR0911  # one return per rule outcome reads best
        self, state: str | None, t_ms: int, *, frame_id: str | None = None, confirmed: bool | None = None
    ) -> tuple[Action, int]:
        """The state became `state` at `t_ms`. Returns (action, wait in media ms)."""
        if state == self.rule.on:
            if self.in_on:
                return "none", 0
            new = self.incident_start_ms is None or (
                self.last_off_ms is not None and t_ms - self.last_off_ms >= self.cooldown_ms
            )
            if new:
                self.incident_start_ms, self.fired = t_ms, False
                self.frame_id, self.confirmed = frame_id, confirmed
            self.in_on, self.last_off_ms = True, None
            if self.fired:
                return "none", 0
            start = t_ms if self.incident_start_ms is None else self.incident_start_ms
            remaining = self.min_ms - (t_ms - start)
            if remaining <= 0:
                self.fired = True
                return "fire", 0
            return "wait", remaining
        if not self.in_on:
            return "none", 0
        self.in_on, self.last_off_ms = False, t_ms
        held = t_ms - (self.incident_start_ms if self.incident_start_ms is not None else t_ms)
        if not self.fired and held >= self.min_ms:
            self.fired = True
            return "fire", 0  # the media time proves it lasted (batch runs)
        return "cancel", 0

    def due(self) -> bool:
        """The min-duration timer ran out: True (and marked fired) if still on and not fired."""
        if self.in_on and not self.fired:
            self.fired = True
            return True
        return False


# --- alert service ------------------------------------------------------------------------------


# A bool ask's state is the aggregator's `on`/`off`; its alert rule names an option key.
_BOOL_STATE_KEY: Final = {"on": "yes", "off": "no"}


STOP_TIMEOUT_S: Final = 2.0  # a stop works off what the bus delivered for at most this long
HELD_EVENTS_CAP: Final = 2000  # state changes waiting for the database, all streams together
HELD_ALERTS_CAP: Final = 200  # decided alerts waiting for the database, all streams together


RUN_ROW_WAIT_S: Final = 60.0  # an alert waits this long, the database answering, for its run's row
REPLAY_PAGE: Final = 500  # stored state changes read at once when an incident is read back
REPLAY_CAP: Final = 5000  # and at most this many


@dataclass(frozen=True, slots=True)
class _Restore:
    """Read back the incidents of a run that goes on, for the asks not followed yet. `head_ms`: the
    media time it had reached (None: what its stored stats say)."""

    stream_id: str
    run_id: str
    head_ms: int | None = None


type _Message = RunEvent | StreamStatus | _Restore  # a StreamStatus: the run ended


class _Inbox(asyncio.Queue[_Message]):
    _queue: deque[_Message]  # asyncio's own: read to see what still waits


@dataclass(frozen=True, slots=True)
class _HeldEvent[M: _Message]:
    message: M
    since: float  # clock.monotonic() when it arrived


@dataclass(frozen=True, slots=True)
class _HeldAlert:
    stream_id: str
    alert: Event
    payload: dict[str, Any]
    delayed: bool = True  # held because the database could not take it (not: waiting for the run row)
    since: float = 0.0  # clock.monotonic() when it was held


@dataclass(frozen=True, slots=True)
class _AskInfo:
    rule: Alert | None
    question: str | None
    stream_name: str | None
    bool_ask: bool = False

    @classmethod
    def of(cls, ask: Ask | None, stream_name: str | None) -> _AskInfo | None:
        if ask is None or ask.spec is None:
            return None
        rule = ask.spec.alert if ask.enabled else None
        return cls(rule, ask.question, stream_name, bool_ask=ask.spec.kind == "bool")

    def key_of(self, state: str | None) -> str | None:
        """The option key of a run's state (runs publish on/off for bool asks)."""
        return _BOOL_STATE_KEY.get(state, state) if self.bool_ask and state is not None else state


class AlertService:
    def __init__(
        self,
        *,
        bus: EventBus,
        store: Store | None,
        clock: Clock,
        dispatcher: WebhookDispatcher | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        queue_size: int = 4096,
        write_retries: int = 1,
        held_events_cap: int = HELD_EVENTS_CAP,
        held_alerts_cap: int = HELD_ALERTS_CAP,
        retry_s: float = 0.5,
        retry_max_s: float = 5.0,
        metrics: Metrics | None = None,
    ) -> None:
        self._metrics = metrics
        self._bus = bus
        self._store = store
        self._clock = clock
        self._dispatcher = dispatcher
        self._sleep = sleep
        self._queue_size = queue_size
        self._write_retries = write_retries
        self._trackers: dict[tuple[str, str], IncidentTracker] = {}
        self._info: dict[tuple[str, str], _AskInfo | None] = {}
        self._timers: dict[tuple[str, str], asyncio.Task[None]] = {}
        self._last: dict[tuple[str, str], Event] = {}  # each ask's newest change: maybe not stored yet
        self._edits = 0  # calls of follow_asks
        self._asks: dict[str, set[str]] = {}  # run id -> its asks, as follow_asks last named them
        self._parked: list[
            _HeldEvent[RunEvent]
        ] = []  # changes of an ask not among them: a delete can still fail
        self._subs: list[Subscription] = []
        self._tasks: list[asyncio.Task[None]] = []
        self._runs: dict[str, str] = {}  # stream id -> its run that is going on
        # What the bus said, in the order it was said (both topics): one task works it off.
        self._inbox = _Inbox()
        self.fired = 0
        self.failed_writes = 0
        # While the database cannot be reached, state changes and decided alerts wait here, in
        # order, in memory (a process that dies loses them). Beyond the cap the newest are dropped
        # and counted in `lost_events` / `lost_alerts` (per stream in `lost_by_stream`).
        self._held_events: deque[_HeldEvent[Any]] = deque()
        self._held_alerts: deque[_HeldAlert] = deque()
        self._held_events_cap = held_events_cap
        self._held_alerts_cap = held_alerts_cap
        self._retry_s = retry_s
        self._retry_max_s = retry_max_s
        self._drain_task: asyncio.Task[None] | None = None
        self._away_at = 0.0  # clock.monotonic() when the database last failed a drain
        self.lost_events = 0
        self.lost_alerts = 0
        self.lost_by_stream: dict[str, int] = {}
        self.delayed = 0  # alerts written after the database came back

    # --- lifecycle ---------------------------------------------------------------------------

    async def start(self) -> None:
        if self._tasks:
            return
        events = self._bus.subscribe(EVENTS_TOPIC, maxsize=self._queue_size)
        status = self._bus.subscribe(STATUS_TOPIC, maxsize=self._queue_size)
        self._subs = [events, status]
        self._tasks = [
            asyncio.create_task(self._listen(events), name="openspan03-alerts-events"),
            asyncio.create_task(self._listen(status), name="openspan03-alerts-runs"),
            asyncio.create_task(self._work(), name="openspan03-alerts"),
        ]

    async def stop(self) -> None:
        for sub in self._subs:
            sub.close()
        with contextlib.suppress(TimeoutError):  # the last changes of the runs that just stopped
            async with asyncio.timeout(STOP_TIMEOUT_S):
                await asyncio.gather(*self._tasks[:2], return_exceptions=True)  # a closed one ends
                await self._inbox.join()
        drain, self._drain_task = self._drain_task, None
        extra = [drain] if drain is not None else []
        for task in [*self._tasks, *self._timers.values(), *extra]:
            task.cancel()
        for task in [*self._tasks, *self._timers.values(), *extra]:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._tasks, self._subs, self._timers = [], [], {}
        if self._held_alerts or self._held_events:
            with contextlib.suppress(Exception):
                await self._drain_once()  # one last try: the database may be back
            if self._held_alerts or self._held_events:
                _log.error(
                    "alerts stopped with %d alert(s) and %d change(s) still waiting for the database: lost",
                    len(self._held_alerts),
                    self._held_changes(),
                )

    # --- while the database is away --------------------------------------------------------------

    def held_for(self, stream_id: str) -> tuple[int, int]:
        """(alerts waiting for the database, alerts or changes lost beyond the cap) of one stream."""
        held = sum(1 for h in self._held_alerts if h.stream_id == stream_id)
        return held + self._held_changes(stream_id), self.lost_by_stream.get(stream_id, 0)

    def _held_changes(self, stream_id: str | None = None) -> int:
        return sum(
            isinstance(h.message, RunEvent) and stream_id in (None, h.message.stream_id)
            for h in self._held_events
        )

    def forget_stream(self, stream_id: str) -> None:
        """The stream was deleted: its count of lost alerts is not shown again."""
        self.lost_by_stream.pop(stream_id, None)
        self._runs.pop(stream_id, None)

    def _lose(
        self, stream_id: str, *, alert: bool, why: str = "the database is away and the hold is full"
    ) -> None:
        if alert:
            self.lost_alerts += 1
        else:
            self.lost_events += 1
        self.lost_by_stream[stream_id] = self.lost_by_stream.get(stream_id, 0) + 1
        if self._metrics is not None:
            self._metrics.alerts_lost.inc()
        what = "alert" if alert else "state change"
        _log.error("%s: an %s of stream %s is lost", why, what, stream_id)

    def _hold_event(self, message: _Message) -> None:
        if isinstance(message, RunEvent) and self._held_changes() >= self._held_events_cap:
            self._lose(message.stream_id, alert=False)
            return
        self._held_events.append(_HeldEvent(message, self._clock.monotonic()))
        self._ensure_drain()

    def _hold_alert(self, held: _HeldAlert) -> None:
        if len(self._held_alerts) >= self._held_alerts_cap:
            self._lose(held.stream_id, alert=True)
            return
        self._held_alerts.append(replace(held, since=self._clock.monotonic()))
        self._ensure_drain()

    def _export_held(self) -> None:
        if self._metrics is not None:
            self._metrics.alerts_held.set(len(self._held_alerts) + self._held_changes())

    def _ensure_drain(self) -> None:
        self._export_held()
        if self._drain_task is None or self._drain_task.done():
            self._drain_task = asyncio.create_task(self._drain(), name="openspan03-alerts-drain")

    async def _drain(self) -> None:
        wait = self._retry_s
        while self._held_alerts or self._held_events:
            await self._sleep(wait)
            try:
                await self._drain_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if not isinstance(exc, NotFound):
                    self._away_at = self._clock.monotonic()
                self.failed_writes += 1
                wait = min(self._retry_max_s, wait * 2)
                _log.warning("alerts: the database is still away (%s)", exc)
            else:
                wait = self._retry_s

    async def _drain_once(self) -> None:
        """Write what is held, oldest first, stopping at the first failure (order is kept)."""
        while True:
            while self._held_alerts:
                held = self._held_alerts[0]
                try:
                    new = await self._write(held.alert, held.payload)
                except NotFound:
                    if await self._ask_gone(held.alert.ask_id):
                        _log.info("alert %s dropped: its ask was deleted", held.alert.id)
                    elif self._clock.monotonic() - max(held.since, self._away_at) < RUN_ROW_WAIT_S:
                        raise  # the run row is not stored yet: wait for it
                    else:  # it never will be, and every later alert waits behind this one
                        self._lose(held.stream_id, alert=True, why="its run was never stored")
                    new = False
                if new:
                    self._announce(held.stream_id, held.alert, delayed=held.delayed)
                self._held_alerts.popleft()
                self._export_held()
            if not self._held_events:
                return
            held_event = self._held_events[0]
            held_s = self._clock.monotonic() - held_event.since
            await self._do(held_event.message, held_s=held_s)
            self._held_events.popleft()
            self._export_held()

    @property
    def dropped(self) -> int:
        """Bus messages lost because this service fell behind (should stay 0)."""
        return sum(s.dropped for s in self._subs)

    async def _listen(self, sub: Subscription) -> None:
        async for message in sub:
            if isinstance(message, RunEvent) and self._inbox.qsize() >= self._queue_size:
                self._lose(message.stream_id, alert=False, why="the alert service is far behind")
            elif isinstance(message, (RunEvent, StreamStatus)):
                self._inbox.put_nowait(message)

    async def _work(self) -> None:
        while True:
            message = await self._inbox.get()
            try:
                if isinstance(message, StreamStatus):
                    await self._follow_run(message)
                elif isinstance(message, _Restore):
                    if self._runs.get(message.stream_id) == message.run_id:  # not ended meanwhile
                        await self._take(message)
                else:
                    await self.handle(message)
            except Exception:
                _log.exception("alert rules failed for a message of stream %s", message.stream_id)
            finally:
                self._inbox.task_done()

    async def _follow_run(self, status: StreamStatus) -> None:
        """A run that goes on gets its incidents back, one that ended is forgotten. A stop for
        changed asks is neither: the same run resumes at once, and its incidents and timers stay."""
        known = self._runs.get(status.stream_id)
        if status.state in TERMINAL:
            if status.reason != ASKS_CHANGED:
                if known == status.run_id:
                    del self._runs[status.stream_id]
                for key in [k for k in self._timers if k[0] == status.run_id]:
                    self._timers.pop(key).cancel()  # now: the rest may wait for the database
                await self._take(status)
        elif known != status.run_id:
            if known is not None:
                self.forget_run(known)
            self._runs[status.stream_id] = status.run_id
            head_ms = int(status.stats.get("last_t_media_ms", -1))
            await self._take(_Restore(status.stream_id, status.run_id, head_ms))

    def forget_run(self, run_id: str) -> None:
        for key in [k for k in {*self._info, *self._last} if k[0] == run_id]:
            self._forget(key)
            self._last.pop(key, None)
        self._asks.pop(run_id, None)
        self._parked = [h for h in self._parked if h.message.event.run_id != run_id]

    def _gone(self, key: tuple[str, str]) -> bool:
        run_id, ask_id = key
        return ask_id not in self._asks.get(run_id, {ask_id})

    def follow_asks(self, run_id: str, asks: Sequence[Ask]) -> None:
        """The run's asks changed (StreamManager.on_asks). An ask deleted or disabled is forgotten; one
        whose rule still waits for the same answer keeps its incident; any other is read again. An ask
        missing here is not looked up either: its delete may be going on and hold its row."""
        self._edits += 1
        now = {a.id: a for a in asks}
        self._asks[run_id] = set(now)
        parked = [h for h in self._parked if h.message.event.run_id == run_id]
        self._parked = [h for h in self._parked if h.message.event.run_id != run_id]
        for held in parked:
            if held.message.event.ask_id in now:  # it was not deleted after all
                self._held_events.append(held)
                self._ensure_drain()
        for key, info in list(self._info.items()):
            if key[0] != run_id:
                continue
            ask, tracker = now.get(key[1]), self._trackers.get(key)
            new = _AskInfo.of(ask, info.stream_name if info is not None else None)
            if ask is None or new is None or info is None or new.bool_ask != info.bool_ask:
                self._forget(key)
            elif new.rule == info.rule:
                self._info[key] = new
            elif tracker is not None and new.rule is not None and new.rule.on == tracker.rule.on:
                self._info[key] = new
                more_s = new.rule.min_duration_s - tracker.rule.min_duration_s
                tracker.rule = new.rule
                timer = self._timers.pop(key, None)
                if timer is not None:
                    timer.cancel()
                    self._arm(tracker.due_at - self._clock.monotonic() + more_s, ask.stream_id, key, tracker)
            else:
                self._forget(key)
        for stream_id in {a.stream_id for a in asks}:
            if self._runs.get(stream_id) == run_id:
                self._inbox.put_nowait(_Restore(stream_id, run_id))

    def _forget(self, key: tuple[str, str]) -> None:
        self._trackers.pop(key, None)
        self._info.pop(key, None)
        timer = self._timers.pop(key, None)
        if timer is not None:
            timer.cancel()

    async def _ask_gone(self, ask_id: str | None) -> bool:
        if self._store is None or ask_id is None:
            return False
        async with self._store.unit_of_work() as uow:
            return await uow.asks.get(ask_id) is None

    # --- rules -------------------------------------------------------------------------------

    async def _load(
        self, stream_id: str, key: tuple[str, str], now_ms: int, *, held_s: float, until: Event | None = None
    ) -> None:
        """Read the ask's rule and, from the state changes stored before `until`, its incident; one
        that is on and has not alerted gets its timer. `now_ms`: the media time the run is at."""
        info, tracker = None, None
        edits = -1
        while self._store is not None and edits != self._edits:  # edited meanwhile: read it again
            edits, tracker = self._edits, None
            async with self._store.unit_of_work() as uow:
                info = await self._ask_info(uow, stream_id, key[1])
                if info is not None:
                    tracker = await self._read_back(uow, stream_id, key, info, now_ms=now_ms, until=until)
        if self._gone(key):
            return
        self._info[key] = info
        if info is None or tracker is None:
            return
        self._trackers[key] = tracker
        if tracker.in_on and not tracker.fired and tracker.incident_start_ms is not None:
            lasted_ms = max(0, now_ms - tracker.incident_start_ms)
            self._arm((tracker.min_ms - lasted_ms) / 1000 - held_s, stream_id, key, tracker)

    async def _ask_info(self, uow: UnitOfWork, stream_id: str, ask_id: str) -> _AskInfo | None:
        ask = await uow.asks.get(ask_id)
        stream = await uow.streams.get(stream_id)
        return _AskInfo.of(ask, stream.name if stream is not None else None)

    async def _read_back(
        self,
        uow: UnitOfWork,
        stream_id: str,
        key: tuple[str, str],
        info: _AskInfo,
        *,
        now_ms: int,
        until: Event | None,
    ) -> IncidentTracker | None:
        """The tracker as it would be had it seen the run's stored changes, read newest first until
        the state was away for a cooldown (nothing before that matters)."""
        rule = info.rule
        if rule is None:
            return None
        tracker = IncidentTracker(rule)
        run_id, ask_id = key
        last = self._last.get(key)
        bound = until or last  # what comes after it is still on its way here
        trim = (await uow.runs.trims([run_id])).get(run_id)
        known = False  # the current incident's start is in `changes`
        # shortcut: REPLAY_CAP changes without a cooldown between them count as one incident that has
        # alerted if the run has any alert; raise the cap if min_duration_s ever outlasts that many.
        for limit in (REPLAY_PAGE, REPLAY_CAP):
            rows = await uow.events.newest_changes(run_id, ask_id, limit=limit)
            whole = len(rows) < limit
            bound = bound or self._first_waiting(key)  # after the read: it may be stored already
            changes = [
                e
                for e in reversed(rows)
                if bound is None or (e.id != bound.id and e.start_ms <= bound.start_ms)
            ]
            if last is not None and (until is None or last.id != until.id):
                changes = [*(e for e in changes if e.id != last.id), last]
            known = whole and trim is None
            away_ms = trim.trimmed_to_ms if whole and trim is not None else None
            for e in changes:
                if info.key_of(e.to_state) == rule.on:
                    known = known or (away_ms is not None and e.start_ms - away_ms >= tracker.cooldown_ms)
                    away_ms = None
                elif away_ms is None:
                    away_ms = e.start_ms
            if whole or known:
                break
        for e in changes:
            tracker.observe(info.key_of(e.to_state), e.start_ms, frame_id=e.frame_id, confirmed=e.confirmed)
        last_ms = changes[-1].start_ms if changes else -1
        since_ms = tracker.incident_start_ms if tracker.incident_start_ms is not None else last_ms
        alert = await uow.events.newest_alert(run_id, ask_id, start_ms=max(0, since_ms) if known else 0)
        if alert is not None and alert.to_state != rule.on:
            alert = None
        if alert is not None and not tracker.in_on and alert.start_ms > last_ms:
            # An alert is stored at once; its state change was lost with the batch a crash cut off.
            tracker.observe(rule.on, alert.start_ms)
            tracker.observe(None, max(now_ms, alert.start_ms))
        if tracker.incident_start_ms is not None:
            start_ms = tracker.incident_start_ms
            tracker.fired = (alert is not None and (alert.start_ms >= start_ms or not known)) or (
                trim is not None and (start_ms <= trim.trimmed_to_ms or not known)  # its alert may be gone
            )
        return tracker

    def _first_waiting(self, key: tuple[str, str]) -> Event | None:
        """The ask's oldest change that this service got but has not applied yet."""
        for message in (*(h.message for h in self._held_events), *self._inbox._queue):
            if (
                isinstance(message, RunEvent)
                and (message.event.run_id, message.event.ask_id) == key
                and message.event.confirmed is not False
            ):
                return message.event
        return None

    async def _restore(self, item: _Restore, *, held_s: float) -> None:
        if self._store is None:
            return
        async with self._store.unit_of_work() as uow:
            asks = await uow.asks.list_for_stream(item.stream_id)
            run = await uow.runs.get(item.run_id)
        head_ms = item.head_ms
        if head_ms is None:
            head_ms, held_s = int(run.stats.get("last_t_media_ms", -1)) if run is not None else -1, 0.0
        for ask in asks:
            if (item.run_id, ask.id) not in self._info:
                await self._load(item.stream_id, (item.run_id, ask.id), head_ms, held_s=held_s)

    async def handle(self, message: RunEvent) -> Event | None:
        """Apply the alert rule to one state change; returns the alert if one fired now.

        With the database unreachable (the ask's rule cannot be read) or changes already waiting,
        the change is held and applied in order when the database is back; None is returned."""
        event = message.event
        if event.kind is not EventKind.STATE_CHANGE or event.ask_id is None or event.confirmed is False:
            return None
        return await self._take(message)

    async def _take(self, message: _Message) -> Event | None:
        if self._held_events:  # keep the order: nothing overtakes what waits
            self._hold_event(message)
            return None
        try:
            return await self._do(message, held_s=0.0)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _log.warning("alerts: a change of stream %s waits for the database: %s", message.stream_id, exc)
            self.failed_writes += 1
            self._hold_event(message)
            return None

    async def _do(self, message: _Message, *, held_s: float) -> Event | None:
        if isinstance(message, RunEvent):
            return await self._apply(message, held_s=held_s)
        if isinstance(message, _Restore):
            await self._restore(message, held_s=held_s)
        else:
            await self._run_over(message, delayed=held_s > 0)
        return None

    async def _run_over(self, status: StreamStatus, *, delayed: bool) -> None:
        """An incident still on that lasted long enough in media time alerts now: a file is analysed
        faster than its timer runs."""
        end_ms = int(status.stats.get("last_t_media_ms", -1))
        for key, tracker in list(self._trackers.items()):
            info, start_ms = self._info.get(key), tracker.incident_start_ms
            if key[0] != status.run_id or info is None or start_ms is None:
                continue
            if end_ms - start_ms >= tracker.min_ms and tracker.due():
                await self._fire(status.stream_id, key, tracker, info, delayed=delayed)
        self.forget_run(status.run_id)

    async def _apply(self, message: RunEvent, *, held_s: float) -> Event | None:
        event = message.event
        assert event.ask_id is not None  # noqa: S101 - handle checks
        key = (event.run_id, event.ask_id)
        if key not in self._info:
            await self._load(message.stream_id, key, event.start_ms, held_s=held_s, until=event)
        if self._gone(key):
            self._parked.append(_HeldEvent(message, self._clock.monotonic() - held_s))
            return None
        self._last[key] = event
        info = self._info[key]
        if info is None or info.rule is None:
            return None
        tracker = self._trackers.get(key)
        if tracker is None:
            tracker = self._trackers[key] = IncidentTracker(info.rule)
        action, wait_ms = tracker.observe(
            info.key_of(event.to_state), event.start_ms, frame_id=event.frame_id, confirmed=event.confirmed
        )
        if action in ("fire", "cancel", "wait"):
            timer = self._timers.pop(key, None)
            if timer is not None:
                timer.cancel()
        if action == "fire":
            return await self._fire(message.stream_id, key, tracker, info, delayed=held_s > 0)
        if action == "wait":
            # the time spent waiting for the database counts
            self._arm(wait_ms / 1000 - held_s, message.stream_id, key, tracker)
        return None

    def _arm(self, wait_s: float, stream_id: str, key: tuple[str, str], tracker: IncidentTracker) -> None:
        tracker.due_at = self._clock.monotonic() + wait_s
        self._timers[key] = asyncio.create_task(
            self._after(max(0.0, wait_s), stream_id, key, tracker),
            name=f"openspan03-alert-timer-{key[1]}",
        )

    async def _after(
        self, seconds: float, stream_id: str, key: tuple[str, str], tracker: IncidentTracker
    ) -> None:
        await self._sleep(seconds)
        while self._first_waiting(key) is not None:  # the state may have gone off meanwhile
            await self._sleep(self._retry_s)
        if self._timers.get(key) is asyncio.current_task():
            del self._timers[key]
        info = self._info.get(key)  # the question as it reads now
        if info is not None and tracker.due():
            await self._fire(stream_id, key, tracker, info)

    async def _fire(
        self,
        stream_id: str,
        key: tuple[str, str],
        tracker: IncidentTracker,
        info: _AskInfo,
        *,
        delayed: bool = False,
    ) -> Event | None:
        if tracker.incident_start_ms is None:  # pragma: no cover  # fire follows an "on"
            return None
        run_id, ask_id = key  # the tracker marked the incident fired: one alert per incident
        alert = Event(
            id=stable_id("alert", run_id, ask_id, tracker.incident_start_ms),
            run_id=run_id,
            ask_id=ask_id,
            kind=EventKind.ALERT,
            to_state=tracker.rule.on,
            start_ms=tracker.incident_start_ms,
            confirmed=tracker.confirmed,
            frame_id=tracker.frame_id,
        )
        payload = {
            "type": ALERT_EVENT,
            "alert_id": alert.id,
            "stream": {"id": stream_id, "name": info.stream_name},
            "run_id": run_id,
            "ask": {"id": ask_id, "question": info.question},
            "state": tracker.rule.on,
            "t_media_ms": tracker.incident_start_ms,
            "frame_id": tracker.frame_id,
            "confirmed": tracker.confirmed,
            "at": self._clock.now().isoformat(),
        }
        if self._held_alerts:  # older alerts wait: this one goes behind them
            behind_database = any(h.delayed for h in self._held_alerts)
            self._hold_alert(
                _HeldAlert(
                    stream_id,
                    alert,
                    {**payload, "delayed": True} if behind_database else payload,
                    delayed=behind_database,
                )
            )
            return None
        try:
            new = await self._write(alert, payload if not delayed else {**payload, "delayed": True})
        except asyncio.CancelledError:
            raise
        except NotFound as exc:
            # The run (or ask) row is not stored yet: the persistence writer writes the run
            # lazily, and the first alert of a new stream can be decided before that. The database
            # is fine, so the alert waits briefly and is not marked `delayed`.
            _log.info("alert %s waits for the run row: %s", alert.id, exc)
            self._hold_alert(_HeldAlert(stream_id, alert, payload, delayed=False))
            return None
        except Exception as exc:
            self.failed_writes += 1
            _log.warning("alert %s waits for the database: %s", alert.id, exc)
            self._hold_alert(_HeldAlert(stream_id, alert, {**payload, "delayed": True}))
            return None
        if not new:
            return None
        self._announce(stream_id, alert, delayed=delayed)
        return alert

    def _announce(self, stream_id: str, alert: Event, *, delayed: bool) -> None:
        """The alert is stored: tell the UI and wake the dispatcher."""
        self.fired += 1
        if delayed:
            self.delayed += 1
        message = RunEvent(stream_id=stream_id, event=alert)
        self._bus.publish(ALERTS_TOPIC, message)
        self._bus.publish(events_topic(alert.run_id), message)
        if self._dispatcher is not None:
            self._dispatcher.wake()
        _log.info("alert: stream %s, ask %s%s", stream_id, alert.ask_id, " (delayed)" if delayed else "")

    async def _write(self, alert: Event, payload: dict[str, Any]) -> bool:
        """Write the alert and its outbox items in one transaction; False if it exists. Raises
        when the database cannot be reached (the caller holds the alert)."""
        if self._store is None:
            return True
        for attempt in range(1, self._write_retries + 1):
            try:
                async with self._store.unit_of_work() as uow:
                    if await uow.events.get(alert.id) is not None:
                        return False  # a replayed run, or written before: alerted once
                    await uow.events.put(alert)
                    now = self._clock.now()
                    for hook in await uow.webhooks.list_all():
                        if hook.enabled and (not hook.events or ALERT_EVENT in hook.events):
                            await uow.outbox.enqueue(
                                OutboxItem(
                                    id=new_id(),
                                    webhook_id=hook.id,
                                    payload=payload,
                                    next_attempt_at=now,
                                    created_at=now,
                                )
                            )
                    await uow.commit()
                return True
            except Exception:
                if attempt == self._write_retries:
                    raise
                await self._sleep(0.5 * 2 ** (attempt - 1))
        return True  # pragma: no cover  # the loop always returns or raises


# --- webhook dispatcher ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DispatcherConfig:
    poll_s: float = 5.0  # look for due items this often (and whenever woken)
    batch: int = 50
    lease_s: float = 60.0  # a claimed item is retried after this if the process died
    timeout_s: float = 10.0
    max_attempts: int = 8
    backoff_base_s: float = 10.0
    backoff_max_s: float = 3600.0
    concurrency: int = 4
    breaker_failures: int = 5
    breaker_reset_s: float = 60.0


@dataclass(slots=True)
class DispatchStats:
    delivered: int = 0
    retried: int = 0
    dead: int = 0
    deferred: int = 0  # breaker open: postponed without using an attempt


def _body(payload: Mapping[str, Any]) -> bytes:
    return json.dumps(payload, separators=(",", ":"), sort_keys=True, default=str).encode()


@dataclass(slots=True)
class WebhookDispatcher:
    store: Store
    sender: WebhookSender
    clock: Clock
    config: DispatcherConfig = field(default_factory=DispatcherConfig)
    rng: random.Random = field(default_factory=random.Random)
    stats: DispatchStats = field(default_factory=DispatchStats)
    _breakers: dict[str, CircuitBreaker] = field(default_factory=dict)
    _wake: asyncio.Event = field(default_factory=asyncio.Event)
    _task: asyncio.Task[None] | None = None

    # --- lifecycle ---------------------------------------------------------------------------

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop(), name="openspan03-webhooks")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    def wake(self) -> None:
        self._wake.set()

    def breaker(self, webhook_id: str) -> CircuitBreaker:
        b = self._breakers.get(webhook_id)
        if b is None:
            b = self._breakers[webhook_id] = CircuitBreaker(
                f"webhook {webhook_id}",
                self.clock,
                failure_threshold=self.config.breaker_failures,
                reset_after_s=self.config.breaker_reset_s,
            )
        return b

    async def _loop(self) -> None:
        while True:
            self._wake.clear()  # before the pass: a wake during it starts the next one at once
            try:
                while await self.run_once() >= self.config.batch:
                    pass
            except asyncio.CancelledError:
                raise
            except Exception:
                _log.exception("webhook dispatcher pass failed")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), self.config.poll_s)

    # --- one pass ------------------------------------------------------------------------------

    async def run_once(self) -> int:
        """Claim and deliver the items due now; returns how many were claimed."""
        now = self.clock.now()
        lease = now + timedelta(seconds=self.config.lease_s)
        async with self.store.unit_of_work() as uow:
            # One statement (FOR UPDATE SKIP LOCKED on PostgreSQL): several dispatchers,
            # in one process or many, never claim the same item.
            claimed = await uow.outbox.claim(now, lease_until=lease, limit=self.config.batch)
            hooks = {h.id: h for h in await uow.webhooks.list_all()} if claimed else {}
            await uow.commit()
        if not claimed:
            return 0
        gate = asyncio.Semaphore(self.config.concurrency)

        async def one(item: OutboxItem) -> None:
            async with gate:
                await self._deliver(item, hooks.get(item.webhook_id))

        await asyncio.gather(*(one(i) for i in claimed))
        return len(claimed)

    async def _deliver(self, item: OutboxItem, hook: Webhook | None) -> None:
        if hook is None or not hook.enabled:
            why = "webhook deleted" if hook is None else "webhook disabled"
            if await self._save(item, status=OutboxStatus.FAILED, error=why):
                self.stats.dead += 1
            return
        breaker = self.breaker(hook.id)
        if not breaker.allow():
            wait = self.config.breaker_reset_s * (0.5 + self.rng.random() / 2)
            deferred = await self._save(
                item, next_at=self.clock.now() + timedelta(seconds=wait), error="circuit open", count=False
            )
            self.stats.deferred += deferred
            return
        sent_at = time.monotonic()
        result = await self._send(hook, item.payload, delivery_id=item.id)
        _log.debug(
            "webhook delivery %s (alert %s): attempt %d to %s -> %s status %s in %.0f ms (monotonic %.3f)",
            item.id,
            item.payload.get("alert_id"),
            item.attempts + 1,
            display_url(hook.url),
            "ok" if result.ok else f"failed ({result.error})",
            result.status,
            (time.monotonic() - sent_at) * 1000,
            sent_at,
        )
        if result.ok:
            breaker.record_success()
            if await self._save(item, status=OutboxStatus.DELIVERED, delivered=True):
                self.stats.delivered += 1
            return
        if result.permanent:
            breaker.record_success()  # it answered; the request is what is wrong
        else:
            breaker.record_failure()
        attempts = item.attempts + 1
        error = result.error or "failed"
        if result.permanent or attempts >= self.config.max_attempts:
            if await self._save(item, status=OutboxStatus.FAILED, error=error):
                self.stats.dead += 1
                _log.warning("webhook %s: delivery %s failed for good: %s", hook.name, item.id, error)
            return
        delay = min(self.config.backoff_max_s, self.config.backoff_base_s * 2 ** (attempts - 1))
        delay *= 0.5 + self.rng.random() / 2
        if result.retry_after_s is not None:
            delay = max(delay, result.retry_after_s)
        if await self._save(item, next_at=self.clock.now() + timedelta(seconds=delay), error=error):
            self.stats.retried += 1

    async def _send(self, hook: Webhook, payload: Mapping[str, Any], *, delivery_id: str) -> DeliveryResult:
        body = _body(payload)
        headers = signed_headers(
            hook.secret,
            body,
            delivery_id=delivery_id,
            event=str(payload.get("type", ALERT_EVENT)),
            timestamp=int(self.clock.now().timestamp()),
        )
        try:
            return await self.sender.send(hook.url, body, headers, timeout_s=self.config.timeout_s)
        except Exception as exc:  # a sender must not raise; treat a bug as a failed attempt
            _log.exception("webhook sender raised")
            return DeliveryResult(False, error=type(exc).__name__)

    async def _save(
        self,
        item: OutboxItem,
        *,
        status: OutboxStatus = OutboxStatus.PENDING,
        next_at: datetime | None = None,
        error: str | None = None,
        delivered: bool = False,
        count: bool = True,
    ) -> bool:
        """Store the result of one attempt, only while this dispatcher still holds the claim
        (the lease it took is still the item's `next_attempt_at`). Returns False when another
        dispatcher took the item over after the lease expired, or it was requeued meanwhile:
        the result of the older attempt is dropped, so it cannot undo the newer one."""
        now = self.clock.now()
        update: dict[str, Any] = {
            "status": status,
            "attempts": item.attempts + (1 if count else 0),
            "last_error": error,
            "next_attempt_at": next_at or now,
        }
        if delivered:
            update["delivered_at"] = now
        async with self.store.unit_of_work() as uow:
            saved = await uow.outbox.settle(item.model_copy(update=update), lease=item.next_attempt_at)
            await uow.commit()
        if not saved:
            _log.warning(
                "webhook delivery %s: its lease ran out and another dispatcher took over; result dropped",
                item.id,
            )
        return saved

    # --- test button -----------------------------------------------------------------------------

    async def send_test(self, webhook: Webhook) -> DeliveryResult:
        """One signed `test` request now (not through the outbox, not retried)."""
        payload = {
            "type": TEST_EVENT,
            "id": new_id(),
            "webhook_id": webhook.id,
            "at": self.clock.now().isoformat(),
        }
        return await self._send(webhook, payload, delivery_id=str(payload["id"]))

    def breaker_states(self) -> dict[str, BreakerState]:
        return {k: b.state for k, b in self._breakers.items()}
