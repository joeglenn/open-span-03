"""Repository and Unit of Work ports: one repository per aggregate of plan 2.9.

Rules every implementation follows (checked by tests/contract/suites/repositories.py):
- Reads of a missing id return None; update/delete of a missing id raise NotFound.
- Adding a record whose id (or unique name) exists raises Conflict.
- Adding a record whose parent does not exist raises NotFound.
- The runtime's writes are idempotent, so a replay after a crash adds nothing twice:
  `decisions.add_many` skips rows whose (run_id, ask_id, t_media_ms) exists, and
  `events.put` / `frames.put` insert or replace by id.
- Deleting a stream deletes its asks, runs, notes and upload row; deleting a run deletes its
  decisions, events, frames and localizations.
- Nothing is visible to other units of work before commit(); leaving the block
  without commit() rolls back. A failed write leaves the unit of work usable.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from types import TracebackType
from typing import Any, Protocol, Self, runtime_checkable

from openspan03.domain.camera_templates import CameraTemplate
from openspan03.domain.models import (
    ApiToken,
    Ask,
    AuditEntry,
    Decision,
    DecisionBucket,
    Event,
    FrameRecord,
    Localization,
    MemoryNote,
    OutboxItem,
    OutboxStatus,
    Run,
    Session,
    Stream,
    Upload,
    User,
    Webhook,
)
from openspan03.domain.retention import RunTrim

# One row of the cross-stream event feed: the event, its stream id, and when it happened
# (the run's start plus the event's media time).
type EventFeedRow = tuple[Event, str, datetime]


class StreamRepository(Protocol):
    async def add(self, stream: Stream) -> None: ...
    async def get(self, stream_id: str, *, for_update: bool = False) -> Stream | None:
        """`for_update`: the row is locked until the unit of work ends (read-modify-write)."""
        ...

    async def list_all(self) -> list[Stream]:
        """Ordered by name."""
        ...

    async def update(self, stream: Stream) -> None: ...
    async def delete(self, stream_id: str) -> None: ...


class AskRepository(Protocol):
    async def add(self, ask: Ask) -> None: ...
    async def get(self, ask_id: str) -> Ask | None: ...
    async def list_for_stream(self, stream_id: str) -> list[Ask]:
        """Ordered by position, then id."""
        ...

    async def list_for_streams(self, stream_ids: Sequence[str]) -> dict[str, list[Ask]]:
        """One query for many streams: each stream's asks in position order (every id is a key)."""
        ...

    async def update(self, ask: Ask) -> None: ...
    async def delete(self, ask_id: str) -> None: ...


class RunRepository(Protocol):
    async def add(self, run: Run) -> None: ...
    async def get(self, run_id: str) -> Run | None: ...
    async def list_for_stream(self, stream_id: str) -> list[Run]:
        """Newest first."""
        ...

    async def latest_for_streams(self, stream_ids: Sequence[str]) -> dict[str, Run]:
        """One query for many streams: the newest run of each (streams without a run are left out)."""
        ...

    async def update(self, run: Run) -> None: ...
    async def delete(self, run_id: str) -> None: ...

    async def trims(self, run_ids: Sequence[str]) -> dict[str, RunTrim]:
        """Where each run's kept history starts, for the runs retention has trimmed (table
        run_trims, domain.retention); runs that keep everything are left out."""
        ...


