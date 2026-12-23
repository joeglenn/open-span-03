"""WebSockets: /ws/runs/{run_id} (below), /ws/push/{stream_id}, /ws/preview/{run_id} and /ws/ping
(at the end of this module; docs/api.md).

/ws/runs/{run_id}: a run's beats and its stream's status as they happen.

Messages (JSON text, server to client; shapes in openspan03.api.schemas WsBeat, WsStatus):

- `{"type": "status", ...StreamStatus, "head_ms"}` first, then whenever the stream's
  state changes (starting, running, paused, degraded, stopped, ...).
- `{"type": "beat", ...}` once per processed frame, exactly the plan 2.10 format
  (openspan03.domain.models.Beat), in strictly increasing `t_ms`.

`?snapshot=1` sends one `{"type": "snapshot", "run_id", "server_time", "answers": [...]}` message
right after the first `status`, before any stored or live beat: every ask's current answer
(the shape of GET /streams/{id}/answers). Without it nothing changes.

Every beat's ask entries also carry `value` (the state in one vocabulary, docs/api.md). A client
never sees the same `t_ms` twice, nor a smaller one: a run that is stopped and resumed with
changed asks while it processes its last frame publishes that frame's beat again, and the
connection drops the second copy (`RunSession._offer`); the changed ask shows from the next
beat on (or in a new `snapshot`).

`?since_ms=N` first sends the stored beats with `t_ms > N`, then live ones, with no gap
and no duplicate. Without it the socket starts live. Stored beats are rebuilt from the
decision rows: one beat per media time that has rows (a beat in which some ask was
evaluated or carried by the change gate), every ask in it (an ask without a row keeps
its last answer, marked carried), each event in the first beat at or after its start,
`effective_hz` 0. The live subscription opens before the database is read and live
messages are held back meanwhile; the switch waits until the database holds the rows of
a held beat (the persistence writer writes beats in order), so no stored beat before it
is missed. Each replay read takes the newest stored time first and the page after it:
under PostgreSQL's READ COMMITTED every statement sees what was committed before it
started, so rows the first read counted are always in the page.

The socket stays open when the run stops: a run waiting for its first ask, or one
restarted with changed asks, continues on the same run id and its beats follow here.

Back-pressure: each connection has a small outbox. A beat still waiting when the next
arrives is replaced by it (latest wins) and hands its events on, so events are never
dropped. A client that falls further behind (too many waiting messages, a send that does
not finish within SEND_TIMEOUT_S, or the bus dropping messages for it) is closed with
4429; it reconnects with `?since_ms=`. Heartbeat: the server's WebSocket ping frames
(uvicorn, every 20 s); JSON messages are `status`, `beat` and (with `?snapshot=1`) one `snapshot`.

The credential the socket was opened with is watched: when that session ends (logout,
a new sign-in replacing it, expiry) or that API token is deleted or expires, the socket
is closed with 4401. Logout and token deletion close it at once (an event on the bus);
expiry within AUTH_RECHECK_S, when the credential is checked again.

Close codes: 4400 bad query, 4401 not signed in or the credential ended, 4403 another
origin (AuthGate), 4404 unknown run, 4429 slow consumer, 1011 internal error.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections import deque
from collections.abc import Sequence
from datetime import datetime
from typing import Any, Final

from fastapi import APIRouter, WebSocket
from starlette.websockets import WebSocketDisconnect, WebSocketState

from openspan03.adapters.sources.push import PushHub
from openspan03.api.deps import WS_CLOSE_UNAUTHORIZED
from openspan03.api.routers.runs import live_run
from openspan03.api.schemas import AnswerOut, StreamStatusOut, WsSnapshot
from openspan03.clock import Clock
from openspan03.domain.models import Ask, AskBeat, Beat, BeatEvent, Decision, Event, Run, StreamKind
from openspan03.domain.vocabulary import value_of_state
from openspan03.ports.eventbus import EventBus, Subscription
from openspan03.ports.repositories import Store
from openspan03.services.answers import load_answers
from openspan03.services.auth import CREDENTIAL_ENDED_TOPIC, AuthService, Principal
from openspan03.services.executors import Executors
from openspan03.services.preview import PreviewFrame, PreviewTap, encode_preview, fit_preview
from openspan03.services.stream_manager import StreamManager
from openspan03.services.stream_runtime import StreamStatus, beat_topic, status_topic

_log = logging.getLogger(__name__)

router = APIRouter()

WS_CLOSE_INTERNAL: Final = 1011
WS_CLOSE_BAD_REQUEST: Final = 4400
WS_CLOSE_NOT_FOUND: Final = 4404
WS_CLOSE_SLOW_CONSUMER: Final = 4429

SEND_TIMEOUT_S = 10.0
SUBSCRIPTION_SIZE = 1024  # bus messages waiting for this connection's pump
MAX_PENDING_MESSAGES = 64  # outbox: messages waiting to be sent (one beat at most)
MAX_PENDING_EVENTS = 1000  # outbox: events carried by the waiting beat
MAX_HELD = 5000  # live messages held back during a replay
REPLAY_PAGE = 2000  # decision rows per database read while replaying
REPLAY_LOOKBACK_MS = 10_000  # rows before since_ms that give each ask its carried answer
CATCH_UP_POLL_S = 0.1
CATCH_UP_TIMEOUT_S = 5.0  # longest wait for the database to reach the live beats
AUTH_RECHECK_S = 30.0  # how often an open socket checks that its credential is still valid


class SlowConsumer(Exception):
    """The client does not keep up; the connection is closed with 4429."""


class CredentialEnded(Exception):
    """The session or token the socket was opened with ended; closed with 4401."""


class Outbox:
    """The messages waiting to be sent on one connection.

    Bounded. A waiting beat is replaced by a newer one, whose events then start with the
    replaced beat's events; everything else keeps its order.
    """

    def __init__(self, *, max_messages: int | None = None, max_events: int | None = None) -> None:
        self._queue: deque[dict[str, Any]] = deque()
        self._wakeup = asyncio.Event()
        self._max_messages = MAX_PENDING_MESSAGES if max_messages is None else max_messages
        self._max_events = MAX_PENDING_EVENTS if max_events is None else max_events
        self.replaced = 0

    def __len__(self) -> int:
        return len(self._queue)

    def put(self, message: dict[str, Any]) -> None:
        if message["type"] == "beat":
            for i, waiting in enumerate(self._queue):
                if waiting["type"] == "beat":
                    del self._queue[i]
                    message = {**message, "events": [*waiting["events"], *message["events"]]}
                    self.replaced += 1
                    break
        self._queue.append(message)
        self._wakeup.set()
        events = sum(len(m["events"]) for m in self._queue if m["type"] == "beat")
        if len(self._queue) > self._max_messages or events > self._max_events:
            raise SlowConsumer(f"{len(self._queue)} messages and {events} events waiting")

    async def get(self) -> dict[str, Any]:
        while not self._queue:
            self._wakeup.clear()
            await self._wakeup.wait()
        return self._queue.popleft()


def status_message(status: StreamStatusOut) -> dict[str, Any]:
    return {"type": "status", **status.model_dump(mode="json")}


def beat_message(beat: Beat) -> dict[str, Any]:
    """The beat as a message: the domain beat, plus `value` (the state in one vocabulary) per ask."""
    message = beat.model_dump(mode="json")
    for ask in message["asks"]:
        ask["value"] = value_of_state(ask["state"])
    return message


def replay_beats(
    decisions: Sequence[Decision],
    events: Sequence[Event],
    order: Sequence[str],
    last: dict[str, AskBeat],
) -> list[Beat]:
    """Beats rebuilt from stored decision rows (sorted by time), as the live ones look.

    Every ask known so far appears in each beat; an ask without a row at that time keeps
    its last answer, marked carried (`last` carries this across calls). Each event goes
    into the first beat at or after its start; rejected ones (`confirmed: false`) are
    left out, as live. `effective_hz` is not stored: 0.
    """
    by_t: dict[int, list[Decision]] = {}
    for d in decisions:
        by_t.setdefault(d.t_media_ms, []).append(d)
    pending = sorted((e for e in events if e.confirmed is not False), key=lambda e: (e.start_ms, e.id))
    rank = {ask_id: i for i, ask_id in enumerate(order)}
    out: list[Beat] = []
    j = 0
    for t in sorted(by_t):
        now = {d.ask_id for d in by_t[t]}
        for ask_id, previous in list(last.items()):
            if ask_id not in now:
                last[ask_id] = previous.model_copy(update={"carried": True})
        for d in by_t[t]:
            last[d.ask_id] = AskBeat(
                ask_id=d.ask_id,
                answer=d.answer,
                confidence=d.confidence,
                state=d.state,
                carried=d.carried,
                probs=d.probs,
            )
        beat_events: list[BeatEvent] = []
        while j < len(pending) and pending[j].start_ms <= t:
            e = pending[j]
            beat_events.append(
                BeatEvent(id=e.id, ask_id=e.ask_id, kind=e.kind, to=e.to_state, t_ms=e.start_ms)
            )
            j += 1
        asks = sorted(last.values(), key=lambda a: (rank.get(a.ask_id, len(rank)), a.ask_id))
        out.append(Beat(t_ms=t, effective_hz=0.0, asks=asks, events=beat_events))
    return out


async def watch_credential(
    principal: Principal, auth: AuthService, ended: Subscription, *, label: str
) -> None:
    """Raises CredentialEnded once `principal`'s session or token is no longer valid: at
    once when its end is announced on the bus (CREDENTIAL_ENDED_TOPIC), otherwise found by
    the check every AUTH_RECHECK_S (expiry). A failed check (database down) keeps the
    socket. Closes `ended` when it returns."""
    try:
        while True:
            try:
                if not await auth.still_valid(principal):
                    raise CredentialEnded(principal.via)
            except CredentialEnded:
                raise
            except Exception:
                _log.warning("ws %s: credential check failed", label, exc_info=True)
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(AUTH_RECHECK_S):
                    while await ended.get() != principal.credential_id:
                        pass
    finally:
        ended.close()


KEPT_FROM_TTL_S = 300.0  # a run's retention mark moves at most once a maintenance pass


class RunSession:
    """One WebSocket connection watching one run."""

    def __init__(
        self,
        ws: WebSocket,
        *,
        run: Run,
        asks: Sequence[Ask],
        store: Store,
        bus: EventBus,
        streams: StreamManager,
        principal: Principal | None = None,
        auth: AuthService | None = None,
    ) -> None:
        self.ws = ws
        self.principal = principal
        self.auth = auth
        self.run = run
        self.asks = sorted(asks, key=lambda a: (a.position, a.id))
        self.order = [a.id for a in self.asks]
        self.store = store
        self.bus = bus
        self.streams = streams
        self.outbox = Outbox()
        self.held: list[dict[str, Any]] = []
        # where retention cut the run's beginning, read again at most every KEPT_FROM_TTL_S
        self._kept: tuple[int | None, datetime | None] = (None, None)
        self._kept_at: float | None = None
        self._kept_failed = False
        self.replaying = False
        self.last_t = -1
        self.tasks: list[asyncio.Task[None]] = []

    async def cancel_tasks(self) -> None:
        for task in self.tasks:
            task.cancel()
        for task in self.tasks:
            with contextlib.suppress(BaseException):
                await task
        self.tasks.clear()

    def running(self) -> bool:
        runtime = self.streams.runtime(self.run.stream_id)
        return runtime is not None and runtime.run_id == self.run.id and not runtime.done

    # --- live side ---------------------------------------------------------------------------

    def _offer(self, message: dict[str, Any]) -> None:
        """Into the outbox, or held back while a replay runs (beats and status, in order)."""
        if self.replaying:
            self.held.append(message)
            if len(self.held) > MAX_HELD:
                raise SlowConsumer("too many live messages while replaying")
            return
        if message["type"] == "beat":
            if message["t_ms"] <= self.last_t:
                return  # already sent (a resumed run replays its last beats)
            self.last_t = message["t_ms"]
        self.outbox.put(message)

    def _first_held_evaluated_t(self) -> int | None:
        """The first held beat in which an ask was evaluated: it has decision rows."""
        return next(
            (
                m["t_ms"]
                for m in self.held
                if m["type"] == "beat" and any(not a["carried"] for a in m["asks"])
            ),
            None,
        )

    async def with_kept_from(self, status: StreamStatusOut) -> StreamStatusOut:
        """The status with where retention cut this run's beginning (`kept_from_ms`), as
        GET /streams/{id}/status gives it; a status of another run is left as it is."""
        if status.run_id != self.run.id:
            return status
        now = time.monotonic()
        if self._kept_at is None or now - self._kept_at >= KEPT_FROM_TTL_S:
            self._kept_at = now
            try:
                async with self.store.unit_of_work() as uow:
                    trim = (await uow.runs.trims([self.run.id])).get(self.run.id)
            except Exception:  # a frozen database must not close a live view: keep the last value
                if not self._kept_failed:
                    _log.warning(
                        "ws run %s: the retention mark could not be read; sending the last one", self.run.id
                    )
                self._kept_failed = True
            else:
                self._kept = (trim.trimmed_to_ms, trim.trimmed_to_at) if trim else (None, None)
                self._kept_failed = False
        return status.model_copy(update={"kept_from_ms": self._kept[0], "kept_from": self._kept[1]})

    async def pump(self, beats: Subscription, statuses: Subscription) -> None:
        """Bus -> outbox, in publish order per topic, until the client leaves."""
        beat_task: asyncio.Task[Any] = asyncio.create_task(beats.get())
        status_task: asyncio.Task[Any] = asyncio.create_task(statuses.get())
        try:
            while True:
                done, _ = await asyncio.wait({beat_task, status_task}, return_when=asyncio.FIRST_COMPLETED)
                if beats.dropped or statuses.dropped:
                    raise SlowConsumer("the event bus dropped messages for this connection")
                if beat_task in done:
                    beat: Beat = beat_task.result()
                    self._offer(beat_message(beat))
                    beat_task = asyncio.create_task(beats.get())
                if status_task in done:
                    status: StreamStatus = status_task.result()
                    status_task = asyncio.create_task(statuses.get())
                    self._offer(status_message(await self.with_kept_from(StreamStatusOut.of(status))))
        finally:
            for task in (beat_task, status_task):
                task.cancel()
            beats.close()
            statuses.close()

    async def send_loop(self) -> None:
        while True:
            await self.send(await self.outbox.get())

    async def send(self, message: dict[str, Any]) -> None:
        text = json.dumps(message, separators=(",", ":"))
        try:
            async with asyncio.timeout(SEND_TIMEOUT_S):
                await self.ws.send_text(text)
        except TimeoutError:
            raise SlowConsumer(f"a send took over {SEND_TIMEOUT_S:g} s") from None

    async def watch_credential(self, ended: Subscription) -> None:
        """Raises CredentialEnded once the socket's session or token is no longer valid
        (see watch_credential below)."""
        if self.principal is None or self.auth is None:  # pragma: no cover  # _serve starts it only with both
            ended.close()
            return
        await watch_credential(self.principal, self.auth, ended, label=f"run {self.run.id}")

    async def receive_loop(self) -> None:
        """Reads (and ignores) client messages; returns when the client goes away."""
        while True:
            message = await self.ws.receive()
            if message["type"] == "websocket.disconnect":
                return

    # --- replay ------------------------------------------------------------------------------

    async def _asks_before(self, since_ms: int) -> dict[str, AskBeat]:
        """What each ask showed at since_ms (its carried answer in the first beat)."""
        async with self.store.unit_of_work() as uow:
            seed = await uow.decisions.in_range(
                self.run.id, start_ms=max(0, since_ms + 1 - REPLAY_LOOKBACK_MS), end_ms=since_ms + 1
            )
        last: dict[str, AskBeat] = {}
        replay_beats(seed, [], self.order, last)
        return last

    async def replay(self, since_ms: int) -> None:
        """Stored beats after `since_ms`, then the held live messages (module doc)."""
        cursor = since_ms + 1
        self.last_t = max(self.last_t, since_ms)  # held live beats up to since_ms are skipped
        last = await self._asks_before(since_ms)
        loop = asyncio.get_running_loop()
        waiting_since: float | None = None
        while True:
            target = next((m["t_ms"] for m in self.held if m["type"] == "beat"), None)
            async with self.store.unit_of_work() as uow:
                # span before page: each statement may read its own snapshot (READ
                # COMMITTED), and the later one sees at least what the earlier one did.
                span = await uow.decisions.span(self.run.id)
                rows = await uow.decisions.page(
                    self.run.id, start_ms=cursor, end_ms=target, limit=REPLAY_PAGE
                )
                full = len(rows) == REPLAY_PAGE
                if full:  # the last beat may continue on the next page: keep it for then
                    cut = rows[-1].t_media_ms
                    rows = [d for d in rows if d.t_media_ms < cut] or rows
                upper = rows[-1].t_media_ms + 1 if rows else cursor
                events = (
                    await uow.events.list_for_run(self.run.id, start_ms=cursor, end_ms=upper) if rows else []
                )
            for beat in replay_beats(rows, events, self.order, last):
                await self.send(beat_message(beat))
                self.last_t = beat.t_ms
            if rows:
                cursor = upper
                waiting_since = None
            if full:
                continue
            if not self.running():
                # Stopped: its writer flushed before the final status, so one more read
                # (this one, after the stop) has everything.
                if not rows:
                    break
                continue
            evaluated = self._first_held_evaluated_t()
            if evaluated is not None and span is not None and span[1] >= evaluated:
                # Rows are written in beat order: a stored row of a held beat means every
                # row before it is stored too, so nothing between replay and live is missing.
                break
            now = loop.time()
            waiting_since = waiting_since if waiting_since is not None else now
            if now - waiting_since >= CATCH_UP_TIMEOUT_S:
                _log.info("ws run %s: switched to live before the database caught up", self.run.id)
                break
            await asyncio.sleep(CATCH_UP_POLL_S)
        await self._switch_to_live()

    async def _switch_to_live(self) -> None:
        # The held messages are sent as they are (no latest-wins: they are part of the
        # catch-up); messages arriving meanwhile join the held list, so the order stays.
        while self.held:
            message = self.held.pop(0)
            if message["type"] == "beat":
                if message["t_ms"] <= self.last_t:
                    continue
                self.last_t = message["t_ms"]
            await self.send(message)
        self.replaying = False


def _since_ms(ws: WebSocket) -> int | None:
    raw = ws.query_params.get("since_ms")
    if raw is None:
        return None
    if not raw.isdigit() or len(raw) > 15:
        raise ValueError(raw)
    return int(raw)


async def _close(ws: WebSocket, code: int, reason: str | None = None) -> None:
    if ws.application_state is WebSocketState.CONNECTED:
        with contextlib.suppress(Exception):
            await ws.close(code, reason)


async def _first_done(
    tasks: list[asyncio.Task[None]], receiver: asyncio.Task[None]
) -> set[asyncio.Task[None]]:
    """The tasks that finished first; raises the error of a failed one; empty when the
    client left."""
    done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    if receiver in done:
        return set()
    for task in done:
        error = task.exception()
        if error is not None:
            raise error
    return done


def _snapshot_requested(ws: WebSocket) -> bool:
    raw = ws.query_params.get("snapshot")
    if raw is None or raw in ("0", "false"):
        return False
    if raw in ("1", "true"):
        return True
    raise ValueError(raw)


async def _snapshot(session: RunSession, clock: Clock) -> dict[str, Any]:
    """Every ask's current answer, as GET /streams/{id}/answers gives it (archived asks left out)."""
    now = clock.now()
    asks = [a for a in session.asks if a.archived_at is None]
    async with session.store.unit_of_work() as uow:
        found = await load_answers(
            uow,
            {session.run.id: asks},
            [session.run],
            active_run_ids=frozenset({session.run.id}) if session.running() else frozenset(),
            now=now,
        )
    message = WsSnapshot(
        run_id=session.run.id,
        server_time=now,
        answers=[AnswerOut.of(a) for a in found[session.run.id]],
    )
    return message.model_dump(mode="json")


