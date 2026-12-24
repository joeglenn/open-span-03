"""In-memory Store for tests: the same contract as PostgreSQL, without a database.

Each unit of work reads from a private copy of the tables and records its writes;
commit() applies the writes to the shared tables, so uncommitted writes are never
visible to other units of work.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Callable, Hashable, Iterable, Sequence
from datetime import datetime, timedelta
from types import TracebackType
from typing import Any, Self

from openspan03.domain.camera_templates import CameraTemplate, name_key
from openspan03.domain.models import (
    ApiToken,
    Ask,
    AuditEntry,
    Decision,
    DecisionBucket,
    Event,
    EventKind,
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
from openspan03.errors import Conflict, DatabaseUnavailable, NotFound
from openspan03.ports.repositories import (
    ApiTokenRepository,
    AskRepository,
    AuditLogRepository,
    CameraTemplateRepository,
    DecisionRepository,
    EventFeedRow,
    EventRepository,
    FrameRepository,
    LocalizationRepository,
    MemoryNoteRepository,
    OutboxRepository,
    RunRepository,
    SessionRepository,
    SettingsRepository,
    StreamRepository,
    UploadRepository,
    UserRepository,
    WebhookRepository,
)

_TABLES = (
    "streams",
    "uploads",
    "asks",
    "runs",
    "decisions",
    "events",
    "frames",
    "localizations",
    "run_trims",
    "notes",
    "users",
    "sessions",
    "tokens",
    "webhooks",
    "camera_templates",
    "outbox",
    "settings",
    "audit",
)
_DELETED = object()
_WORD = re.compile(r"\w+")

Tables = dict[str, dict[Hashable, Any]]


class _Tx:
    """Private working copy of the tables plus the list of writes to apply on commit."""

    def __init__(self, store: InMemoryStore) -> None:
        self._store = store
        self.work: Tables = {}
        self.changes: list[tuple[str, Hashable, Any]] = []
        self.reset()

    def reset(self) -> None:
        self.work = {name: dict(rows) for name, rows in self._store.tables.items()}
        self.changes = []

    def rows(self, table: str) -> Iterable[Any]:
        return self.work[table].values()

    def get(self, table: str, key: Hashable) -> Any:  # noqa: ANN401  # rows of every table share these helpers
        return self.work[table].get(key)

    def put(self, table: str, key: Hashable, value: Any) -> None:  # noqa: ANN401  # rows of every table share these helpers
        self.work[table][key] = value
        self.changes.append((table, key, value))

    def remove(self, table: str, key: Hashable) -> None:
        self.work[table].pop(key, None)
        self.changes.append((table, key, _DELETED))

    def remove_where(self, table: str, pred: Callable[[Any], bool]) -> int:
        keys = [k for k, v in self.work[table].items() if pred(v)]
        for k in keys:
            self.remove(table, k)
        return len(keys)

    def insert(self, table: str, key: Hashable, value: Any) -> None:  # noqa: ANN401  # rows of every table share these helpers
        if key in self.work[table]:
            raise Conflict(f"{table} {key} exists")
        self.put(table, key, value)

    def replace(self, table: str, key: Hashable, value: Any) -> None:  # noqa: ANN401  # rows of every table share these helpers
        if key not in self.work[table]:
            raise NotFound(f"{table} {key}")
        self.put(table, key, value)

    def require(self, table: str, key: Hashable) -> None:
        if key not in self.work[table]:
            raise NotFound(f"{table} {key}")

    def unique(self, table: str, attr: str, value: Any, own_key: Hashable) -> None:  # noqa: ANN401  # rows of every table share these helpers
        for key, row in self.work[table].items():
            if key != own_key and getattr(row, attr) == value:
                raise Conflict(f"{table}.{attr} must be unique")

    def drop(self, table: str, key: Hashable) -> None:
        self.require(table, key)
        self.remove(table, key)

    def commit(self) -> None:
        for table, key, value in self.changes:
            if value is _DELETED:
                self._store.tables[table].pop(key, None)
            else:
                self._store.tables[table][key] = value
        self.reset()

    # cascades (ON DELETE CASCADE in PostgreSQL)
    def delete_run(self, run_id: str) -> None:
        self.drop("runs", run_id)
        for table in ("decisions", "events", "frames", "localizations", "run_trims"):
            self.remove_where(table, lambda row: row.run_id == run_id)
        for key, row in list(self.work["notes"].items()):  # ON DELETE SET NULL
            if row.run_id == run_id:
                self.put("notes", key, row.model_copy(update={"run_id": None}))

    def delete_stream(self, stream_id: str) -> None:
        self.drop("streams", stream_id)
        self.remove_where("uploads", lambda row: row.stream_id == stream_id)
        self.remove_where("asks", lambda row: row.stream_id == stream_id)
        self.remove_where("notes", lambda row: row.stream_id == stream_id)
        for run in [r for r in self.rows("runs") if r.stream_id == stream_id]:
            self.delete_run(run.id)


def _in_window(t: int, start_ms: int, end_ms: int | None) -> bool:
    return t >= start_ms and (end_ms is None or t < end_ms)


def _majority(values: Iterable[str | None]) -> str | None:
    """The most frequent non-null value; a tie goes to the largest ("yes" over "no", "on"
    over "off", the higher count), as PostgreSQL's mode() WITHIN GROUP (ORDER BY x DESC)."""
    counts = Counter(v for v in values if v is not None)
    if not counts:
        return None
    best = max(counts.values())
    return max(v for v, n in counts.items() if n == best)