class DecisionRepository(Protocol):
    async def add_many(self, decisions: Sequence[Decision]) -> int:
        """Insert; rows whose (run_id, ask_id, t_media_ms) exists, in the table or earlier in
        the batch, are skipped. Returns how many were inserted."""
        ...

    async def last_for_run(self, run_id: str) -> list[Decision]:
        """The latest decision (highest t_media_ms) of every ask of the run, by ask_id."""
        ...

    async def last_for_runs(self, run_ids: Sequence[str]) -> dict[str, list[Decision]]:
        """`last_for_run` for many runs in one query (every id is a key)."""
        ...

    async def in_range(
        self,
        run_id: str,
        *,
        ask_id: str | None = None,
        start_ms: int = 0,
        end_ms: int | None = None,
        limit: int | None = None,
    ) -> list[Decision]:
        """start_ms <= t_media_ms < end_ms, ordered by t_media_ms then ask_id."""
        ...

    async def page(
        self,
        run_id: str,
        *,
        ask_id: str | None = None,
        start_ms: int = 0,
        end_ms: int | None = None,
        after: tuple[int, str] | None = None,
        limit: int,
        descending: bool = False,
    ) -> list[Decision]:
        """Like in_range, from the first row whose (t_media_ms, ask_id) comes after `after`
        (keyset paging: pass the last row of the previous page). `descending`: newest first, and
        `after` then means the rows before it."""
        ...

    async def span(self, run_id: str) -> tuple[int, int] | None:
        """(first, last) t_media_ms of the run's decisions; None when it has none."""
        ...

    async def buckets(
        self,
        run_id: str,
        *,
        bucket_ms: int,
        ask_id: str | None = None,
        start_ms: int = 0,
        end_ms: int | None = None,
    ) -> list[DecisionBucket]:
        """Decisions in [start_ms, end_ms) summarised per ask and per bucket of `bucket_ms`
        (bucket i starts at start_ms + i * bucket_ms); empty buckets are left out.
        Ordered by start_ms then ask_id."""
        ...


class EventRepository(Protocol):
    async def add(self, event: Event) -> None: ...
    async def put(self, event: Event) -> None:
        """Insert, or replace the event with the same id."""
        ...

    async def get(self, event_id: str) -> Event | None: ...
    async def list_for_run(
        self, run_id: str, *, ask_id: str | None = None, start_ms: int = 0, end_ms: int | None = None
    ) -> list[Event]:
        """Events starting in [start_ms, end_ms), ordered by start_ms then id."""
        ...

    async def page(
        self,
        run_id: str,
        *,
        ask_id: str | None = None,
        start_ms: int = 0,
        end_ms: int | None = None,
        after: tuple[int, str] | None = None,
        limit: int,
    ) -> list[Event]:
        """Like list_for_run, after the (start_ms, id) of the previous page's last event."""
        ...

    async def acknowledge(self, event_id: str) -> Event:
        """Mark the event as seen, change nothing else, and return it as stored."""
        ...

    async def latest_state_changes(self, run_ids: Sequence[str], *, each_state: bool = False) -> list[Event]:
        """In one query: per (run, ask) the newest `state_change` event the deep model did not
        reject (`confirmed` is not false) and that names a state (`to_state`): the ask
        is in that state, since `start_ms`. `each_state`: the newest one to each state instead."""
        ...

    async def newest_changes(self, run_id: str, ask_id: str, *, limit: int) -> list[Event]:
        """The ask's newest `limit` standing changes in the run (as in `latest_state_changes`),
        newest first by (start_ms, id)."""
        ...

    async def newest_alert(self, run_id: str, ask_id: str, *, start_ms: int = 0) -> Event | None:
        """The ask's newest `alert` in the run that starts at `start_ms` or later."""
        ...

    async def feed(
        self,
        *,
        stream_ids: Sequence[str] = (),
        kinds: Sequence[str] = (),
        ask_id: str | None = None,
        acknowledged: bool | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        before: tuple[datetime, str] | None = None,
        limit: int,
    ) -> list[EventFeedRow]:
        """Events of every stream, newest first by (at, id), where `at` is the run's start
        plus the event's media time (wall clock for live runs). Filters: any of the
        streams / kinds (empty: all), `since <= at < until`, keyset `(at, id) < before`."""
        ...


class FrameRepository(Protocol):
    async def add(self, frame: FrameRecord) -> None: ...
    async def put(self, frame: FrameRecord) -> None:
        """Insert, or replace the frame record with the same id."""
        ...

    async def get(self, frame_id: str) -> FrameRecord | None: ...
    async def list_for_run(self, run_id: str) -> list[FrameRecord]:
        """Ordered by t_media_ms."""
        ...

    async def nearest(self, run_id: str, t_media_ms: int) -> FrameRecord | None:
        """The run's kept frame closest in time to t_media_ms (a tie: the earlier one)."""
        ...

    async def delete(self, frame_id: str) -> None: ...


