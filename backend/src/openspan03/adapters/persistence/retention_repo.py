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
from openspan03.adapters.persistence.retention_sql import STREAM_ALLOWS, STREAM_ALLOWS_ALERTS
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


# An alert of run `r` (alias `x`) provably older than `:alerts_before` (domain.retention.alert_cutoff):
# its run ended before it, or the first kept frame of the run at or after the alert's media time is
# older than it (media time and wall time grow together within a run, so the alert is older still).
# One index probe of frames (run_id, t_media_ms). An alert without such a frame on a run that has
# not ended stays (its age cannot be proven).
_ALERT_OLD = (
    "((r.ended_at IS NOT NULL AND r.ended_at < CAST(:alerts_before AS timestamptz)) "
    "OR (SELECT g.wall_time FROM frames g WHERE g.run_id = x.run_id "
    "AND g.t_media_ms >= COALESCE(x.end_ms, x.start_ms) ORDER BY g.t_media_ms LIMIT 1) "
    "< CAST(:alerts_before AS timestamptz))"
)

# An event of run `r` (alias `x`) that retention may remove at all (the rule of
# domain.retention.event_is_kept, in SQL): not an alert nobody acknowledged unless it is past the
# alert cutoff (`:alerts_before`, null: never), and not the newest standing change of its ask and
# state. "Newer" is a later standing change of the same ask and state in the same run, or in a run of
# the stream that started later. Each is one backward probe of ix_events_standing (ORDER BY ... DESC
# LIMIT 1 in the index's own order), never a sort or a scan of the stream's events.
_NEWEST_IN_RUN = (
    "(SELECT y.start_ms, y.id FROM events y WHERE y.run_id = {run} AND y.ask_id = x.ask_id "
    "AND y.to_state = x.to_state AND y.kind = 'state_change' AND y.confirmed IS NOT FALSE "
    "ORDER BY y.start_ms DESC, y.id DESC LIMIT 1)"
)


def _event_removable(*, guarded: bool) -> str:
    """`guarded`: a deleting statement, which checks the alert cutoff against the stream's own row
    too (STREAM_ALLOWS_ALERTS); a count or a probe may leave that out."""
    alert_past = (
        "CAST(:alerts_before AS timestamptz) IS NOT NULL AND "
        + (f"{STREAM_ALLOWS_ALERTS} AND " if guarded else "")
        + _ALERT_OLD
    )
    return (
        f"NOT (x.kind = 'alert' AND NOT x.acknowledged AND NOT COALESCE(({alert_past}), false)) "  # noqa: S608  # constant SQL text
        "AND (x.kind <> 'state_change' OR x.ask_id IS NULL OR x.to_state IS NULL OR x.confirmed IS FALSE "
        f"OR (x.start_ms, x.id) < {_NEWEST_IN_RUN.format(run='x.run_id')} "
        "OR EXISTS (SELECT 1 FROM runs r2 WHERE r2.stream_id = r.stream_id "
        "AND (r2.started_at, r2.id) > (r.started_at, r.id) "
        f"AND (SELECT n.id FROM {_NEWEST_IN_RUN.format(run='r2.id')} n) IS NOT NULL OFFSET 0))"
    )


# Rows of run `r` (mark `w`) retention may remove now, up to the media time `{upto}` (the run's
# mark as the pass read it; no bound for a run that ended before the cutoff). The same text
# selects a batch (trim_events, trim_localizations) and tells whether a run has anything left
# (trim_runs), so a run is visited exactly while a batch would find something.
def _events_past(*, guarded: bool) -> str:
    return (
        _past("COALESCE(x.end_ms, x.start_ms) <= w.trimmed_to_ms")
        # a standing change that has not ended is still going on (in a run that did not end)
        + " AND NOT (x.kind = 'state_change' AND x.end_ms IS NULL AND x.confirmed IS NOT FALSE "
        "AND NOT (r.ended_at IS NOT NULL AND r.ended_at < :before)) "
        f"AND {_event_removable(guarded=guarded)} AND x.start_ms <= {{upto}}"
    )


_LOCS_PAST = _past("x.t_media_ms <= w.trimmed_to_ms") + " AND x.t_media_ms <= {upto}"
# A run's bound in trim_runs: the same as _upto, in SQL.
_RUN_UPTO = "CASE WHEN r.ended_at IS NOT NULL AND r.ended_at < :before THEN :nobound ELSE w.trimmed_to_ms END"


