"""Text vectors for notes that were written without one (finding F5).

A note written while the embedding service was away is stored without a text vector, and
search by meaning cannot find it. `VectorBackfill` finds such notes again and embeds them:

- It works from the database, not from memory: the work list is "notes (any level) with no
  vector of the current embedder", so it survives a restart and needs no queue.
- The same query handles a changed embedding model or size: vectors are tagged with the
  embedder that made them and never compared across embedders (ports.memory), so after a
  swap every older note counts as waiting and is embedded again with the new model. The old
  vectors stay (swapping back finds them) until their note expires. System status says how
  many of the waiting notes are that case (`waiting_after_model_change`).
- Bounded: one request per batch of `batch` notes (default 16), `pause_s` (default 1 s)
  between batches while work remains (so at most 16 notes a second), one batch in flight,
  newest notes first. Nothing waits: it checks again after `idle_s` (30 s); with the service
  unavailable it only polls its state every `unavailable_s` (5 s, no request); after a failed
  batch it waits `retry_first_s` (5 s), doubling up to `retry_max_s` (30 s), and the first
  success resets that.
- A failure it cannot cure by waiting (the embedding server's identity is refused: a name
  or vector size the app does not take) is `blocked`, with a reason code and a sentence that
  says what to set; it checks again every `retry_max_s`. Any failure logs its traceback once;
  while it repeats, each try is one short line.
- Off the live path: its own task, only network and database I/O (async); the text of the
  vectors is made in a worker thread by the repository. It never takes a scheduler slot of
  the fast or deep model.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from openspan03.clock import Clock, backoff_s
from openspan03.domain.memory import EmbedderId
from openspan03.errors import EmbedSizePinned, InferenceError, OpenSpan03Error
from openspan03.ports.memory import MemoryRepository, TextEmbedder

_log = logging.getLogger(__name__)

BackfillState = Literal["off", "idle", "working", "waiting_for_embedder", "backing_off", "blocked"]
# Why the backfill is not simply working (`BackfillStatus.reason`); None while it is.
REASON_UNAVAILABLE = "embedder_unavailable"  # the embedding service does not answer
REASON_EMBEDDER_ERROR = "embedder_error"  # a batch failed at the embedding service
REASON_DATABASE = "database_error"
REASON_IDENTITY = "embedder_identity_refused"  # a setting problem: waiting does not help
REASON_UNEXPECTED = "unexpected_error"  # a bug; the log has its traceback (once)


@dataclass(frozen=True, slots=True)
class BackfillConfig:
    enabled: bool = True
    batch: int = 16  # notes per embedding request
    pause_s: float = 1.0  # between batches while work remains
    idle_s: float = 30.0  # between checks when nothing waits
    unavailable_s: float = 5.0  # between polls while the embedder is not available
    retry_first_s: float = 5.0  # first wait after a failed batch; doubles
    retry_max_s: float = 30.0

    def __post_init__(self) -> None:
        if not 1 <= self.batch <= 256:
            raise ValueError("batch must be between 1 and 256")
        if min(self.pause_s, self.idle_s, self.unavailable_s, self.retry_first_s, self.retry_max_s) <= 0:
            raise ValueError("backfill intervals must be positive")
        if self.retry_max_s < self.retry_first_s:
            raise ValueError("retry_max_s must not be below retry_first_s")


@dataclass(frozen=True, slots=True)
class BackfillStatus:
    state: BackfillState
    reason: str | None  # a code (REASON_*) when it is not working; last_error says it in words
    embedder: str | None  # name and size of the model the vectors are made with, once known
    waiting: int | None  # notes still without a vector of it; None until it is known
    waiting_after_model_change: int | None  # the part of `waiting` that has vectors of another model
    embedded: int  # notes given a vector since the app started
    last_error: str | None
    last_at: datetime | None  # the last batch stored


class VectorBackfill:
    def __init__(
        self,
        repo: MemoryRepository,
        embedder: TextEmbedder | None,
        clock: Clock,
        config: BackfillConfig | None = None,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._repo = repo
        self._embedder = embedder
        self._clock = clock
        self.config = config or BackfillConfig()
        self._sleep = sleep
        self._state: BackfillState = "idle" if self.config.enabled else "off"
        self._identity: EmbedderId | None = None
        self._waiting: int | None = None
        self._other: int | None = None
        self._embedded = 0
        self._last_error: str | None = None
        self._reason: str | None = None
        self._logged: str | None = None  # the failure whose traceback was logged
        self._last_at: datetime | None = None
        self._failures = 0

    def status(self) -> BackfillStatus:
        ident = self._identity
        return BackfillStatus(
            state=self._state,
            reason=self._reason,
            embedder=ident.key if ident else None,
            waiting=self._waiting,
            waiting_after_model_change=self._other,
            embedded=self._embedded,
            last_error=self._last_error,
            last_at=self._last_at,
        )

    async def run(self) -> None:
        """Step after step until cancelled; a failing step is logged and retried with backoff."""
        if not self.config.enabled:
            return
        while True:
            try:
                delay = await self.step()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # a bug must not end the loop
                delay = self._failed(
                    f"unexpected error: {type(exc).__name__}: {exc}", REASON_UNEXPECTED, exc_info=exc
                )
            await self._sleep(delay)

    async def step(self) -> float:  # noqa: PLR0911 - one early return per outcome
        """One batch (or one check); returns the seconds to wait before the next."""
        cfg = self.config
        if self._embedder is None:
            self._state = "waiting_for_embedder"
            self._reason = REASON_UNAVAILABLE
            return cfg.idle_s
        try:
            identity = await self._embedder.identity()
        except EmbedSizePinned as exc:  # OPENSPAN03_EMBED_DIM and the server disagree
            return self._blocked_by_pin(exc)
        except InferenceError:
            identity = None
        except ValueError as exc:  # the name or size the server reports is refused
            return self._blocked(exc)
        if identity is None:
            self._state = "waiting_for_embedder"
            self._reason = REASON_UNAVAILABLE
            await self._recount()  # the notes written meanwhile show in the status
            return cfg.unavailable_s
        if identity != self._identity:
            self._identity = identity
            self._waiting = self._other = None  # counted again below
        try:
            notes = await self._repo.notes_without_vector(identity, limit=cfg.batch)
            if not notes:
                self._waiting, self._other = 0, 0
                self._state, self._failures, self._reason = "idle", 0, None
                self._logged = None
                return cfg.idle_s
            if self._waiting is None or self._waiting == 0:
                backlog = await self._repo.vector_backlog(identity)
                self._waiting, self._other = backlog.waiting, backlog.other_model
            self._state = "working"
            if self._reason in (REASON_UNAVAILABLE, REASON_IDENTITY):
                self._reason = None  # the cause is gone; a failed batch sets its own
            vectors = await self._embedder.embed_documents([n.text for n in notes])
            stored = await self._repo.add_note_vectors(
                [(n.id, v) for n, v in zip(notes, vectors, strict=True)]
            )
        except EmbedSizePinned as exc:
            return self._blocked_by_pin(exc)
        except InferenceError as exc:
            return self._failed(str(exc), REASON_EMBEDDER_ERROR)
        except OpenSpan03Error as exc:  # the database
            return self._failed(f"{type(exc).__name__}: {exc}", REASON_DATABASE)
        self._failures = 0
        self._last_error = self._reason = self._logged = None
        self._embedded += stored
        self._last_at = self._clock.now()
        self._waiting = max(0, (self._waiting or 0) - len(notes))
        self._other = min(self._other or 0, self._waiting)
        return cfg.pause_s

    async def _recount(self) -> None:
        """While the embedder is away: how many notes wait, for the model last seen (if any)."""
        if self._identity is None:
            return
        try:
            backlog = await self._repo.vector_backlog(self._identity)
        except OpenSpan03Error:
            return
        self._waiting, self._other = backlog.waiting, backlog.other_model

    def _blocked(self, exc: ValueError) -> float:
        """The embedding server's identity cannot be used: say so in words, check rarely."""
        self._state = "blocked"
        self._reason = REASON_IDENTITY
        self._last_error = (
            f"The embedding model cannot be identified ({exc}). Start the embedding server "
            "with --alias <model name> and check its vector size (docs/providers.md)."
        )[:300]
        self._log_failure(self._last_error, exc)
        return self.config.retry_max_s

    def _blocked_by_pin(self, exc: EmbedSizePinned) -> float:
        """The server's vectors are not the size this install pins: nothing can be embedded."""
        self._state = "blocked"
        self._reason = REASON_IDENTITY
        self._last_error = (
            f"The embedding server returns {exc.got}-wide vectors but this install pins the size to "
            f"{exc.pinned} (OPENSPAN03_EMBED_DIM). Point the embeddings provider at a model with "
            f"{exc.pinned}-wide vectors, or remove OPENSPAN03_EMBED_DIM and redeploy so the size is read "
            "from the server."
        )[:300]
        self._log_failure(self._last_error, exc)
        return self.config.retry_max_s

    def _failed(self, why: str, reason: str, *, exc_info: BaseException | None = None) -> float:
        self._state = "backing_off"
        self._reason = reason
        self._last_error = why[:300]
        delay = backoff_s(self.config.retry_first_s, self.config.retry_max_s, self._failures)
        self._failures += 1
        self._log_failure(f"{why}; trying again in {delay:.0f} s", exc_info)
        return delay

    def _log_failure(self, line: str, exc_info: BaseException | None) -> None:
        """The traceback of a failure once; the same failure again is one short line."""
        key = f"{self._reason}:{self._last_error}"
        if exc_info is not None and self._logged != key:
            self._logged = key
            _log.error("memory vector backfill: %s", line, exc_info=exc_info)
        else:
            _log.info("memory vector backfill: %s", line)
