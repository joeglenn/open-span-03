"""PostgreSQL schema (plan 2.9) as SQLAlchemy Core tables.

The baseline migration (migrations/versions/0001_baseline.py) creates exactly this;
tests/integration/test_migrations.py fails when the two drift apart.

- `decisions` is partitioned by range on `wall_time` (one partition per month, plus a
  default partition); see openspan03.adapters.persistence.db.ensure_decision_partitions.
- `memory_notes.embedding` is a pgvector column with an HNSW cosine index, and
  `memory_notes.tsv` a generated tsvector with a GIN index.
- Stream URIs and webhook secrets are stored encrypted (`*_encrypted` columns).
- Frame references (events.frame_id, memory_notes.keyframe_id) are
  not foreign keys: retention deletes frames and readers treat a missing frame as gone.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Computed,
    DateTime,
    Double,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    PrimaryKeyConstraint,
    SmallInteger,
    Table,
    Text,
    UniqueConstraint,
    cast,
    text,
    type_coerce,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR
from sqlalchemy.engine import Dialect
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.types import UserDefinedType

from openspan03.domain.models import NOTE_EMBEDDING_DIM, float32

NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}
metadata = MetaData(naming_convention=NAMING)


class Vector(UserDefinedType[list[float]]):
    """pgvector `vector(dim)`, sent and read as its text form so no driver codec is needed."""

    cache_ok = True

    def __init__(self, dim: int | None = None) -> None:
        self.dim = dim

    def get_col_spec(self, **kw: Any) -> str:  # noqa: ANN401  # SQLAlchemy's TypeEngine signature
        return f"vector({self.dim})" if self.dim else "vector"

    def bind_expression(self, bindvalue: Any) -> ColumnElement[Any]:  # noqa: ANN401  # SQLAlchemy's TypeEngine signature
        return cast(cast(bindvalue, Text), self)

    def column_expression(self, colexpr: Any) -> ColumnElement[Any]:  # noqa: ANN401  # SQLAlchemy's TypeEngine signature
        return type_coerce(cast(colexpr, Text), self)

    def bind_processor(self, dialect: Dialect) -> Callable[[Any], str | None]:
        def process(value: Any) -> str | None:  # noqa: ANN401  # SQLAlchemy's TypeEngine signature
            if value is None:
                return None
            return "[" + ",".join(repr(float(v)) for v in value) + "]"

        return process

    def result_processor(self, dialect: Dialect, coltype: object) -> Callable[[Any], list[float] | None]:
        def process(value: Any) -> list[float] | None:  # noqa: ANN401  # SQLAlchemy's TypeEngine signature
            if value is None:
                return None
            body = str(value).strip().strip("[]")
            return float32([float(v) for v in body.split(",")] if body else [])

        return process


def _ts(name: str, *, nullable: bool = False) -> Column[Any]:
    return Column(name, DateTime(timezone=True), nullable=nullable)


def _fk(name: str, target: str, *, nullable: bool = False, on_delete: str = "CASCADE") -> Column[Any]:
    return Column(name, Text, ForeignKey(target, ondelete=on_delete), nullable=nullable)


streams = Table(
    "streams",
    metadata,
    Column("id", Text, primary_key=True),
    Column("name", Text, nullable=False, unique=True),
    Column("kind", Text, nullable=False),
    Column("uri_encrypted", Text),
    Column("cadence_preset", Text, nullable=False),
    Column("retention_days", Integer),
    Column("retention_held_days", Integer),
    _ts("retention_hold_until", nullable=True),
    Column("schedule", JSONB),
    Column("detail", Text, nullable=False, server_default="standard"),
    Column("frame_max_side", Integer),
    _ts("created_at"),
    CheckConstraint("detail IN ('standard', 'high')", name="detail"),
)

uploads = Table(
    "uploads",
    metadata,
    Column("id", Text, primary_key=True),
    _fk("stream_id", "streams.id", nullable=True),
    Column("original_name", Text, nullable=False),
    Column("stored_name", Text, nullable=False, unique=True),
    Column("size_bytes", BigInteger, nullable=False),
    Column("format_name", Text, nullable=False),
    Column("video_codec", Text),
    Column("width", Integer),
    Column("height", Integer),
    Column("duration_ms", BigInteger),
    _ts("created_at"),
    Index(None, "stream_id"),
)

asks = Table(
    "asks",
    metadata,
    Column("id", Text, primary_key=True),
    _fk("stream_id", "streams.id"),
    Column("question", Text, nullable=False),
    Column("spec", JSONB),
    Column("enabled", Boolean, nullable=False),
    Column("position", Integer, nullable=False),
    _ts("created_at"),
    _ts("archived_at", nullable=True),
    Index(None, "stream_id", "position"),
)

runs = Table(
    "runs",
    metadata,
    Column("id", Text, primary_key=True),
    _fk("stream_id", "streams.id"),
    Column("mode", Text, nullable=False),
    Column("models", JSONB, nullable=False),
    _ts("started_at"),
    _ts("ended_at", nullable=True),
    Column("stats", JSONB, nullable=False),
    Index(None, "stream_id", "started_at"),
)

decisions = Table(
    "decisions",
    metadata,
    _fk("run_id", "runs.id"),
    _fk("ask_id", "asks.id"),
    Column("t_media_ms", BigInteger, nullable=False),
    _ts("wall_time"),
    Column("answer", Text),
    Column("confidence", Double, nullable=False),
    Column("probs", JSONB, nullable=False),
    Column("state", Text),
    Column("latency_ms", Double, nullable=False),
    Column("carried", Boolean, nullable=False),
    Column("covered_mass", Double),
    Column("readout_route", Text),
    Column("state_source", Text),
    # The partition key must be part of the primary key.
    PrimaryKeyConstraint("run_id", "ask_id", "t_media_ms", "wall_time"),
    Index(None, "run_id", "t_media_ms"),
    postgresql_partition_by="RANGE (wall_time)",
)

events = Table(
    "events",
    metadata,
    Column("id", Text, primary_key=True),
    _fk("run_id", "runs.id"),
    _fk("ask_id", "asks.id", nullable=True),
    Column("kind", Text, nullable=False),
    Column("from_state", Text),
    Column("to_state", Text),
    Column("start_ms", BigInteger, nullable=False),
    Column("end_ms", BigInteger),
    Column("confirmed", Boolean),
    Column("frame_id", Text),
    Column("acknowledged", Boolean, nullable=False),
    Index(None, "run_id", "start_ms"),
)

frames = Table(
    "frames",
    metadata,
    Column("id", Text, primary_key=True),
    _fk("run_id", "runs.id"),
    Column("t_media_ms", BigInteger, nullable=False),
    _ts("wall_time"),
    Column("path", Text, nullable=False),
    Column("phash", Text),
    Column("embedding", Vector()),
    Index(None, "run_id", "t_media_ms"),
)

localizations = Table(
    "localizations",
    metadata,
    Column("id", Text, primary_key=True),
    _fk("run_id", "runs.id"),
    _fk("ask_id", "asks.id"),
    Column("t_media_ms", BigInteger, nullable=False),
    Column("w", SmallInteger, nullable=False),
    Column("h", SmallInteger, nullable=False),
    Column("grid", LargeBinary, nullable=False),
    Column("boxes", JSONB, nullable=False),
    Column("tracks", JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    Column("count", Integer),
    Index(None, "run_id", "t_media_ms"),
)

memory_notes = Table(
    "memory_notes",
    metadata,
    Column("id", Text, primary_key=True),
    _fk("stream_id", "streams.id"),
    _fk("run_id", "runs.id", nullable=True, on_delete="SET NULL"),
    Column("start_ms", BigInteger, nullable=False),
    Column("end_ms", BigInteger, nullable=False),
    Column("level", SmallInteger, nullable=False),
    Column("text", Text, nullable=False),
    Column("entities", ARRAY(Text), nullable=False),
    Column("embedding", Vector(NOTE_EMBEDDING_DIM)),
    Column("tsv", TSVECTOR, Computed("to_tsvector('english', text)", persisted=True), nullable=False),
    Column("keyframe_id", Text),
    _ts("created_at"),
    CheckConstraint("level BETWEEN 0 AND 3", name="level"),
    Index(None, "stream_id", "start_ms"),
    Index("ix_memory_notes_tsv", "tsv", postgresql_using="gin"),
    Index(
        "ix_memory_notes_embedding",
        "embedding",
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    ),
)

users = Table(
    "users",
    metadata,
    Column("id", Text, primary_key=True),
    Column("username", Text, nullable=False, unique=True),
    Column("password_hash", Text, nullable=False),
    Column("is_admin", Boolean, nullable=False),
    _ts("created_at"),
    # One admin (plan 2.12): two first-run setups racing each other cannot both commit.
    Index("uq_users_single_admin", "is_admin", unique=True, postgresql_where=text("is_admin")),
)

sessions = Table(
    "sessions",
    metadata,
    Column("id", Text, primary_key=True),
    _fk("user_id", "users.id"),
    _ts("created_at"),
    _ts("expires_at"),
    _ts("last_seen_at"),
    Column("ip", Text),
    Index(None, "user_id"),
    Index(None, "expires_at"),
)

api_tokens = Table(
    "api_tokens",
    metadata,
    Column("id", Text, primary_key=True),
    _fk("user_id", "users.id"),
    Column("name", Text, nullable=False),
    Column("token_hash", Text, nullable=False),
    Column("prefix", Text, nullable=False),
    _ts("created_at"),
    _ts("expires_at", nullable=True),
    _ts("last_used_at", nullable=True),
    Column("scope", Text, nullable=False, server_default="write"),
    UniqueConstraint("token_hash"),
    Index(None, "user_id"),
)

webhooks = Table(
    "webhooks",
    metadata,
    Column("id", Text, primary_key=True),
    Column("name", Text, nullable=False),
    Column("url", Text, nullable=False),
    Column("secret_encrypted", Text, nullable=False),
    Column("events", ARRAY(Text), nullable=False),
    Column("enabled", Boolean, nullable=False),
    _ts("created_at"),
)

# Camera templates (migration 0013): the user's own sets of asks. `asks` is the list of
# {question, spec} objects as the API shows them; `name_key` is the name without case and
# spacing, unique per install. Built-in templates are code, not rows.
camera_templates = Table(
    "camera_templates",
    metadata,
    Column("id", Text, primary_key=True),
    Column("name", Text, nullable=False),
    Column("name_key", Text, nullable=False, unique=True),
    Column("description", Text, nullable=False, server_default=""),
    Column("asks", JSONB, nullable=False),
    _ts("created_at"),
    _ts("updated_at"),
)

webhook_outbox = Table(
    "webhook_outbox",
    metadata,
    Column("id", Text, primary_key=True),
    _fk("webhook_id", "webhooks.id"),
    Column("payload", JSONB, nullable=False),
    Column("status", Text, nullable=False),
    Column("attempts", Integer, nullable=False),
    _ts("next_attempt_at"),
    Column("last_error", Text),
    _ts("created_at"),
    _ts("delivered_at", nullable=True),
    Index(None, "status", "next_attempt_at"),
)

settings = Table(
    "settings",
    metadata,
    Column("key", Text, primary_key=True),
    Column("value", JSONB, nullable=False),
)

audit_log = Table(
    "audit_log",
    metadata,
    Column("id", Text, primary_key=True),
    _ts("at"),
    Column("action", Text, nullable=False),
    Column("actor_user_id", Text),
    Column("ip", Text),
    Column("detail", JSONB, nullable=False),
    Index(None, "at"),
    Index(None, "action", "at"),
)

# --- memory (task 4.x, migration 0004_memory) ---------------------------------------------
# Wall-clock spans of notes and rollups, and vectors tagged with the embedder that made
# them (name + dimension): vectors of different embedders are never compared. The HNSW
# index of each embedder is created at run time (`ixv_*`, see memory_repo), because its
# dimension is only known once the embedder is probed.

memory_note_meta = Table(
    "memory_note_meta",
    metadata,
    Column("note_id", Text, ForeignKey("memory_notes.id", ondelete="CASCADE"), primary_key=True),
    _fk("stream_id", "streams.id"),
    Column("level", SmallInteger, nullable=False),
    _ts("wall_start"),
    _ts("wall_end"),
    Column("trigger", Text),
    Column("sources", Integer, nullable=False),
    Index(None, "stream_id", "level", "wall_start"),
    # One rollup per stream, level and window.
    Index(
        "uq_memory_note_meta_window",
        "stream_id",
        "level",
        "wall_start",
        unique=True,
        postgresql_where=text("level > 0"),
    ),
)

memory_note_vectors = Table(
    "memory_note_vectors",
    metadata,
    _fk("note_id", "memory_notes.id"),
    Column("embedder", Text, nullable=False),
    Column("dim", Integer, nullable=False),
    Column("embedding", Vector(), nullable=False),
    PrimaryKeyConstraint("note_id", "embedder", "dim"),
    CheckConstraint("vector_dims(embedding) = dim", name="dim"),
)

frame_vectors = Table(
    "frame_vectors",
    metadata,
    _fk("frame_id", "frames.id"),
    Column("embedder", Text, nullable=False),
    Column("dim", Integer, nullable=False),
    Column("embedding", Vector(), nullable=False),
    PrimaryKeyConstraint("frame_id", "embedder", "dim"),
    CheckConstraint("vector_dims(embedding) = dim", name="dim"),
)

# Retention on live runs (migration 0014): a run's data with media time <= `trimmed_to_ms` may have
# been removed by its stream's `retention_days`; `trimmed_to_at` is the wall time of that point
# (always older than the cutoff that removed it). Written in the transaction that deletes the
# decisions, so it is never behind what is gone. Readers show the run as starting there.
run_trims = Table(
    "run_trims",
    metadata,
    Column("run_id", Text, ForeignKey("runs.id", ondelete="CASCADE"), primary_key=True),
    Column("trimmed_to_ms", BigInteger, nullable=False),
    _ts("trimmed_to_at"),
    _ts("updated_at"),
)

# Retention looks up which notes and events still use a keyframe before deleting it.
Index("ix_memory_notes_keyframe_id", memory_notes.c.keyframe_id)
Index("ix_events_frame_id", events.c.frame_id)
# Retention keeps the newest standing change of each ask and state: one probe per candidate event
# (retention_repo._EVENT_REMOVABLE), in the same run or in a later run of the stream.
Index(
    "ix_events_standing",
    events.c.run_id,
    events.c.ask_id,
    events.c.to_state,
    events.c.start_ms,
    events.c.id,
    postgresql_where=text("kind = 'state_change' AND confirmed IS NOT FALSE"),
)
