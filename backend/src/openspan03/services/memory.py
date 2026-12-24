"""Memory services (plan 2.7): the note writer, the working context, answers from memory
and the event history of asks.

- `NoteWriter` (task 4.1), one per running stream: listens to the run's beats, events
  and scene samples on the bus, decides when to write (domain.memory.NoteTrigger),
  pins the keyframe, asks the deep model for `{text, entities}` and stores the note
  with its text vector (embed endpoint) and the keyframe's image vector (perception)
  when those endpoints are there. Work goes through a bounded queue (oldest dropped,
  counted) and a worker task per stream, so a slow or failing deep model never stalls
  the stream, and streams never wait on each other.
- `ContextBuilder` (task 4.3): the working context of the fast model's prompt, pushed
  through StreamRuntime.update_context at most every `refresh_s` and only when the
  text changes, so the cached prompt prefix stays byte-identical in between.
- `MemoryService.answer_from_memory` (task 4.6): hybrid retrieval, an evidence-bound
  prompt with numbered notes and up to four keyframes, the answer streamed in chunks
  with its citations; `NoEvidence` (memory.no_evidence) when nothing relevant is found.
- `event_history` (task 4.8): what an ask's stored events imply, so latched asks stay
  ON across restarts.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Final, Literal

from openspan03.adapters.inference.prompts_memory import (
    NOTE_SCHEMA,
    AnswerPrompt,
    EvidenceNote,
    NotePromptData,
    answer_messages,
    note_messages,
)
from openspan03.clock import Clock
from openspan03.domain.asks import AskSpec
from openspan03.domain.memory import (
    ContextConfig,
    EmbeddedVector,
    Note,
    NoteLevel,
    NoteTrigger,
    SceneSample,
    Trigger,
    TriggerConfig,
    TriggerReason,
    build_working_context,
    history_state,
    is_latched,
    parse_note_draft,
)
from openspan03.domain.models import Beat, Event, FrameRecord, RunMode, new_id
from openspan03.errors import (
    InferenceError,
    InferenceUnavailable,
    NoEvidence,
    NotFound,
    OpenSpan03Error,
    RateLimited,
)
from openspan03.ports.eventbus import EventBus, Subscription
from openspan03.ports.inference import ChatClient
from openspan03.ports.memory import ContextSink, ImageEmbedder, MemoryFilters, MemoryRepository, TextEmbedder
from openspan03.ports.repositories import Store
from openspan03.ports.storage import FrameStore, frame_key
from openspan03.services.executors import Executors
from openspan03.services.inference_scheduler import InferenceScheduler
from openspan03.services.memory_retrieval import MemoryHit, MemoryRetriever, RetrievalConfig, SearchReport
from openspan03.services.stream_runtime import (
    ASKS_CHANGED,
    DEEP,
    STATUS_TOPIC,
    TERMINAL,
    RunEvent,
    StreamStatus,
    beat_topic,
    events_topic,
    scene_topic,
    stable_id,
)

_log = logging.getLogger(__name__)

NOTES_TOPIC = "memory.notes"  # every stream's new notes and rollups


def notes_topic(stream_id: str) -> str:
    """New notes and rollups of one stream (a Note per message)."""
    return f"stream.{stream_id}.notes"


@dataclass(frozen=True, slots=True)
class MemoryConfig:
    trigger: TriggerConfig = field(default_factory=TriggerConfig)
    context: ContextConfig = field(default_factory=ContextConfig)
    context_refresh_s: float = 10.0
    queue_size: int = 8  # notes waiting per stream; more and the oldest is dropped
    note_timeout_s: float = 60.0
    # A note whose deep call could not reach the endpoint is sent again this many times, after
    # `note_retry_delay_s` (a pooled connection the server had closed, a restart, a busy moment).
    # A timeout or an answer that is no note is not repeated: it would only load the GPU again.
    note_retries: int = 1
    note_retry_delay_s: float = 3.0
    note_max_tokens: int = 200
    previous_keyframe: bool = True
    answer_candidates: int = 8  # evidence notes given to the deep model
    answer_keyframes: int = 4
    answer_max_tokens: int = 400
    listen_queue: int = 64  # bus messages a writer holds while it starts or is busy
    run_wait_s: float = 15.0  # a note waits this long for its run row (review M8)
    run_wait_first_s: float = 0.2  # first retry; doubles up to run_wait_max_s
    run_wait_max_s: float = 2.0
    max_concurrent_answers: int = 2  # answers from memory at once; more get 429 (review M3)
    max_concurrent_searches: int = 8  # searches at once (each embeds the query and scans); more: 429
    answer_timeout_s: float = 120.0
    end_drain_s: float = 20.0  # a run that ends waits this long for its notes in flight (a short file run)

    def __post_init__(self) -> None:
        if self.queue_size < 1:
            raise ValueError("queue_size must be >= 1")
        if not 0 <= self.answer_keyframes <= 4:
            raise ValueError("answer_keyframes must be between 0 and 4")


@dataclass(slots=True)
class MemoryDeps:
    repo: MemoryRepository
    bus: EventBus
    frame_store: FrameStore
    clock: Clock
    chat: Callable[[], ChatClient | None] = lambda: None  # the deep model, None while absent
    text_embedder: TextEmbedder | None = None
    image_embedder: ImageEmbedder | None = None
    store: Store | None = None  # asks (for their questions) and events
    scheduler: InferenceScheduler | None = None  # deep calls queue behind live escalations
    executors: Executors | None = None
    # The repository search and answers read through (the API's, with time limits); the
    # writers and the retention job use `repo`. None: `repo`.
    api_repo: MemoryRepository | None = None

    @property
    def search_repo(self) -> MemoryRepository:
        return self.api_repo or self.repo


# --- working context (task 4.3) ---------------------------------------------------------------


_QUOTED = re.compile(
    r'"[^"]{0,400}"'  # "..."
    r"|\u201c[^\u201d]{0,400}\u201d"  # curly double quotes
    r"|\u2018[^\u2019]{0,400}\u2019"  # curly single quotes
    r"|\u00ab[^\u00bb]{0,400}\u00bb"  # guillemets
    r"|(?<![\w'])'[^']{1,400}'(?![\w'])"  # '...' (not apostrophes: "driver's")
)
QUOTED_PLACEHOLDER = "[quoted text]"


def unquote(text: str) -> str:
    """Text with every quoted passage replaced by a placeholder."""
    return _QUOTED.sub(QUOTED_PLACEHOLDER, text)


class ContextBuilder:
    """Pushes the working context to `sink` when its text changes, at most every
    `refresh_s` seconds; a change that comes too early waits for tick()."""

    def __init__(
        self, sink: ContextSink, clock: Clock, *, refresh_s: float = 10.0, config: ContextConfig | None = None
    ) -> None:
        self._sink = sink
        self._clock = clock
        self._refresh_s = refresh_s
        self._config = config or ContextConfig()
        self._pushed: tuple[str, ...] | None = None
        self._pushed_at: float | None = None
        self._pending: tuple[str, ...] | None = None
        self.pushes = 0

    @property
    def lines(self) -> tuple[str, ...]:
        return self._pushed or ()

    def offer(self, *, rollup: str | None, notes: Sequence[str], states: Sequence[tuple[str, str]]) -> bool:
        """New inputs; True when the context was pushed now. Quoted text in notes (a sign or
        a screen the deep model read out) is replaced before it reaches the decision prompt
        (review L8): the fast model must not be steered by text in the frame."""
        lines = build_working_context(
            rollup=unquote(rollup) if rollup is not None else None,
            notes=[unquote(n) for n in notes],
            states=states,
            config=self._config,
        )
        if lines == self._pushed:
            self._pending = None
            return False
        self._pending = lines
        return self.tick()

    def tick(self) -> bool:
        """Push a waiting change once the interval has passed; True when pushed."""
        if self._pending is None:
            return False
        now = self._clock.monotonic()
        if self._pushed_at is not None and now - self._pushed_at < self._refresh_s:
            return False
        lines, self._pending = self._pending, None
        if lines == self._pushed:
            return False
        self._pushed, self._pushed_at = lines, now
        self.pushes += 1
        self._sink.update_context(lines)
        return True


# --- note writer (task 4.1) -------------------------------------------------------------------------


@dataclass(slots=True)
class NoteWriterStats:
    triggers: int = 0
    written: int = 0
    dropped: int = 0  # queue full: the oldest waiting note was dropped
    failed: int = 0  # deep model or database errors, invalid answers
    skipped_no_deep: int = 0
    no_frame: int = 0  # the frame was gone from the ring before it could be pinned
    merged: int = 0  # notes whose text equalled the previous note's: its span was extended, no new row
    skipped_nothing_new: int = 0  # the deep model said the frame shows nothing new: no row (see _write)
    retried: int = 0  # stores retried because the run row was not written yet
    deep_retries: int = 0  # deep calls sent again because the endpoint could not be reached
    without_text_vector: int = 0
    without_image_vector: int = 0

    def as_run_stats(self) -> dict[str, int]:
        """What a run's stats show of the notes (`notes_` keys beside the beat counters)."""
        return {
            "notes_written": self.written,
            "notes_merged": self.merged,
            "notes_skipped_nothing_new": self.skipped_nothing_new,
            "notes_dropped": self.dropped,
            "notes_failed": self.failed,
        }