async def _serve(
    session: RunSession, *, since_ms: int | None, status: StreamStatusOut, snapshot: Clock | None = None
) -> None:
    """status, the snapshot (when asked for), the replay, then live messages until the client
    leaves (or its credential ends: CredentialEnded, at any point, the replay included)."""
    run, bus, tasks = session.run, session.bus, session.tasks
    beats = bus.subscribe(beat_topic(run.id), maxsize=SUBSCRIPTION_SIZE)
    statuses = bus.subscribe(status_topic(run.stream_id), maxsize=SUBSCRIPTION_SIZE)
    session.replaying = since_ms is not None
    tasks.append(asyncio.create_task(session.pump(beats, statuses), name=f"openspan03-ws-pump-{run.id}"))
    if session.principal is not None and session.auth is not None:
        ended = bus.subscribe(CREDENTIAL_ENDED_TOPIC, maxsize=SUBSCRIPTION_SIZE)
        tasks.append(
            asyncio.create_task(session.watch_credential(ended), name=f"openspan03-ws-auth-{run.id}")
        )
    await session.send(status_message(status))
    if snapshot is not None:
        await session.send(await _snapshot(session, snapshot))
    receiver = asyncio.create_task(session.receive_loop(), name=f"openspan03-ws-recv-{run.id}")
    tasks.append(receiver)
    if since_ms is not None:
        replay = asyncio.create_task(session.replay(since_ms), name=f"openspan03-ws-replay-{run.id}")
        tasks.append(replay)
        if replay not in await _first_done(tasks, receiver):
            return  # the client left (or a task ended without an error: nothing to serve)
        tasks.remove(replay)
    tasks.append(asyncio.create_task(session.send_loop(), name=f"openspan03-ws-send-{run.id}"))
    await _first_done(tasks, receiver)


