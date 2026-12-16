"""Memory ports (plan 2.7): note storage and search, and the embedders memory uses.

The repository keeps scene notes and rollups (`memory_notes` plus their wall-clock
span in `memory_note_meta`), their text vectors and the keyframes' image vectors.
Every vector is stored with the embedder that made it (name and dimension) and is
only ever compared with vectors of the same embedder: swapping the image or text
model starts a new index instead of mixing spaces.

Implementations: adapters.persistence.memory_repo (PostgreSQL) and
adapters.persistence.memory_fake (in memory, for tests).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol, runtime_checkable

from openspan03.domain.memory import EmbeddedVector, EmbedderId, Note, NoteLevel
from openspan03.domain.models import FrameRecord


@dataclass(frozen=True, slots=True)
class MemoryFilters:
    """Which notes a search may return. Times are wall clock; a note matches when its
    span overlaps [since, until)."""

    stream_ids: tuple[str, ...] = ()  # empty: every stream
    since: datetime | None = None
    until: datetime | None = None
    levels: tuple[int, ...] = ()  # empty: every level

    def __post_init__(self) -> None:
        if self.since is not None and self.until is not None and self.until <= self.since:
            raise ValueError("until must be after since")

    def matches(self, note: Note) -> bool:
        if self.stream_ids and note.stream_id not in self.stream_ids:
            return False
        if self.levels and int(note.level) not in self.levels:
            return False
        if self.since is not None and note.wall_end < self.since:
            return False
        return self.until is None or note.wall_start < self.until


@dataclass(frozen=True, slots=True)
class NoteHit:
    note: Note
    score: float  # text: rank (higher is better); vector: cosine distance (lower is better)


@dataclass(frozen=True, slots=True)
class KeyframeHit:
    note: Note  # the note the keyframe belongs to
    frame_id: str
    distance: float  # cosine distance between the query text and the keyframe image


@dataclass(frozen=True, slots=True)
class ExpiredNotes:
    deleted: int
    frame_paths: list[str] = field(default_factory=list)  # keyframes no longer referenced: unpin


@dataclass(frozen=True, slots=True)
class VectorBacklog:
    """Notes (every level) that have no text vector of the current embedder.
    `other_model`: the part of them that has vectors of another embedder, that is, notes
    that were embedded before the embedding model (or its size) changed."""

    waiting: int
    other_model: int = 0


@dataclass(frozen=True, slots=True)
class MemoryCounts:
    notes: dict[int, int]  # level -> rows
    frames: int
    decisions: int
    note_vectors: int
    frame_vectors: int


@runtime_checkable
class MemoryRepository(Protocol):
    async def put_keyframe(self, frame: FrameRecord, vector: EmbeddedVector | None = None) -> None:
        """Insert or replace the frame row; add its image vector (one per embedder).
        Raises NotFound when the run does not exist."""
        ...

    async def add_note(self, note: Note, vector: EmbeddedVector | None = None) -> bool:
        """Insert the note (and its text vector). False, and nothing written, when the id
        exists or a rollup of the same stream, level and window exists (idempotent).
        Raises NotFound when the stream (or run) does not exist."""
        ...

    async def extend_note(self, note_id: str, *, end_ms: int, wall_end: datetime) -> bool:
        """Move the end of a note's span later (never earlier). False when there is no such note."""
        ...

    async def get_notes(self, ids: Sequence[str]) -> list[Note]:
        """The notes that exist, in the order of `ids`."""
        ...

    async def recent(self, stream_id: str, *, level: NoteLevel, limit: int) -> list[Note]:
        """Newest first (wall_start, then id)."""
        ...

    async def in_window(
        self, stream_id: str, *, level: NoteLevel, start: datetime, end: datetime
    ) -> list[Note]:
        """Notes of `level` with start <= wall_start < end, oldest first."""
        ...

    async def rollup_candidates(
        self, level: NoteLevel, *, before: datetime, limit: int
    ) -> list[tuple[str, datetime]]:
        """(stream id, window start) of `level` windows that end at or before `before`,
        hold notes of the level below and have no rollup yet; oldest first."""
        ...

    async def notes_without_vector(self, embedder: EmbedderId, *, limit: int) -> list[Note]:
        """Up to `limit` notes of any level with no text vector of `embedder`, newest first
        (so recent notes become searchable first); the backfill's work list."""
        ...

    async def add_note_vectors(self, vectors: Sequence[tuple[str, EmbeddedVector]]) -> int:
        """Store (note id, vector) pairs; a pair whose note is gone (retention) or that
        already has a vector of the embedder is skipped. Returns how many were stored."""
        ...

    async def vector_backlog(self, embedder: EmbedderId) -> VectorBacklog:
        """How many notes still wait for a text vector of `embedder`."""
        ...

    async def search_text(self, query: str, filters: MemoryFilters, *, limit: int) -> list[NoteHit]:
        """Full-text search (any query word), best first; ties by id."""
        ...

    async def search_vector(
        self, vector: EmbeddedVector, filters: MemoryFilters, *, limit: int
    ) -> list[NoteHit]:
        """Notes with a text vector of the same embedder, nearest first; ties by id."""
        ...

    async def search_keyframes(
        self, vector: EmbeddedVector, filters: MemoryFilters, *, limit: int
    ) -> list[KeyframeHit]:
        """Notes whose keyframe has an image vector of the same embedder, nearest first."""
        ...

    async def keyframe_paths(self, frame_ids: Sequence[str]) -> dict[str, str]:
        """Frame id -> frame store key, for the frames that exist."""
        ...

    async def expire_scene_notes(
        self,
        before: datetime,
        *,
        limit: int,
        stream_id: str | None = None,
        dry_run: bool = False,
        now: datetime | None = None,
    ) -> ExpiredNotes:
        """Delete up to `limit` scene notes older than `before` whose 10-minute window has
        a rollup (`stream_id`: only that stream's, and only while its own setting allows `before`
        at `now`, which is then required). Keyframes no other note or event references are
        deleted too; their frame store keys come back so the caller unpins (removes) the files.
        `dry_run`: count the notes that would go, change nothing."""
        ...

    async def referenced_frame_paths(self, paths: Sequence[str]) -> set[str]:
        """Of these frame keys, the ones an event (so an alert) or a note's keyframe points to."""
        ...

    async def runs_past_retention(self, stream_id: str, *, before: datetime, now: datetime) -> list[str]:
        """Ids of the stream's runs that ended before `before` (the cutoff retention may use now:
        services.retention_plan). A run without an end (active, or cut off by a crash) is never
        listed, nor is any run of a stream whose own setting does not allow `before` at `now`."""
        ...

    async def stream_retention(self) -> list[tuple[str, int | None]]:
        """Every stream's decision retention in days (None: keep forever)."""
        ...

    async def decision_partitions(self) -> list[tuple[str, datetime, datetime]]:
        """Monthly partitions of `decisions` as (name, lower, upper); not the default one."""
        ...

    async def drop_decision_partition(self, name: str, *, now: datetime | None = None) -> bool:
        """Drop a monthly decisions partition (and move the runs' marks past it). With `now`, only
        if every stream with a run in that month still lets go of all of it, read again (and locked
        against a concurrent change of the setting) in the drop's own transaction; False: kept."""
        ...

    async def delete_decisions(
        self,
        stream_id: str,
        *,
        before: datetime,
        limit: int,
        now: datetime,
        per_run: dict[str, int] | None = None,
    ) -> int:
        """Delete up to `limit` decisions of the stream's runs with wall_time < before, oldest
        first, only while the stream's own setting allows `before` at `now` (it checks the row
        itself); in the same transaction each run's mark (domain.retention) moves up to the newest
        decision deleted from it. Dropping a partition moves the marks the same way. `per_run`:
        filled with the rows deleted per run (the disk-use figures subtract them)."""
        ...

    async def counts(self) -> MemoryCounts: ...


@runtime_checkable
class TextEmbedder(Protocol):
    """Note text embeddings (the `embed` endpoint)."""

    async def identity(self) -> EmbedderId | None:
        """Name and dimension of the current embedder; None when it is not available."""
        ...

    async def embed_documents(self, texts: Sequence[str]) -> list[EmbeddedVector]: ...

    async def embed_queries(self, texts: Sequence[str]) -> list[EmbeddedVector]: ...


@runtime_checkable
class ImageEmbedder(Protocol):
    """Keyframe embeddings and the matching text encoder (the `perception` endpoint)."""

    async def identity(self) -> EmbedderId | None: ...

    async def embed_image(self, jpeg: bytes) -> EmbeddedVector: ...

    async def embed_texts(self, texts: Sequence[str]) -> list[EmbeddedVector]: ...


@runtime_checkable
class ContextSink(Protocol):
    """Where the working context goes (StreamRuntime.update_context)."""

    def update_context(self, notes: Sequence[str]) -> None: ...
