"""Batched, idempotent persistence of a run (task 2.13).

The runtime hands every beat's decisions, events, kept-frame records and the run's
latest stats to a `PersistenceWriter`; the writer stores them in batches through the
UnitOfWork port: every `flush_rows` rows or `flush_interval_s` seconds, and on close.

- Idempotent: decisions are keyed by (run_id, ask_id, t_media_ms) and skipped when
  they exist; events and frame records are upserted by their deterministic ids. A
  restart that replays beats therefore adds nothing twice.
- Crash: rows not yet flushed are lost (at most one batch); the resumed run replays
  from its last stored decision.
- Back-pressure: the buffer is bounded (`max_rows` decisions). Batch mode waits for
  room (nothing is dropped); live mode drops the oldest buffered decisions, after
  counting them in `dropped_rows`. Events, frames and the run are never dropped.
- Database down or slow: the batch stays buffered and is retried with jittered
  backoff; `on_health(reason)` reports the outage (None when writes work again), and
  the runtime shows `degraded` with that reason while it keeps publishing live beats.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from openspan03.clock import backoff_s
from openspan03.domain.models import Decision, Event, FrameRecord, Run
from openspan03.errors import NotFound
from openspan03.metrics import Metrics
from openspan03.ports.repositories import Store

_log = logging.getLogger(__name__)

HealthCallback = Callable[[str | None], None]


@dataclass(frozen=True, slots=True)
class WriterConfig:
    flush_rows: int = 200
    flush_interval_s: float = 0.5
    max_rows: int = 5000  # buffered decisions before back-pressure / drops
    retry_base_s: float = 0.2
    retry_max_s: float = 5.0
    close_timeout_s: float = 5.0  # final flush on close: give up after this long

    def __post_init__(self) -> None:
        if self.flush_rows < 1 or self.max_rows < self.flush_rows:
            raise ValueError("need 1 <= flush_rows <= max_rows")
        if self.flush_interval_s <= 0 or self.retry_base_s <= 0 or self.retry_max_s < self.retry_base_s:
            raise ValueError("intervals must be positive and retry_base_s <= retry_max_s")


@dataclass(slots=True)
class WriterStats:
    written_rows: int = 0  # decisions inserted (replays not counted)
    skipped_rows: int = 0  # decisions that already existed (a replay after a restart)
    dropped_rows: int = 0  # live mode: dropped when the buffer was full
    flushes: int = 0
    failures: int = 0  # failed flush attempts
    lost_rows: int = 0  # still buffered when close gave up


class PersistenceWriter:
    def __init__(
        self,
        store: Store,
        run: Run,
        *,
        live: bool,
        config: WriterConfig | None = None,
        on_health: HealthCallback | None = None,
        metrics: Metrics | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rng: random.Random | None = None,
    ) -> None:
        self._store = store
        self._run = run
        self._run_dirty = True
        self._run_stored = False
        self.live = live
        self.config = config or WriterConfig()
        self._on_health = on_health
        self._metrics = metrics
        self._sleep = sleep
        self._rng = rng or random.Random()  # noqa: S311 - jitter, not security
        self._decisions: deque[Decision] = deque()
        self._events: dict[str, Event] = {}
        self._frames: dict[str, FrameRecord] = {}
        self._changed = asyncio.Condition()
        self._first_pending_at: float | None = None
        self._task: asyncio.Task[None] | None = None
        self._closing = False
        self._series_dropped = False  # the run's queue gauge was removed at close
        self._down: str | None = None
        self._inflight = 0  # decisions at the front of the buffer being written now
        self.stats = WriterStats()

    # --- state ---------------------------------------------------------------------------

    @property
    def pending_rows(self) -> int:
        return len(self._decisions)

    @property
    def down_reason(self) -> str | None:
        """Why writes fail right now, or None while they work."""
        return self._down

    def _pending(self) -> bool:
        return bool(self._decisions or self._events or self._frames or self._run_dirty)

    # --- input ---------------------------------------------------------------------------

    async def add_decisions(self, decisions: Sequence[Decision]) -> None:
        if not decisions:
            return
        async with self._changed:
            if not self.live:
                await self._changed.wait_for(
                    lambda: (
                        len(self._decisions) + len(decisions) <= self.config.max_rows or not self._decisions
                    )
                )
            self._decisions.extend(decisions)
            while self.live and len(self._decisions) > self.config.max_rows:
                # live: the oldest rows not being written right now go, counted
                if self._inflight < len(self._decisions):
                    del self._decisions[self._inflight]
                    self.stats.dropped_rows += 1
                else:  # pragma: no cover - max_rows >= flush_rows keeps room
                    break
            self._touch()
            if not self.live:
                # Batch: at most one batch is ever uncommitted, so a crash loses at most
                # one batch; the producer waits for the commit (back-pressure).
                await self._changed.wait_for(
                    lambda: len(self._decisions) < self.config.flush_rows or self._closing
                )

    async def add_event(self, event: Event) -> None:
        async with self._changed:
            self._events[event.id] = event
            self._touch()

    async def add_frame(self, frame: FrameRecord) -> None:
        async with self._changed:
            self._frames[frame.id] = frame
            self._touch()

    async def set_run(self, run: Run) -> None:
        async with self._changed:
            self._run = run
            self._run_dirty = True
            self._touch()

    def _touch(self) -> None:
        if self._first_pending_at is None:
            self._first_pending_at = asyncio.get_running_loop().time()
        self._export_depth()
        self._changed.notify_all()

    # --- lifecycle -------------------------------------------------------------------------

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop(), name=f"openspan03-writer-{self._run.id}")

    async def close(self) -> None:
        """Flush what is buffered (retrying until close_timeout_s), then stop."""
        self._closing = True
        async with self._changed:
            self._changed.notify_all()
        if self._task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(self._task), self.config.close_timeout_s)
            except TimeoutError:
                self._task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._task
            self._task = None
        else:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._flush_all(), self.config.close_timeout_s)
        self.stats.lost_rows += len(self._decisions)
        if self._decisions:
            _log.warning("run %s: %d decisions not stored at shutdown", self._run.id, len(self._decisions))
        self._forget_queue_series()

    def _export_depth(self) -> None:
        if self._metrics is not None and not self._series_dropped:
            self._metrics.queue_depth.labels(queue=f"persist:{self._run.id}").set(len(self._decisions))

    def _forget_queue_series(self) -> None:
        """A run's queue gauge goes with the run: one series per run ever started would not stop
        growing (a late write after the close does not bring it back)."""
        self._series_dropped = True
        if self._metrics is not None:
            self._metrics.forget_queue(f"persist:{self._run.id}")

    async def abort(self) -> None:
        """Stop at once without flushing (what a crash does): buffered rows are lost."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        self.stats.lost_rows += len(self._decisions)
        self._forget_queue_series()

    async def _loop(self) -> None:
        attempt = 0
        loop = asyncio.get_running_loop()
        while True:
            async with self._changed:
                while not self._closing and not self._due(loop.time()):
                    timeout = self._wait_time(loop.time())
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(self._changed.wait(), timeout)
            if self._closing and not self._pending():
                return
            try:
                await self._flush_all()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # any database failure: keep the rows, retry
                if isinstance(exc, NotFound) and await self._drop_deleted_asks():
                    continue  # rows of an ask deleted mid-run: not an outage
                attempt += 1
                self.stats.failures += 1
                self._set_down(
                    f"database unavailable ({type(exc).__name__}); {len(self._decisions)} rows waiting"
                )
                delay = backoff_s(self.config.retry_base_s, self.config.retry_max_s, attempt - 1)
                await self._sleep(delay * (0.5 + self._rng.random() / 2))
                continue
            attempt = 0
            self._set_down(None)
            if self._closing and not self._pending():
                return

    def _due(self, now: float) -> bool:
        if not self._pending():
            return False
        if len(self._decisions) >= self.config.flush_rows or self._down is not None:
            return True
        first = self._first_pending_at
        return first is not None and now - first >= self.config.flush_interval_s

    def _wait_time(self, now: float) -> float | None:
        first = self._first_pending_at
        if first is None:
            return None
        return max(0.0, self.config.flush_interval_s - (now - first))

    def _set_down(self, reason: str | None) -> None:
        was_down = self._down is not None
        self._down = reason
        if was_down == (reason is not None):
            return  # no change between working and failing: report each change once
        if reason is None:
            _log.info("run %s: database writes work again", self._run.id)
        else:
            _log.warning("run %s: %s", self._run.id, reason)
        if self._on_health is not None:
            self._on_health(reason)

    # --- flushing --------------------------------------------------------------------------

    async def _drop_deleted_asks(self) -> bool:
        """Drop buffered rows of asks deleted while the run goes on (their rows are erased
        anyway); True when any went, so the batch can be retried at once."""
        # Only asks buffered before the read can be judged: one created meanwhile is not in it.
        seen = {d.ask_id for d in self._decisions} | {e.ask_id for e in self._events.values() if e.ask_id}
        try:
            async with self._store.unit_of_work() as uow:
                deleted = seen - {a.id for a in await uow.asks.list_for_stream(self._run.stream_id)}
        except Exception:  # the database is away: the normal retry handles it
            return False
        async with self._changed:
            kept = deque(d for d in self._decisions if d.ask_id not in deleted)
            gone = [k for k, e in self._events.items() if e.ask_id in deleted]
            dropped = len(self._decisions) - len(kept)
            self._decisions = kept
            for key in gone:
                del self._events[key]
            if dropped or gone:
                _log.info(
                    "run %s: dropped %d rows and %d events of deleted asks", self._run.id, dropped, len(gone)
                )
                self._export_depth()
                self._changed.notify_all()
        return bool(dropped or gone)

    async def _flush_all(self) -> None:
        while self._pending():
            await self._flush_one()
            if self._closing:
                continue
            if len(self._decisions) < self.config.flush_rows:
                return

    async def _flush_one(self) -> None:
        """Write one batch in one transaction; on failure everything stays buffered."""
        batch = [self._decisions[i] for i in range(min(self.config.flush_rows, len(self._decisions)))]
        self._inflight = len(batch)
        try:
            await self._write(batch)
        finally:
            self._inflight = 0

    async def _write(self, batch: list[Decision]) -> None:
        events = dict(self._events)
        frames = dict(self._frames)
        run, run_dirty = self._run, self._run_dirty
        async with self._store.unit_of_work() as uow:
            if run_dirty or not self._run_stored:
                if await uow.runs.get(run.id) is None:
                    await uow.runs.add(run)
                else:
                    await uow.runs.update(run)
            for frame in frames.values():
                await uow.frames.put(frame)
            inserted = await uow.decisions.add_many(batch)
            for event in events.values():
                await uow.events.put(event)
            await uow.commit()
        # Committed: the batch is still at the front (overflow never drops in-flight rows).
        async with self._changed:
            for _ in batch:
                self._decisions.popleft()
            for key, event in events.items():
                if self._events.get(key) is event:
                    del self._events[key]
            for key, frame in frames.items():
                if self._frames.get(key) is frame:
                    del self._frames[key]
            if self._run is run:
                self._run_dirty = False
            self._run_stored = True
            self._first_pending_at = asyncio.get_running_loop().time() if self._pending() else None
            self._changed.notify_all()
        self.stats.flushes += 1
        self.stats.written_rows += inserted
        self.stats.skipped_rows += len(batch) - inserted
        self._export_depth()