@router.websocket("/ws/runs/{run_id}")
async def ws_run(ws: WebSocket, run_id: str) -> None:
    """Beats of one run and its stream's status (see the module docstring)."""
    await ws.accept()
    try:
        since_ms = _since_ms(ws)
        want_snapshot = _snapshot_requested(ws)
    except ValueError:
        await _close(ws, WS_CLOSE_BAD_REQUEST)
        return
    state = ws.app.state
    store: Store = state.store
    streams: StreamManager = state.streams
    async with store.unit_of_work() as uow:
        run = await uow.runs.get(run_id) or live_run(streams, run_id)
        asks = await uow.asks.list_for_stream(run.stream_id) if run is not None else []
        stream = await uow.streams.get(run.stream_id) if run is not None else None
    if run is None:
        await _close(ws, WS_CLOSE_NOT_FOUND)
        return
    runtime = streams.runtime(run.stream_id)
    if runtime is not None and runtime.run_id == run.id:
        status = StreamStatusOut.of(runtime.status())
    else:
        status = StreamStatusOut.of_stored(
            run.stream_id,
            run,
            stream.kind if stream else None,
            image_detail=stream.detail if stream else "standard",
            image_detail_in_effect=streams.detail_in_effect(stream.detail) if stream else "standard",
        )
    principal = ws.scope.get("state", {}).get("principal")
    session = RunSession(
        ws,
        run=run,
        asks=asks,
        store=store,
        bus=state.bus,
        streams=streams,
        principal=principal if isinstance(principal, Principal) else None,
        auth=state.auth,
    )
    try:
        status = await session.with_kept_from(status)
        await _serve(
            session, since_ms=since_ms, status=status, snapshot=state.clock if want_snapshot else None
        )
    except CredentialEnded as exc:
        _log.info("ws run %s: closed, the %s ended", run_id, exc)
        await _close(ws, WS_CLOSE_UNAUTHORIZED)
    except SlowConsumer as exc:
        _log.info("ws run %s: slow consumer closed: %s", run_id, exc)
        await _close(ws, WS_CLOSE_SLOW_CONSUMER)
    except WebSocketDisconnect:
        return
    except Exception:
        _log.exception("ws run %s failed", run_id)
        await _close(ws, WS_CLOSE_INTERNAL)
    finally:
        await session.cancel_tasks()