class UploadRepository(Protocol):
    """Uploaded files; a row is deleted with its stream."""

    async def add(self, upload: Upload) -> None: ...
    async def get(self, upload_id: str) -> Upload | None: ...
    async def get_for_stream(self, stream_id: str) -> Upload | None: ...
    async def get_for_streams(self, stream_ids: Sequence[str]) -> dict[str, Upload]:
        """One query for many streams (streams without an upload are left out)."""
        ...

    async def attach(self, upload_id: str, stream_id: str) -> None:
        """Give the upload to a stream. NotFound for an unknown upload or stream;
        Conflict when the upload already belongs to a stream."""
        ...

    async def delete(self, upload_id: str) -> None:
        """Remove the row (the caller removes the file). NotFound when missing."""
        ...

    async def list_unattached(self, created_before: datetime, limit: int = 200) -> list[Upload]:
        """Uploads no stream uses, created before `created_before`, oldest first."""
        ...

    async def delete_unattached(self, upload_id: str) -> bool:
        """Remove the row only if no stream uses it now (one statement, so an
        attach in between wins); False when it is used or gone."""
        ...


class LocalizationRepository(Protocol):
    async def add(self, localization: Localization) -> None: ...
    async def list_for_run(
        self,
        run_id: str,
        *,
        ask_id: str | None = None,
        start_ms: int = 0,
        end_ms: int | None = None,
        after: tuple[int, str, str] | None = None,
        limit: int | None = None,
    ) -> list[Localization]:
        """start_ms <= t_media_ms < end_ms, ordered by t_media_ms, ask_id, id; at most `limit`
        rows after the (t_media_ms, ask_id, id) `after` of the previous page's last row."""
        ...


class MemoryNoteRepository(Protocol):
    async def add(self, note: MemoryNote) -> None: ...
    async def get(self, note_id: str) -> MemoryNote | None: ...
    async def list_for_stream(self, stream_id: str, *, level: int | None = None) -> list[MemoryNote]:
        """Ordered by start_ms then id."""
        ...

    async def search_text(
        self, query: str, *, stream_id: str | None = None, limit: int = 10
    ) -> list[MemoryNote]:
        """Notes containing every word of the query (full-text match), best first."""
        ...

    async def search_vector(
        self, embedding: Sequence[float], *, stream_id: str | None = None, limit: int = 10
    ) -> list[tuple[MemoryNote, float]]:
        """Notes with an embedding, nearest first, with their cosine distance."""
        ...

    async def delete(self, note_id: str) -> None: ...


class UserRepository(Protocol):
    async def add(self, user: User) -> None: ...
    async def get(self, user_id: str, *, for_update: bool = False) -> User | None:
        """With `for_update` the row stays locked until the unit of work ends."""
        ...

    async def get_by_username(self, username: str) -> User | None: ...
    async def count(self) -> int: ...
    async def update(self, user: User) -> None: ...


class SessionRepository(Protocol):
    async def add(self, session: Session) -> None: ...
    async def get(self, session_id: str) -> Session | None: ...
    async def update(self, session: Session) -> None: ...
    async def delete(self, session_id: str) -> None:
        """Unknown ids are ignored (logout is idempotent)."""
        ...

    async def delete_for_user(self, user_id: str) -> int: ...
    async def delete_for_user_except(self, user_id: str, keep_id: str) -> list[str]:
        """End every session of the user but `keep_id`; returns the ids that were deleted."""
        ...

    async def delete_expired(self, now: datetime) -> int: ...


class ApiTokenRepository(Protocol):
    async def add(self, token: ApiToken) -> None: ...
    async def get(self, token_id: str) -> ApiToken | None: ...
    async def get_by_hash(self, token_hash: str) -> ApiToken | None: ...
    async def list_for_user(self, user_id: str) -> list[ApiToken]:
        """Oldest first."""
        ...

    async def update(self, token: ApiToken) -> None: ...
    async def delete(self, token_id: str) -> None: ...


class CameraTemplateRepository(Protocol):
    """The user's own camera templates (the built-in ones are code, not rows). Names are unique
    per install, ignoring case and spacing: a second one with the same name is `Conflict`."""

    async def add(self, template: CameraTemplate) -> None: ...
    async def get(self, template_id: str) -> CameraTemplate | None: ...
    async def list_all(self) -> list[CameraTemplate]:
        """Ordered by name, then id."""
        ...

    async def count(self) -> int: ...
    async def update(self, template: CameraTemplate) -> None: ...
    async def delete(self, template_id: str) -> None: ...