@dataclass(frozen=True, slots=True)
class _Job:
    trigger: Trigger
    wall_time: datetime
    readings: tuple[tuple[str, str], ...]
    events: tuple[Mapping[str, str], ...]  # the events this note stands for (usually none or one)


class NoteWriter:
    def __init__(
        self,
        *,
        stream_id: str,
        run_id: str,
        questions: Mapping[str, str],
        deps: MemoryDeps,
        config: MemoryConfig | None = None,
        sink: ContextSink | None = None,
        live: bool = True,
    ) -> None:
        self.stream_id = stream_id
        self.run_id = run_id
        self.config = config or MemoryConfig()
        self.stats = NoteWriterStats()
        self._questions = dict(questions)
        self._deps = deps
        self._live = live
        self._trigger = NoteTrigger(self.config.trigger)
        self._context = (
            ContextBuilder(
                sink, deps.clock, refresh_s=self.config.context_refresh_s, config=self.config.context
            )
            if sink is not None
            else None
        )
        self._queue: deque[_Job] = deque(maxlen=self.config.queue_size)
        self._wake = asyncio.Event()
        self._idle = asyncio.Event()
        self._idle.set()
        self._ready = asyncio.Event()  # start() has loaded the context and runs the worker
        self._states: dict[str, str] = {}
        self._events: dict[str, Event] = {}
        self._recent: deque[str] = deque(maxlen=2)  # the stream's newest notes: the fast model's context
        # What the note prompt gets as "earlier": this run's own notes only. A new run's first note
        # given the last run's keyframe and notes (hours older, a different light) was told to say
        # what changed since it, and wrote "now visible in daylight" of the same night scene.
        self._earlier: deque[str] = deque(maxlen=2)
        self._last_note: tuple[str, str] | None = None  # (id, same-text key) of this run's newest note
        self._last_note_ms: int | None = None  # media time the newest note of this run reaches to
        self._rollup: str | None = None
        self._last_key: str | None = None
        self._last_wall: tuple[int, datetime] | None = None
        self._subs: list[Subscription] = []
        self._tasks: list[asyncio.Task[None]] = []
        self._load_questions: Callable[[], Awaitable[Mapping[str, str]]] | None = None
        self._questions_task: asyncio.Task[None] | None = None

    @property
    def queued(self) -> int:
        return len(self._queue)

    # --- lifecycle ---------------------------------------------------------------------

    async def start(self, questions: Callable[[], Awaitable[Mapping[str, str]]] | None = None) -> None:
        """Listen first, then load the context (earlier notes, rollup, ask questions): what
        the run publishes meanwhile waits in the subscriptions (review M8)."""
        bus = self._deps.bus
        listeners: list[tuple[str, Callable[[object], None]]] = [  # events first: a scene
            (events_topic(self.run_id), self._on_event),  # sample queued behind an event
            (beat_topic(self.run_id), self._on_beat),  # then acts on it
            (scene_topic(self.run_id), self._on_scene),
        ]
        subs = [
            (bus.subscribe(topic, maxsize=self.config.listen_queue), handler) for topic, handler in listeners
        ]
        self._subs.extend(sub for sub, _ in subs)
        self._load_questions = questions
        if questions is not None:
            self._questions.update(await questions())
        recent = await self._deps.repo.recent(self.stream_id, level=NoteLevel.SCENE, limit=2)
        self._recent.extend(n.text for n in reversed(recent))
        own = [n for n in recent if n.run_id == self.run_id]  # a resumed run, not an earlier one
        self._earlier.extend(n.text for n in reversed(own))
        if own:
            self._last_note_ms = own[0].end_ms
        if own and own[0].keyframe_id:
            paths = await self._deps.repo.keyframe_paths([own[0].keyframe_id])
            self._last_key = paths.get(own[0].keyframe_id)
        await self._load_rollup()
        for sub, handler in subs:
            self._tasks.append(
                asyncio.create_task(self._listen(sub, handler), name="openspan03-notes-listen")
            )
        self._tasks.append(asyncio.create_task(self._work(), name=f"openspan03-notes-{self.stream_id}"))
        self._ready.set()

    async def stop(self) -> None:
        for sub in self._subs:
            sub.close()
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._tasks.clear()
        self._subs.clear()
        self._events.clear()  # events still waiting for a note die with the writer

    async def drain(self) -> None:
        """Wait until the queue is empty and nothing is being written (tests, shutdown)."""
        await self._ready.wait()
        for _ in range(10):  # let the listeners hand over what the subscriptions hold
            await asyncio.sleep(0)
        while self._queue or not self._idle.is_set():
            await self._idle.wait()
            await asyncio.sleep(0)

    async def _listen(self, sub: Subscription, handler: Callable[[object], None]) -> None:
        async for message in sub:
            try:
                handler(message)
            except Exception:  # a bad message must not end the listener
                _log.exception("stream %s: note writer could not handle a message", self.stream_id)

    # --- inputs ------------------------------------------------------------------------

    def _on_scene(self, message: object) -> None:
        if not isinstance(message, SceneSample):
            return
        self._last_wall = (message.t_ms, message.wall_time)
        self._trigger.on_scene(message.t_ms, message.distance, changed=message.changed)
        trigger = self._trigger.poll(message.t_ms, self._deps.clock.monotonic())
        if trigger is not None:
            self._enqueue(trigger)
        if self._context is not None:
            self._context.tick()

    def _on_beat(self, message: object) -> None:
        if not isinstance(message, Beat):
            return
        states = {a.ask_id: a.state for a in message.asks if a.state is not None}
        if any(a not in self._questions for a in states) and self._load_questions is not None:
            self._refresh_questions()  # an ask joined the running stream (ask swap)
        if states != self._states:
            # An ask that leaves "unknown" is giving its first answer, not changing: on a still
            # scene it would otherwise make a "nothing changed" periodic note 60 s into every run.
            before = self._states
            if any(before.get(k) not in (None, "unknown") and before[k] != now for k, now in states.items()):
                self._trigger.on_state_change()
            self._states = states
            self._offer_context()

    def _on_event(self, message: object) -> None:
        if not isinstance(message, RunEvent):
            return
        event = message.event
        # Kept only until the trigger that carries its id fires (`_enqueue` takes it out). An event
        # the trigger does not take (its onset is inside the last event note's frame) never gets a
        # note of its own: forgetting it here keeps the dict as small as the notes still to come.
        self._events[event.id] = event
        if not self._trigger.on_event(event.start_ms, event.id):
            del self._events[event.id]

    def _refresh_questions(self) -> None:
        if self._questions_task is not None and not self._questions_task.done():
            return
        loader = self._load_questions
        assert loader is not None  # noqa: S101 - the caller checks

        async def load() -> None:
            with contextlib.suppress(OpenSpan03Error):
                self._questions.update(await loader())

        self._questions_task = asyncio.create_task(load(), name="openspan03-notes-questions")
        self._tasks.append(self._questions_task)

    def _readings(self) -> tuple[tuple[str, str], ...]:
        return tuple((self._questions.get(a, a), s) for a, s in self._states.items())

    def _offer_context(self) -> None:
        if self._context is not None:
            self._context.offer(rollup=self._rollup, notes=list(self._recent), states=self._readings())

    def _wall_at(self, t_ms: int) -> datetime:
        if self._last_wall is None:
            return self._deps.clock.now()
        last_t, last_wall = self._last_wall
        return last_wall - timedelta(milliseconds=last_t - t_ms)

    def _enqueue(self, trigger: Trigger) -> None:
        self.stats.triggers += 1
        events: list[Mapping[str, str]] = []
        for event_id in trigger.event_ids:
            if (event := self._events.pop(event_id, None)) is not None:
                question = self._questions.get(event.ask_id or "", event.ask_id or "")
                events.append(
                    {"question": question, "from": event.from_state or "", "to": event.to_state or ""}
                )
        if len(self._queue) == self._queue.maxlen:
            self.stats.dropped += 1  # deque(maxlen) drops the oldest
        self._queue.append(_Job(trigger, self._wall_at(trigger.t_ms), self._readings(), tuple(events)))
        self._wake.set()

    # --- worker ------------------------------------------------------------------------

    async def _work(self) -> None:
        while True:
            while not self._queue:
                self._idle.set()
                self._wake.clear()
                await self._wake.wait()
            self._idle.clear()
            job = self._queue.popleft()
            try:
                await self._write_with_retries(job)
            except asyncio.CancelledError:
                raise
            except (OpenSpan03Error, ValueError) as exc:
                self.stats.failed += 1
                _log.info("stream %s: note not written: %s", self.stream_id, exc)
            except Exception:
                self.stats.failed += 1
                _log.exception("stream %s: note writer failed", self.stream_id)

    async def _write_with_retries(self, job: _Job) -> None:
        for attempt in range(self.config.note_retries + 1):
            try:
                await self._write(job)
                return
            except InferenceUnavailable as exc:
                if attempt >= self.config.note_retries:
                    raise
                self.stats.deep_retries += 1
                _log.info("stream %s: note not written yet (%s); trying again", self.stream_id, exc)
                await self._deps.clock.sleep(self.config.note_retry_delay_s)

    async def _deep[T](self, fn: Callable[[], Awaitable[T]]) -> T:
        scheduler = self._deps.scheduler
        if scheduler is None:
            return await asyncio.wait_for(fn(), self.config.note_timeout_s)
        return await scheduler.submit(
            fn,
            stream=self.stream_id,
            endpoint=DEEP,
            live=False,
            deadline_s=self.config.note_timeout_s,
            kind="note",
        )

    async def _previous_frame(self) -> bytes | None:
        if not self.config.previous_keyframe or self._last_key is None:
            return None
        try:
            return await self._deps.frame_store.get(self._last_key)
        except NotFound:
            return None

    async def _write(self, job: _Job) -> None:
        chat = self._deps.chat()
        if chat is None:
            self.stats.skipped_no_deep += 1
            return
        t_ms = job.trigger.t_ms
        key = frame_key(self.run_id, t_ms)
        try:
            jpeg = await self._deps.frame_store.get(key)
        except NotFound:
            self.stats.no_frame += 1
            return
        data = NotePromptData(
            trigger=job.trigger.reason.value,
            time=job.wall_time.isoformat(timespec="seconds"),
            earlier_notes=tuple(self._earlier),
            readings=job.readings,
            event=job.events[0] if job.events else None,
            more_events=job.events[1:],
        )
        messages = note_messages(jpeg, await self._previous_frame(), data)
        answer = await self._deep(
            lambda: chat.complete(messages, max_tokens=self.config.note_max_tokens, json_schema=NOTE_SCHEMA)
        )
        draft = parse_note_draft(json.loads(answer))
        if draft.nothing_new and self._may_skip(job):
            # The model says there is nothing to remember (a still scene whose clock overlay ticked).
            # No row and nothing pinned; the writer's counters (and the run's stats) say so.
            self.stats.skipped_nothing_new += 1
            return
        same = _same_text_key(draft.text)
        # The model describes what it saw before in the same words: one note for it, its span
        # extended (the earlier keyframe stays its picture; an event pins its own frame).
        if (
            self._last_note is not None
            and self._last_note[1] == same
            and await self._deps.repo.extend_note(self._last_note[0], end_ms=t_ms, wall_end=job.wall_time)
        ):
            self.stats.merged += 1
            self._last_note_ms = t_ms
            return
        text_vector, image_vector = await asyncio.gather(
            self._text_vector(draft.text), self._image_vector(jpeg)
        )
        frame = FrameRecord(
            id=stable_id("frame", self.run_id, t_ms),
            run_id=self.run_id,
            t_media_ms=t_ms,
            wall_time=job.wall_time,
            path=key,
        )
        note = Note(
            id=new_id(),
            stream_id=self.stream_id,
            run_id=self.run_id,
            level=NoteLevel.SCENE,
            text=draft.text,
            entities=draft.entities,
            start_ms=t_ms,
            end_ms=t_ms,
            wall_start=job.wall_time,
            wall_end=job.wall_time,
            keyframe_id=frame.id,
            trigger=job.trigger.reason.value,
            created_at=self._deps.clock.now(),
        )
        await self._store(frame, image_vector, note, text_vector)
        # Pinned only now that a row points at the frame: a merged, dropped or failed note pins
        # nothing (there is no unpin, and a pinned frame no row points at is never removed on a
        # stream without retention_days).
        if not await self._deps.frame_store.pin(key):
            self.stats.no_frame += 1  # gone from the ring while the note was written
        self.stats.written += 1
        self._last_note = (note.id, same)
        self._last_note_ms = t_ms
        self._recent.append(note.text)
        self._earlier.append(note.text)
        self._last_key = key
        self._deps.bus.publish(notes_topic(self.stream_id), note)
        self._deps.bus.publish(NOTES_TOPIC, note)
        await self._load_rollup()
        self._offer_context()

    def _may_skip(self, job: _Job) -> bool:
        """A `nothing_new` note is dropped unless it is the run's first note, is tied to an event (a real
        transition), or is the sign of life that is due (nothing stored for `heartbeat_s` of media)."""
        if job.trigger.reason is TriggerReason.EVENT or self._last_note_ms is None:
            return False
        heartbeat_ms = self.config.trigger.heartbeat_s * 1000
        return not (heartbeat_ms > 0 and job.trigger.t_ms - self._last_note_ms >= heartbeat_ms)

    async def _store(
        self,
        frame: FrameRecord,
        image_vector: EmbeddedVector | None,
        note: Note,
        text_vector: EmbeddedVector | None,
    ) -> None:
        """Keyframe and note; a run row not written yet (a note in a run's first second
        comes before the persistence writer's first flush) is waited for with backoff."""
        delay = self.config.run_wait_first_s
        waited = 0.0
        while True:
            try:
                await self._deps.repo.put_keyframe(frame, image_vector)
                await self._deps.repo.add_note(note, text_vector)
                return
            except NotFound:
                if waited >= self.config.run_wait_s:
                    raise
            self.stats.retried += 1
            await asyncio.sleep(delay)
            waited += delay
            delay = min(delay * 2, self.config.run_wait_max_s)

    async def _text_vector(self, text: str) -> EmbeddedVector | None:
        embedder = self._deps.text_embedder
        try:
            if embedder is not None and await embedder.identity() is not None:
                return (await embedder.embed_documents([text]))[0]
        except (InferenceError, ValueError) as exc:
            # ValueError: the embedder's identity was refused (a name or size the domain rule
            # does not take). The note's text is kept either way; the backfill adds the vector.
            _log.info("stream %s: note stored without a text vector: %s", self.stream_id, exc)
        self.stats.without_text_vector += 1
        return None

    async def _image_vector(self, jpeg: bytes) -> EmbeddedVector | None:
        embedder = self._deps.image_embedder
        try:
            if embedder is not None and await embedder.identity() is not None:
                return await embedder.embed_image(jpeg)
        except (InferenceError, ValueError) as exc:
            _log.info("stream %s: keyframe stored without an image vector: %s", self.stream_id, exc)
        self.stats.without_image_vector += 1
        return None

    async def _load_rollup(self) -> None:
        for level in (NoteLevel.TEN_MINUTES, NoteLevel.HOUR, NoteLevel.DAY):
            latest = await self._deps.repo.recent(self.stream_id, level=level, limit=1)
            if latest:
                self._rollup = latest[0].text
                return