# --- /ws/push/{stream_id}: browser webcam or screen frames in (task 5.2) -----------------------

WS_CLOSE_IDLE: Final = 4408
WS_CLOSE_BUSY: Final = 4409
PUSH_OUTBOX = 256  # verdicts and statuses waiting to be sent to the producer


class PushIdle(Exception):
    """The producer sent nothing for push_ws_idle_s; closed with 4408."""


class PushSession:
    """One producer feeding one push stream. Frames are binary messages, one JPEG each,
    numbered from 0 (`seq`). Latest wins: a frame that arrives while the one before it
    is still being checked replaces a waiting one, which is answered `superseded`."""

    def __init__(self, ws: WebSocket, *, stream_id: str, hub: PushHub, idle_s: float) -> None:
        self.ws = ws
        self.stream_id = stream_id
        self.hub = hub
        self.idle_s = idle_s
        self.outbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=PUSH_OUTBOX)
        self.pending: tuple[int, bytes] | None = None
        self.wake = asyncio.Event()
        self.seq = -1
        self.accepted = 0
        self.rejected: dict[str, int] = {}

    def emit(self, message: dict[str, Any]) -> None:
        try:
            self.outbox.put_nowait(message)
        except asyncio.QueueFull:
            raise SlowConsumer(f"{PUSH_OUTBOX} messages waiting for the producer") from None

    def reject(self, seq: int | None, reason: str, detail: str | None) -> None:
        self.rejected[reason] = self.rejected.get(reason, 0) + 1
        self.emit({"type": "rejected", "seq": seq, "reason": reason, "detail": detail})

    async def receive_loop(self) -> None:
        while True:
            try:
                async with asyncio.timeout(self.idle_s):
                    message = await self.ws.receive()
            except TimeoutError:
                raise PushIdle(f"no message for {self.idle_s:g} s") from None
            if message["type"] == "websocket.disconnect":
                return
            data = message.get("bytes")
            if data is None:
                self.reject(None, "not_binary", "send each frame as one binary message (a JPEG)")
                continue
            self.seq += 1
            if self.pending is not None:
                self.reject(
                    self.pending[0], "superseded", "a newer frame arrived before this one was checked"
                )
            self.pending = (self.seq, data)
            self.wake.set()

    async def process_loop(self) -> None:
        while True:
            await self.wake.wait()
            self.wake.clear()
            if self.pending is None:
                continue
            (seq, data), self.pending = self.pending, None
            verdict = await self.hub.push(self.stream_id, data)
            if verdict.accepted:
                self.accepted += 1
                self.emit({"type": "ack", "seq": seq})
            else:
                self.reject(seq, verdict.reason or "rejected", verdict.detail)

    async def send_loop(self) -> None:
        while True:
            text = json.dumps(await self.outbox.get(), separators=(",", ":"))
            try:
                async with asyncio.timeout(SEND_TIMEOUT_S):
                    await self.ws.send_text(text)
            except TimeoutError:
                raise SlowConsumer(f"a send took over {SEND_TIMEOUT_S:g} s") from None

    async def status_loop(self, statuses: Subscription) -> None:
        try:
            async for status in statuses:
                if isinstance(status, StreamStatus):
                    self.emit(status_message(StreamStatusOut.of(status)))
        finally:
            statuses.close()


