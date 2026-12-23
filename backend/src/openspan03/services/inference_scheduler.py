"""One InferenceScheduler for all streams (plan 2.3, task 2.10).

Every inference call goes through `submit()`, tagged with its stream and endpoint.
Per endpoint, at most `concurrency[endpoint]` calls run at once (set it to the
server's parallel slots); waiting calls are taken

- live before batch (a camera never waits behind a file being analysed), except that
  after `batch_every` live turns in a row one waiting batch call goes first, so batch
  work (file analyses, notes, ask compiles, answers from memory) gets at least one turn in
  `batch_every + 1` and live keeps at least `batch_every` in `batch_every + 1` while both are waiting,
- round-robin across streams within each class (one turn per stream),
- failing calls whose deadline passed while they waited (InferenceTimeout) on time,
  wherever they are in the queue: every dispatch scans all queued deadlines and a timer
  fires for the earliest one, so a call that never gets a turn still ends at its deadline,

and a running call is cut off at its deadline, unless the caller gave `run_limit_s`: then the
deadline is only how long the call may wait for its turn, and a call that has its turn runs
to its end, up to that limit. A live beat that waited behind the other cameras and was then
cut off at the deadline had cost the model its whole run for nothing: on the real install,
with three cameras on the one slot, two beats in three were thrown away this way.

With `run_limit_s` the wait allowed is also scaled by the number of cameras using the endpoint
(up to `MAX_SHARERS`): each is due one turn per round, so the wait for a turn grows with their
number by design, and one fixed wait made the third camera in line run out of time just before
its turn, round after round, while the model was only shared.

When a live stream submits beat b, its queued calls for older beats are dropped
(BeatSuperseded, counted as dropped beats): latest wins, so a live stream never falls behind
real time. Batch calls are never dropped. Endpoints are independent: a slow endpoint holds
only its own slots.

`capacity()` is the measured answers per second per endpoint, for the UI's demand
vs capacity display.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from openspan03.clock import Clock
from openspan03.domain.scheduling import RateMeter
from openspan03.errors import InferenceTimeout, InferenceUnavailable, OpenSpan03Error
from openspan03.metrics import Metrics

MAX_SHARERS = 6  # cameras counted when the wait allowed for a turn is scaled
USAGE_WINDOW_S = 60.0  # what `usage()` looks back over


@dataclass(frozen=True, slots=True)
class EndpointUsage:
    """What one endpoint did over the last `USAGE_WINDOW_S` seconds (or since the scheduler started,
    when that is shorter)."""

    busy_share: float = 0.0  # share of the endpoint's slots that had a call running (0..1)
    per_min: Mapping[str, float] = field(default_factory=dict)  # calls started per minute, by kind


class BeatSuperseded(OpenSpan03Error):
    """A newer beat of the same live stream replaced this one before it ran."""

    status = 409
    code = "inference.beat_superseded"
    title = "Superseded by a newer beat"


@dataclass(eq=False, slots=True)
class _Job:
    fn: Callable[[], Awaitable[Any]]
    stream: str
    endpoint: str
    live: bool
    beat: int | None
    deadline: float | None  # clock.monotonic() time
    run_limit: float | None  # seconds a running call may take; None: until the deadline
    answers: int
    future: asyncio.Future[Any]
    kind: str = ""
    started: float = 0.0  # clock.monotonic() when it got its turn
    task: asyncio.Task[None] | None = field(default=None)


type _Queue = OrderedDict[str, deque[_Job]]  # stream -> its waiting jobs, in turn order


class InferenceScheduler:
    def __init__(
        self,
        clock: Clock,
        *,
        concurrency: Mapping[str, int] | None = None,
        metrics: Metrics | None = None,
        window_s: float = 10.0,
        batch_every: int = 4,
    ) -> None:
        if batch_every < 1:
            raise ValueError("batch_every must be >= 1")
        self._batch_every = batch_every
        self._streak: dict[str, int] = {}  # endpoint -> live turns since a batch turn, batch waiting
        self._timers: dict[str, asyncio.TimerHandle] = {}
        self._clock = clock
        self._metrics = metrics
        self._window_s = window_s
        self._limits: dict[str, int] = {}
        self._queues: dict[str, tuple[_Queue, _Queue]] = {}  # endpoint -> (live, batch)
        self._running: dict[str, set[_Job]] = {}
        self._meters: dict[str, RateMeter] = {}
        self._created = clock.monotonic()
        # Per endpoint, the calls that ran: (start, end, kind), oldest first, trimmed to the window.
        self._ran: dict[str, deque[tuple[float, float, str]]] = {}
        self.dropped: dict[str, int] = {}
        self._closed = False
        for endpoint, n in (concurrency or {}).items():
            self.set_concurrency(endpoint, n)

    # --- configuration and state -----------------------------------------------------------

    def set_concurrency(self, endpoint: str, n: int) -> None:
        if n < 1:
            raise ValueError("concurrency must be >= 1")
        self._limits[endpoint] = n
        if endpoint in self._queues:
            self._pump(endpoint)

    def running(self, endpoint: str) -> int:
        return len(self._running.get(endpoint, ()))

    def pending(self, endpoint: str | None = None) -> int:
        endpoints = [endpoint] if endpoint is not None else list(self._queues)
        return sum(
            len(jobs) for name in endpoints for queue in self._queues.get(name, ()) for jobs in queue.values()
        )

    def usage(self, endpoint: str) -> EndpointUsage:
        """How busy the endpoint was over the last minute and with which kinds of call."""
        now = self._clock.monotonic()
        span = min(USAGE_WINDOW_S, now - self._created)
        if span <= 0:
            return EndpointUsage()
        floor = now - span
        calls = list(self._ran.get(endpoint, ()))  # older calls add nothing below: before floor
        calls += [(j.started, now, j.kind) for j in self._running.get(endpoint, ())]
        busy = sum(max(0.0, end - max(start, floor)) for start, end, _ in calls)
        counts: dict[str, int] = {}
        for start, _, kind in calls:
            if start >= floor:
                counts[kind] = counts.get(kind, 0) + 1
        slots = self._limits.get(endpoint, 1)
        return EndpointUsage(
            busy_share=min(1.0, busy / (span * slots)),
            per_min={kind: n * 60.0 / span for kind, n in counts.items()},
        )

    def capacity(self) -> dict[str, float]:
        """Measured answers per second per endpoint (over the last `window_s`)."""
        return {endpoint: meter.rate() for endpoint, meter in self._meters.items()}

    # --- submitting ----------------------------------------------------------------------

    async def submit[T](
        self,
        fn: Callable[[], Awaitable[T]],
        *,
        stream: str,
        endpoint: str,
        live: bool = True,
        beat: int | None = None,
        deadline_s: float | None = None,
        run_limit_s: float | None = None,
        answers: int = 1,
        kind: str | None = None,
    ) -> T:
        """Run `fn` when its turn comes; its result or exception is returned here. `kind` names
        the work for `usage()` (a deep call: `confirmation`, `note`); without one it is `live` or
        `background`."""
        if self._closed:
            raise InferenceUnavailable("inference scheduler closed")
        if deadline_s is not None and run_limit_s is not None and live:
            deadline_s *= self._sharers(stream, endpoint)
        job = _Job(
            fn=fn,
            stream=stream,
            endpoint=endpoint,
            live=live,
            beat=beat,
            deadline=self._clock.monotonic() + deadline_s if deadline_s is not None else None,
            run_limit=run_limit_s,
            answers=answers,
            future=asyncio.get_running_loop().create_future(),
            kind=kind or ("live" if live else "background"),
        )
        if live and beat is not None:
            self._drop_older(stream, beat)
        if endpoint not in self._meters:  # capacity is measured from the endpoint's first call
            self._meters[endpoint] = RateMeter(self._clock, window_s=self._window_s)
        live_q, batch_q = self._queues.setdefault(endpoint, (OrderedDict(), OrderedDict()))
        (live_q if live else batch_q).setdefault(stream, deque()).append(job)
        self._pump(endpoint)
        try:
            result: T = await job.future
        except asyncio.CancelledError:
            self._abandon(job)
            raise
        return result

    def _sharers(self, stream: str, endpoint: str) -> int:
        """Cameras with a live call queued or running on the endpoint, this one included."""
        queues = self._queues.get(endpoint)
        streams = {stream}
        if queues is not None:
            streams.update(name for name, jobs in queues[0].items() if jobs)
        streams.update(j.stream for j in self._running.get(endpoint, ()) if j.live)
        return min(len(streams), MAX_SHARERS)

    def _drop_older(self, stream: str, beat: int) -> None:
        for endpoint, (live_q, _) in self._queues.items():
            jobs = live_q.get(stream)
            if not jobs:
                continue
            stale = [j for j in jobs if j.beat is not None and j.beat < beat]
            for job in stale:
                jobs.remove(job)
                if not job.future.done():
                    job.future.set_exception(
                        BeatSuperseded(f"{stream}: beat {job.beat} replaced by beat {beat}")
                    )
                self.dropped[stream] = self.dropped.get(stream, 0) + 1
                if self._metrics is not None:
                    self._metrics.dropped_beats.labels(stream=stream).inc()
            if not jobs:
                del live_q[stream]
            self._export_depth(endpoint)

    def _abandon(self, job: _Job) -> None:
        if job.task is not None:
            job.task.cancel()
            return
        queues = self._queues.get(job.endpoint)
        if queues is None:  # pragma: no cover - a job is always queued on its endpoint
            return
        queue = queues[0] if job.live else queues[1]
        jobs = queue.get(job.stream)
        if jobs is not None and job in jobs:
            jobs.remove(job)
            if not jobs:
                del queue[job.stream]
        self._export_depth(job.endpoint)

    # --- dispatch ------------------------------------------------------------------------

    def _next(self, endpoint: str) -> _Job | None:
        queues = self._queues.get(endpoint)
        if queues is None:
            return None
        live_q, batch_q = queues
        if batch_q and (not live_q or self._streak.get(endpoint, 0) >= self._batch_every):
            self._streak[endpoint] = 0
            return self._take(batch_q)
        if live_q:
            if batch_q:
                self._streak[endpoint] = self._streak.get(endpoint, 0) + 1
            return self._take(live_q)
        return None

    @staticmethod
    def _take(queue: _Queue) -> _Job:
        stream, jobs = next(iter(queue.items()))
        job = jobs.popleft()
        if jobs:
            queue.move_to_end(stream)  # its next job waits for every other stream's turn
        else:
            del queue[stream]
        return job

    def _expire(self, endpoint: str) -> None:
        """Fail every queued call whose deadline has passed, wherever it waits."""
        now = self._clock.monotonic()
        for queue in self._queues.get(endpoint, ()):
            for stream in list(queue):
                jobs = queue[stream]
                late = [j for j in jobs if j.deadline is not None and now >= j.deadline]
                for job in late:
                    jobs.remove(job)
                    if not job.future.done():
                        job.future.set_exception(
                            InferenceTimeout(f"{endpoint}: deadline passed while queued")
                        )
                if not jobs:
                    del queue[stream]

    def _arm_timer(self, endpoint: str) -> None:
        """One timer per endpoint, set for the earliest deadline among the waiting calls."""
        handle = self._timers.pop(endpoint, None)
        if handle is not None:
            handle.cancel()
        if self._closed:
            return
        deadlines = [
            j.deadline
            for queue in self._queues.get(endpoint, ())
            for jobs in queue.values()
            for j in jobs
            if j.deadline is not None
        ]
        if not deadlines:
            return
        delay = max(0.05, min(deadlines) - self._clock.monotonic())
        self._timers[endpoint] = asyncio.get_running_loop().call_later(delay, self._on_timer, endpoint)

    def _on_timer(self, endpoint: str) -> None:
        self._timers.pop(endpoint, None)
        self._pump(endpoint)

    def _pump(self, endpoint: str) -> None:
        running = self._running.setdefault(endpoint, set())
        limit = self._limits.get(endpoint, 1)
        self._expire(endpoint)
        while len(running) < limit and (job := self._next(endpoint)) is not None:
            if job.future.done():
                continue
            running.add(job)
            job.started = self._clock.monotonic()
            job.task = asyncio.create_task(self._run(job), name=f"inference-{endpoint}-{job.stream}")
        self._arm_timer(endpoint)
        self._export_depth(endpoint)

    async def _run(self, job: _Job) -> None:
        if job.run_limit is not None:
            remaining: float | None = job.run_limit  # its turn has come: the deadline no longer applies
        else:
            remaining = None if job.deadline is None else max(0.0, job.deadline - self._clock.monotonic())
        timeout = asyncio.timeout(remaining)
        try:
            async with timeout:
                result = await job.fn()
        except asyncio.CancelledError:
            if not job.future.done():
                job.future.cancel()
        except Exception as exc:
            expired = isinstance(exc, TimeoutError) and timeout.expired()
            error = InferenceTimeout(f"{job.endpoint}: deadline passed while running") if expired else exc
            if not job.future.done():
                job.future.set_exception(error)
        else:
            if not job.future.done():
                job.future.set_result(result)
            self._meters[job.endpoint].record(job.answers)
        finally:
            self._running[job.endpoint].discard(job)
            now = self._clock.monotonic()
            ran = self._ran.setdefault(job.endpoint, deque())
            ran.append((job.started, now, job.kind))
            while ran[0][1] < now - USAGE_WINDOW_S:  # only the last minute is ever read
                ran.popleft()
            if not self._closed:
                self._pump(job.endpoint)

    def forget_stream(self, stream: str) -> None:
        """A deleted stream's drop count is not needed again (its id is never reused)."""
        self.dropped.pop(stream, None)

    def _export_depth(self, endpoint: str) -> None:
        if self._metrics is not None:
            self._metrics.queue_depth.labels(queue=f"inference:{endpoint}").set(self.pending(endpoint))

    async def aclose(self) -> None:
        """Fail every queued and running call; later submits fail at once."""
        self._closed = True
        for handle in self._timers.values():
            handle.cancel()
        self._timers.clear()
        error = InferenceUnavailable("inference scheduler closed")
        for endpoint, queues in self._queues.items():
            for queue in queues:
                for jobs in queue.values():
                    for job in jobs:
                        if not job.future.done():
                            job.future.set_exception(error)
                queue.clear()
            self._export_depth(endpoint)
        tasks = [job.task for running in self._running.values() for job in running if job.task is not None]
        for running in self._running.values():
            for job in running:
                if not job.future.done():
                    job.future.set_exception(error)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