# --- answers from memory (task 4.6) --------------------------------------------------------------


def _same_text_key(text: str) -> str:
    """Two notes with this key equal say the same thing in the same words (case, spacing and
    the final punctuation aside)."""
    return " ".join(text.casefold().split()).rstrip(".!? ")


class MemoryBusy(RateLimited):
    """MemoryConfig.max_concurrent_answers answers are already streaming."""

    code = "memory.busy"
    title = "Too many answers from memory at once"
    expose = True


@dataclass(frozen=True, slots=True)
class Citation:
    n: int  # the number the answer cites, [n]
    note_id: str
    stream_id: str
    run_id: str | None
    level: int
    wall_start: datetime
    wall_end: datetime
    start_ms: int
    end_ms: int
    keyframe_id: str | None
    text: str
    keyframe_sent: bool  # the deep model saw this note's keyframe


@dataclass(slots=True)
class MemoryAnswer:
    citations: list[Citation]
    chunks: AsyncIterator[str]
    mode: Literal["model", "extractive"]


_LEVEL_NAMES = {0: "note", 1: "10-minute summary", 2: "hourly summary", 3: "daily summary"}


def _extractive(citations: Sequence[Citation], reason: str) -> str:
    lines = [f"{reason} The closest notes are:"]
    lines += [f"[{c.n}] {c.wall_start.isoformat(timespec='seconds')}: {c.text}" for c in citations]
    return "\n".join(lines)


