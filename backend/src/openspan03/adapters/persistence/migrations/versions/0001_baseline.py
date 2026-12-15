"""Baseline schema (plan 2.9).

Revision ID: 0001
Revises:
Create Date: 2026-12-08
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

from openspan03.adapters.persistence.tables import Vector

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "streams",
        sa.Column("id", sa.Text, nullable=False),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("uri_encrypted", sa.Text),
        sa.Column("cadence_preset", sa.Text, nullable=False),
        sa.Column("retention_days", sa.Integer),
        sa.Column("schedule", pg.JSONB),
        sa.Column("created_at", TS, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_streams"),
        sa.UniqueConstraint("name", name="uq_streams_name"),
    )
    op.create_table(
        "asks",
        sa.Column("id", sa.Text, nullable=False),
        sa.Column("stream_id", sa.Text, nullable=False),
        sa.Column("question", sa.Text, nullable=False),
        sa.Column("spec", pg.JSONB),
        sa.Column("enabled", sa.Boolean, nullable=False),
        sa.Column("position", sa.Integer, nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_asks"),
        sa.ForeignKeyConstraint(
            ["stream_id"], ["streams.id"], ondelete="CASCADE", name="fk_asks_stream_id_streams"
        ),
    )
    op.create_index("ix_asks_stream_id", "asks", ["stream_id", "position"])

    op.create_table(
        "runs",
        sa.Column("id", sa.Text, nullable=False),
        sa.Column("stream_id", sa.Text, nullable=False),
        sa.Column("mode", sa.Text, nullable=False),
        sa.Column("models", pg.JSONB, nullable=False),
        sa.Column("started_at", TS, nullable=False),
        sa.Column("ended_at", TS),
        sa.Column("stats", pg.JSONB, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_runs"),
        sa.ForeignKeyConstraint(
            ["stream_id"], ["streams.id"], ondelete="CASCADE", name="fk_runs_stream_id_streams"
        ),
    )
    op.create_index("ix_runs_stream_id", "runs", ["stream_id", "started_at"])

    op.create_table(
        "decisions",
        sa.Column("run_id", sa.Text, nullable=False),
        sa.Column("ask_id", sa.Text, nullable=False),
        sa.Column("t_media_ms", sa.BigInteger, nullable=False),
        sa.Column("wall_time", TS, nullable=False),
        sa.Column("answer", sa.Text),
        sa.Column("confidence", sa.Double, nullable=False),
        sa.Column("probs", pg.JSONB, nullable=False),
        sa.Column("state", sa.Text),
        sa.Column("latency_ms", sa.Double, nullable=False),
        sa.Column("carried", sa.Boolean, nullable=False),
        sa.PrimaryKeyConstraint("run_id", "ask_id", "t_media_ms", "wall_time", name="pk_decisions"),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], ondelete="CASCADE", name="fk_decisions_run_id_runs"),
        sa.ForeignKeyConstraint(["ask_id"], ["asks.id"], ondelete="CASCADE", name="fk_decisions_ask_id_asks"),
        postgresql_partition_by="RANGE (wall_time)",
    )
    op.create_index("ix_decisions_run_id", "decisions", ["run_id", "t_media_ms"])
    # Catches rows outside every monthly partition (see db.ensure_decision_partitions).
    op.execute("CREATE TABLE decisions_default PARTITION OF decisions DEFAULT")

    op.create_table(
        "events",
        sa.Column("id", sa.Text, nullable=False),
        sa.Column("run_id", sa.Text, nullable=False),
        sa.Column("ask_id", sa.Text),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("from_state", sa.Text),
        sa.Column("to_state", sa.Text),
        sa.Column("start_ms", sa.BigInteger, nullable=False),
        sa.Column("end_ms", sa.BigInteger),
        sa.Column("confirmed", sa.Boolean),
        sa.Column("frame_id", sa.Text),
        sa.Column("acknowledged", sa.Boolean, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_events"),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], ondelete="CASCADE", name="fk_events_run_id_runs"),
        sa.ForeignKeyConstraint(["ask_id"], ["asks.id"], ondelete="CASCADE", name="fk_events_ask_id_asks"),
    )
    op.create_index("ix_events_run_id", "events", ["run_id", "start_ms"])

    op.create_table(
        "frames",
        sa.Column("id", sa.Text, nullable=False),
        sa.Column("run_id", sa.Text, nullable=False),
        sa.Column("t_media_ms", sa.BigInteger, nullable=False),
        sa.Column("wall_time", TS, nullable=False),
        sa.Column("path", sa.Text, nullable=False),
        sa.Column("phash", sa.Text),
        sa.Column("embedding", Vector()),
        sa.PrimaryKeyConstraint("id", name="pk_frames"),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], ondelete="CASCADE", name="fk_frames_run_id_runs"),
    )
    op.create_index("ix_frames_run_id", "frames", ["run_id", "t_media_ms"])

    op.create_table(
        "localizations",
        sa.Column("id", sa.Text, nullable=False),
        sa.Column("run_id", sa.Text, nullable=False),
        sa.Column("ask_id", sa.Text, nullable=False),
        sa.Column("t_media_ms", sa.BigInteger, nullable=False),
        sa.Column("w", sa.SmallInteger, nullable=False),
        sa.Column("h", sa.SmallInteger, nullable=False),
        sa.Column("grid", sa.LargeBinary, nullable=False),
        sa.Column("boxes", pg.JSONB, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_localizations"),
        sa.ForeignKeyConstraint(
            ["run_id"], ["runs.id"], ondelete="CASCADE", name="fk_localizations_run_id_runs"
        ),
        sa.ForeignKeyConstraint(
            ["ask_id"], ["asks.id"], ondelete="CASCADE", name="fk_localizations_ask_id_asks"
        ),
    )
    op.create_index("ix_localizations_run_id", "localizations", ["run_id", "t_media_ms"])

    op.create_table(
        "memory_notes",
        sa.Column("id", sa.Text, nullable=False),
        sa.Column("stream_id", sa.Text, nullable=False),
        sa.Column("run_id", sa.Text),
        sa.Column("start_ms", sa.BigInteger, nullable=False),
        sa.Column("end_ms", sa.BigInteger, nullable=False),
        sa.Column("level", sa.SmallInteger, nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("entities", pg.ARRAY(sa.Text), nullable=False),
        sa.Column("embedding", Vector(1024)),
        sa.Column(
            "tsv", pg.TSVECTOR, sa.Computed("to_tsvector('english', text)", persisted=True), nullable=False
        ),
        sa.Column("keyframe_id", sa.Text),
        sa.Column("created_at", TS, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_memory_notes"),
        sa.ForeignKeyConstraint(
            ["stream_id"], ["streams.id"], ondelete="CASCADE", name="fk_memory_notes_stream_id_streams"
        ),
        sa.ForeignKeyConstraint(
            ["run_id"], ["runs.id"], ondelete="SET NULL", name="fk_memory_notes_run_id_runs"
        ),
        sa.CheckConstraint("level BETWEEN 0 AND 3", name="ck_memory_notes_level"),
    )
    op.create_index("ix_memory_notes_stream_id", "memory_notes", ["stream_id", "start_ms"])
    op.create_index("ix_memory_notes_tsv", "memory_notes", ["tsv"], postgresql_using="gin")
    op.create_index(
        "ix_memory_notes_embedding",
        "memory_notes",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )

    op.create_table(
        "guides",
        sa.Column("id", sa.Text, nullable=False),
        sa.Column("run_id", sa.Text),
        sa.Column("title", sa.Text, nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("updated_at", TS, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_guides"),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], ondelete="SET NULL", name="fk_guides_run_id_runs"),
    )
    op.create_table(
        "guide_steps",
        sa.Column("guide_id", sa.Text, nullable=False),
        sa.Column("index", sa.Integer, nullable=False),
        sa.Column("t_ms", sa.BigInteger, nullable=False),
        sa.Column("x", sa.Double),
        sa.Column("y", sa.Double),
        sa.Column("title", sa.Text, nullable=False),
        sa.Column("body", sa.Text, nullable=False),
        sa.Column("before_frame_id", sa.Text),
        sa.Column("after_frame_id", sa.Text),
        sa.PrimaryKeyConstraint("guide_id", "index", name="pk_guide_steps"),
        sa.ForeignKeyConstraint(
            ["guide_id"], ["guides.id"], ondelete="CASCADE", name="fk_guide_steps_guide_id_guides"
        ),
    )

    op.create_table(
        "users",
        sa.Column("id", sa.Text, nullable=False),
        sa.Column("username", sa.Text, nullable=False),
        sa.Column("password_hash", sa.Text, nullable=False),
        sa.Column("is_admin", sa.Boolean, nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_users"),
        sa.UniqueConstraint("username", name="uq_users_username"),
    )
    op.create_table(
        "sessions",
        sa.Column("id", sa.Text, nullable=False),
        sa.Column("user_id", sa.Text, nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("expires_at", TS, nullable=False),
        sa.Column("last_seen_at", TS, nullable=False),
        sa.Column("ip", sa.Text),
        sa.PrimaryKeyConstraint("id", name="pk_sessions"),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], ondelete="CASCADE", name="fk_sessions_user_id_users"
        ),
    )
    op.create_index("ix_sessions_user_id", "sessions", ["user_id"])
    op.create_index("ix_sessions_expires_at", "sessions", ["expires_at"])

    op.create_table(
        "api_tokens",
        sa.Column("id", sa.Text, nullable=False),
        sa.Column("user_id", sa.Text, nullable=False),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("token_hash", sa.Text, nullable=False),
        sa.Column("prefix", sa.Text, nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("expires_at", TS),
        sa.Column("last_used_at", TS),
        sa.PrimaryKeyConstraint("id", name="pk_api_tokens"),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], ondelete="CASCADE", name="fk_api_tokens_user_id_users"
        ),
        sa.UniqueConstraint("token_hash", name="uq_api_tokens_token_hash"),
    )
    op.create_index("ix_api_tokens_user_id", "api_tokens", ["user_id"])

    op.create_table(
        "webhooks",
        sa.Column("id", sa.Text, nullable=False),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("url", sa.Text, nullable=False),
        sa.Column("secret_encrypted", sa.Text, nullable=False),
        sa.Column("events", pg.ARRAY(sa.Text), nullable=False),
        sa.Column("enabled", sa.Boolean, nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_webhooks"),
    )
    op.create_table(
        "webhook_outbox",
        sa.Column("id", sa.Text, nullable=False),
        sa.Column("webhook_id", sa.Text, nullable=False),
        sa.Column("payload", pg.JSONB, nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False),
        sa.Column("next_attempt_at", TS, nullable=False),
        sa.Column("last_error", sa.Text),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("delivered_at", TS),
        sa.PrimaryKeyConstraint("id", name="pk_webhook_outbox"),
        sa.ForeignKeyConstraint(
            ["webhook_id"], ["webhooks.id"], ondelete="CASCADE", name="fk_webhook_outbox_webhook_id_webhooks"
        ),
    )
    op.create_index("ix_webhook_outbox_status", "webhook_outbox", ["status", "next_attempt_at"])

    op.create_table(
        "settings",
        sa.Column("key", sa.Text, nullable=False),
        sa.Column("value", pg.JSONB, nullable=False),
        sa.PrimaryKeyConstraint("key", name="pk_settings"),
    )
    op.create_table(
        "audit_log",
        sa.Column("id", sa.Text, nullable=False),
        sa.Column("at", TS, nullable=False),
        sa.Column("action", sa.Text, nullable=False),
        sa.Column("actor_user_id", sa.Text),
        sa.Column("ip", sa.Text),
        sa.Column("detail", pg.JSONB, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_audit_log"),
    )
    op.create_index("ix_audit_log_at", "audit_log", ["at"])
    op.create_index("ix_audit_log_action", "audit_log", ["action", "at"])


def downgrade() -> None:
    for table in (
        "audit_log",
        "settings",
        "webhook_outbox",
        "webhooks",
        "api_tokens",
        "sessions",
        "users",
        "guide_steps",
        "guides",
        "memory_notes",
        "localizations",
        "frames",
        "events",
        "decisions",  # drops its partitions too
        "runs",
        "asks",
        "streams",
    ):
        op.drop_table(table)
    # The vector extension stays: other databases objects may use it, and dropping
    # it needs more privileges than creating tables.