def _principal(ws: WebSocket) -> Principal | None:
    principal = ws.scope.get("state", {}).get("principal")
    return principal if isinstance(principal, Principal) else None


async def _run_tasks(tasks: list[asyncio.Task[None]], receiver: asyncio.Task[None]) -> None:
    """Until the first task ends; raises its error (the receiver's too: an idle producer)."""
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            error = task.exception()
            if error is not None:
                raise error
    finally:
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(BaseException):
                await task


@router.websocket("/ws/push/{stream_id}")
async def ws_push(ws: WebSocket, stream_id: str) -> None:
    """Frames from the browser (webcam or screen) into a `push` stream.

    Client to server: binary messages, one JPEG each. Server to client (JSON): `ready`
    first (limits, whether a run takes the frames), then per frame `ack {seq}` or
    `rejected {seq, reason, detail}`, and the stream's `status` messages. Close codes:
    4401, 4403 (auth, as /ws/runs), 4404 unknown stream, 4400 not a push stream, 4409
    another producer is connected to this stream, 4408 nothing sent for push_ws_idle_s,
    4429 the producer does not read its acks, 1011 server error.
    """
    await ws.accept()
    state = ws.app.state
    store: Store = state.store
    async with store.unit_of_work() as uow:
        stream = await uow.streams.get(stream_id)
    if stream is None:
        await _close(ws, WS_CLOSE_NOT_FOUND, "unknown stream")
        return
    if stream.kind is not StreamKind.PUSH:
        await _close(ws, WS_CLOSE_BAD_REQUEST, f"a {stream.kind.value} stream takes no pushed frames")
        return
    producers: set[str] = state.push_producers
    if stream_id in producers:
        await _close(ws, WS_CLOSE_BUSY, "another producer is sending to this stream")
        return
    producers.add(stream_id)
    hub: PushHub = state.push_hub
    settings = state.settings
    session = PushSession(ws, stream_id=stream_id, hub=hub, idle_s=settings.push_ws_idle_s)
    bus: EventBus = state.bus
    tasks: list[asyncio.Task[None]] = []
    try:
        statuses = bus.subscribe(status_topic(stream_id), maxsize=SUBSCRIPTION_SIZE)
        limits = hub.limits
        session.emit(
            {
                "type": "ready",
                "stream_id": stream_id,
                "watching": hub.source(stream_id) is not None,
                "limits": {
                    "max_bytes": limits.max_bytes,
                    "max_fps": limits.max_fps,
                    "burst": limits.burst,
                    "max_width": limits.max_width,
                    "max_height": limits.max_height,
                    "idle_timeout_s": limits.idle_timeout_s,
                },
            }
        )
        receiver = asyncio.create_task(session.receive_loop(), name=f"openspan03-ws-push-recv-{stream_id}")
        tasks += [
            receiver,
            asyncio.create_task(session.process_loop(), name=f"openspan03-ws-push-check-{stream_id}"),
            asyncio.create_task(session.send_loop(), name=f"openspan03-ws-push-send-{stream_id}"),
            asyncio.create_task(session.status_loop(statuses), name=f"openspan03-ws-push-status-{stream_id}"),
        ]
        principal = _principal(ws)
        if principal is not None:
            ended = bus.subscribe(CREDENTIAL_ENDED_TOPIC, maxsize=SUBSCRIPTION_SIZE)
            watch = watch_credential(principal, state.auth, ended, label=f"push {stream_id}")
            tasks.append(asyncio.create_task(watch, name=f"openspan03-ws-push-auth-{stream_id}"))
        await _run_tasks(tasks, receiver)
    except CredentialEnded:
        await _close(ws, WS_CLOSE_UNAUTHORIZED)
    except PushIdle as exc:
        await _close(ws, WS_CLOSE_IDLE, str(exc))
    except SlowConsumer as exc:
        _log.info("ws push %s: slow consumer closed: %s", stream_id, exc)
        await _close(ws, WS_CLOSE_SLOW_CONSUMER)
    except WebSocketDisconnect:
        return
    except Exception:
        _log.exception("ws push %s failed", stream_id)
        await _close(ws, WS_CLOSE_INTERNAL)
    finally:
        producers.discard(stream_id)
        _log.info(
            "ws push %s: closed after %d frames (%d accepted, rejected %s)",
            stream_id, session.seq + 1, session.accepted, session.rejected,
        )  # fmt: skip