def _bucket_answer(rows: Sequence[Decision]) -> str | None:
    """None when most of the bucket abstained, else the majority answer."""
    abstained = sum(1 for d in rows if d.answer is None)
    return None if 2 * abstained > len(rows) else _majority(d.answer for d in rows)


def _bucket_state(rows: Sequence[Decision]) -> str | None:
    """A bucket with any beat ON is drawn ON (a short event stays visible zoomed out)."""
    return "on" if any(d.state == "on" for d in rows) else _majority(d.state for d in rows)


class _Uploads:
    def __init__(self, tx: _Tx) -> None:
        self._tx = tx

    async def add(self, upload: Upload) -> None:
        if upload.stream_id is not None:
            self._tx.require("streams", upload.stream_id)
        self._tx.insert("uploads", upload.id, upload)

    async def attach(self, upload_id: str, stream_id: str) -> None:
        upload: Upload | None = self._tx.get("uploads", upload_id)
        if upload is None:
            raise NotFound(f"upload {upload_id}")
        if upload.stream_id is not None:
            raise Conflict(f"upload {upload_id} already belongs to a stream")
        self._tx.require("streams", stream_id)
        self._tx.replace("uploads", upload_id, upload.model_copy(update={"stream_id": stream_id}))

    async def get(self, upload_id: str) -> Upload | None:
        result: Upload | None = self._tx.get("uploads", upload_id)
        return result

    async def get_for_stream(self, stream_id: str) -> Upload | None:
        return next((u for u in self._tx.rows("uploads") if u.stream_id == stream_id), None)

    async def get_for_streams(self, stream_ids: Sequence[str]) -> dict[str, Upload]:
        wanted = set(stream_ids)
        out: dict[str, Upload] = {}
        for u in sorted(self._tx.rows("uploads"), key=lambda u: u.id):
            if u.stream_id in wanted and u.stream_id not in out:
                out[u.stream_id] = u
        return out

    def _unattached(self, upload: Upload) -> bool:
        return upload.stream_id is None

    async def list_unattached(self, created_before: datetime, limit: int = 200) -> list[Upload]:
        found = [u for u in self._tx.rows("uploads") if self._unattached(u) and u.created_at < created_before]
        return sorted(found, key=lambda u: (u.created_at, u.id))[:limit]

    async def delete_unattached(self, upload_id: str) -> bool:
        upload: Upload | None = self._tx.get("uploads", upload_id)
        if upload is None or not self._unattached(upload):
            return False
        self._tx.drop("uploads", upload_id)
        return True

    async def delete(self, upload_id: str) -> None:
        self._tx.drop("uploads", upload_id)