def _frames_doomed(*, guarded: bool, lock: bool) -> str:
    """Kept-frame rows of stream `:s` older than `:before` that nothing points to, oldest first,
    up to `:limit`. Per run of the stream, in the order of the run index (run_id, t_media_ms), up
    to the first frame that is not older than the cutoff: only the run's old frames are read (a few
    pinned ones once the backlog is gone), never every frame of the run, and each candidate is
    checked against events and notes through their indexes, never by a scan of either table.
    `guarded`: with the stream's own check (STREAM_ALLOWS); only a count may leave it out."""
    return (
        "SELECT f.id FROM runs r CROSS JOIN LATERAL (SELECT f.id, f.wall_time FROM frames f "  # noqa: S608  # constant SQL, values bound
        "WHERE f.run_id = r.id AND f.wall_time < :before "
        "AND f.t_media_ms < COALESCE((SELECT min(g.t_media_ms) FROM frames g "
        "WHERE g.run_id = r.id AND g.wall_time >= :before), :nobound) "
        # OFFSET 0 keeps each check a lookup per candidate (an index probe): as a join, the
        # planner may hash the whole events table, every stream's, for each batch.
        "AND NOT EXISTS (SELECT 1 FROM events e WHERE e.frame_id = f.id OFFSET 0) "
        "AND NOT EXISTS (SELECT 1 FROM memory_notes n WHERE n.keyframe_id = f.id OFFSET 0) "
        "ORDER BY f.t_media_ms LIMIT :limit"
        + (" FOR UPDATE OF f SKIP LOCKED" if lock else "")
        + ") f WHERE r.stream_id = :s"
        + (f" AND {STREAM_ALLOWS}" if guarded else "")
        + " ORDER BY f.wall_time, f.id LIMIT :limit"
    )


def _finish(select_doomed: str, delete: str, *, dry_run: bool) -> str:
    """The doomed rows counted (dry run) or deleted (with RETURNING `delete`'s columns)."""
    if dry_run:
        return f"WITH doomed AS ({select_doomed}) SELECT count(*) AS n FROM doomed"  # noqa: S608  # constant SQL, values bound
    return f"WITH doomed AS ({select_doomed}) {delete}"


# One table: its bytes, rows, the average stored width of a row's columns (pg_stats), the key
# width of each plain b-tree index, and the bytes estimated per table instead of per row (other
# indexes, such as vector indexes, and TOAST).
_ROW_BYTES_SQL = """
WITH t AS (SELECT CAST(:t AS regclass) AS oid),
s AS (
  SELECT st.attname, st.avg_width FROM pg_stats st, t
  WHERE st.schemaname = current_schema() AND st.tablename = (SELECT relname FROM pg_class WHERE oid = t.oid)
    AND NOT st.inherited
),
idx AS (
  SELECT am.amname = 'btree' AND NOT (0 = ANY(i.indkey::int2[])) AS plain,
    (SELECT COALESCE(sum(s.avg_width), 0) FROM unnest(i.indkey::int2[]) k
       JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k JOIN s ON s.attname = a.attname) AS w,
    pg_relation_size(i.indexrelid) AS b
  FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid JOIN pg_am am ON am.oid = c.relam, t
  WHERE i.indrelid = t.oid
)
SELECT pg_total_relation_size(t.oid) AS total_b,
  (SELECT reltuples FROM pg_class WHERE oid = t.oid) AS rows,
  (SELECT sum(avg_width) FROM s) AS heap_w,
  (SELECT count(*) FROM s) AS n_stats,
  (SELECT count(*) FROM pg_attribute WHERE attrelid = t.oid AND attnum > 0 AND NOT attisdropped) AS n_cols,
  (SELECT array_agg(w) FROM idx WHERE plain) AS btree_w,
  COALESCE((SELECT sum(b) FROM idx WHERE NOT plain), 0)
    + pg_total_relation_size(t.oid) - pg_relation_size(t.oid) - pg_indexes_size(t.oid) AS other_b
FROM t
"""

_NO_BOUND = 9223372036854775807


def _upto(run: TrimRun) -> int:
    """An upper bound for the run index scan of one statement: the run's mark as the pass read it
    (marks only move forward, so it can only keep more than the statement's own condition), none
    for a run that ended before the cutoff. A live run's rows above its mark are never read."""
    if run.whole or run.trimmed_to_ms is None:
        return _NO_BOUND
    return run.trimmed_to_ms