# --- /ws/preview/{run_id}: the analysis frames of a run (task 5.3) ------------------------------


class PreviewSession:
    """Sends, for each beat of the run, the JPEG the beat analysed (services/preview.py
    has the binary format). One-slot outbox: a frame not yet sent is replaced by the
    next (latest wins), so a slow client sees fewer frames, never old ones."""

    def __init__(
        self, ws: WebSocket, *, run_id: str, tap: PreviewTap, executors: Executors | None = None
    ) -> None:
        self.ws = ws
        self.executors = executors
        self.run_id = run_id
        self.tap = tap
        self.slot: PreviewFrame | None = None
        self.wake = asyncio.Event()
        self.sent = 0
        self.replaced = 0
        self.missing = 0

    async def pump(self, beats: Subscription) -> None:
        try:
            async for beat in beats:
                if not isinstance(beat, Beat):
                    continue
                frame = self.tap.frame(self.run_id, beat.t_ms)
                if frame is None:
                    self.missing += 1
                    continue
                if self.slot is not None:
                    self.replaced += 1
                self.slot = frame
                self.wake.set()
        finally:
            beats.close()

    async def send_loop(self) -> None:
        while True:
            await self.wake.wait()
            self.wake.clear()
            frame, self.slot = self.slot, None
            if frame is None:
                continue
            if self.executors is not None:  # a larger picture size is shrunk for the preview
                small = await self.executors.run_image(fit_preview, frame.jpeg)
                if small is not frame.jpeg:
                    frame = PreviewFrame(frame.t_ms, frame.wall_ms, small)
            try:
                async with asyncio.timeout(SEND_TIMEOUT_S):
                    await self.ws.send_bytes(encode_preview(frame))
            except TimeoutError:
                raise SlowConsumer(f"a send took over {SEND_TIMEOUT_S:g} s") from None
            self.sent += 1

    async def receive_loop(self) -> None:
        while True:
            message = await self.ws.receive()
            if message["type"] == "websocket.disconnect":
                return


