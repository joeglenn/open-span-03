"""PostgreSQL RetentionRepository (ports.retention): the bounded statements of the retention pass
on live runs, the marks where runs' kept history starts, and the cheap reads behind the disk-use
figures.

Each method is one short transaction on its own connection (the retention job's pool, without the
API's limits). Every deleting statement names the stream (`r.stream_id = :s`) and the cutoff
(`:before`) in its own WHERE clause, computes whether a run is past its cutoff from the run row
itself, and deletes at most `:limit` rows chosen oldest first; with `dry_run` the same selection is
counted and nothing is written.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from openspan03.adapters.persistence.memory_repo import UPSERT_MARK
from openspan03.domain.retention import RunTrim, TrimBatch, TrimRun
from openspan03.errors import DatabaseUnavailable
from openspan03.ports.retention import CountedTable, RunInfo, TableSize
from openspan03.ports.storage import parse_frame_key

_TIME_COLUMN: dict[str, str] = {
    "decisions": "t_media_ms",
    "events": "start_ms",
    "localizations": "t_media_ms",
    "frames": "t_media_ms",
}


def _past(older: str) -> str:
    """A row of run `r` (mark `w`) is past the stream's cutoff: its run ended before the cutoff, or
    `older` (the row is at or before the mark) holds and the mark's wall time is older than it."""
    return f"((r.ended_at IS NOT NULL AND r.ended_at < :before) OR (w.trimmed_to_at < :before AND {older}))"


def _finish(select_doomed: str, delete: str, *, dry_run: bool) -> str:
    """The doomed rows counted (dry run) or deleted (with RETURNING `delete`'s columns)."""
    if dry_run:
        return f"WITH doomed AS ({select_doomed}) SELECT count(*) AS n FROM doomed"  # noqa: S608  # constant SQL, values bound
    return f"WITH doomed AS ({select_doomed}) {delete}"