class _Streams:
    def __init__(self, tx: _Tx) -> None:
        self._tx = tx

    async def add(self, stream: Stream) -> None:
        self._tx.unique("streams", "name", stream.name, stream.id)
        self._tx.insert("streams", stream.id, stream)

    async def get(self, stream_id: str, *, for_update: bool = False) -> Stream | None:
        result: Stream | None = self._tx.get("streams", stream_id)
        return result

    async def list_all(self) -> list[Stream]:
        return sorted(self._tx.rows("streams"), key=lambda s: (s.name, s.id))

    async def update(self, stream: Stream) -> None:
        self._tx.require("streams", stream.id)
        self._tx.unique("streams", "name", stream.name, stream.id)
        self._tx.replace("streams", stream.id, stream)

    async def delete(self, stream_id: str) -> None:
        self._tx.delete_stream(stream_id)


class _Asks:
    def __init__(self, tx: _Tx) -> None:
        self._tx = tx

    async def add(self, ask: Ask) -> None:
        self._tx.require("streams", ask.stream_id)
        self._tx.insert("asks", ask.id, ask)

    async def get(self, ask_id: str) -> Ask | None:
        result: Ask | None = self._tx.get("asks", ask_id)
        return result

    async def list_for_stream(self, stream_id: str) -> list[Ask]:
        rows = [a for a in self._tx.rows("asks") if a.stream_id == stream_id]
        return sorted(rows, key=lambda a: (a.position, a.id))

    async def list_for_streams(self, stream_ids: Sequence[str]) -> dict[str, list[Ask]]:
        return {sid: await self.list_for_stream(sid) for sid in stream_ids}

    async def update(self, ask: Ask) -> None:
        self._tx.replace("asks", ask.id, ask)

    async def delete(self, ask_id: str) -> None:
        self._tx.drop("asks", ask_id)


class _Runs:
    def __init__(self, tx: _Tx) -> None:
        self._tx = tx

    async def add(self, run: Run) -> None:
        self._tx.require("streams", run.stream_id)
        self._tx.insert("runs", run.id, run)

    async def get(self, run_id: str) -> Run | None:
        result: Run | None = self._tx.get("runs", run_id)
        return result

    async def list_for_stream(self, stream_id: str) -> list[Run]:
        rows = [r for r in self._tx.rows("runs") if r.stream_id == stream_id]
        return sorted(rows, key=lambda r: (r.started_at, r.id), reverse=True)

    async def latest_for_streams(self, stream_ids: Sequence[str]) -> dict[str, Run]:
        out: dict[str, Run] = {}
        for sid in stream_ids:
            runs = await self.list_for_stream(sid)
            if runs:
                out[sid] = runs[0]
        return out

    async def update(self, run: Run) -> None:
        self._tx.replace("runs", run.id, run)

    async def delete(self, run_id: str) -> None:
        self._tx.delete_run(run_id)

    async def trims(self, run_ids: Sequence[str]) -> dict[str, RunTrim]:
        out: dict[str, RunTrim] = {}
        for run_id in run_ids:
            mark: RunTrim | None = self._tx.get("run_trims", run_id)
            if mark is not None:
                out[run_id] = mark
        return out


