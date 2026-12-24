"""PostgreSQL MemoryRepository (ports.memory): notes with spans, tagged vectors, search
and the retention statements.

Each method is one transaction on its own connection (no unit of work: the note writer,
the retriever and the retention job work independently of the request handlers).

Vectors live in `memory_note_vectors` / `frame_vectors` as untyped pgvector values with
their embedder name and dimension. An HNSW index per (table, embedder, dimension) is
created the first time that embedder writes: a partial expression index
`((embedding::vector(dim)) vector_cosine_ops) WHERE embedder = '<name>' AND dim = <dim>`
named `ixv_*`. Searches repeat that expression and predicate (as literals, so the planner
can match the partial index) and use pgvector's iterative scans so filters do not starve
the result.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import insert, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from openspan03.adapters.persistence import tables as t
from openspan03.adapters.persistence.db import DEFAULT_PARTITION, PARTITION_LOCK_KEY
from openspan03.adapters.persistence.retention_sql import STREAM_ALLOWS
from openspan03.domain.memory import WINDOW_SECONDS, EmbeddedVector, EmbedderId, Note, NoteLevel
from openspan03.domain.models import FrameRecord
from openspan03.domain.retention import removal_cutoff
from openspan03.errors import DatabaseUnavailable, NotFound
from openspan03.ports.memory import (
    ExpiredNotes,
    KeyframeHit,
    MemoryCounts,
    MemoryFilters,
    NoteHit,
    VectorBacklog,
)
from openspan03.ports.storage import parse_frame_key

_log = logging.getLogger(__name__)

_UNIQUE_VIOLATION = "23505"
_FOREIGN_KEY_VIOLATION = "23503"
_PARTITION = re.compile(r"decisions_y(?P<y>\d{4})m(?P<m>\d{2})")
_WORD = re.compile(r"[a-z0-9]+")
_ORIGIN = datetime(2000, 1, 1, tzinfo=UTC)  # same alignment as domain.memory.window_floor
_INDEX_LOCK_KEY = 0x6F73_7034  # "osp4": serialises vector index creation across processes
# A run's mark (table run_trims, domain.retention) moves forward only.
UPSERT_MARK = (
    "INSERT INTO run_trims (run_id, trimmed_to_ms, trimmed_to_at, updated_at) "
    "SELECT run_id, t_media_ms, wall_time, now() FROM {source} "
    "ON CONFLICT (run_id) DO UPDATE SET trimmed_to_ms = EXCLUDED.trimmed_to_ms, "
    "trimmed_to_at = EXCLUDED.trimmed_to_at, updated_at = EXCLUDED.updated_at "
    "WHERE run_trims.trimmed_to_ms < EXCLUDED.trimmed_to_ms"
)
MAX_QUERY_WORDS = 32
EF_SEARCH = 100

_NOTE_COLS = (
    "n.id, n.stream_id, n.run_id, n.level, n.text, n.entities, n.start_ms, n.end_ms, n.keyframe_id, "
    "n.created_at, m.wall_start, m.wall_end, m.trigger, m.sources"
)
_NOTES = "memory_notes n JOIN memory_note_meta m ON m.note_id = n.id"


def partition_bounds(name: str) -> tuple[datetime, datetime]:
    """[lower, upper) of a monthly partition named by db.partition_name."""
    match = _PARTITION.fullmatch(name)
    if match is None:
        raise ValueError(f"{name!r} is not a monthly decisions partition")
    year, month = int(match["y"]), int(match["m"])
    upper = datetime(year + month // 12, month % 12 + 1, 1, tzinfo=UTC)
    return datetime(year, month, 1, tzinfo=UTC), upper


def _sqlstate(exc: IntegrityError) -> str | None:
    code = getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None)
    return str(code) if code is not None else None


def vector_literal(values: Sequence[float]) -> str:
    return "[" + ",".join(repr(float(v)) for v in values) + "]"


def _embedder_sql(embedder: EmbedderId) -> tuple[str, str]:
    """(predicate, cast) with the embedder as literals. EmbedderId's name pattern allows
    no quotes or backslashes, and dim is an int, so they are safe to inline."""
    name = embedder.name.replace("'", "''")
    return f"embedder = '{name}' AND dim = {int(embedder.dim)}", f"vector({int(embedder.dim)})"


def index_name(table: str, embedder: EmbedderId) -> str:
    short = {"memory_note_vectors": "mnv", "frame_vectors": "frv"}[table]
    return f"ixv_{short}_{hashlib.sha256(embedder.key.encode()).hexdigest()[:16]}"


def _tsquery(query: str) -> str:
    """Any of the query's words, for to_tsquery (which stems and drops stop words)."""
    words = list(dict.fromkeys(_WORD.findall(query.lower())))[:MAX_QUERY_WORDS]
    return " | ".join(words)