@router.websocket("/ws/preview/{run_id}")
async def ws_preview(ws: WebSocket, run_id: str) -> None:
    """The frames the model sees, one binary message per beat: a 20-byte header (`OSPF`,
    t_ms and wall_ms as unsigned 64-bit big-endian), then the JPEG. Their `t_ms` equals
    the beats' on /ws/runs/{run_id}. Close codes as /ws/runs (4401 also when the session
    or token ends, 4404 unknown run, 4429 too slow)."""
    await ws.accept()
    state = ws.app.state
    store: Store = state.store
    streams: StreamManager = state.streams
    async with store.unit_of_work() as uow:
        run = await uow.runs.get(run_id) or live_run(streams, run_id)
    if run is None:
        await _close(ws, WS_CLOSE_NOT_FOUND, "unknown run")
        return
    tap: PreviewTap = state.preview
    bus: EventBus = state.bus
    session = PreviewSession(ws, run_id=run_id, tap=tap, executors=state.executors)
    tasks: list[asyncio.Task[None]] = []
    try:
        with tap.listen(run_id):
            beats = bus.subscribe(beat_topic(run_id), maxsize=SUBSCRIPTION_SIZE)
            receiver = asyncio.create_task(
                session.receive_loop(), name=f"openspan03-ws-preview-recv-{run_id}"
            )
            tasks += [
                receiver,
                asyncio.create_task(session.pump(beats), name=f"openspan03-ws-preview-pump-{run_id}"),
                asyncio.create_task(session.send_loop(), name=f"openspan03-ws-preview-send-{run_id}"),
            ]
            principal = _principal(ws)
            if principal is not None:
                ended = bus.subscribe(CREDENTIAL_ENDED_TOPIC, maxsize=SUBSCRIPTION_SIZE)
                watch = watch_credential(principal, state.auth, ended, label=f"preview {run_id}")
                tasks.append(asyncio.create_task(watch, name=f"openspan03-ws-preview-auth-{run_id}"))
            await _run_tasks(tasks, receiver)
    except CredentialEnded:
        await _close(ws, WS_CLOSE_UNAUTHORIZED)
    except SlowConsumer as exc:
        _log.info("ws preview %s: slow consumer closed: %s", run_id, exc)
        await _close(ws, WS_CLOSE_SLOW_CONSUMER)
    except WebSocketDisconnect:
        return
    except Exception:
        _log.exception("ws preview %s failed", run_id)
        await _close(ws, WS_CLOSE_INTERNAL)


@router.websocket("/ws/ping")
async def ws_ping(ws: WebSocket) -> None:
    """Diagnostic: answers each text message with "pong" (binary ones are ignored). Needs a
    session or token like every WebSocket, so it shows that WebSockets work end to end (proxy,
    server, auth); closes with 4401 when the session or token ends."""
    await ws.accept()

    async def echo() -> None:
        while True:
            message = await ws.receive()
            if message["type"] == "websocket.disconnect":
                return
            if message.get("text") is not None:
                await ws.send_text("pong")

    receiver = asyncio.create_task(echo(), name="openspan03-ws-ping")
    tasks = [receiver]
    principal = _principal(ws)
    if principal is not None:
        ended = ws.app.state.bus.subscribe(CREDENTIAL_ENDED_TOPIC, maxsize=SUBSCRIPTION_SIZE)
        watch = watch_credential(principal, ws.app.state.auth, ended, label="ping")
        tasks.append(asyncio.create_task(watch, name="openspan03-ws-ping-auth"))
    try:
        await _run_tasks(tasks, receiver)
    except CredentialEnded:
        await _close(ws, WS_CLOSE_UNAUTHORIZED)
    except WebSocketDisconnect:
        return