class _Decisions:
    def __init__(self, tx: _Tx) -> None:
        self._tx = tx

    async def add_many(self, decisions: Sequence[Decision]) -> int:
        fresh: dict[tuple[str, str, int], Decision] = {}
        for d in decisions:
            self._tx.require("runs", d.run_id)
            self._tx.require("asks", d.ask_id)
            key = (d.run_id, d.ask_id, d.t_media_ms)
            if key not in fresh and self._tx.get("decisions", key) is None:
                fresh[key] = d
        for key, d in fresh.items():
            self._tx.put("decisions", key, d)
        return len(fresh)

    async def last_for_runs(self, run_ids: Sequence[str]) -> dict[str, list[Decision]]:
        return {rid: await self.last_for_run(rid) for rid in run_ids}

    async def last_for_run(self, run_id: str) -> list[Decision]:
        last: dict[str, Decision] = {}
        for d in self._tx.rows("decisions"):
            if d.run_id == run_id and (d.ask_id not in last or d.t_media_ms > last[d.ask_id].t_media_ms):
                last[d.ask_id] = d
        return [last[k] for k in sorted(last)]

    async def in_range(
        self,
        run_id: str,
        *,
        ask_id: str | None = None,
        start_ms: int = 0,
        end_ms: int | None = None,
        limit: int | None = None,
    ) -> list[Decision]:
        rows = [
            d
            for d in self._tx.rows("decisions")
            if d.run_id == run_id
            and (ask_id is None or d.ask_id == ask_id)
            and _in_window(d.t_media_ms, start_ms, end_ms)
        ]
        rows.sort(key=lambda d: (d.t_media_ms, d.ask_id))
        return rows if limit is None else rows[:limit]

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
        rows = await self.in_range(run_id, ask_id=ask_id, start_ms=start_ms, end_ms=end_ms)
        if descending:
            rows.reverse()
        if after is not None:
            rows = [
                d
                for d in rows
                if ((d.t_media_ms, d.ask_id) < after if descending else (d.t_media_ms, d.ask_id) > after)
            ]
        return rows[:limit]

    async def span(self, run_id: str) -> tuple[int, int] | None:
        times = [d.t_media_ms for d in self._tx.rows("decisions") if d.run_id == run_id]
        return (min(times), max(times)) if times else None

    async def buckets(
        self,
        run_id: str,
        *,
        bucket_ms: int,
        ask_id: str | None = None,
        start_ms: int = 0,
        end_ms: int | None = None,
    ) -> list[DecisionBucket]:
        groups: dict[tuple[int, str], list[Decision]] = {}
        for d in await self.in_range(run_id, ask_id=ask_id, start_ms=start_ms, end_ms=end_ms):
            index = (d.t_media_ms - start_ms) // bucket_ms
            groups.setdefault((start_ms + index * bucket_ms, d.ask_id), []).append(d)
        return [
            DecisionBucket(
                ask_id=ask,
                start_ms=start,
                first_ms=rows[0].t_media_ms,
                last_ms=rows[-1].t_media_ms,
                answer=_bucket_answer(rows),
                state=_bucket_state(rows),
                confidence=min(1.0, math.fsum(d.confidence for d in rows) / len(rows)),
                carried=any(d.carried for d in rows),
                abstained=any(d.answer is None for d in rows),
                count=len(rows),
            )
            for (start, ask), rows in sorted(groups.items())
        ]


class _Events:
    def __init__(self, tx: _Tx) -> None:
        self._tx = tx

    async def add(self, event: Event) -> None:
        self._tx.require("runs", event.run_id)
        if event.ask_id is not None:
            self._tx.require("asks", event.ask_id)
        self._tx.insert("events", event.id, event)

    async def put(self, event: Event) -> None:
        self._tx.require("runs", event.run_id)
        if event.ask_id is not None:
            self._tx.require("asks", event.ask_id)
        self._tx.put("events", event.id, self._keeping_ack(event))

    def _keeping_ack(self, event: Event) -> Event:
        """An acknowledgement is never undone by a later write of the event."""
        stored: Event | None = self._tx.get("events", event.id)
        if stored is not None and stored.acknowledged and not event.acknowledged:
            return event.model_copy(update={"acknowledged": True})
        return event

    async def get(self, event_id: str) -> Event | None:
        result: Event | None = self._tx.get("events", event_id)
        return result

    async def latest_state_changes(self, run_ids: Sequence[str], *, each_state: bool = False) -> list[Event]:
        wanted = set(run_ids)
        best: dict[tuple[str, ...], Event] = {}
        for e in self._tx.rows("events"):
            if e.run_id not in wanted or e.ask_id is None or e.kind is not EventKind.STATE_CHANGE:
                continue
            if e.confirmed is False or e.to_state is None:
                continue
            key = (e.run_id, e.ask_id, e.to_state) if each_state else (e.run_id, e.ask_id)
            if key not in best or (e.start_ms, e.id) > (best[key].start_ms, best[key].id):
                best[key] = e
        return [best[k] for k in sorted(best)]

    async def newest_changes(self, run_id: str, ask_id: str, *, limit: int) -> list[Event]:
        rows = [
            e
            for e in await self.list_for_run(run_id, ask_id=ask_id)
            if e.kind is EventKind.STATE_CHANGE and e.confirmed is not False and e.to_state is not None
        ]
        return rows[::-1][:limit]

    async def newest_alert(self, run_id: str, ask_id: str, *, start_ms: int = 0) -> Event | None:
        rows = await self.list_for_run(run_id, ask_id=ask_id, start_ms=start_ms)
        return next((e for e in reversed(rows) if e.kind is EventKind.ALERT), None)

    async def list_for_run(
        self, run_id: str, *, ask_id: str | None = None, start_ms: int = 0, end_ms: int | None = None
    ) -> list[Event]:
        rows = [
            e
            for e in self._tx.rows("events")
            if e.run_id == run_id
            and (ask_id is None or e.ask_id == ask_id)
            and _in_window(e.start_ms, start_ms, end_ms)
        ]
        return sorted(rows, key=lambda e: (e.start_ms, e.id))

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
        rows = await self.list_for_run(run_id, ask_id=ask_id, start_ms=start_ms, end_ms=end_ms)
        if after is not None:
            rows = [e for e in rows if (e.start_ms, e.id) > after]
        return rows[:limit]

    async def acknowledge(self, event_id: str) -> Event:
        event = await self.get(event_id)
        if event is None:
            raise NotFound(f"event {event_id}")
        event = event.model_copy(update={"acknowledged": True})
        self._tx.put("events", event_id, event)
        return event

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
        runs = {r.id: r for r in self._tx.rows("runs")}
        out: list[EventFeedRow] = []
        for e in self._tx.rows("events"):
            run = runs.get(e.run_id)
            if run is None:  # pragma: no cover  # the cascade removes them together
                continue
            at = run.started_at + timedelta(milliseconds=e.start_ms)
            if (
                (stream_ids and run.stream_id not in stream_ids)
                or (kinds and e.kind.value not in kinds)
                or (ask_id is not None and e.ask_id != ask_id)
                or (acknowledged is not None and e.acknowledged is not acknowledged)
                or (since is not None and at < since)
                or (until is not None and at >= until)
                or (before is not None and (at, e.id) >= before)
            ):
                continue
            out.append((e, run.stream_id, at))
        out.sort(key=lambda row: (row[2], row[0].id), reverse=True)
        return out[:limit]