def _filters(filters: MemoryFilters, params: dict[str, Any]) -> str:
    conds = ["TRUE"]
    if filters.stream_ids:
        conds.append("n.stream_id = ANY(:f_streams)")
        params["f_streams"] = list(filters.stream_ids)
    if filters.levels:
        conds.append("n.level = ANY(:f_levels)")
        params["f_levels"] = [int(v) for v in filters.levels]
    if filters.since is not None:
        conds.append("m.wall_end >= :f_since")
        params["f_since"] = filters.since
    if filters.until is not None:
        conds.append("m.wall_start < :f_until")
        params["f_until"] = filters.until
    return " AND ".join(conds)


def _note(row: Any) -> Note:  # noqa: ANN401  # a SQLAlchemy row
    m = row._mapping
    return Note(
        id=m["id"],
        stream_id=m["stream_id"],
        run_id=m["run_id"],
        level=NoteLevel(m["level"]),
        text=m["text"],
        entities=list(m["entities"]),
        start_ms=m["start_ms"],
        end_ms=m["end_ms"],
        wall_start=m["wall_start"],
        wall_end=m["wall_end"],
        keyframe_id=m["keyframe_id"],
        trigger=m["trigger"],
        sources=m["sources"],
        created_at=m["created_at"],
    )


class SqlMemoryRepository:
    """`acquire_s`: give up waiting for a connection after this long (the API's search);
    None: wait (the note writers and the retention job)."""

    def __init__(self, engine: AsyncEngine, *, acquire_s: float | None = None) -> None:
        self._engine = engine
        self._acquire_s = acquire_s
        self._indexed: set[tuple[str, str]] = set()

    @asynccontextmanager
    async def _tx(self) -> AsyncIterator[AsyncConnection]:
        try:
            conn = await asyncio.wait_for(self._engine.connect(), self._acquire_s)
        except (OSError, DBAPIError) as exc:
            raise DatabaseUnavailable(f"cannot connect: {type(exc).__name__}") from exc
        except (TimeoutError, PoolTimeout) as exc:
            raise DatabaseUnavailable("no database connection in time") from exc
        try:
            async with conn.begin():
                yield conn
        finally:
            await conn.close()

    async def _ensure_index(self, table: str, embedder: EmbedderId) -> None:
        key = (table, embedder.key)
        if key in self._indexed:
            return
        predicate, cast = _embedder_sql(embedder)
        name = index_name(table, embedder)
        ddl = (
            f"CREATE INDEX IF NOT EXISTS {name} ON {table} USING hnsw "
            f"((embedding::{cast}) vector_cosine_ops) WHERE {predicate}"
        )
        try:
            async with self._tx() as conn:
                await conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _INDEX_LOCK_KEY})
                await conn.execute(text(ddl))
        except DBAPIError as exc:  # search still works without the index, only slower
            _log.warning("memory: vector index %s not created: %s", name, type(exc).__name__)
            return
        self._indexed.add(key)

    async def _insert_vector(
        self, conn: AsyncConnection, table: str, key_col: str, key: str, vector: EmbeddedVector
    ) -> None:
        await conn.execute(
            text(
                f"INSERT INTO {table} ({key_col}, embedder, dim, embedding) "  # noqa: S608  # constant names
                "VALUES (:key, :embedder, :dim, CAST(:v AS vector)) "
                f"ON CONFLICT ({key_col}, embedder, dim) DO UPDATE SET embedding = EXCLUDED.embedding"
            ),
            {
                "key": key,
                "embedder": vector.embedder.name,
                "dim": vector.embedder.dim,
                "v": vector_literal(vector.values),
            },
        )

    # --- writes -------------------------------------------------------------------------

    async def put_keyframe(self, frame: FrameRecord, vector: EmbeddedVector | None = None) -> None:
        if vector is not None:
            await self._ensure_index("frame_vectors", vector.embedder)
        row = frame.model_dump()
        stmt = pg_insert(t.frames).values(row).on_conflict_do_update(index_elements=[t.frames.c.id], set_=row)
        try:
            async with self._tx() as conn:
                await conn.execute(stmt)
                if vector is not None:
                    await self._insert_vector(conn, "frame_vectors", "frame_id", frame.id, vector)
        except IntegrityError as exc:
            if _sqlstate(exc) == _FOREIGN_KEY_VIOLATION:
                raise NotFound(f"frame {frame.id}: run not found") from None
            raise

    async def add_note(self, note: Note, vector: EmbeddedVector | None = None) -> bool:
        if vector is not None:
            await self._ensure_index("memory_note_vectors", vector.embedder)
        try:
            async with self._tx() as conn:
                await conn.execute(
                    insert(t.memory_notes).values(
                        id=note.id,
                        stream_id=note.stream_id,
                        run_id=note.run_id,
                        start_ms=note.start_ms,
                        end_ms=note.end_ms,
                        level=int(note.level),
                        text=note.text,
                        entities=list(note.entities),
                        keyframe_id=note.keyframe_id,
                        created_at=note.created_at,
                    )
                )
                await conn.execute(
                    insert(t.memory_note_meta).values(
                        note_id=note.id,
                        stream_id=note.stream_id,
                        level=int(note.level),
                        wall_start=note.wall_start,
                        wall_end=note.wall_end,
                        trigger=note.trigger,
                        sources=note.sources,
                    )
                )
                if vector is not None:
                    await self._insert_vector(conn, "memory_note_vectors", "note_id", note.id, vector)
        except IntegrityError as exc:
            state = _sqlstate(exc)
            if state == _UNIQUE_VIOLATION:
                return False
            if state == _FOREIGN_KEY_VIOLATION:
                raise NotFound(f"note {note.id}: stream or run not found") from None
            raise
        return True

    async def notes_without_vector(self, embedder: EmbedderId, *, limit: int) -> list[Note]:
        if limit <= 0:
            return []
        async with self._tx() as conn:
            rows = await conn.execute(
                text(
                    f"SELECT {_NOTE_COLS} FROM {_NOTES} "  # noqa: S608  # constant SQL
                    "WHERE NOT EXISTS (SELECT 1 FROM memory_note_vectors v "
                    "WHERE v.note_id = n.id AND v.embedder = :e AND v.dim = :d) "
                    "ORDER BY m.wall_start DESC, n.id DESC LIMIT :limit"
                ),
                {"e": embedder.name, "d": embedder.dim, "limit": limit},
            )
            return [_note(r) for r in rows]

    async def extend_note(self, note_id: str, *, end_ms: int, wall_end: datetime) -> bool:
        async with self._tx() as conn:
            result = await conn.execute(
                text("UPDATE memory_notes SET end_ms = GREATEST(end_ms, :e) WHERE id = :id"),
                {"e": end_ms, "id": note_id},
            )
            if result.rowcount < 1:
                return False
            await conn.execute(
                text("UPDATE memory_note_meta SET wall_end = GREATEST(wall_end, :w) WHERE note_id = :id"),
                {"w": wall_end, "id": note_id},
            )
        return True

    async def add_note_vectors(self, vectors: Sequence[tuple[str, EmbeddedVector]]) -> int:
        if not vectors:
            return 0
        embedders = {v.embedder for _, v in vectors}
        for embedder in embedders:
            await self._ensure_index("memory_note_vectors", embedder)
        # The text of 16 vectors of 1000+ numbers is the one CPU-sized step: off the event loop.
        literals = await asyncio.to_thread(lambda: [vector_literal(v.values) for _, v in vectors])
        stored = 0
        async with self._tx() as conn:
            for (note_id, vector), literal in zip(vectors, literals, strict=True):
                result = await conn.execute(
                    text(
                        "INSERT INTO memory_note_vectors (note_id, embedder, dim, embedding) "
                        "SELECT n.id, :embedder, :dim, CAST(:v AS vector) "
                        "FROM memory_notes n WHERE n.id = :key "
                        "ON CONFLICT (note_id, embedder, dim) DO NOTHING"
                    ),
                    {
                        "key": note_id,
                        "embedder": vector.embedder.name,
                        "dim": vector.embedder.dim,
                        "v": literal,
                    },
                )
                stored += max(result.rowcount, 0)
        return stored

    async def vector_backlog(self, embedder: EmbedderId) -> VectorBacklog:
        async with self._tx() as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT count(*) AS waiting, "
                        "count(*) FILTER (WHERE EXISTS (SELECT 1 FROM memory_note_vectors o "
                        "WHERE o.note_id = n.id)) AS other "
                        "FROM memory_notes n WHERE NOT EXISTS (SELECT 1 FROM memory_note_vectors v "
                        "WHERE v.note_id = n.id AND v.embedder = :e AND v.dim = :d)"
                    ),
                    {"e": embedder.name, "d": embedder.dim},
                )
            ).one()
        return VectorBacklog(waiting=int(row.waiting), other_model=int(row.other))

    # --- reads --------------------------------------------------------------------------

    async def get_notes(self, ids: Sequence[str]) -> list[Note]:
        if not ids:
            return []
        async with self._tx() as conn:
            rows = await conn.execute(
                text(f"SELECT {_NOTE_COLS} FROM {_NOTES} WHERE n.id = ANY(:ids)"),  # noqa: S608  # constant SQL
                {"ids": list(ids)},
            )
            found = {n.id: n for n in map(_note, rows)}
        return [found[i] for i in ids if i in found]

    async def recent(self, stream_id: str, *, level: NoteLevel, limit: int) -> list[Note]:
        async with self._tx() as conn:
            rows = await conn.execute(
                text(
                    f"SELECT {_NOTE_COLS} FROM {_NOTES} WHERE m.stream_id = :s AND m.level = :l "  # noqa: S608  # constant SQL
                    "ORDER BY m.wall_start DESC, n.id DESC LIMIT :limit"
                ),
                {"s": stream_id, "l": int(level), "limit": limit},
            )
            return [_note(r) for r in rows]

    async def in_window(
        self, stream_id: str, *, level: NoteLevel, start: datetime, end: datetime
    ) -> list[Note]:
        async with self._tx() as conn:
            rows = await conn.execute(
                text(
                    f"SELECT {_NOTE_COLS} FROM {_NOTES} WHERE m.stream_id = :s AND m.level = :l "  # noqa: S608  # constant SQL
                    "AND m.wall_start >= :start AND m.wall_start < :end ORDER BY m.wall_start, n.id"
                ),
                {"s": stream_id, "l": int(level), "start": start, "end": end},
            )
            return [_note(r) for r in rows]

    async def rollup_candidates(
        self, level: NoteLevel, *, before: datetime, limit: int
    ) -> list[tuple[str, datetime]]:
        if limit <= 0:
            return []
        span = timedelta(seconds=WINDOW_SECONDS[level])
        async with self._tx() as conn:
            rows = await conn.execute(
                text(
                    "SELECT DISTINCT c.stream_id, date_bin(:span, c.wall_start, :origin) AS w "
                    "FROM memory_note_meta c WHERE c.level = :child "
                    "AND date_bin(:span, c.wall_start, :origin) + :span <= :before "
                    "AND NOT EXISTS (SELECT 1 FROM memory_note_meta r WHERE r.stream_id = c.stream_id "
                    "AND r.level = :level AND r.wall_start = date_bin(:span, c.wall_start, :origin)) "
                    "ORDER BY w, c.stream_id LIMIT :limit"
                ),
                {
                    "span": span,
                    "origin": _ORIGIN,
                    "child": int(level) - 1,
                    "level": int(level),
                    "before": before,
                    "limit": limit,
                },
            )
            return [(r.stream_id, r.w) for r in rows]

    async def search_text(self, query: str, filters: MemoryFilters, *, limit: int) -> list[NoteHit]:
        tsq = _tsquery(query)
        if not tsq:
            return []
        params: dict[str, Any] = {"q": tsq, "limit": limit}
        where = _filters(filters, params)
        sql = (
            f"SELECT {_NOTE_COLS}, ts_rank(n.tsv, q.q, 1) AS rank "  # noqa: S608  # filters are bound
            f"FROM {_NOTES}, to_tsquery('english', :q) AS q(q) "
            f"WHERE n.tsv @@ q.q AND {where} ORDER BY rank DESC, n.id LIMIT :limit"
        )
        async with self._tx() as conn:
            rows = await conn.execute(text(sql), params)
            return [NoteHit(_note(r), float(r.rank)) for r in rows]

    async def _nearest(self, conn: AsyncConnection) -> None:
        await conn.execute(text("SELECT set_config('hnsw.ef_search', :ef, true)"), {"ef": str(EF_SEARCH)})
        await conn.execute(text("SELECT set_config('hnsw.iterative_scan', 'relaxed_order', true)"))

    async def search_vector(
        self, vector: EmbeddedVector, filters: MemoryFilters, *, limit: int
    ) -> list[NoteHit]:
        predicate, cast = _embedder_sql(vector.embedder)
        params: dict[str, Any] = {"v": vector_literal(vector.values), "limit": limit}
        where = _filters(filters, params)
        sql = (
            f"SELECT {_NOTE_COLS}, d.distance FROM ("  # noqa: S608  # literals checked in _embedder_sql
            f"SELECT v.note_id, (v.embedding::{cast}) <=> CAST(:v AS {cast}) AS distance "
            f"FROM memory_note_vectors v JOIN {_NOTES} ON n.id = v.note_id "
            f"WHERE v.{predicate.replace(' AND dim', ' AND v.dim')} AND {where} "
            "ORDER BY distance LIMIT :limit) d "
            f"JOIN {_NOTES} ON n.id = d.note_id ORDER BY d.distance, n.id"
        )
        async with self._tx() as conn:
            await self._nearest(conn)
            rows = await conn.execute(text(sql), params)
            return [NoteHit(_note(r), float(r.distance)) for r in rows]

    async def search_keyframes(
        self, vector: EmbeddedVector, filters: MemoryFilters, *, limit: int
    ) -> list[KeyframeHit]:
        predicate, cast = _embedder_sql(vector.embedder)
        params: dict[str, Any] = {"v": vector_literal(vector.values), "limit": limit}
        where = _filters(filters, params)
        sql = (
            f"SELECT {_NOTE_COLS}, d.frame_id, d.distance FROM ("  # noqa: S608  # literals checked in _embedder_sql
            f"SELECT n.id AS note_id, f.frame_id, (f.embedding::{cast}) <=> CAST(:v AS {cast}) AS distance "
            f"FROM frame_vectors f JOIN {_NOTES} ON n.keyframe_id = f.frame_id "
            f"WHERE f.{predicate.replace(' AND dim', ' AND f.dim')} AND {where} "
            "ORDER BY distance LIMIT :limit) d "
            f"JOIN {_NOTES} ON n.id = d.note_id ORDER BY d.distance, n.id"
        )
        async with self._tx() as conn:
            await self._nearest(conn)
            rows = await conn.execute(text(sql), params)
            return [KeyframeHit(_note(r), r.frame_id, float(r.distance)) for r in rows]

    async def keyframe_paths(self, frame_ids: Sequence[str]) -> dict[str, str]:
        if not frame_ids:
            return {}
        async with self._tx() as conn:
            rows = await conn.execute(
                text("SELECT id, path FROM frames WHERE id = ANY(:ids)"), {"ids": list(frame_ids)}
            )
            return {r.id: r.path for r in rows}

    # --- retention ----------------------------------------------------------------------

    async def expire_scene_notes(
        self,
        before: datetime,
        *,
        limit: int,
        stream_id: str | None = None,
        dry_run: bool = False,
        now: datetime | None = None,
    ) -> ExpiredNotes:
        if limit <= 0:
            return ExpiredNotes(deleted=0)
        if stream_id is not None and now is None and not dry_run:
            raise ValueError("a stream's notes are removed with `now`: the statement checks its setting")
        doomed = (
            "SELECT n.id, n.keyframe_id FROM memory_notes n "  # noqa: S608  # constant SQL, values bound
            "JOIN memory_note_meta m ON m.note_id = n.id "
            # by its end: a note a static scene keeps extending is still current (wall_start is
            # there too, so the (stream_id, level, wall_start) index bounds the scan)
            "WHERE m.level = 0 AND m.wall_start < :before AND m.wall_end < :before "
            + ("AND m.stream_id = :s AND n.stream_id = :s " if stream_id is not None else "")
            + (f"AND {STREAM_ALLOWS} " if stream_id is not None and not dry_run else "")
            + "AND EXISTS ("
            "SELECT 1 FROM memory_note_meta r WHERE r.stream_id = m.stream_id AND r.level = 1 "
            "AND r.wall_start = date_bin(:span, m.wall_start, :origin)) "
            "ORDER BY m.wall_start, n.id LIMIT :limit"
        )
        params: dict[str, Any] = {
            "before": before,
            "span": timedelta(seconds=WINDOW_SECONDS[NoteLevel.TEN_MINUTES]),
            "origin": _ORIGIN,
            "limit": limit,
        }
        if stream_id is not None:
            params["s"] = stream_id
            params["now"] = now
        if dry_run:
            async with self._tx() as conn:
                n = await conn.scalar(text(f"SELECT count(*) FROM ({doomed}) d"), params)  # noqa: S608  # constant SQL
            return ExpiredNotes(deleted=int(n or 0))
        async with self._tx() as conn:
            row = (
                await conn.execute(
                    text(
                        f"WITH doomed AS ({doomed} FOR UPDATE OF n SKIP LOCKED), "  # noqa: S608  # constant SQL
                        "gone AS (DELETE FROM memory_notes n USING doomed d WHERE n.id = d.id "
                        "RETURNING d.keyframe_id) "
                        "SELECT count(*) AS deleted, "
                        "array_agg(DISTINCT keyframe_id) FILTER (WHERE keyframe_id IS NOT NULL) AS frames "
                        "FROM gone"
                    ),
                    params,
                )
            ).one()
            frames = list(row.frames or [])
            paths: list[str] = []
            if frames:
                result = await conn.execute(
                    text(
                        "DELETE FROM frames f WHERE f.id = ANY(:ids) "
                        "AND NOT EXISTS (SELECT 1 FROM memory_notes n WHERE n.keyframe_id = f.id) "
                        "AND NOT EXISTS (SELECT 1 FROM events e WHERE e.frame_id = f.id) RETURNING f.path"
                    ),
                    {"ids": frames},
                )
                paths = sorted(result.scalars())
        return ExpiredNotes(deleted=int(row.deleted), frame_paths=paths)

    async def referenced_frame_paths(self, paths: Sequence[str]) -> set[str]:
        if not paths:
            return set()
        params: dict[str, Any] = {"paths": list(paths)}
        parsed = [p for p in map(parse_frame_key, paths) if p is not None]
        by_time = ""
        if len(parsed) == len(paths):  # by (run_id, t_media_ms): the index, not a scan of all paths
            by_time = "f.run_id = ANY(:runs) AND f.t_media_ms = ANY(:ts) AND "
            params |= {"runs": sorted({r for r, _ in parsed}), "ts": sorted({t for _, t in parsed})}
        async with self._tx() as conn:
            rows = await conn.execute(
                text(
                    f"SELECT f.path FROM frames f WHERE {by_time}f.path = ANY(:paths) AND ("  # noqa: S608  # constant SQL
                    "EXISTS (SELECT 1 FROM events e WHERE e.frame_id = f.id) "
                    "OR EXISTS (SELECT 1 FROM memory_notes n WHERE n.keyframe_id = f.id))"
                ),
                params,
            )
            return set(rows.scalars())

    async def runs_past_retention(self, stream_id: str, *, before: datetime, now: datetime) -> list[str]:
        async with self._tx() as conn:
            rows = await conn.execute(
                text(
                    "SELECT r.id FROM runs r WHERE r.stream_id = :s AND r.ended_at IS NOT NULL "  # noqa: S608  # constant SQL, values bound
                    f"AND r.ended_at < :before AND {STREAM_ALLOWS} ORDER BY r.id"
                ),
                {"s": stream_id, "before": before, "now": now},
            )
            return list(rows.scalars())

    async def stream_retention(self) -> list[tuple[str, int | None]]:
        async with self._tx() as conn:
            rows = await conn.execute(text("SELECT id, retention_days FROM streams ORDER BY id"))
            return [(r.id, r.retention_days) for r in rows]

    async def decision_partitions(self) -> list[tuple[str, datetime, datetime]]:
        async with self._tx() as conn:
            rows = await conn.execute(
                text(
                    "SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
                    "JOIN pg_class p ON p.oid = i.inhparent WHERE p.relname = 'decisions' "
                    "AND c.relname <> :default ORDER BY c.relname"
                ),
                {"default": DEFAULT_PARTITION},
            )
            names = [n for n in rows.scalars() if _PARTITION.fullmatch(n)]
        return [(n, *partition_bounds(n)) for n in names]

    async def drop_decision_partition(self, name: str, *, now: datetime | None = None) -> bool:
        lower, upper = partition_bounds(name)  # raises ValueError for anything but a monthly name
        async with self._tx() as conn:
            await conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": PARTITION_LOCK_KEY})
            if now is not None:
                # The plan is minutes old by now (the rollups run in between): read every stream
                # that may have rows in this month again, locked FOR SHARE (a PATCH of its setting
                # takes FOR UPDATE, so it waits until this transaction ends), and drop only if each
                # one's setting still lets go of the whole month.
                rows = (
                    await conn.execute(
                        text(
                            "SELECT s.retention_days, s.retention_held_days, s.retention_hold_until "
                            "FROM streams s WHERE EXISTS (SELECT 1 FROM runs r WHERE r.stream_id = s.id "
                            "AND r.started_at < :upper AND (r.ended_at IS NULL OR r.ended_at >= :lower)) "
                            "ORDER BY s.id FOR SHARE OF s"
                        ),
                        {"lower": lower, "upper": upper},
                    )
                ).all()
                for days, held, until in rows:
                    cut = removal_cutoff(days, held, until, now)
                    if cut is None or cut < upper:
                        return False
            exists = await conn.scalar(text("SELECT to_regclass(:n) IS NOT NULL"), {"n": name})
            if exists:
                # The runs' marks move past the rows this drop removes, in the same transaction
                # (a partition is only dropped when every stream's cutoff is past its upper bound).
                await conn.execute(
                    text(
                        UPSERT_MARK.format(
                            source=f"(SELECT DISTINCT ON (run_id) run_id, t_media_ms, wall_time FROM {name} "  # noqa: S608  # constant SQL, values bound
                            "ORDER BY run_id, t_media_ms DESC) top"
                        )
                    )
                )
            await conn.execute(text(f"DROP TABLE IF EXISTS {name}"))
        return True

    async def delete_decisions(
        self,
        stream_id: str,
        *,
        before: datetime,
        limit: int,
        now: datetime,
        per_run: dict[str, int] | None = None,
    ) -> int:
        if limit <= 0:
            return 0
        async with self._tx() as conn:
            # The newest deleted decision of each run (older than the cutoff) becomes the run's mark
            # in the same statement: events, localizations and frames up to it may go next
            # (domain.retention). A pass that stops after this leaves a mark that is never behind.
            result = await conn.execute(
                text(
                    "WITH k AS (SELECT x.run_id, x.ask_id, x.t_media_ms, x.wall_time FROM decisions x "  # noqa: S608  # constant SQL, values bound
                    "JOIN runs r ON r.id = x.run_id WHERE r.stream_id = :s AND x.wall_time < :before "
                    f"AND {STREAM_ALLOWS} ORDER BY x.wall_time LIMIT :limit), "
                    "gone AS (DELETE FROM decisions d USING k "
                    "WHERE d.run_id = k.run_id AND d.ask_id = k.ask_id AND d.t_media_ms = k.t_media_ms "
                    "AND d.wall_time = k.wall_time RETURNING d.run_id, d.t_media_ms, d.wall_time), "
                    "top AS (SELECT DISTINCT ON (run_id) run_id, t_media_ms, wall_time FROM gone "
                    "ORDER BY run_id, t_media_ms DESC), "
                    f"marked AS ({UPSERT_MARK.format(source='top')} RETURNING 1) "
                    "SELECT run_id, count(*) AS n FROM gone GROUP BY run_id"
                ),
                {"s": stream_id, "before": before, "limit": limit, "now": now},
            )
            counts = {str(r.run_id): int(r.n) for r in result}
            if per_run is not None:
                for run_id, n in counts.items():
                    per_run[run_id] = per_run.get(run_id, 0) + n
            return sum(counts.values())

    async def counts(self) -> MemoryCounts:
        async with self._tx() as conn:
            levels = await conn.execute(
                text(f"SELECT m.level, count(*) AS n FROM {_NOTES} GROUP BY m.level ORDER BY m.level")  # noqa: S608  # constant SQL
            )
            notes = {int(r.level): int(r.n) for r in levels}
            row = (
                await conn.execute(
                    text(
                        "SELECT (SELECT count(*) FROM frames) AS frames, "
                        "(SELECT count(*) FROM decisions) AS decisions, "
                        "(SELECT count(*) FROM memory_note_vectors) AS nv, "
                        "(SELECT count(*) FROM frame_vectors) AS fv"
                    )
                )
            ).one()
        return MemoryCounts(
            notes=notes, frames=row.frames, decisions=row.decisions, note_vectors=row.nv, frame_vectors=row.fv
        )