class MemoryService:
    """What the routers and the app lifespan use: note writers per stream, search, answers."""

    def __init__(
        self,
        deps: MemoryDeps,
        config: MemoryConfig | None = None,
        *,
        contexts: Callable[[str], ContextSink | None] = lambda stream_id: None,
        retrieval: RetrievalConfig | None = None,
    ) -> None:
        self._deps = deps
        self.config = config or MemoryConfig()
        self._contexts = contexts
        self.retriever = MemoryRetriever(deps.search_repo, deps.text_embedder, deps.image_embedder, retrieval)
        self._writers: dict[str, NoteWriter] = {}
        self._status_locks: dict[str, asyncio.Lock] = {}  # one per stream: its statuses in order
        self._finishing: set[asyncio.Task[None]] = set()  # writers of ended runs, finishing their notes
        self._searching = 0  # searches running now (capped: MemoryConfig.max_concurrent_searches)
        self._answering = 0  # answers streaming now (capped: MemoryConfig.max_concurrent_answers)

    # --- note writers ------------------------------------------------------------------

    def writer(self, stream_id: str) -> NoteWriter | None:
        return self._writers.get(stream_id)

    def forget_stream(self, stream_id: str) -> None:
        """The stream was deleted: drop its status lock (a handler that holds it keeps its own reference)."""
        self._status_locks.pop(stream_id, None)

    def note_stats(self, stream_id: str, run_id: str) -> dict[str, int]:
        """The `notes_*` counters of a run's note writer, for the run's stats; none for another run."""
        writer = self._writers.get(stream_id)
        return writer.stats.as_run_stats() if writer is not None and writer.run_id == run_id else {}

    async def _questions(self, stream_id: str) -> dict[str, str]:
        if self._deps.store is None:
            return {}
        async with self._deps.store.unit_of_work() as uow:
            asks = await uow.asks.list_for_stream(stream_id)
        return {a.id: a.question for a in asks}

    async def attach(self, stream_id: str, run_id: str, *, live: bool = True) -> NoteWriter:
        """Start writing notes for a run (replaces the stream's previous writer). The
        writer subscribes before it loads anything (review M8)."""
        current = self._writers.get(stream_id)
        if current is not None and current.run_id == run_id:
            return current
        await self.detach(stream_id)
        writer = NoteWriter(
            stream_id=stream_id,
            run_id=run_id,
            questions={},
            deps=self._deps,
            config=self.config,
            sink=self._contexts(stream_id),
            live=live,
        )
        self._writers[stream_id] = writer
        try:
            await writer.start(questions=lambda: self._questions(stream_id))
        except BaseException:
            if self._writers.get(stream_id) is writer:
                del self._writers[stream_id]
            await writer.stop()
            raise
        return writer

    async def detach(self, stream_id: str) -> None:
        writer = self._writers.pop(stream_id, None)
        if writer is not None:
            await writer.stop()

    def _finish_later(self, writer: NoteWriter) -> None:
        """A run ended: let the notes already triggered or being written finish (a short file
        run ends before the deep model has answered), for at most `end_drain_s`, then stop."""

        async def finish() -> None:
            try:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(writer.drain(), self.config.end_drain_s)
            finally:
                await writer.stop()

        task = asyncio.create_task(finish(), name=f"openspan03-notes-finish-{writer.stream_id}")
        self._finishing.add(task)
        task.add_done_callback(self._finishing.discard)

    async def on_status(self, status: StreamStatus) -> None:
        """Follow the streams: a writer while a run is active, none once it ends. A stop
        for an ask change resumes the same run at once: its writer stays, queue and all."""
        if status.state in TERMINAL:
            current = self._writers.get(status.stream_id)
            if current is not None and current.run_id == status.run_id and status.reason != ASKS_CHANGED:
                self._writers.pop(status.stream_id, None)
                self._finish_later(current)
            return
        await self.attach(status.stream_id, status.run_id, live=status.mode is RunMode.LIVE)

    async def run(self) -> None:
        """Watch every stream's status on the bus until cancelled (start in the lifespan).
        Each stream's statuses are handled in order in their own task, so one slow
        stream does not hold up the others."""
        sub = self._deps.bus.subscribe(STATUS_TOPIC, maxsize=256)
        locks = self._status_locks
        tasks: set[asyncio.Task[None]] = set()

        async def handle(status: StreamStatus) -> None:
            async with locks.setdefault(status.stream_id, asyncio.Lock()):  # FIFO per stream
                try:
                    await self.on_status(status)
                except OpenSpan03Error as exc:
                    _log.warning("memory: stream %s: %s", status.stream_id, exc)

        try:
            async for status in sub:
                if isinstance(status, StreamStatus):
                    task = asyncio.create_task(handle(status), name=f"openspan03-memory-{status.stream_id}")
                    tasks.add(task)
                    task.add_done_callback(tasks.discard)
        finally:
            sub.close()
            for task in list(tasks):
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def aclose(self) -> None:
        for stream_id in list(self._writers):
            await self.detach(stream_id)
        if self._finishing:  # notes of ended runs get what is left of their time, then stop
            await asyncio.wait(self._finishing, timeout=self.config.end_drain_s + 1)
            for task in list(self._finishing):
                task.cancel()
            await asyncio.gather(*self._finishing, return_exceptions=True)

    # --- search and answers --------------------------------------------------------------

    async def search(self, query: str, filters: MemoryFilters, *, limit: int = 10) -> list[MemoryHit]:
        return await self.retriever.search(query, filters, limit=limit)

    async def search_report(
        self,
        query: str,
        filters: MemoryFilters,
        *,
        limit: int = 10,
        after: tuple[float, int, str] | None = None,
        per_source: int | None = None,
    ) -> SearchReport:
        """The hits and the method that answered (`semantic`, or `text` as the fallback)."""
        if self._searching >= self.config.max_concurrent_searches:
            raise MemoryBusy(
                f"{self.config.max_concurrent_searches} memory searches are already running", retry_after_s=2
            )
        self._searching += 1
        try:
            return await self.retriever.search_report(
                query, filters, limit=limit, after=after, per_source=per_source
            )
        finally:
            self._searching -= 1

    async def _keyframes(self, hits: Sequence[MemoryHit]) -> dict[str, bytes]:
        wanted = [h.note.keyframe_id for h in hits if h.note.keyframe_id][: self.config.answer_keyframes]
        paths = await self._deps.search_repo.keyframe_paths([w for w in wanted if w])
        out: dict[str, bytes] = {}
        for frame_id, path in paths.items():
            with contextlib.suppress(NotFound):
                out[frame_id] = await self._deps.frame_store.get(path)
        return out

    async def answer_from_memory(self, question: str, filters: MemoryFilters) -> MemoryAnswer:
        """Evidence-bound answer: raises NoEvidence before anything streams when search
        finds nothing above the evidence thresholds; otherwise the citations are known
        up front and `chunks` streams the deep model's answer (or, without the deep
        model, the evidence itself). The answer holds the deep slot through the
        InferenceScheduler; over the cap it raises MemoryBusy (429) (review M3)."""
        if self._answering >= self.config.max_concurrent_answers:
            raise MemoryBusy(
                f"{self.config.max_concurrent_answers} answers from memory are already running",
                retry_after_s=5,
            )
        self._answering += 1
        try:
            answer = await self._answer(question, filters)
        except BaseException:
            self._answering -= 1
            raise
        answer.chunks = self._release_after(answer.chunks)
        return answer

    async def _release_after(self, chunks: AsyncIterator[str]) -> AsyncIterator[str]:
        try:
            async for chunk in chunks:
                yield chunk
        finally:
            self._answering -= 1

    def _scheduled(self, make: Callable[[], AsyncIterator[str]]) -> AsyncIterator[str]:
        """A deep-model stream run as one scheduler job (background class): it waits for
        its turn behind live escalations and holds the deep slot until it ends."""
        scheduler = self._deps.scheduler
        if scheduler is None:
            return make()
        return _job_stream(scheduler, make, self.config.answer_timeout_s)

    async def _answer(self, question: str, filters: MemoryFilters) -> MemoryAnswer:
        hits = [
            h
            for h in await self.retriever.search(question, filters, limit=self.config.answer_candidates * 2)
            if h.evidence
        ]
        hits = hits[: self.config.answer_candidates]
        if not hits:
            raise NoEvidence("no note in memory matches the question")
        frames = await self._keyframes(hits)
        citations = [
            Citation(
                n=i,
                note_id=h.note.id,
                stream_id=h.note.stream_id,
                run_id=h.note.run_id,
                level=int(h.note.level),
                wall_start=h.note.wall_start,
                wall_end=h.note.wall_end,
                start_ms=h.note.start_ms,
                end_ms=h.note.end_ms,
                keyframe_id=h.note.keyframe_id,
                text=h.note.text,
                keyframe_sent=h.note.keyframe_id in frames,
            )
            for i, h in enumerate(hits, start=1)
        ]
        chat = self._deps.chat()
        if chat is None:
            return MemoryAnswer(
                citations, _once(_extractive(citations, "The deep model is not available.")), "extractive"
            )
        prompt = AnswerPrompt(
            question=question,
            notes=[
                EvidenceNote(
                    n=c.n,
                    time=c.wall_start.isoformat(timespec="seconds"),
                    stream=c.stream_id,
                    text=c.text,
                    kind=_LEVEL_NAMES.get(c.level, "note"),
                )
                for c in citations
            ],
            keyframes=[(c.n, frames[c.keyframe_id]) for c in citations if c.keyframe_id in frames],
        )
        messages = answer_messages(prompt)
        stream = self._scheduled(lambda: chat.stream(messages, max_tokens=self.config.answer_max_tokens))
        return MemoryAnswer(citations, self._guarded(stream, citations), "model")

    async def _guarded(self, chunks: AsyncIterator[str], citations: Sequence[Citation]) -> AsyncIterator[str]:
        sent = False
        try:
            async for chunk in chunks:
                sent = True
                yield chunk
        except InferenceError as exc:
            _log.info("memory answer: deep model failed: %s", exc)
            if sent:
                yield "\n[The answer was cut off: the deep model stopped answering.]"
            else:
                yield _extractive(citations, "The deep model did not answer.")