class _Frames:
    def __init__(self, tx: _Tx) -> None:
        self._tx = tx

    async def add(self, frame: FrameRecord) -> None:
        self._tx.require("runs", frame.run_id)
        self._tx.insert("frames", frame.id, frame)

    async def put(self, frame: FrameRecord) -> None:
        self._tx.require("runs", frame.run_id)
        self._tx.put("frames", frame.id, frame)

    async def get(self, frame_id: str) -> FrameRecord | None:
        result: FrameRecord | None = self._tx.get("frames", frame_id)
        return result

    async def list_for_run(self, run_id: str) -> list[FrameRecord]:
        rows = [f for f in self._tx.rows("frames") if f.run_id == run_id]
        return sorted(rows, key=lambda f: (f.t_media_ms, f.id))

    async def nearest(self, run_id: str, t_media_ms: int) -> FrameRecord | None:
        rows = await self.list_for_run(run_id)
        return min(rows, key=lambda f: (abs(f.t_media_ms - t_media_ms), f.t_media_ms), default=None)

    async def delete(self, frame_id: str) -> None:
        self._tx.drop("frames", frame_id)


class _Localizations:
    def __init__(self, tx: _Tx) -> None:
        self._tx = tx

    async def add(self, localization: Localization) -> None:
        self._tx.require("runs", localization.run_id)
        self._tx.require("asks", localization.ask_id)
        self._tx.insert("localizations", localization.id, localization)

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
        rows = [
            x
            for x in self._tx.rows("localizations")
            if x.run_id == run_id
            and (ask_id is None or x.ask_id == ask_id)
            and _in_window(x.t_media_ms, start_ms, end_ms)
            and (after is None or (x.t_media_ms, x.ask_id, x.id) > after)
        ]
        return sorted(rows, key=lambda x: (x.t_media_ms, x.ask_id, x.id))[:limit]


