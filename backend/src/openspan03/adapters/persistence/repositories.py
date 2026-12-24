"""PostgreSQL repositories and Unit of Work (implement openspan03.ports.repositories)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from concurrent.futures import Executor
from datetime import datetime
from types import TracebackType
from typing import Any, Self

from sqlalchemy import (
    BigInteger,
    Double,
    Select,
    Table,
    case,
    cast,
    delete,
    event,
    func,
    insert,
    literal,
    literal_column,
    null,
    or_,
    select,
    text,
    true,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine.interfaces import ExceptionContext
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncTransaction
from sqlalchemy.sql.elements import ColumnElement

from openspan03.adapters.persistence import tables as t
from openspan03.adapters.persistence.crypto import SecretBox
from openspan03.adapters.persistence.db import DbLimits
from openspan03.adapters.persistence.failures import database_failure
from openspan03.domain.asks import AskSpec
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

_UNIQUE_VIOLATION = "23505"
_FOREIGN_KEY_VIOLATION = "23503"


def _sqlstate(exc: IntegrityError) -> str | None:
    orig = exc.orig
    code = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    return str(code) if code is not None else None


_log = logging.getLogger(__name__)


class _Repo:
    def __init__(self, uow: SqlUnitOfWork) -> None:
        self._uow = uow

    @property
    def _conn(self) -> AsyncConnection:
        return self._uow.connection

    async def _write(self, *statements: Any, what: str) -> int:  # noqa: ANN401  # SQLAlchemy statements of any kind
        """Run statements in a savepoint; map constraint violations to domain errors."""
        rowcount = 0
        try:
            async with self._conn.begin_nested():
                for statement in statements:
                    result = await self._conn.execute(statement)
                    rowcount += max(result.rowcount, 0)
        except IntegrityError as exc:
            state = _sqlstate(exc)
            if state == _FOREIGN_KEY_VIOLATION:
                raise NotFound(f"{what}: referenced record not found") from None
            if state == _UNIQUE_VIOLATION:
                raise Conflict(f"{what}: already exists") from None
            raise
        return rowcount

    async def _write_one(self, statement: Any, what: str) -> None:  # noqa: ANN401  # SQLAlchemy statements of any kind
        """An update/delete that must hit exactly one row."""
        if await self._write(statement, what=what) == 0:
            raise NotFound(what)

    async def _rows(self, query: Select[Any]) -> list[dict[str, Any]]:
        result = await self._conn.execute(query)
        return [dict(row._mapping) for row in result]

    async def _row(self, query: Select[Any]) -> dict[str, Any] | None:
        rows = await self._rows(query)
        return rows[0] if rows else None


def _cols(table: Table, *exclude: str) -> list[Any]:
    return [c for c in table.c if c.name not in exclude]


def _window(table: Table, column: str, start_ms: int, end_ms: int | None) -> list[Any]:
    conds = [table.c[column] >= start_ms]
    if end_ms is not None:
        conds.append(table.c[column] < end_ms)
    return conds


class SqlStreams(_Repo):
    # Fernet runs in a worker thread (SecretBox.aencrypt/adecrypt), never on the loop.
    async def _to_row(self, s: Stream) -> dict[str, Any]:
        row = s.model_dump(mode="json", exclude={"uri"})
        row["created_at"] = s.created_at
        row["retention_hold_until"] = s.retention_hold_until
        row["uri_encrypted"] = None if s.uri is None else await self._uow.box.aencrypt(s.uri)
        return row

    async def _from_row(self, row: dict[str, Any]) -> Stream:
        enc = row.pop("uri_encrypted")
        row["uri"] = None if enc is None else await self._uow.box.adecrypt(enc)
        return Stream.model_validate(row)

    async def add(self, stream: Stream) -> None:
        await self._write(insert(t.streams).values(await self._to_row(stream)), what=f"stream {stream.id}")

    async def get(self, stream_id: str, *, for_update: bool = False) -> Stream | None:
        query = select(t.streams).where(t.streams.c.id == stream_id)
        if for_update:  # a read-modify-write: a second PATCH waits for this one and reads its result
            query = query.with_for_update()
        row = await self._row(query)
        return None if row is None else await self._from_row(row)

    async def list_all(self) -> list[Stream]:
        rows = await self._rows(select(t.streams).order_by(t.streams.c.name, t.streams.c.id))
        return [await self._from_row(r) for r in rows]

    async def update(self, stream: Stream) -> None:
        row = await self._to_row(stream)
        await self._write_one(
            update(t.streams).where(t.streams.c.id == stream.id).values(row), f"stream {stream.id}"
        )

    async def delete(self, stream_id: str) -> None:
        await self._write_one(delete(t.streams).where(t.streams.c.id == stream_id), f"stream {stream_id}")


class SqlUploads(_Repo):
    async def add(self, upload: Upload) -> None:
        await self._write(insert(t.uploads).values(_dump(upload)), what=f"upload {upload.id}")

    async def get(self, upload_id: str) -> Upload | None:
        row = await self._row(select(t.uploads).where(t.uploads.c.id == upload_id))
        return None if row is None else Upload.model_validate(row)

    async def get_for_streams(self, stream_ids: Sequence[str]) -> dict[str, Upload]:
        if not stream_ids:
            return {}
        c = t.uploads.c
        q = (
            select(t.uploads)
            .where(c.stream_id.in_(list(stream_ids)))
            .ext(distinct_on(c.stream_id))
            .order_by(c.stream_id, c.id)
        )
        return {r["stream_id"]: Upload.model_validate(r) for r in await self._rows(q)}

    async def get_for_stream(self, stream_id: str) -> Upload | None:
        q = select(t.uploads).where(t.uploads.c.stream_id == stream_id).order_by(t.uploads.c.id).limit(1)
        row = await self._row(q)
        return None if row is None else Upload.model_validate(row)

    async def delete(self, upload_id: str) -> None:
        await self._write_one(delete(t.uploads).where(t.uploads.c.id == upload_id), f"upload {upload_id}")

    @staticmethod
    def _unattached() -> ColumnElement[bool]:
        c = t.uploads.c
        return c.stream_id.is_(None)

    async def list_unattached(self, created_before: datetime, limit: int = 200) -> list[Upload]:
        q = (
            select(t.uploads)
            .where(self._unattached(), t.uploads.c.created_at < created_before)
            .order_by(t.uploads.c.created_at, t.uploads.c.id)
            .limit(limit)
        )
        return [Upload.model_validate(r) for r in await self._rows(q)]

    async def delete_unattached(self, upload_id: str) -> bool:
        statement = delete(t.uploads).where(t.uploads.c.id == upload_id, self._unattached())
        return await self._write(statement, what=f"upload {upload_id}") > 0

    async def attach(self, upload_id: str, stream_id: str) -> None:
        c = t.uploads.c
        statement = (
            update(t.uploads).where(c.id == upload_id, c.stream_id.is_(None)).values(stream_id=stream_id)
        )
        if await self._write(statement, what=f"upload {upload_id}") == 0:
            if await self.get(upload_id) is None:
                raise NotFound(f"upload {upload_id}")
            raise Conflict(f"upload {upload_id} already belongs to a stream")


class SqlAsks(_Repo):
    @staticmethod
    def _to_row(a: Ask) -> dict[str, Any]:
        return {
            "id": a.id,
            "stream_id": a.stream_id,
            "question": a.question,
            "spec": None if a.spec is None else a.spec.model_dump(mode="json"),
            "enabled": a.enabled,
            "position": a.position,
            "created_at": a.created_at,
            "archived_at": a.archived_at,
        }

    @staticmethod
    def _from_row(row: dict[str, Any]) -> Ask:
        spec = row.pop("spec")
        return Ask.model_validate(row | {"spec": None if spec is None else AskSpec.model_validate(spec)})

    async def add(self, ask: Ask) -> None:
        await self._write(insert(t.asks).values(self._to_row(ask)), what=f"ask {ask.id}")

    async def get(self, ask_id: str) -> Ask | None:
        row = await self._row(select(t.asks).where(t.asks.c.id == ask_id))
        return None if row is None else self._from_row(row)

    async def list_for_stream(self, stream_id: str) -> list[Ask]:
        q = select(t.asks).where(t.asks.c.stream_id == stream_id).order_by(t.asks.c.position, t.asks.c.id)
        return [self._from_row(r) for r in await self._rows(q)]

    async def list_for_streams(self, stream_ids: Sequence[str]) -> dict[str, list[Ask]]:
        out: dict[str, list[Ask]] = {sid: [] for sid in stream_ids}
        if not out:
            return out
        q = (
            select(t.asks)
            .where(t.asks.c.stream_id.in_(list(out)))
            .order_by(t.asks.c.stream_id, t.asks.c.position, t.asks.c.id)
        )
        for row in await self._rows(q):
            ask = self._from_row(row)
            out[ask.stream_id].append(ask)
        return out

    async def update(self, ask: Ask) -> None:
        await self._write_one(
            update(t.asks).where(t.asks.c.id == ask.id).values(self._to_row(ask)), f"ask {ask.id}"
        )

    async def delete(self, ask_id: str) -> None:
        await self._write_one(delete(t.asks).where(t.asks.c.id == ask_id), f"ask {ask_id}")


def _dump(model: Any, **kw: Any) -> dict[str, Any]:  # noqa: ANN401  # any pydantic model, any model_dump option
    """model_dump keeping datetimes and bytes as Python objects for the driver."""
    return dict(model.model_dump(**kw))


class SqlRuns(_Repo):
    async def add(self, run: Run) -> None:
        await self._write(insert(t.runs).values(_dump(run)), what=f"run {run.id}")

    async def get(self, run_id: str) -> Run | None:
        row = await self._row(select(t.runs).where(t.runs.c.id == run_id))
        return None if row is None else Run.model_validate(row)

    async def list_for_stream(self, stream_id: str) -> list[Run]:
        q = (
            select(t.runs)
            .where(t.runs.c.stream_id == stream_id)
            .order_by(t.runs.c.started_at.desc(), t.runs.c.id.desc())
        )
        return [Run.model_validate(r) for r in await self._rows(q)]

    async def latest_for_streams(self, stream_ids: Sequence[str]) -> dict[str, Run]:
        if not stream_ids:
            return {}
        c = t.runs.c
        q = (
            select(t.runs)
            .where(c.stream_id.in_(list(stream_ids)))
            .ext(distinct_on(c.stream_id))
            .order_by(c.stream_id, c.started_at.desc(), c.id.desc())
        )
        return {r["stream_id"]: Run.model_validate(r) for r in await self._rows(q)}

    async def update(self, run: Run) -> None:
        await self._write_one(update(t.runs).where(t.runs.c.id == run.id).values(_dump(run)), f"run {run.id}")

    async def delete(self, run_id: str) -> None:
        await self._write_one(delete(t.runs).where(t.runs.c.id == run_id), f"run {run_id}")

    async def trims(self, run_ids: Sequence[str]) -> dict[str, RunTrim]:
        if not run_ids:
            return {}
        c = t.run_trims.c
        rows = await self._rows(select(t.run_trims).where(c.run_id.in_(list(run_ids))))
        return {r["run_id"]: RunTrim(r["run_id"], int(r["trimmed_to_ms"]), r["trimmed_to_at"]) for r in rows}


class SqlDecisions(_Repo):
    async def add_many(self, decisions: Sequence[Decision]) -> int:
        """Idempotent on (run_id, ask_id, t_media_ms). The table is partitioned by wall
        time, so no unique index can hold that key alone: existing keys are looked up
        first (each run has one writer, so nothing races between lookup and insert)."""
        fresh: dict[tuple[str, str, int], Decision] = {}
        for d in decisions:
            fresh.setdefault((d.run_id, d.ask_id, d.t_media_ms), d)
        c = t.decisions.c
        by_run: dict[str, list[int]] = {}
        for run_id, _, t_ms in fresh:
            by_run.setdefault(run_id, []).append(t_ms)
        for run_id, times in by_run.items():
            q = select(c.ask_id, c.t_media_ms).where(
                c.run_id == run_id, c.t_media_ms >= min(times), c.t_media_ms <= max(times)
            )
            for row in await self._rows(q):
                fresh.pop((run_id, row["ask_id"], row["t_media_ms"]), None)
        if fresh:
            await self._write(
                insert(t.decisions).values([_dump(d) for d in fresh.values()]), what="decisions"
            )
        return len(fresh)

    async def last_for_run(self, run_id: str) -> list[Decision]:
        return (await self.last_for_runs([run_id]))[run_id]

    async def last_for_runs(self, run_ids: Sequence[str]) -> dict[str, list[Decision]]:
        out: dict[str, list[Decision]] = {rid: [] for rid in run_ids}
        if not out:
            return out
        # One index lookup per ask of the run's stream: DISTINCT ON would read the whole run, which is
        # weeks long on a camera.
        c, runs, asks = t.decisions.c, t.runs.c, t.asks.c
        newest = (
            select(t.decisions)
            .where(c.run_id == runs.id, c.ask_id == asks.id)
            .order_by(c.t_media_ms.desc())
            .limit(1)
            .lateral("newest")
        )
        q = (
            select(newest)
            .select_from(t.runs.join(t.asks, asks.stream_id == runs.stream_id).join(newest, true()))
            .where(runs.id.in_(list(out)))
            .order_by(newest.c.run_id, newest.c.ask_id)
        )
        for row in await self._rows(q):
            out[row["run_id"]].append(Decision.model_validate(row))
        return out

    async def in_range(
        self,
        run_id: str,
        *,
        ask_id: str | None = None,
        start_ms: int = 0,
        end_ms: int | None = None,
        limit: int | None = None,
    ) -> list[Decision]:
        c = t.decisions.c
        q = select(t.decisions).where(
            c.run_id == run_id, *_window(t.decisions, "t_media_ms", start_ms, end_ms)
        )
        if ask_id is not None:
            q = q.where(c.ask_id == ask_id)
        q = q.order_by(c.t_media_ms, c.ask_id).limit(limit)
        return [Decision.model_validate(r) for r in await self._rows(q)]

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
        c = t.decisions.c
        q = select(t.decisions).where(
            c.run_id == run_id, *_window(t.decisions, "t_media_ms", start_ms, end_ms)
        )
        if ask_id is not None:
            q = q.where(c.ask_id == ask_id)
        if after is not None:
            key = tuple_(c.t_media_ms, c.ask_id)
            q = q.where(key < tuple_(*after) if descending else key > tuple_(*after))
        order = (c.t_media_ms.desc(), c.ask_id.desc()) if descending else (c.t_media_ms, c.ask_id)
        q = q.order_by(*order).limit(limit)
        return [Decision.model_validate(r) for r in await self._rows(q)]

    async def span(self, run_id: str) -> tuple[int, int] | None:
        c = t.decisions.c
        row = await self._row(
            select(func.min(c.t_media_ms).label("lo"), func.max(c.t_media_ms).label("hi")).where(
                c.run_id == run_id
            )
        )
        if row is None or row["lo"] is None:
            return None
        return int(row["lo"]), int(row["hi"])

    async def buckets(
        self,
        run_id: str,
        *,
        bucket_ms: int,
        ask_id: str | None = None,
        start_ms: int = 0,
        end_ms: int | None = None,
    ) -> list[DecisionBucket]:
        """One GROUP BY in the database, so only the summary rows travel. mode() picks the
        majority (nulls ignored; a tie goes to the last value in sort order: "yes" over
        "no", "on" over "off"); a bucket with any beat ON is ON, and its answer is NULL
        when most of it abstained (review L14: zoomed out, neither may read "all clear")."""
        if bucket_ms < 1:
            raise ValueError("bucket_ms must be positive")
        c = t.decisions.c
        # Literal integers, not bind parameters: GROUP BY must repeat the very expression
        # of the select list, and two sets of parameters would make them differ.
        start, size = (literal_column(str(int(v)), BigInteger) for v in (start_ms, bucket_ms))
        index = ((c.t_media_ms - start) // size).label("idx")  # integer division, t >= start
        q = select(
            c.ask_id,
            index,
            func.min(c.t_media_ms).label("first_ms"),
            func.max(c.t_media_ms).label("last_ms"),
            case(
                (
                    func.count().filter(c.answer.is_(None)) * 2 > func.count(),
                    null(),
                ),
                else_=func.mode().within_group(c.answer.desc()),
            ).label("answer"),
            case(
                (func.bool_or(c.state == "on"), literal("on")),
                else_=func.mode().within_group(c.state.desc()),
            ).label("state"),
            func.avg(c.confidence).label("confidence"),
            func.bool_or(c.carried).label("carried"),
            func.bool_or(c.answer.is_(None)).label("abstained"),
            func.count().label("count"),
        ).where(c.run_id == run_id, *_window(t.decisions, "t_media_ms", start_ms, end_ms))
        if ask_id is not None:
            q = q.where(c.ask_id == ask_id)
        q = q.group_by(c.ask_id, index).order_by(index, c.ask_id)
        return [
            DecisionBucket(
                ask_id=r["ask_id"],
                start_ms=start_ms + int(r["idx"]) * bucket_ms,
                first_ms=int(r["first_ms"]),
                last_ms=int(r["last_ms"]),
                answer=r["answer"],
                state=r["state"],
                confidence=min(1.0, float(r["confidence"])),
                carried=bool(r["carried"]),
                abstained=bool(r["abstained"]),
                count=int(r["count"]),
            )
            for r in await self._rows(q)
        ]


# The newest standing change of each ask, from ix_events_standing alone: first the states the ask has
# been in, one lookup each (min, then the next above it), then the newest change to each of them.
# Reading the run backwards instead finds the last change of a busy ask at once, but reads all of a
# long run for one that seldom changes.
_LATEST_STATE_CHANGES = text(
    "WITH RECURSIVE states AS ("
    "SELECT r.id AS run_id, a.id AS ask_id, (SELECT min(e.to_state) FROM events e WHERE e.run_id = r.id "
    "AND e.ask_id = a.id AND e.kind = 'state_change' AND e.confirmed IS NOT FALSE) AS state "
    "FROM runs r JOIN asks a ON a.stream_id = r.stream_id WHERE r.id = ANY(:runs) "
    "UNION ALL "
    "SELECT s.run_id, s.ask_id, (SELECT min(e.to_state) FROM events e WHERE e.run_id = s.run_id "
    "AND e.ask_id = s.ask_id AND e.kind = 'state_change' AND e.confirmed IS NOT FALSE "
    "AND e.to_state > s.state) FROM states s WHERE s.state IS NOT NULL) "
    "SELECT n.* FROM states s JOIN LATERAL ("
    "SELECT * FROM events e WHERE e.run_id = s.run_id AND e.ask_id = s.ask_id AND e.to_state = s.state "
    "AND e.kind = 'state_change' AND e.confirmed IS NOT FALSE "
    "ORDER BY e.start_ms DESC, e.id DESC LIMIT 1) n ON true "
    "ORDER BY s.run_id, s.ask_id, n.start_ms DESC, n.id DESC"
)

# The same walk for one ask, `:n` changes to each state: a state that flaps is read no further.
_NEWEST_CHANGES = text(
    "WITH RECURSIVE states AS ("
    "SELECT (SELECT min(e.to_state) FROM events e WHERE e.run_id = :run AND e.ask_id = :ask "
    "AND e.kind = 'state_change' AND e.confirmed IS NOT FALSE) AS state "
    "UNION ALL "
    "SELECT (SELECT min(e.to_state) FROM events e WHERE e.run_id = :run AND e.ask_id = :ask "
    "AND e.kind = 'state_change' AND e.confirmed IS NOT FALSE AND e.to_state > s.state) "
    "FROM states s WHERE s.state IS NOT NULL) "
    "SELECT n.* FROM states s JOIN LATERAL ("
    "SELECT * FROM events e WHERE e.run_id = :run AND e.ask_id = :ask AND e.to_state = s.state "
    "AND e.kind = 'state_change' AND e.confirmed IS NOT FALSE "
    "ORDER BY e.start_ms DESC, e.id DESC LIMIT :n) n ON true "
    "ORDER BY n.start_ms DESC, n.id DESC LIMIT :n"
)


class SqlEvents(_Repo):
    async def add(self, event: Event) -> None:
        await self._write(insert(t.events).values(_dump(event)), what=f"event {event.id}")

    async def put(self, event: Event) -> None:
        row = _dump(event)
        stmt = pg_insert(t.events).values(row)
        # An acknowledgement is never undone by a later write of the event (the run rewrites
        # it when it sets the end time or the confirmation): the stored flag is kept if set.
        replaced = {**row, "acknowledged": or_(t.events.c.acknowledged, stmt.excluded.acknowledged)}
        stmt = stmt.on_conflict_do_update(index_elements=[t.events.c.id], set_=replaced)
        await self._write(stmt, what=f"event {event.id}")

    async def get(self, event_id: str) -> Event | None:
        row = await self._row(select(t.events).where(t.events.c.id == event_id))
        return None if row is None else Event.model_validate(row)

    async def list_for_run(
        self, run_id: str, *, ask_id: str | None = None, start_ms: int = 0, end_ms: int | None = None
    ) -> list[Event]:
        c = t.events.c
        q = select(t.events).where(c.run_id == run_id, *_window(t.events, "start_ms", start_ms, end_ms))
        if ask_id is not None:
            q = q.where(c.ask_id == ask_id)
        return [Event.model_validate(r) for r in await self._rows(q.order_by(c.start_ms, c.id))]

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
        c = t.events.c
        q = select(t.events).where(c.run_id == run_id, *_window(t.events, "start_ms", start_ms, end_ms))
        if ask_id is not None:
            q = q.where(c.ask_id == ask_id)
        if after is not None:
            q = q.where(tuple_(c.start_ms, c.id) > tuple_(*after))
        q = q.order_by(c.start_ms, c.id).limit(limit)
        return [Event.model_validate(r) for r in await self._rows(q)]

    async def latest_state_changes(self, run_ids: Sequence[str], *, each_state: bool = False) -> list[Event]:
        if not run_ids:
            return []
        rows = await self._conn.execute(_LATEST_STATE_CHANGES, {"runs": list(run_ids)})
        events = [Event.model_validate(dict(row._mapping)) for row in rows]
        if each_state:
            return events
        newest: dict[tuple[str, str | None], Event] = {}
        for e in events:  # newest first within an ask
            newest.setdefault((e.run_id, e.ask_id), e)
        return list(newest.values())

    async def newest_changes(self, run_id: str, ask_id: str, *, limit: int) -> list[Event]:
        rows = await self._conn.execute(_NEWEST_CHANGES, {"run": run_id, "ask": ask_id, "n": limit})
        return [Event.model_validate(dict(row._mapping)) for row in rows]

    async def newest_alert(self, run_id: str, ask_id: str, *, start_ms: int = 0) -> Event | None:
        c = t.events.c
        q = select(t.events).where(
            c.run_id == run_id, c.ask_id == ask_id, c.kind == EventKind.ALERT.value, c.start_ms >= start_ms
        )
        row = await self._row(q.order_by(c.start_ms.desc(), c.id.desc()).limit(1))
        return None if row is None else Event.model_validate(row)

    async def acknowledge(self, event_id: str) -> Event:
        # The one column: the run's writer may store the end or the confirmation at the same moment.
        stmt = update(t.events).where(t.events.c.id == event_id).values(acknowledged=True)
        row = (await self._conn.execute(stmt.returning(t.events))).one_or_none()
        if row is None:
            raise NotFound(f"event {event_id}")
        return Event.model_validate(dict(row._mapping))

    @staticmethod
    def feed_query(
        *,
        stream_ids: Sequence[str] = (),
        kinds: Sequence[str] = (),
        ask_id: str | None = None,
        acknowledged: bool | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        before: tuple[datetime, str] | None = None,
        limit: int,
    ) -> Select[Any]:
        c, r = t.events.c, t.runs.c
        at = (r.started_at + func.make_interval(0, 0, 0, 0, 0, 0, cast(c.start_ms, Double) / 1000.0)).label(
            "feed_at"
        )
        q = select(t.events, r.stream_id.label("feed_stream_id"), at).join(t.runs, r.id == c.run_id)
        if stream_ids:
            q = q.where(r.stream_id.in_(list(stream_ids)))
        if kinds:
            q = q.where(c.kind.in_(list(kinds)))
        if ask_id is not None:
            q = q.where(c.ask_id == ask_id)
        if acknowledged is not None:
            q = q.where(c.acknowledged.is_(acknowledged))
        if since is not None:
            q = q.where(at >= since)
        if until is not None:
            q = q.where(at < until, r.started_at < until)  # `at` >= the run's start: prune whole runs
        if before is not None:
            q = q.where(tuple_(at, c.id) < tuple_(*before), r.started_at <= before[0])
        return q.order_by(at.desc(), c.id.desc()).limit(limit)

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
        q = self.feed_query(
            stream_ids=stream_ids,
            kinds=kinds,
            ask_id=ask_id,
            acknowledged=acknowledged,
            since=since,
            until=until,
            before=before,
            limit=limit,
        )
        out: list[EventFeedRow] = []
        for row in await self._rows(q):
            stream_id, when = row.pop("feed_stream_id"), row.pop("feed_at")
            out.append((Event.model_validate(row), stream_id, when))
        return out


class SqlFrames(_Repo):
    async def add(self, frame: FrameRecord) -> None:
        await self._write(insert(t.frames).values(_dump(frame)), what=f"frame {frame.id}")

    async def put(self, frame: FrameRecord) -> None:
        row = _dump(frame)
        stmt = pg_insert(t.frames).values(row)
        stmt = stmt.on_conflict_do_update(index_elements=[t.frames.c.id], set_=row)
        await self._write(stmt, what=f"frame {frame.id}")

    async def get(self, frame_id: str) -> FrameRecord | None:
        row = await self._row(select(t.frames).where(t.frames.c.id == frame_id))
        return None if row is None else FrameRecord.model_validate(row)

    async def list_for_run(self, run_id: str) -> list[FrameRecord]:
        c = t.frames.c
        q = select(t.frames).where(c.run_id == run_id).order_by(c.t_media_ms, c.id)
        return [FrameRecord.model_validate(r) for r in await self._rows(q)]

    async def nearest(self, run_id: str, t_media_ms: int) -> FrameRecord | None:
        """The closest frame at or before and the closest after, each one index lookup."""
        c = t.frames.c
        before = (
            select(t.frames)
            .where(c.run_id == run_id, c.t_media_ms <= t_media_ms)
            .order_by(c.t_media_ms.desc(), c.id)
            .limit(1)
        )
        after = (
            select(t.frames)
            .where(c.run_id == run_id, c.t_media_ms > t_media_ms)
            .order_by(c.t_media_ms, c.id)
            .limit(1)
        )
        found = [
            FrameRecord.model_validate(r) for q in (before, after) if (r := await self._row(q)) is not None
        ]
        return min(found, key=lambda f: (abs(f.t_media_ms - t_media_ms), f.t_media_ms), default=None)

    async def delete(self, frame_id: str) -> None:
        await self._write_one(delete(t.frames).where(t.frames.c.id == frame_id), f"frame {frame_id}")


class SqlLocalizations(_Repo):
    async def add(self, localization: Localization) -> None:
        row = _dump(localization)
        row["boxes"] = [list(b) for b in localization.boxes]
        row["tracks"] = [{"id": tr.id, "box": list(tr.box), "score": tr.score} for tr in localization.tracks]
        await self._write(insert(t.localizations).values(row), what=f"localization {localization.id}")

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
        c = t.localizations.c
        q = select(t.localizations).where(
            c.run_id == run_id, *_window(t.localizations, "t_media_ms", start_ms, end_ms)
        )
        if ask_id is not None:
            q = q.where(c.ask_id == ask_id)
        if after is not None:
            q = q.where(tuple_(c.t_media_ms, c.ask_id, c.id) > tuple_(*after))
        rows = await self._rows(q.order_by(c.t_media_ms, c.ask_id, c.id).limit(limit))
        return [Localization.model_validate(r | {"grid": bytes(r["grid"])}) for r in rows]


class SqlNotes(_Repo):
    _columns = _cols(t.memory_notes, "tsv")

    async def add(self, note: MemoryNote) -> None:
        await self._write(insert(t.memory_notes).values(_dump(note)), what=f"note {note.id}")

    async def get(self, note_id: str) -> MemoryNote | None:
        row = await self._row(select(*self._columns).where(t.memory_notes.c.id == note_id))
        return None if row is None else MemoryNote.model_validate(row)

    async def list_for_stream(self, stream_id: str, *, level: int | None = None) -> list[MemoryNote]:
        c = t.memory_notes.c
        q = select(*self._columns).where(c.stream_id == stream_id)
        if level is not None:
            q = q.where(c.level == level)
        return [MemoryNote.model_validate(r) for r in await self._rows(q.order_by(c.start_ms, c.id))]

    async def search_text(
        self, query: str, *, stream_id: str | None = None, limit: int = 10
    ) -> list[MemoryNote]:
        c = t.memory_notes.c
        tsquery = func.websearch_to_tsquery(literal_column("'english'::regconfig"), query)
        q = select(*self._columns).where(c.tsv.op("@@")(tsquery))
        if stream_id is not None:
            q = q.where(c.stream_id == stream_id)
        q = q.order_by(func.ts_rank(c.tsv, tsquery).desc(), c.id).limit(limit)
        return [MemoryNote.model_validate(r) for r in await self._rows(q)]

    async def search_vector(
        self, embedding: Sequence[float], *, stream_id: str | None = None, limit: int = 10
    ) -> list[tuple[MemoryNote, float]]:
        c = t.memory_notes.c
        distance = c.embedding.op("<=>", return_type=Double)(list(embedding)).label("distance")
        q = select(*self._columns, distance).where(c.embedding.is_not(None))
        if stream_id is not None:
            q = q.where(c.stream_id == stream_id)
        rows = await self._rows(q.order_by(distance, c.id).limit(limit))
        return [
            (MemoryNote.model_validate({k: v for k, v in r.items() if k != "distance"}), r["distance"])
            for r in rows
        ]

    async def delete(self, note_id: str) -> None:
        await self._write_one(delete(t.memory_notes).where(t.memory_notes.c.id == note_id), f"note {note_id}")


class SqlUsers(_Repo):
    async def add(self, user: User) -> None:
        await self._write(insert(t.users).values(_dump(user)), what=f"user {user.username}")

    async def get(self, user_id: str, *, for_update: bool = False) -> User | None:
        query = select(t.users).where(t.users.c.id == user_id)
        if for_update:  # key_share: rows that refer to the user (a new token) need not wait
            query = query.with_for_update(key_share=True)
        row = await self._row(query)
        return None if row is None else User.model_validate(row)

    async def get_by_username(self, username: str) -> User | None:
        row = await self._row(select(t.users).where(t.users.c.username == username))
        return None if row is None else User.model_validate(row)

    async def count(self) -> int:
        return int(await self._conn.scalar(select(func.count()).select_from(t.users)) or 0)

    async def update(self, user: User) -> None:
        await self._write_one(
            update(t.users).where(t.users.c.id == user.id).values(_dump(user)), f"user {user.id}"
        )


class SqlSessions(_Repo):
    async def add(self, session: Session) -> None:
        await self._write(insert(t.sessions).values(_dump(session)), what="session")

    async def get(self, session_id: str) -> Session | None:
        row = await self._row(select(t.sessions).where(t.sessions.c.id == session_id))
        return None if row is None else Session.model_validate(row)

    async def update(self, session: Session) -> None:
        stmt = update(t.sessions).where(t.sessions.c.id == session.id).values(_dump(session))
        await self._write_one(stmt, "session")

    async def delete(self, session_id: str) -> None:
        await self._write(delete(t.sessions).where(t.sessions.c.id == session_id), what="session")

    async def delete_for_user(self, user_id: str) -> int:
        return await self._write(delete(t.sessions).where(t.sessions.c.user_id == user_id), what="sessions")

    async def delete_for_user_except(self, user_id: str, keep_id: str) -> list[str]:
        rows = await self._rows(
            select(t.sessions.c.id).where(t.sessions.c.user_id == user_id, t.sessions.c.id != keep_id)
        )
        ids = [str(r["id"]) for r in rows]
        if ids:
            await self._write(delete(t.sessions).where(t.sessions.c.id.in_(ids)), what="sessions")
        return ids

    async def delete_expired(self, now: datetime) -> int:
        return await self._write(delete(t.sessions).where(t.sessions.c.expires_at <= now), what="sessions")


class SqlTokens(_Repo):
    async def add(self, token: ApiToken) -> None:
        await self._write(insert(t.api_tokens).values(_dump(token)), what=f"token {token.id}")

    async def get(self, token_id: str) -> ApiToken | None:
        row = await self._row(select(t.api_tokens).where(t.api_tokens.c.id == token_id))
        return None if row is None else ApiToken.model_validate(row)

    async def get_by_hash(self, token_hash: str) -> ApiToken | None:
        row = await self._row(select(t.api_tokens).where(t.api_tokens.c.token_hash == token_hash))
        return None if row is None else ApiToken.model_validate(row)

    async def list_for_user(self, user_id: str) -> list[ApiToken]:
        c = t.api_tokens.c
        q = select(t.api_tokens).where(c.user_id == user_id).order_by(c.created_at, c.id)
        return [ApiToken.model_validate(r) for r in await self._rows(q)]

    async def update(self, token: ApiToken) -> None:
        stmt = update(t.api_tokens).where(t.api_tokens.c.id == token.id).values(_dump(token))
        await self._write_one(stmt, f"token {token.id}")

    async def delete(self, token_id: str) -> None:
        await self._write_one(delete(t.api_tokens).where(t.api_tokens.c.id == token_id), f"token {token_id}")


class SqlWebhooks(_Repo):
    async def _to_row(self, w: Webhook) -> dict[str, Any]:
        return _dump(w, exclude={"secret"}) | {"secret_encrypted": await self._uow.box.aencrypt(w.secret)}

    async def _from_row(self, row: dict[str, Any]) -> Webhook:
        secret = await self._uow.box.adecrypt(row.pop("secret_encrypted"))
        return Webhook.model_validate(row | {"secret": secret})

    async def add(self, webhook: Webhook) -> None:
        await self._write(
            insert(t.webhooks).values(await self._to_row(webhook)), what=f"webhook {webhook.id}"
        )

    async def get(self, webhook_id: str) -> Webhook | None:
        row = await self._row(select(t.webhooks).where(t.webhooks.c.id == webhook_id))
        return None if row is None else await self._from_row(row)

    async def list_all(self) -> list[Webhook]:
        rows = await self._rows(select(t.webhooks).order_by(t.webhooks.c.name, t.webhooks.c.id))
        return [await self._from_row(r) for r in rows]

    async def update(self, webhook: Webhook) -> None:
        row = await self._to_row(webhook)
        stmt = update(t.webhooks).where(t.webhooks.c.id == webhook.id).values(row)
        await self._write_one(stmt, f"webhook {webhook.id}")

    async def delete(self, webhook_id: str) -> None:
        await self._write_one(
            delete(t.webhooks).where(t.webhooks.c.id == webhook_id), f"webhook {webhook_id}"
        )


class SqlCameraTemplates(_Repo):
    @staticmethod
    def _to_row(template: CameraTemplate) -> dict[str, Any]:
        return {
            "id": template.id,
            "name": template.name,
            "name_key": name_key(template.name),
            "description": template.description,
            "asks": [a.model_dump(mode="json") for a in template.asks],
            "created_at": template.created_at,
            "updated_at": template.updated_at,
        }

    @staticmethod
    def _from_row(row: dict[str, Any]) -> CameraTemplate | None:
        """None for a row that no longer fits the model (edited by hand, or written by a release whose
        ask spec was different): it is logged and left out, so one bad row cannot take the list down."""
        try:
            return CameraTemplate.model_validate({k: v for k, v in row.items() if k != "name_key"})
        except ValueError as exc:
            _log.warning(
                "camera template %s is stored in a shape this release cannot read; skipped: %s",
                row.get("id"),
                exc,
            )
            return None

    async def add(self, template: CameraTemplate) -> None:
        await self._write(
            insert(t.camera_templates).values(self._to_row(template)), what=f"camera template {template.id}"
        )

    async def get(self, template_id: str) -> CameraTemplate | None:
        row = await self._row(select(t.camera_templates).where(t.camera_templates.c.id == template_id))
        return None if row is None else self._from_row(row)

    async def list_all(self) -> list[CameraTemplate]:
        rows = await self._rows(
            select(t.camera_templates).order_by(t.camera_templates.c.name, t.camera_templates.c.id)
        )
        return [template for r in rows if (template := self._from_row(r)) is not None]

    async def count(self) -> int:
        result = await self._conn.execute(select(func.count()).select_from(t.camera_templates))
        return int(result.scalar_one())

    async def update(self, template: CameraTemplate) -> None:
        stmt = (
            update(t.camera_templates)
            .where(t.camera_templates.c.id == template.id)
            .values(self._to_row(template))
        )
        await self._write_one(stmt, f"camera template {template.id}")

    async def delete(self, template_id: str) -> None:
        await self._write_one(
            delete(t.camera_templates).where(t.camera_templates.c.id == template_id),
            f"camera template {template_id}",
        )


class SqlOutbox(_Repo):
    async def enqueue(self, item: OutboxItem) -> None:
        await self._write(insert(t.webhook_outbox).values(_dump(item)), what=f"outbox {item.id}")

    async def get(self, item_id: str) -> OutboxItem | None:
        row = await self._row(select(t.webhook_outbox).where(t.webhook_outbox.c.id == item_id))
        return None if row is None else OutboxItem.model_validate(row)

    async def due(self, now: datetime, *, limit: int = 50) -> list[OutboxItem]:
        c = t.webhook_outbox.c
        q = (
            select(t.webhook_outbox)
            .where(c.status == OutboxStatus.PENDING.value, c.next_attempt_at <= now)
            .order_by(c.next_attempt_at, c.id)
            .limit(limit)
        )
        return [OutboxItem.model_validate(r) for r in await self._rows(q)]

    async def update(self, item: OutboxItem) -> None:
        stmt = update(t.webhook_outbox).where(t.webhook_outbox.c.id == item.id).values(_dump(item))
        await self._write_one(stmt, f"outbox {item.id}")

    async def settle(self, item: OutboxItem, *, lease: datetime) -> bool:
        c = t.webhook_outbox.c
        stmt = (
            update(t.webhook_outbox)
            .where(c.id == item.id, c.status == OutboxStatus.PENDING.value, c.next_attempt_at == lease)
            .values(_dump(item))
        )
        return await self._write(stmt, what=f"outbox {item.id}") == 1

    async def claim(self, now: datetime, *, lease_until: datetime, limit: int) -> list[OutboxItem]:
        c = t.webhook_outbox.c
        due = (
            select(c.id)
            .where(c.status == OutboxStatus.PENDING.value, c.next_attempt_at <= now)
            .order_by(c.next_attempt_at, c.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        stmt = (
            update(t.webhook_outbox)
            .where(c.id.in_(due))
            .values(next_attempt_at=lease_until)
            .returning(t.webhook_outbox)
        )
        result = await self._conn.execute(stmt)
        items = [OutboxItem.model_validate(dict(row._mapping)) for row in result]
        return sorted(items, key=lambda o: (o.created_at, o.id))

    async def list_deliveries(
        self,
        *,
        webhook_id: str | None = None,
        status: OutboxStatus | None = None,
        before: tuple[datetime, str] | None = None,
        limit: int,
    ) -> list[OutboxItem]:
        c = t.webhook_outbox.c
        q = select(t.webhook_outbox)
        if webhook_id is not None:
            q = q.where(c.webhook_id == webhook_id)
        if status is not None:
            q = q.where(c.status == status.value)
        if before is not None:
            q = q.where(tuple_(c.created_at, c.id) < tuple_(*before))
        q = q.order_by(c.created_at.desc(), c.id.desc()).limit(limit)
        return [OutboxItem.model_validate(r) for r in await self._rows(q)]

    async def requeue(self, item_id: str, now: datetime) -> OutboxItem:
        item = await self.get(item_id)
        if item is None:
            raise NotFound(f"delivery {item_id}")
        if item.status is not OutboxStatus.FAILED:
            raise Conflict(f"delivery {item_id} is {item.status.value}, not failed")
        again = item.model_copy(
            update={"status": OutboxStatus.PENDING, "attempts": 0, "next_attempt_at": now}
        )
        await self.update(again)
        return again

    async def requeue_failed(self, webhook_id: str, now: datetime) -> int:
        c = t.webhook_outbox.c
        stmt = (
            update(t.webhook_outbox)
            .where(c.webhook_id == webhook_id, c.status == OutboxStatus.FAILED.value)
            .values(status=OutboxStatus.PENDING.value, attempts=0, next_attempt_at=now)
        )
        return await self._write(stmt, what=f"deliveries of webhook {webhook_id}")


class SqlSettings(_Repo):
    async def get(self, key: str) -> Any | None:  # noqa: ANN401  # settings values are arbitrary JSON
        row = await self._row(select(t.settings.c.value).where(t.settings.c.key == key))
        return None if row is None else row["value"]

    async def set(self, key: str, value: Any) -> None:  # noqa: ANN401  # settings values are arbitrary JSON
        stmt = pg_insert(t.settings).values(key=key, value=value)
        await self._write(
            stmt.on_conflict_do_update(index_elements=["key"], set_={"value": value}), what="setting"
        )

    async def all(self) -> dict[str, Any]:
        return {r["key"]: r["value"] for r in await self._rows(select(t.settings).order_by(t.settings.c.key))}

    async def delete(self, key: str) -> None:
        await self._write(delete(t.settings).where(t.settings.c.key == key), what="setting")


class SqlAudit(_Repo):
    async def add(self, entry: AuditEntry) -> None:
        await self._write(insert(t.audit_log).values(_dump(entry)), what="audit entry")

    async def list_recent(self, *, action: str | None = None, limit: int = 100) -> list[AuditEntry]:
        c = t.audit_log.c
        q = select(t.audit_log)
        if action is not None:
            q = q.where(c.action == action)
        q = q.order_by(c.at.desc(), c.id.desc()).limit(limit)
        return [AuditEntry.model_validate(r) for r in await self._rows(q)]

    async def delete_before(self, cutoff: datetime) -> int:
        return await self._write(delete(t.audit_log).where(t.audit_log.c.at < cutoff), what="audit entries")


class SqlUnitOfWork:
    def __init__(self, engine: AsyncEngine, box: SecretBox, *, acquire_s: float | None = None) -> None:
        self._engine = engine
        self.box = box
        self._acquire_s = acquire_s
        self._conn: AsyncConnection | None = None
        self._tx: AsyncTransaction | None = None
        self.streams: StreamRepository = SqlStreams(self)
        self.uploads: UploadRepository = SqlUploads(self)
        self.asks: AskRepository = SqlAsks(self)
        self.runs: RunRepository = SqlRuns(self)
        self.decisions: DecisionRepository = SqlDecisions(self)
        self.events: EventRepository = SqlEvents(self)
        self.frames: FrameRepository = SqlFrames(self)
        self.localizations: LocalizationRepository = SqlLocalizations(self)
        self.notes: MemoryNoteRepository = SqlNotes(self)
        self.users: UserRepository = SqlUsers(self)
        self.sessions: SessionRepository = SqlSessions(self)
        self.tokens: ApiTokenRepository = SqlTokens(self)
        self.webhooks: WebhookRepository = SqlWebhooks(self)
        self.camera_templates: CameraTemplateRepository = SqlCameraTemplates(self)
        self.outbox: OutboxRepository = SqlOutbox(self)
        self.settings: SettingsRepository = SqlSettings(self)
        self.audit: AuditLogRepository = SqlAudit(self)

    @property
    def connection(self) -> AsyncConnection:
        if self._conn is None:
            raise RuntimeError("use the unit of work in an `async with` block")
        return self._conn

    async def __aenter__(self) -> Self:
        try:
            self._conn = await asyncio.wait_for(self._engine.connect(), self._acquire_s)
        except (TimeoutError, PoolTimeout) as exc:  # no connection in time (a frozen or busy database)
            raise DatabaseUnavailable("no database connection in time") from exc
        except Exception as exc:
            if isinstance(exc, OSError | DBAPIError) or database_failure(exc):
                raise DatabaseUnavailable(f"cannot connect: {type(exc).__name__}") from exc
            raise
        self._tx = await self._conn.begin()
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        try:
            if self._tx is not None and self._tx.is_active:
                try:
                    await self._tx.rollback()
                except DatabaseUnavailable:
                    # The connection is gone, so the server has rolled the transaction back
                    # already; a request whose work is done must not fail on that.
                    if exc is not None:
                        raise
                    _log.warning("rollback at the end of a unit of work: the connection was lost")
        finally:
            if self._conn is not None:
                try:
                    await self._conn.close()
                except DatabaseUnavailable:
                    _log.warning("closing a lost database connection")
            self._conn = self._tx = None

    async def commit(self) -> None:
        if self._tx is not None:
            await self._tx.commit()
        self._tx = await self.connection.begin()

    async def rollback(self) -> None:
        if self._tx is not None:
            await self._tx.rollback()
        self._tx = await self.connection.begin()


def translate_timeout(context: ExceptionContext) -> DatabaseUnavailable | None:
    """`handle_error` hook of an engine with DbLimits: a statement the client gave up on
    (`command_timeout`), one the server cancelled (statement or lock timeout) and any
    failure of the connection itself (reset, closed, server shutting down, refused) at a
    statement, a commit, a rollback or a connection check become `DatabaseUnavailable`, so
    the API answers 503 with Retry-After. Errors that are the code's own fault (constraint
    violations, bad SQL) are left alone: SQLAlchemy raises what the hook returns instead of
    the original error, and None keeps it. The pool's pre-ping is left alone: a dead pooled
    connection there makes SQLAlchemy open a new one, which only fails (and then raises from
    the connect) when the server really is away."""
    if getattr(context, "is_pre_ping", False):
        return None
    if getattr(context, "is_disconnect", False) or database_failure(context.original_exception):
        return DatabaseUnavailable("the database did not answer in time or the connection was lost")
    return None


class SqlStore:
    """`limits`: this store's engine was made with DbLimits (the API's); units of work then
    also stop waiting for a connection after `limits.acquire_s`."""

    def __init__(self, engine: AsyncEngine, box: SecretBox, *, limits: DbLimits | None = None) -> None:
        self.engine = engine
        self._box = box
        self.limits = limits
        if limits is not None:
            event.listen(engine.sync_engine, "handle_error", translate_timeout)

    def limited(self, engine: AsyncEngine, limits: DbLimits) -> SqlStore:
        """A store with its own `engine` (made with `limits`) sharing this one's key box:
        the API's view of the same database. This store stays the one without limits, for the
        engine's own writes and the housekeeping."""
        return SqlStore(engine, self._box, limits=limits)

    def unit_of_work(self) -> SqlUnitOfWork:
        acquire = None if self.limits is None else self.limits.acquire_s
        return SqlUnitOfWork(self.engine, self._box, acquire_s=acquire)

    def use_executor(self, executor: Executor | None) -> None:
        """Run encryption of stream URIs and webhook secrets in this pool (the app's I/O pool)."""
        self._box.executor = executor

    async def open(self) -> None:
        """Load the encryption key (file I/O in a worker thread); call before first use."""
        await self._box.open()

    async def ping(self) -> None:
        try:
            async with self.engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        except DatabaseUnavailable:
            raise
        except (TimeoutError, PoolTimeout) as exc:
            raise DatabaseUnavailable("no database connection in time") from exc
        except Exception as exc:
            if isinstance(exc, OSError | DBAPIError) or database_failure(exc):
                raise DatabaseUnavailable(f"cannot connect: {type(exc).__name__}") from exc
            raise

    async def close(self) -> None:
        await self.engine.dispose()