async def _once(text: str) -> AsyncIterator[str]:
    yield text


_DONE: Final = object()
ANSWER_STREAM: Final = "memory-answers"  # the scheduler's stream name for answers


async def _job_stream(
    scheduler: InferenceScheduler, make: Callable[[], AsyncIterator[str]], deadline_s: float
) -> AsyncIterator[str]:
    """Chunks of `make()` produced inside one scheduler job (it keeps the slot until done)."""
    chunks: asyncio.Queue[object] = asyncio.Queue(maxsize=64)

    async def job() -> None:
        async for chunk in make():
            await chunks.put(chunk)
        await chunks.put(_DONE)

    task = asyncio.create_task(
        scheduler.submit(job, stream=ANSWER_STREAM, endpoint=DEEP, live=False, deadline_s=deadline_s),
        name="openspan03-memory-answer",
    )
    try:
        while True:
            getter = asyncio.ensure_future(chunks.get())
            await asyncio.wait({getter, task}, return_when=asyncio.FIRST_COMPLETED)
            if not getter.done():
                getter.cancel()
                if task.exception() is not None:
                    raise task.exception()  # type: ignore[misc]
                while not chunks.empty():  # the job ended: what it left, then the end
                    item = chunks.get_nowait()
                    if item is _DONE:
                        return
                    yield str(item)
                return
            item = getter.result()
            if item is _DONE:
                return
            yield str(item)
    finally:
        if not task.done():
            task.cancel()
        with contextlib.suppress(BaseException):
            await task


