"""In-memory MemoryRepository for tests: the same contract as memory_repo, no database.

It shares the InMemoryStore's committed tables (streams, runs, notes, frames, events,
decisions) and keeps note spans and vectors beside them; writes apply at once, like
autocommitted statements. "Partitions" of decisions are the calendar months present.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import datetime

from openspan03.adapters.persistence.fake import InMemoryStore, Tables
from openspan03.adapters.persistence.memory_repo import partition_bounds
from openspan03.domain.memory import (
    EmbeddedVector,
    EmbedderId,
    Note,
    NoteLevel,
    query_terms,
    window_end,
    window_floor,
)
from openspan03.domain.models import Decision, FrameRecord, MemoryNote
from openspan03.domain.retention import RunTrim, allows, removal_cutoff
from openspan03.errors import NotFound
from openspan03.ports.memory import (
    ExpiredNotes,
    KeyframeHit,
    MemoryCounts,
    MemoryFilters,
    NoteHit,
    VectorBacklog,
)


def cosine_distance(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return 1.0 - dot / (na * nb)


class InMemoryMemoryRepository:
    def __init__(self, store: InMemoryStore) -> None:
        self._store = store
        self._notes: dict[str, Note] = {}
        self._note_vectors: dict[tuple[str, str], EmbeddedVector] = {}
        self._frame_vectors: dict[tuple[str, str], EmbeddedVector] = {}

    # --- helpers ------------------------------------------------------------------------

    @property
    def _t(self) -> Tables:
        return self._store.tables

    def _live(self) -> list[Note]:
        """Notes whose row still exists (a deleted stream takes its notes along)."""
        rows = self._t["notes"]
        return [n for i, n in self._notes.items() if i in rows]

    def _frame_ok(self, frame_id: str) -> bool:
        return frame_id in self._t["frames"]

    # --- writes -------------------------------------------------------------------------

    async def put_keyframe(self, frame: FrameRecord, vector: EmbeddedVector | None = None) -> None:
        if frame.run_id not in self._t["runs"]:
            raise NotFound(f"frame {frame.id}: run not found")
        self._t["frames"][frame.id] = frame
        if vector is not None:
            self._frame_vectors[(frame.id, vector.embedder.key)] = vector

    async def add_note(self, note: Note, vector: EmbeddedVector | None = None) -> bool:
        if note.stream_id not in self._t["streams"]:
            raise NotFound(f"note {note.id}: stream not found")
        if note.run_id is not None and note.run_id not in self._t["runs"]:
            raise NotFound(f"note {note.id}: run not found")
        if note.id in self._t["notes"]:
            return False
        if note.level != NoteLevel.SCENE and any(
            n.stream_id == note.stream_id and n.level == note.level and n.wall_start == note.wall_start
            for n in self._live()
        ):
            return False
        self._t["notes"][note.id] = MemoryNote(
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
        self._notes[note.id] = note
        if vector is not None:
            self._note_vectors[(note.id, vector.embedder.key)] = vector
        return True

    async def notes_without_vector(self, embedder: EmbedderId, *, limit: int) -> list[Note]:
        todo = [n for n in self._live() if (n.id, embedder.key) not in self._note_vectors]
        todo.sort(key=lambda n: (n.wall_start, n.id), reverse=True)
        return todo[: max(limit, 0)]

    async def extend_note(self, note_id: str, *, end_ms: int, wall_end: datetime) -> bool:
        note = next((n for n in self._live() if n.id == note_id), None)
        if note is None:
            return False
        end_ms = max(end_ms, note.end_ms)
        wall_end = max(wall_end, note.wall_end)
        self._notes[note_id] = note.model_copy(update={"end_ms": end_ms, "wall_end": wall_end})
        self._t["notes"][note_id] = self._t["notes"][note_id].model_copy(update={"end_ms": end_ms})
        return True

    async def add_note_vectors(self, vectors: Sequence[tuple[str, EmbeddedVector]]) -> int:
        live = {n.id for n in self._live()}
        stored = 0
        for note_id, vector in vectors:
            key = (note_id, vector.embedder.key)
            if note_id in live and key not in self._note_vectors:
                self._note_vectors[key] = vector
                stored += 1
        return stored

    async def vector_backlog(self, embedder: EmbedderId) -> VectorBacklog:
        waiting = [n for n in self._live() if (n.id, embedder.key) not in self._note_vectors]
        has_other = {note_id for note_id, key in self._note_vectors if key != embedder.key}
        return VectorBacklog(waiting=len(waiting), other_model=sum(1 for n in waiting if n.id in has_other))

    # --- reads --------------------------------------------------------------------------

    async def get_notes(self, ids: Sequence[str]) -> list[Note]:
        live = {n.id: n for n in self._live()}
        return [live[i] for i in ids if i in live]

    async def recent(self, stream_id: str, *, level: NoteLevel, limit: int) -> list[Note]:
        notes = [n for n in self._live() if n.stream_id == stream_id and n.level == level]
        notes.sort(key=lambda n: (n.wall_start, n.id), reverse=True)
        return notes[:limit]

    async def in_window(
        self, stream_id: str, *, level: NoteLevel, start: datetime, end: datetime
    ) -> list[Note]:
        notes = [
            n
            for n in self._live()
            if n.stream_id == stream_id and n.level == level and start <= n.wall_start < end
        ]
        return sorted(notes, key=lambda n: (n.wall_start, n.id))

    async def rollup_candidates(
        self, level: NoteLevel, *, before: datetime, limit: int
    ) -> list[tuple[str, datetime]]:
        live = self._live()
        done = {(n.stream_id, n.wall_start) for n in live if n.level == level}
        windows: set[tuple[datetime, str]] = set()
        for n in live:
            if n.level != level - 1:
                continue
            start = window_floor(n.wall_start, level)
            if window_end(start, level) <= before and (n.stream_id, start) not in done:
                windows.add((start, n.stream_id))
        return [(s, w) for w, s in sorted(windows)][: max(limit, 0)]

    async def search_text(self, query: str, filters: MemoryFilters, *, limit: int) -> list[NoteHit]:
        wanted = set(query_terms(query))
        if not wanted:
            return []
        hits: list[NoteHit] = []
        for n in self._live():
            if not filters.matches(n):
                continue
            matched = wanted & set(query_terms(n.text))
            if matched:
                hits.append(NoteHit(n, len(matched) / (1.0 + math.log(1 + len(query_terms(n.text))))))
        hits.sort(key=lambda h: (-h.score, h.note.id))
        return hits[:limit]

    async def search_vector(
        self, vector: EmbeddedVector, filters: MemoryFilters, *, limit: int
    ) -> list[NoteHit]:
        live = {n.id: n for n in self._live() if filters.matches(n)}
        key = vector.embedder.key
        hits = [
            NoteHit(live[note_id], cosine_distance(v.values, vector.values))
            for (note_id, k), v in self._note_vectors.items()
            if k == key and note_id in live
        ]
        hits.sort(key=lambda h: (h.score, h.note.id))
        return hits[:limit]

    async def search_keyframes(
        self, vector: EmbeddedVector, filters: MemoryFilters, *, limit: int
    ) -> list[KeyframeHit]:
        key = vector.embedder.key
        distances = {
            frame_id: cosine_distance(v.values, vector.values)
            for (frame_id, k), v in self._frame_vectors.items()
            if k == key and self._frame_ok(frame_id)
        }
        hits = [
            KeyframeHit(n, n.keyframe_id, distances[n.keyframe_id])
            for n in self._live()
            if n.keyframe_id in distances and filters.matches(n)
        ]
        hits.sort(key=lambda h: (h.distance, h.note.id))
        return hits[:limit]

    async def keyframe_paths(self, frame_ids: Sequence[str]) -> dict[str, str]:
        frames = self._t["frames"]
        out: dict[str, str] = {}
        for i in frame_ids:
            frame = frames.get(i)
            if isinstance(frame, FrameRecord):
                out[i] = frame.path
        return out

    # --- retention ----------------------------------------------------------------------

    def _allows(self, stream_id: str, before: datetime, now: datetime) -> bool:
        """The check the SQL statements make themselves (retention_sql.STREAM_ALLOWS)."""
        stream = self._t["streams"].get(stream_id)
        return stream is not None and allows(stream, before, now)

    async def expire_scene_notes(
        self,
        before: datetime,
        *,
        limit: int,
        stream_id: str | None = None,
        dry_run: bool = False,
        now: datetime | None = None,
    ) -> ExpiredNotes:
        if stream_id is not None and not dry_run:
            if now is None:
                raise ValueError("a stream's notes are removed with `now`: the statement checks its setting")
            if not self._allows(stream_id, before, now):
                return ExpiredNotes(deleted=0)
        live = self._live()
        covered = {(n.stream_id, n.wall_start) for n in live if n.level == NoteLevel.TEN_MINUTES}
        doomed = sorted(
            (
                n
                for n in live
                if n.level == NoteLevel.SCENE
                and n.wall_start < before
                and n.wall_end < before
                and (stream_id is None or n.stream_id == stream_id)
                and (n.stream_id, window_floor(n.wall_start, NoteLevel.TEN_MINUTES)) in covered
            ),
            key=lambda n: (n.wall_start, n.id),
        )[: max(limit, 0)]
        if dry_run:
            return ExpiredNotes(deleted=len(doomed))
        for n in doomed:
            self._t["notes"].pop(n.id, None)
            del self._notes[n.id]
            for key in [k for k in self._note_vectors if k[0] == n.id]:
                del self._note_vectors[key]
        referenced: set[str | None] = {n.keyframe_id for n in self._live() if n.keyframe_id}
        referenced |= {getattr(e, "frame_id", None) for e in self._t["events"].values()}
        paths: list[str] = []
        for frame_id in sorted({n.keyframe_id for n in doomed if n.keyframe_id}):
            frame = self._t["frames"].get(frame_id)
            if frame_id in referenced or not isinstance(frame, FrameRecord):
                continue
            del self._t["frames"][frame_id]
            for key in [k for k in self._frame_vectors if k[0] == frame_id]:
                del self._frame_vectors[key]
            paths.append(frame.path)
        return ExpiredNotes(deleted=len(doomed), frame_paths=paths)

    async def referenced_frame_paths(self, paths: Sequence[str]) -> set[str]:
        wanted = set(paths)
        frames = self._t["frames"]
        used = {e.frame_id for e in self._t["events"].values() if e.frame_id}
        used |= {n.keyframe_id for n in self._t["notes"].values() if n.keyframe_id}
        return {f.path for fid, f in frames.items() if fid in used and f.path in wanted}

    async def runs_past_retention(self, stream_id: str, *, before: datetime, now: datetime) -> list[str]:
        if not self._allows(stream_id, before, now):
            return []
        return sorted(
            r.id
            for r in self._t["runs"].values()
            if r.stream_id == stream_id and r.ended_at is not None and r.ended_at < before
        )

    async def stream_retention(self) -> list[tuple[str, int | None]]:
        return sorted((s.id, s.retention_days) for s in self._t["streams"].values())

    def _decisions(self) -> list[Decision]:
        return [d for d in self._t["decisions"].values() if isinstance(d, Decision)]

    async def decision_partitions(self) -> list[tuple[str, datetime, datetime]]:
        names = {f"decisions_y{d.wall_time.year:04d}m{d.wall_time.month:02d}" for d in self._decisions()}
        return sorted((name, *partition_bounds(name)) for name in names)

    def _mark(self, gone: Sequence[Decision]) -> None:
        """Each run's mark moves up to the newest decision removed from it (never back)."""
        marks = self._t["run_trims"]
        for d in gone:
            mark = marks.get(d.run_id)
            if (mark is None or mark.trimmed_to_ms < d.t_media_ms) and d.run_id in self._t["runs"]:
                marks[d.run_id] = RunTrim(d.run_id, d.t_media_ms, d.wall_time)

    async def drop_decision_partition(self, name: str, *, now: datetime | None = None) -> bool:
        lower, upper = partition_bounds(name)
        if now is not None:  # as the SQL store: every stream with a run in the month lets go of it
            for s in list(self._t["streams"].values()):
                overlaps = any(
                    getattr(r, "stream_id", None) == s.id
                    and r.started_at < upper
                    and (r.ended_at is None or r.ended_at >= lower)
                    for r in self._t["runs"].values()
                )
                if not overlaps:
                    continue
                cut = removal_cutoff(s.retention_days, s.retention_held_days, s.retention_hold_until, now)
                if cut is None or cut < upper:
                    return False
        gone = []
        for key, d in list(self._t["decisions"].items()):
            if isinstance(d, Decision) and lower <= d.wall_time < upper:
                gone.append(d)
                del self._t["decisions"][key]
        self._mark(gone)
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
        if not self._allows(stream_id, before, now):
            return 0
        runs = {r.id for r in self._t["runs"].values() if getattr(r, "stream_id", None) == stream_id}
        doomed = sorted(
            (
                k
                for k, d in self._t["decisions"].items()
                if isinstance(d, Decision) and d.run_id in runs and d.wall_time < before
            ),
            key=lambda k: self._t["decisions"][k].wall_time,
        )[: max(limit, 0)]
        self._mark([self._t["decisions"][key] for key in doomed])
        for key in doomed:
            if per_run is not None:
                run_id = self._t["decisions"][key].run_id
                per_run[run_id] = per_run.get(run_id, 0) + 1
            del self._t["decisions"][key]
        return len(doomed)

    async def counts(self) -> MemoryCounts:
        live = self._live()
        levels: dict[int, int] = {}
        for n in live:
            levels[int(n.level)] = levels.get(int(n.level), 0) + 1
        ids = {n.id for n in live}
        return MemoryCounts(
            notes=dict(sorted(levels.items())),
            frames=len(self._t["frames"]),
            decisions=len(self._t["decisions"]),
            note_vectors=sum(1 for k in self._note_vectors if k[0] in ids),
            frame_vectors=sum(1 for k in self._frame_vectors if self._frame_ok(k[0])),
        )