def _cosine_distance(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return 1.0 - dot / (na * nb) if na and nb else 1.0


class _Notes:
    def __init__(self, tx: _Tx) -> None:
        self._tx = tx

    async def add(self, note: MemoryNote) -> None:
        self._tx.require("streams", note.stream_id)
        if note.run_id is not None:
            self._tx.require("runs", note.run_id)
        self._tx.insert("notes", note.id, note)

    async def get(self, note_id: str) -> MemoryNote | None:
        result: MemoryNote | None = self._tx.get("notes", note_id)
        return result

    def _scoped(self, stream_id: str | None) -> list[MemoryNote]:
        return [n for n in self._tx.rows("notes") if stream_id is None or n.stream_id == stream_id]

    async def list_for_stream(self, stream_id: str, *, level: int | None = None) -> list[MemoryNote]:
        rows = [n for n in self._scoped(stream_id) if level is None or n.level == level]
        return sorted(rows, key=lambda n: (n.start_ms, n.id))

    async def search_text(
        self, query: str, *, stream_id: str | None = None, limit: int = 10
    ) -> list[MemoryNote]:
        words = {w.lower() for w in _WORD.findall(query)}
        if not words:
            return []
        scored = []
        for n in self._scoped(stream_id):
            tokens = [w.lower() for w in _WORD.findall(n.text)]
            if words <= set(tokens):
                scored.append((-sum(tokens.count(w) for w in words) / len(tokens), n.id, n))
        scored.sort(key=lambda item: (item[0], item[1]))
        return [n for _, _, n in scored[:limit]]

    async def search_vector(
        self, embedding: Sequence[float], *, stream_id: str | None = None, limit: int = 10
    ) -> list[tuple[MemoryNote, float]]:
        scored = [
            (n, _cosine_distance(embedding, n.embedding))
            for n in self._scoped(stream_id)
            if n.embedding is not None
        ]
        scored.sort(key=lambda item: (item[1], item[0].id))
        return scored[:limit]

    async def delete(self, note_id: str) -> None:
        self._tx.drop("notes", note_id)


class _Users:
    def __init__(self, tx: _Tx) -> None:
        self._tx = tx

    async def add(self, user: User) -> None:
        self._tx.unique("users", "username", user.username, user.id)
        if user.is_admin and any(u.is_admin and u.id != user.id for u in self._tx.rows("users")):
            raise Conflict("users: there is already an admin")  # uq_users_single_admin
        self._tx.insert("users", user.id, user)

    async def get(self, user_id: str, *, for_update: bool = False) -> User | None:
        result: User | None = self._tx.get("users", user_id)
        return result

    async def get_by_username(self, username: str) -> User | None:
        return next((u for u in self._tx.rows("users") if u.username == username), None)

    async def count(self) -> int:
        return len(self._tx.work["users"])

    async def update(self, user: User) -> None:
        self._tx.require("users", user.id)
        self._tx.unique("users", "username", user.username, user.id)
        self._tx.replace("users", user.id, user)


class _Sessions:
    def __init__(self, tx: _Tx) -> None:
        self._tx = tx

    async def add(self, session: Session) -> None:
        self._tx.require("users", session.user_id)
        self._tx.insert("sessions", session.id, session)

    async def get(self, session_id: str) -> Session | None:
        result: Session | None = self._tx.get("sessions", session_id)
        return result

    async def update(self, session: Session) -> None:
        self._tx.replace("sessions", session.id, session)

    async def delete(self, session_id: str) -> None:
        self._tx.remove("sessions", session_id)

    async def delete_for_user(self, user_id: str) -> int:
        return self._tx.remove_where("sessions", lambda s: s.user_id == user_id)

    async def delete_for_user_except(self, user_id: str, keep_id: str) -> list[str]:
        ids = [str(k) for k, s in self._tx.work["sessions"].items() if s.user_id == user_id and k != keep_id]
        for k in ids:
            self._tx.remove("sessions", k)
        return ids

    async def delete_expired(self, now: datetime) -> int:
        return self._tx.remove_where("sessions", lambda s: s.expires_at <= now)


class _Tokens:
    def __init__(self, tx: _Tx) -> None:
        self._tx = tx

    async def add(self, token: ApiToken) -> None:
        self._tx.require("users", token.user_id)
        self._tx.unique("tokens", "token_hash", token.token_hash, token.id)
        self._tx.insert("tokens", token.id, token)

    async def get(self, token_id: str) -> ApiToken | None:
        result: ApiToken | None = self._tx.get("tokens", token_id)
        return result

    async def get_by_hash(self, token_hash: str) -> ApiToken | None:
        return next((t for t in self._tx.rows("tokens") if t.token_hash == token_hash), None)

    async def list_for_user(self, user_id: str) -> list[ApiToken]:
        rows = [t for t in self._tx.rows("tokens") if t.user_id == user_id]
        return sorted(rows, key=lambda t: (t.created_at, t.id))

    async def update(self, token: ApiToken) -> None:
        self._tx.require("tokens", token.id)
        self._tx.unique("tokens", "token_hash", token.token_hash, token.id)
        self._tx.replace("tokens", token.id, token)

    async def delete(self, token_id: str) -> None:
        self._tx.drop("tokens", token_id)


class _Webhooks:
    def __init__(self, tx: _Tx) -> None:
        self._tx = tx

    async def add(self, webhook: Webhook) -> None:
        self._tx.insert("webhooks", webhook.id, webhook)

    async def get(self, webhook_id: str) -> Webhook | None:
        result: Webhook | None = self._tx.get("webhooks", webhook_id)
        return result

    async def list_all(self) -> list[Webhook]:
        return sorted(self._tx.rows("webhooks"), key=lambda w: (w.name, w.id))

    async def update(self, webhook: Webhook) -> None:
        self._tx.replace("webhooks", webhook.id, webhook)

    async def delete(self, webhook_id: str) -> None:
        self._tx.drop("webhooks", webhook_id)
        self._tx.remove_where("outbox", lambda o: o.webhook_id == webhook_id)


class _CameraTemplates:
    def __init__(self, tx: _Tx) -> None:
        self._tx = tx

    def _unique(self, template: CameraTemplate) -> None:
        key = name_key(template.name)
        for row in self._tx.rows("camera_templates"):
            if row.id != template.id and name_key(row.name) == key:
                raise Conflict("camera template name must be unique")

    async def add(self, template: CameraTemplate) -> None:
        self._unique(template)
        self._tx.insert("camera_templates", template.id, template)

    async def get(self, template_id: str) -> CameraTemplate | None:
        result: CameraTemplate | None = self._tx.get("camera_templates", template_id)
        return result

    async def list_all(self) -> list[CameraTemplate]:
        return sorted(self._tx.rows("camera_templates"), key=lambda t: (t.name, t.id))

    async def count(self) -> int:
        return len(list(self._tx.rows("camera_templates")))

    async def update(self, template: CameraTemplate) -> None:
        self._tx.require("camera_templates", template.id)
        self._unique(template)
        self._tx.replace("camera_templates", template.id, template)

    async def delete(self, template_id: str) -> None:
        self._tx.drop("camera_templates", template_id)


class _Outbox:
    def __init__(self, tx: _Tx) -> None:
        self._tx = tx

    async def enqueue(self, item: OutboxItem) -> None:
        self._tx.require("webhooks", item.webhook_id)
        self._tx.insert("outbox", item.id, item)

    async def get(self, item_id: str) -> OutboxItem | None:
        result: OutboxItem | None = self._tx.get("outbox", item_id)
        return result

    async def due(self, now: datetime, *, limit: int = 50) -> list[OutboxItem]:
        rows = [
            o
            for o in self._tx.rows("outbox")
            if o.status is OutboxStatus.PENDING and o.next_attempt_at <= now
        ]
        rows.sort(key=lambda o: (o.next_attempt_at, o.id))
        return rows[:limit]

    async def update(self, item: OutboxItem) -> None:
        self._tx.replace("outbox", item.id, item)

    async def settle(self, item: OutboxItem, *, lease: datetime) -> bool:
        stored: OutboxItem | None = self._tx.get("outbox", item.id)
        if stored is None or stored.status is not OutboxStatus.PENDING or stored.next_attempt_at != lease:
            return False
        self._tx.replace("outbox", item.id, item)
        return True

    async def claim(self, now: datetime, *, lease_until: datetime, limit: int) -> list[OutboxItem]:
        claimed = [
            o.model_copy(update={"next_attempt_at": lease_until}) for o in await self.due(now, limit=limit)
        ]
        for item in claimed:
            self._tx.replace("outbox", item.id, item)
        return sorted(claimed, key=lambda o: (o.created_at, o.id))

    async def list_deliveries(
        self,
        *,
        webhook_id: str | None = None,
        status: OutboxStatus | None = None,
        before: tuple[datetime, str] | None = None,
        limit: int,
    ) -> list[OutboxItem]:
        rows = [
            o
            for o in self._tx.rows("outbox")
            if (webhook_id is None or o.webhook_id == webhook_id)
            and (status is None or o.status is status)
            and (before is None or (o.created_at, o.id) < before)
        ]
        rows.sort(key=lambda o: (o.created_at, o.id), reverse=True)
        return rows[:limit]

    async def requeue(self, item_id: str, now: datetime) -> OutboxItem:
        item: OutboxItem | None = self._tx.get("outbox", item_id)
        if item is None:
            raise NotFound(f"delivery {item_id}")
        if item.status is not OutboxStatus.FAILED:
            raise Conflict(f"delivery {item_id} is {item.status.value}, not failed")
        again = item.model_copy(
            update={"status": OutboxStatus.PENDING, "attempts": 0, "next_attempt_at": now}
        )
        self._tx.replace("outbox", item_id, again)
        return again

    async def requeue_failed(self, webhook_id: str, now: datetime) -> int:
        failed = [
            o
            for o in self._tx.rows("outbox")
            if o.webhook_id == webhook_id and o.status is OutboxStatus.FAILED
        ]
        for o in failed:
            await self.requeue(o.id, now)
        return len(failed)


class _Settings:
    def __init__(self, tx: _Tx) -> None:
        self._tx = tx

    async def get(self, key: str) -> Any | None:  # noqa: ANN401  # rows of every table share these helpers
        return self._tx.get("settings", key)

    async def set(self, key: str, value: Any) -> None:  # noqa: ANN401  # rows of every table share these helpers
        self._tx.put("settings", key, value)

    async def all(self) -> dict[str, Any]:
        return {str(k): v for k, v in self._tx.work["settings"].items()}

    async def delete(self, key: str) -> None:
        self._tx.remove("settings", key)


class _Audit:
    def __init__(self, tx: _Tx) -> None:
        self._tx = tx

    async def add(self, entry: AuditEntry) -> None:
        self._tx.insert("audit", entry.id, entry)

    async def list_recent(self, *, action: str | None = None, limit: int = 100) -> list[AuditEntry]:
        rows = [e for e in self._tx.rows("audit") if action is None or e.action == action]
        rows.sort(key=lambda e: (e.at, e.id), reverse=True)
        return rows[:limit]

    async def delete_before(self, cutoff: datetime) -> int:
        return self._tx.remove_where("audit", lambda e: e.at < cutoff)


class InMemoryUnitOfWork:
    def __init__(self, store: InMemoryStore) -> None:
        self._store = store
        self._tx = _Tx(store)
        tx = self._tx
        self.streams: StreamRepository = _Streams(tx)
        self.uploads: UploadRepository = _Uploads(tx)
        self.asks: AskRepository = _Asks(tx)
        self.runs: RunRepository = _Runs(tx)
        self.decisions: DecisionRepository = _Decisions(tx)
        self.events: EventRepository = _Events(tx)
        self.frames: FrameRepository = _Frames(tx)
        self.localizations: LocalizationRepository = _Localizations(tx)
        self.notes: MemoryNoteRepository = _Notes(tx)
        self.users: UserRepository = _Users(tx)
        self.sessions: SessionRepository = _Sessions(tx)
        self.tokens: ApiTokenRepository = _Tokens(tx)
        self.webhooks: WebhookRepository = _Webhooks(tx)
        self.camera_templates: CameraTemplateRepository = _CameraTemplates(tx)
        self.outbox: OutboxRepository = _Outbox(tx)
        self.settings: SettingsRepository = _Settings(tx)
        self.audit: AuditLogRepository = _Audit(tx)

    async def __aenter__(self) -> Self:
        if not self._store.healthy:
            raise DatabaseUnavailable("in-memory store marked unhealthy")
        self._tx.reset()
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        await self.rollback()

    async def commit(self) -> None:
        self._tx.commit()

    async def rollback(self) -> None:
        self._tx.reset()


class InMemoryStore:
    def __init__(self) -> None:
        self.tables: Tables = {name: {} for name in _TABLES}
        self.healthy = True  # set False to make ping() and every unit of work fail (database down)

    def unit_of_work(self) -> InMemoryUnitOfWork:
        return InMemoryUnitOfWork(self)

    async def ping(self) -> None:
        if not self.healthy:
            raise ConnectionError("in-memory store marked unhealthy")

    async def close(self) -> None:
        return None