# --- event history (task 4.8) ----------------------------------------------------------------------

MAX_HISTORY_RUNS = 200


async def event_history(
    store: Store,
    stream_id: str,
    asks: Sequence[tuple[str, AskSpec]],
    *,
    run_id: str | None = None,
    latched_only: bool = False,
    max_runs: int = MAX_HISTORY_RUNS,
) -> dict[str, str]:
    """The state each ask's stored events imply (domain.memory.history_state), over the
    stream's last `max_runs` runs, or one run. `latched_only`: only latched asks."""
    wanted = [(a, s) for a, s in asks if is_latched(s) or not latched_only]
    if not wanted:
        return {}
    async with store.unit_of_work() as uow:
        if run_id is not None:
            run_ids = [run_id]
        else:
            run_ids = [r.id for r in reversed((await uow.runs.list_for_stream(stream_id))[:max_runs])]
        # The newest change to each state says as much as all of them, and a run may hold weeks of them.
        events = await uow.events.latest_state_changes(run_ids, each_state=True)
    order = {rid: i for i, rid in enumerate(run_ids)}  # oldest run first: media time restarts with each run
    events.sort(key=lambda e: (order[e.run_id], e.start_ms, e.id))
    out: dict[str, str] = {}
    for ask_id, spec in wanted:
        state = history_state(spec, ask_id, events)
        if state is not None:
            out[ask_id] = state
    return out