class WebhookRepository(Protocol):
    async def add(self, webhook: Webhook) -> None: ...
    async def get(self, webhook_id: str) -> Webhook | None: ...
    async def list_all(self) -> list[Webhook]:
        """Ordered by name."""
        ...

    async def update(self, webhook: Webhook) -> None: ...
    async def delete(self, webhook_id: str) -> None: ...


class OutboxRepository(Protocol):
    async def enqueue(self, item: OutboxItem) -> None: ...
    async def get(self, item_id: str) -> OutboxItem | None: ...
    async def due(self, now: datetime, *, limit: int = 50) -> list[OutboxItem]:
        """Pending items with next_attempt_at <= now, oldest next_attempt_at first."""
        ...

    async def update(self, item: OutboxItem) -> None: ...

    async def settle(self, item: OutboxItem, *, lease: datetime) -> bool:
        """Store the result of a delivery, only if the caller still holds the claim: the item
        is pending and its `next_attempt_at` is still the `lease` the claim set. False when
        another dispatcher took the item over after the lease expired (or it was requeued or
        settled meanwhile): the older result is dropped, never overwrites the newer one."""
        ...

    async def claim(self, now: datetime, *, lease_until: datetime, limit: int) -> list[OutboxItem]:
        """Take up to `limit` due items: their next_attempt_at moves to `lease_until`, in this
        transaction. Safe with several processes: an item another transaction is claiming is
        skipped (PostgreSQL: FOR UPDATE SKIP LOCKED), never returned twice."""
        ...

    async def list_deliveries(
        self,
        *,
        webhook_id: str | None = None,
        status: OutboxStatus | None = None,
        before: tuple[datetime, str] | None = None,
        limit: int,
    ) -> list[OutboxItem]:
        """Newest first by (created_at, id); keyset `(created_at, id) < before`."""
        ...

    async def requeue(self, item_id: str, now: datetime) -> OutboxItem:
        """A failed item back to pending: attempts 0, due now. NotFound; Conflict if not failed."""
        ...

    async def requeue_failed(self, webhook_id: str, now: datetime) -> int:
        """Every failed item of the webhook back to pending; returns how many."""
        ...


class SettingsRepository(Protocol):
    async def get(self, key: str) -> Any | None:  # noqa: ANN401  # JSON values
        ...

    async def set(self, key: str, value: Any) -> None:  # noqa: ANN401  # settings values are arbitrary JSON
        ...

    async def all(self) -> dict[str, Any]: ...
    async def delete(self, key: str) -> None:
        """Unknown keys are ignored."""
        ...


class AuditLogRepository(Protocol):
    async def add(self, entry: AuditEntry) -> None: ...
    async def list_recent(self, *, action: str | None = None, limit: int = 100) -> list[AuditEntry]:
        """Newest first."""
        ...

    async def delete_before(self, cutoff: datetime) -> int:
        """Delete entries older than `cutoff` (retention); returns how many."""
        ...


@runtime_checkable
class UnitOfWork(Protocol):
    """One transaction across all repositories: `async with store.unit_of_work() as uow:`."""

    streams: StreamRepository
    uploads: UploadRepository
    asks: AskRepository
    runs: RunRepository
    decisions: DecisionRepository
    events: EventRepository
    frames: FrameRepository
    localizations: LocalizationRepository
    notes: MemoryNoteRepository
    users: UserRepository
    sessions: SessionRepository
    tokens: ApiTokenRepository
    webhooks: WebhookRepository
    camera_templates: CameraTemplateRepository
    outbox: OutboxRepository
    settings: SettingsRepository
    audit: AuditLogRepository

    async def __aenter__(self) -> Self: ...
    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        """Rolls back whatever was not committed."""
        ...

    async def commit(self) -> None: ...
    async def rollback(self) -> None: ...


@runtime_checkable
class Store(Protocol):
    """The persistence backend: hands out units of work and reports its health."""

    def unit_of_work(self) -> UnitOfWork: ...

    async def ping(self) -> None:
        """Return when the store answers; raise any exception when it does not."""
        ...

    async def close(self) -> None: ...