class SqlRetentionRepository:
    def __init__(self, engine: AsyncEngine, *, acquire_s: float | None = None) -> None:
        self._engine = engine
        self._acquire_s = acquire_s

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

    # --- marks ------------------------------------------------------------------------------

    async def advance_trims_from_frames(self, stream_id: str, *, before: datetime) -> int:
        # Per run: the first kept frame above the mark that is not older than the cutoff bounds the
        # search, so only the frames between the mark and the cutoff are read (one hour's worth at
        # a steady pass, the whole backlog once after an upgrade).
        sql = (
            "WITH found AS (SELECT r.id AS run_id, x.t_media_ms, x.wall_time FROM runs r "  # noqa: S608  # constant SQL, values bound
            "LEFT JOIN run_trims w ON w.run_id = r.id "
            "CROSS JOIN LATERAL (SELECT f.t_media_ms, f.wall_time FROM frames f "
            "WHERE f.run_id = r.id AND f.t_media_ms > COALESCE(w.trimmed_to_ms, -1) "
            "AND f.wall_time < :before AND f.t_media_ms < COALESCE((SELECT min(g.t_media_ms) FROM frames g "
            "WHERE g.run_id = r.id AND g.t_media_ms > COALESCE(w.trimmed_to_ms, -1) "
            "AND g.wall_time >= :before), 9223372036854775807) "
            "ORDER BY f.t_media_ms DESC LIMIT 1) x WHERE r.stream_id = :s), "
            f"marked AS ({UPSERT_MARK.format(source='found')} RETURNING 1) "
            "SELECT count(*) FROM marked"
        )
        async with self._tx() as conn:
            return int(await conn.scalar(text(sql), {"s": stream_id, "before": before}) or 0)

    async def trim_runs(self, stream_id: str, *, before: datetime) -> list[TrimRun]:
        async with self._tx() as conn:
            rows = await conn.execute(
                text(
                    "SELECT r.id, (r.ended_at IS NOT NULL AND r.ended_at < :before) AS whole, "
                    "w.trimmed_to_ms FROM runs r LEFT JOIN run_trims w ON w.run_id = r.id "
                    "WHERE r.stream_id = :s AND ((r.ended_at IS NOT NULL AND r.ended_at < :before) "
                    "OR w.trimmed_to_at < :before) ORDER BY r.started_at, r.id"
                ),
                {"s": stream_id, "before": before},
            )
            return [TrimRun(r.id, bool(r.whole), r.trimmed_to_ms) for r in rows]

    async def run_trims(self, run_ids: Sequence[str]) -> dict[str, RunTrim]:
        if not run_ids:
            return {}
        async with self._tx() as conn:
            rows = await conn.execute(
                text("SELECT run_id, trimmed_to_ms, trimmed_to_at FROM run_trims WHERE run_id = ANY(:ids)"),
                {"ids": list(run_ids)},
            )
            return {r.run_id: RunTrim(r.run_id, int(r.trimmed_to_ms), r.trimmed_to_at) for r in rows}

    async def marked_runs(self) -> list[tuple[str, str, int]]:
        async with self._tx() as conn:
            rows = await conn.execute(
                text(
                    "SELECT w.run_id, r.stream_id, w.trimmed_to_ms FROM run_trims w "
                    "JOIN runs r ON r.id = w.run_id JOIN streams s ON s.id = r.stream_id "
                    "WHERE s.retention_days IS NOT NULL ORDER BY w.run_id"
                )
            )
            return [(r.run_id, r.stream_id, int(r.trimmed_to_ms)) for r in rows]

    # --- deletes ------------------------------------------------------------------------------

    async def keep_events(self, stream_id: str) -> list[str]:
        async with self._tx() as conn:
            rows = await conn.execute(
                text(
                    "SELECT DISTINCT ON (e.ask_id) e.id FROM events e JOIN runs r ON r.id = e.run_id "
                    "WHERE r.stream_id = :s AND e.ask_id IS NOT NULL AND e.kind = 'state_change' "
                    "AND e.confirmed IS NOT FALSE AND e.to_state IS NOT NULL "
                    "ORDER BY e.ask_id, r.started_at DESC, r.id DESC, e.start_ms DESC, e.id DESC"
                ),
                {"s": stream_id},
            )
            return sorted(rows.scalars())

    async def _batch(self, sql: str, params: dict[str, Any], *, dry_run: bool) -> int:
        async with self._tx() as conn:
            if dry_run:
                return int(await conn.scalar(text(sql), params) or 0)
            result = await conn.execute(text(sql), params)
            return max(result.rowcount, 0)

    async def trim_events(
        self,
        stream_id: str,
        run: TrimRun,
        *,
        before: datetime,
        keep: Sequence[str],
        limit: int,
        dry_run: bool = False,
    ) -> TrimBatch:
        if limit <= 0:
            return TrimBatch(0)
        past = _past("COALESCE(x.end_ms, x.start_ms) <= w.trimmed_to_ms")
        doomed = (
            "SELECT x.id FROM events x JOIN runs r ON r.id = x.run_id "  # noqa: S608  # constant SQL, values bound
            "LEFT JOIN run_trims w ON w.run_id = r.id "
            f"WHERE x.run_id = :r AND r.stream_id = :s AND {past} "
            # a standing change that has not ended is still going on (in a run that did not end)
            "AND NOT (x.kind = 'state_change' AND x.end_ms IS NULL AND x.confirmed IS NOT FALSE "
            "AND NOT (r.ended_at IS NOT NULL AND r.ended_at < :before)) "
            "AND x.id <> ALL(CAST(:keep AS text[])) "
            "ORDER BY x.start_ms, x.id LIMIT :limit"
        )
        sql = _finish(doomed, "DELETE FROM events e USING doomed d WHERE e.id = d.id", dry_run=dry_run)
        params = {"r": run.run_id, "s": stream_id, "before": before, "keep": list(keep), "limit": limit}
        return TrimBatch(await self._batch(sql, params, dry_run=dry_run))

    async def trim_localizations(
        self, stream_id: str, run: TrimRun, *, before: datetime, limit: int, dry_run: bool = False
    ) -> TrimBatch:
        if limit <= 0:
            return TrimBatch(0)
        doomed = (
            "SELECT x.id FROM localizations x JOIN runs r ON r.id = x.run_id "  # noqa: S608  # constant SQL, values bound
            "LEFT JOIN run_trims w ON w.run_id = r.id "
            f"WHERE x.run_id = :r AND r.stream_id = :s AND {_past('x.t_media_ms <= w.trimmed_to_ms')} "
            "ORDER BY x.t_media_ms, x.id LIMIT :limit"
        )
        sql = _finish(doomed, "DELETE FROM localizations l USING doomed d WHERE l.id = d.id", dry_run=dry_run)
        params = {"r": run.run_id, "s": stream_id, "before": before, "limit": limit}
        return TrimBatch(await self._batch(sql, params, dry_run=dry_run))

    async def trim_frames(
        self, stream_id: str, *, before: datetime, limit: int, dry_run: bool = False
    ) -> TrimBatch:
        if limit <= 0:
            return TrimBatch(0)
        doomed = (
            "SELECT f.id FROM frames f JOIN runs r ON r.id = f.run_id "  # noqa: S608  # constant SQL, values bound
            "WHERE r.stream_id = :s AND f.wall_time < :before "
            "AND NOT EXISTS (SELECT 1 FROM events e WHERE e.frame_id = f.id) "
            "AND NOT EXISTS (SELECT 1 FROM memory_notes n WHERE n.keyframe_id = f.id) "
            "ORDER BY f.wall_time, f.id LIMIT :limit" + ("" if dry_run else " FOR UPDATE OF f SKIP LOCKED")
        )
        params = {"s": stream_id, "before": before, "limit": limit}
        if dry_run:
            return TrimBatch(await self._batch(_finish(doomed, "", dry_run=True), params, dry_run=True))
        sql = _finish(
            doomed,
            "DELETE FROM frames f USING doomed d WHERE f.id = d.id RETURNING f.run_id, f.path",
            dry_run=False,
        )
        async with self._tx() as conn:
            rows = (await conn.execute(text(sql), params)).all()
        return TrimBatch(len(rows), sorted((r.run_id, r.path) for r in rows))

    async def existing_frame_keys(self, keys: Sequence[str]) -> set[str]:
        if not keys:
            return set()
        parsed = [p for p in map(parse_frame_key, keys) if p is not None]
        if not parsed:
            return set()
        async with self._tx() as conn:  # by (run_id, t_media_ms): the index, not a scan of all paths
            rows = await conn.execute(
                text(
                    "SELECT path FROM frames WHERE run_id = ANY(:runs) AND t_media_ms = ANY(:ts) "
                    "AND path = ANY(:k)"
                ),
                {
                    "runs": sorted({r for r, _ in parsed}),
                    "ts": sorted({t for _, t in parsed}),
                    "k": list(keys),
                },
            )
            return set(rows.scalars())

    # --- disk-use figures -----------------------------------------------------------------

    async def usage_runs(self) -> list[RunInfo]:
        async with self._tx() as conn:
            rows = await conn.execute(
                text(
                    "SELECT id, stream_id, started_at, ended_at, "
                    "COALESCE((stats->>'last_t_media_ms')::bigint, -1) AS head FROM runs ORDER BY id"
                )
            )
            return [RunInfo(r.id, r.stream_id, r.started_at, r.ended_at, int(r.head)) for r in rows]

    async def count_rows(
        self, table: CountedTable, run_id: str, *, after_ms: int | None, upto_ms: int | None
    ) -> int:
        col = _TIME_COLUMN[table]  # KeyError for anything else: the name is never user input
        conds = ["run_id = :r"]
        params: dict[str, Any] = {"r": run_id}
        if after_ms is not None:
            conds.append(f"{col} > :a")
            params["a"] = after_ms
        if upto_ms is not None:
            conds.append(f"{col} <= :b")
            params["b"] = upto_ms
        async with self._tx() as conn:
            sql = f"SELECT count(*) FROM {table} WHERE {' AND '.join(conds)}"  # noqa: S608  # constant names
            return int(await conn.scalar(text(sql), params) or 0)

    async def note_counts(self, *, since: datetime) -> dict[str, tuple[int, int]]:
        async with self._tx() as conn:
            rows = await conn.execute(
                text(
                    "SELECT stream_id, count(*) AS n, count(*) FILTER (WHERE wall_start >= :since) AS recent "
                    "FROM memory_note_meta GROUP BY stream_id"
                ),
                {"since": since},
            )
            return {r.stream_id: (int(r.n), int(r.recent)) for r in rows}

    async def oldest_kept(self) -> dict[str, datetime]:
        async with self._tx() as conn:
            rows = await conn.execute(
                text(
                    "SELECT r.stream_id, min(LEAST(d.w, f.w)) AS oldest FROM runs r "
                    "LEFT JOIN LATERAL (SELECT x.wall_time AS w FROM decisions x WHERE x.run_id = r.id "
                    "ORDER BY x.t_media_ms LIMIT 1) d ON true "
                    "LEFT JOIN LATERAL (SELECT y.wall_time AS w FROM frames y WHERE y.run_id = r.id "
                    "ORDER BY y.t_media_ms LIMIT 1) f ON true GROUP BY r.stream_id"
                )
            )
            return {r.stream_id: r.oldest for r in rows if r.oldest is not None}

    async def table_sizes(self) -> dict[str, TableSize]:
        async with self._tx() as conn:
            decisions = (
                await conn.execute(
                    text(
                        "SELECT COALESCE(sum(pg_total_relation_size(p.relid)), 0) AS b, "
                        "COALESCE(sum(GREATEST(c.reltuples, 0)) FILTER (WHERE p.isleaf), 0) AS n "
                        "FROM pg_partition_tree('decisions') p JOIN pg_class c ON c.oid = p.relid"
                    )
                )
            ).one()
            out = {"decisions": TableSize(int(decisions.b), int(decisions.n))}
            groups = {
                "events": ("events",),
                "localizations": ("localizations",),
                "frames": ("frames", "frame_vectors"),
                "notes": ("memory_notes", "memory_note_meta", "memory_note_vectors"),
            }
            for name, tables in groups.items():
                size = 0
                for table in tables:
                    size += int(
                        await conn.scalar(
                            text("SELECT pg_total_relation_size(CAST(:t AS regclass))"), {"t": table}
                        )
                        or 0
                    )
                main = tables[0]
                rows = await conn.scalar(
                    text("SELECT reltuples FROM pg_class WHERE oid = CAST(:t AS regclass)"), {"t": main}
                )
                if rows is None or rows < 0:  # never analysed (a new, small table): count it
                    rows = await conn.scalar(text(f"SELECT count(*) FROM {main}"))  # noqa: S608  # constant names
                out[name] = TableSize(size, int(rows or 0))
            db = await conn.scalar(text("SELECT pg_database_size(current_database())"))
            out["database"] = TableSize(int(db or 0), 0)
        return out