_TUPLE_OVERHEAD = 40  # heap tuple header (24), line pointer (4), alignment padding of the columns (about 12)
_INDEX_OVERHEAD = 12  # index tuple header (8) and line pointer (4)
_INDEX_FILL = 0.9  # b-tree leaf pages are filled to 90 %


def row_bytes_estimate(heap_width: float, index_widths: Sequence[float]) -> float:
    """Bytes one row takes in its table and its plain b-tree indexes, from the columns' average
    stored widths. Measured against tables rewritten without free space (VACUUM FULL), on rows
    like the soak's: 2 to 9 % under the real size (docs/operations.md, "Disk use per stream")."""
    return heap_width + _TUPLE_OVERHEAD + sum((w + _INDEX_OVERHEAD) / _INDEX_FILL for w in index_widths)


UNANALYSED_COUNT_CAP = 100_000  # rows counted of a table PostgreSQL has not analysed yet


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

    async def advance_trims_from_frames(self, stream_id: str, *, before: datetime, now: datetime) -> int:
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
            f"ORDER BY f.t_media_ms DESC LIMIT 1) x WHERE r.stream_id = :s AND {STREAM_ALLOWS}), "
            f"marked AS ({UPSERT_MARK.format(source='found')} RETURNING 1) "
            "SELECT count(*) FROM marked"
        )
        async with self._tx() as conn:
            return int(await conn.scalar(text(sql), {"s": stream_id, "before": before, "now": now}) or 0)

    async def trim_runs(
        self, stream_id: str, *, before: datetime, alerts_before: datetime | None = None
    ) -> list[TrimRun]:
        async with self._tx() as conn:
            rows = await conn.execute(
                text(
                    # only runs a batch would find something in, and which kinds: one probe each,
                    # no statement per emptied run on every pass
                    "SELECT * FROM (SELECT r.id, r.started_at, "  # noqa: S608  # constant SQL, values bound
                    "(r.ended_at IS NOT NULL AND r.ended_at < :before) AS whole, w.trimmed_to_ms, "
                    # the first removable event in the run index's order, and the oldest heatmap row
                    # (both a forward probe of the run index, stopping at the first hit)
                    "(SELECT x.id FROM events x WHERE x.run_id = r.id AND "
                    f"{_events_past(guarded=False).format(upto=_RUN_UPTO)} ORDER BY x.start_ms LIMIT 1) "
                    "IS NOT NULL AS has_events, "
                    "COALESCE((SELECT x.t_media_ms FROM localizations x WHERE x.run_id = r.id "
                    f"ORDER BY x.t_media_ms LIMIT 1) <= {_RUN_UPTO}, false) AS has_localizations "
                    "FROM runs r LEFT JOIN run_trims w ON w.run_id = r.id "
                    "WHERE r.stream_id = :s AND ((r.ended_at IS NOT NULL AND r.ended_at < :before) "
                    "OR w.trimmed_to_at < :before)) q "
                    "WHERE q.has_events OR q.has_localizations ORDER BY q.started_at, q.id"
                ),
                {"s": stream_id, "before": before, "nobound": _NO_BOUND, "alerts_before": alerts_before},
            )
            return [
                TrimRun(r.id, bool(r.whole), r.trimmed_to_ms, bool(r.has_events), bool(r.has_localizations))
                for r in rows
            ]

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
        now: datetime,
        limit: int,
        dry_run: bool = False,
        alerts_before: datetime | None = None,
        alert_extra_days: int = 0,
    ) -> TrimBatch:
        if limit <= 0:
            return TrimBatch(0)
        doomed = (
            "SELECT x.id FROM events x JOIN runs r ON r.id = x.run_id "  # noqa: S608  # constant SQL, values bound
            "LEFT JOIN run_trims w ON w.run_id = r.id "
            f"WHERE x.run_id = :r AND r.stream_id = :s AND {STREAM_ALLOWS} "
            f"AND {_events_past(guarded=True).format(upto=':upto')} "
            "ORDER BY x.start_ms, x.id LIMIT :limit"
        )
        sql = _finish(doomed, "DELETE FROM events e USING doomed d WHERE e.id = d.id", dry_run=dry_run)
        params = {
            "r": run.run_id,
            "s": stream_id,
            "before": before,
            "now": now,
            "limit": limit,
            "upto": _upto(run),
            "alerts_before": alerts_before,
            "alert_extra_days": max(int(alert_extra_days), 0),
        }
        return TrimBatch(await self._batch(sql, params, dry_run=dry_run))

    async def trim_localizations(
        self,
        stream_id: str,
        run: TrimRun,
        *,
        before: datetime,
        now: datetime,
        limit: int,
        dry_run: bool = False,
    ) -> TrimBatch:
        if limit <= 0:
            return TrimBatch(0)
        doomed = (
            "SELECT x.id FROM localizations x JOIN runs r ON r.id = x.run_id "  # noqa: S608  # constant SQL, values bound
            "LEFT JOIN run_trims w ON w.run_id = r.id "
            f"WHERE x.run_id = :r AND r.stream_id = :s AND {STREAM_ALLOWS} "
            f"AND {_LOCS_PAST.format(upto=':upto')} "
            "ORDER BY x.t_media_ms, x.id LIMIT :limit"
        )
        sql = _finish(doomed, "DELETE FROM localizations l USING doomed d WHERE l.id = d.id", dry_run=dry_run)
        params = {
            "r": run.run_id,
            "s": stream_id,
            "before": before,
            "now": now,
            "limit": limit,
            "upto": _upto(run),
        }
        return TrimBatch(await self._batch(sql, params, dry_run=dry_run))

    async def trim_frames(
        self, stream_id: str, *, before: datetime, now: datetime, limit: int, dry_run: bool = False
    ) -> TrimBatch:
        if limit <= 0:
            return TrimBatch(0)
        doomed = _frames_doomed(guarded=True, lock=not dry_run)
        params = {"s": stream_id, "before": before, "now": now, "limit": limit, "nobound": _NO_BOUND}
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

    async def count_older(
        self, stream_id: str, *, before: datetime, cap: int, alerts_before: datetime | None = None
    ) -> dict[str, int]:
        params = {
            "s": stream_id,
            "before": before,
            "cap": cap,
            "nobound": _NO_BOUND,
            "alerts_before": alerts_before,
        }
        # each run of the stream with its mark: the stored one, or where it would be: the newest kept
        # frame older than the cutoff, else the media time the cutoff falls on (about: a run that
        # had an outage is counted a little further than its mark will be)
        runs = (
            # MATERIALIZED: each run's mark is worked out once, not again for every row counted
            # (inlined, the frames lookup ran per event: 19 s for 20000 events on real data)
            "WITH r AS MATERIALIZED (SELECT r.id, r.stream_id, r.started_at, r.ended_at, "
            "(r.ended_at IS NOT NULL AND r.ended_at < :before) AS whole, "
            "GREATEST(COALESCE(w.trimmed_to_ms, -1), COALESCE((SELECT f.t_media_ms FROM frames f "
            "WHERE f.run_id = r.id AND f.wall_time < :before ORDER BY f.t_media_ms DESC LIMIT 1), "
            "(EXTRACT(EPOCH FROM (CAST(:before AS timestamptz) - r.started_at)) * 1000)::bigint)) AS mark "
            "FROM runs r LEFT JOIN run_trims w ON w.run_id = r.id WHERE r.stream_id = :s) "
        )
        upto = "CASE WHEN r.whole THEN :nobound ELSE r.mark END"
        events = (
            "SELECT count(*) FROM (SELECT 1 FROM r JOIN events x ON x.run_id = r.id "  # noqa: S608  # constant SQL
            f"WHERE x.start_ms <= {upto} AND (r.whole OR COALESCE(x.end_ms, x.start_ms) <= r.mark) "
            "AND NOT (x.kind = 'state_change' AND x.end_ms IS NULL AND x.confirmed IS NOT FALSE "
            f"AND NOT r.whole) AND {_event_removable(guarded=False)} LIMIT :cap) c"
        )
        localizations = (
            "SELECT count(*) FROM (SELECT 1 FROM r JOIN localizations x "  # noqa: S608  # constant SQL
            f"ON x.run_id = r.id WHERE x.t_media_ms <= {upto} LIMIT :cap) c"
        )
        sql = {
            "decisions": "SELECT count(*) FROM (SELECT 1 FROM decisions x JOIN runs r ON r.id = x.run_id "
            "WHERE r.stream_id = :s AND x.wall_time < :before LIMIT :cap) c",
            "events": runs + events,
            "localizations": runs + localizations,
        }
        out: dict[str, int] = {}
        async with self._tx() as conn:
            for kind, statement in sql.items():
                out[kind] = int(await conn.scalar(text(statement), params) or 0)
        frames = _finish(_frames_doomed(guarded=False, lock=False), "", dry_run=True)
        async with self._tx() as conn:
            out["frames"] = int(await conn.scalar(text(frames), params | {"limit": cap}) or 0)
        return out

    async def count_unacked_alerts(self, stream_id: str, *, before: datetime, cap: int) -> int:
        sql = (
            "SELECT count(*) FROM (SELECT 1 FROM events x JOIN runs r ON r.id = x.run_id "  # noqa: S608  # constant SQL, values bound
            "WHERE r.stream_id = :s AND x.kind = 'alert' AND NOT x.acknowledged "
            f"AND {_ALERT_OLD} LIMIT :cap) c"
        )
        async with self._tx() as conn:
            return int(
                await conn.scalar(text(sql), {"s": stream_id, "alerts_before": before, "cap": cap}) or 0
            )

    async def newest_data(self) -> dict[str, datetime]:
        async with self._tx() as conn:
            rows = await conn.execute(
                text(
                    "SELECT r.stream_id, max(GREATEST((SELECT d.wall_time FROM decisions d "
                    "WHERE d.run_id = r.id ORDER BY d.t_media_ms DESC LIMIT 1), (SELECT f.wall_time "
                    "FROM frames f WHERE f.run_id = r.id ORDER BY f.t_media_ms DESC LIMIT 1))) "
                    # over all of the stream's runs (runs without rows give NULL, which max skips):
                    # two index probes per run
                    "AS newest FROM runs r GROUP BY r.stream_id"
                )
            )
            return {r.stream_id: r.newest for r in rows if r.newest is not None}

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
        """Bytes on disk and, per live row, the bytes the row really takes (`row_bytes`): from the
        column statistics (ANALYZE keeps them), not from the file size. Rows that retention removed
        leave free space in the files, which new rows reuse; dividing the file size by the rows left
        would charge that space to the streams that kept theirs."""
        async with self._tx() as conn:
            leaves = list(
                (
                    await conn.execute(
                        text("SELECT relid::regclass::text FROM pg_partition_tree('decisions') WHERE isleaf")
                    )
                ).scalars()
            )
            groups: dict[str, Sequence[str]] = {
                "decisions": leaves,
                "events": ("events",),
                "localizations": ("localizations",),
                "frames": ("frames", "frame_vectors"),
                "notes": ("memory_notes", "memory_note_meta", "memory_note_vectors"),
            }
            out: dict[str, TableSize] = {}
            for name, tables in groups.items():
                size = rows = 0
                used: float | None = 0.0
                for table in tables:
                    r = (await conn.execute(text(_ROW_BYTES_SQL), {"t": table})).one()
                    size += int(r.total_b)
                    n = int(r.rows) if r.rows is not None and r.rows >= 0 else -1
                    if n < 0:  # never analysed (a new table, or just after a restore): a bounded
                        # count, never one of a whole table that may be large (exact up to the cap,
                        # an underestimate above it until autovacuum has analysed the table)
                        n = int(
                            await conn.scalar(
                                text(f"SELECT count(*) FROM (SELECT 1 FROM {table} LIMIT :cap) c"),  # noqa: S608  # names from the catalogue
                                {"cap": UNANALYSED_COUNT_CAP},
                            )
                            or 0
                        )
                    if name == "decisions" or table == tables[0]:
                        rows += n
                    if used is None or n == 0:
                        continue
                    if r.heap_w is None or r.n_stats < r.n_cols:  # no statistics yet: the file size
                        used = None
                        continue
                    used += n * row_bytes_estimate(
                        float(r.heap_w), [float(w) for w in r.btree_w or []]
                    ) + float(r.other_b)
                per_row = None if used is None or rows == 0 else used / rows
                out[name] = TableSize(size, rows, per_row)
            db = await conn.scalar(text("SELECT pg_database_size(current_database())"))
            out["database"] = TableSize(int(db or 0), 0)
        return out
