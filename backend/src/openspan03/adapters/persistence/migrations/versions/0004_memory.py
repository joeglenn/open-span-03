"""Memory: note spans, and text and image vectors tagged with their embedder (tasks 4.1-4.5).

The old fixed-size columns (`memory_notes.embedding` vector(1024), `frames.embedding`)
stay but are not written: their vectors carry no embedder, so they could be mixed up
when a model is swapped. Per-embedder HNSW indexes are created at run time.

Revision ID: 0004
Revises: 0002
Create Date: 2026-12-08
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from openspan03.adapters.persistence.tables import Vector

revision = "0004"
down_revision = "0002"
branch_labels = None
depends_on = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "memory_note_meta",
        sa.Column("note_id", sa.Text, nullable=False),
        sa.Column("stream_id", sa.Text, nullable=False),
        sa.Column("level", sa.SmallInteger, nullable=False),
        sa.Column("wall_start", TS, nullable=False),
        sa.Column("wall_end", TS, nullable=False),
        sa.Column("trigger", sa.Text),
        sa.Column("sources", sa.Integer, nullable=False),
        sa.PrimaryKeyConstraint("note_id", name="pk_memory_note_meta"),
        sa.ForeignKeyConstraint(
            ["note_id"],
            ["memory_notes.id"],
            ondelete="CASCADE",
            name="fk_memory_note_meta_note_id_memory_notes",
        ),
        sa.ForeignKeyConstraint(
            ["stream_id"], ["streams.id"], ondelete="CASCADE", name="fk_memory_note_meta_stream_id_streams"
        ),
    )
    op.create_index("ix_memory_note_meta_stream_id", "memory_note_meta", ["stream_id", "level", "wall_start"])
    op.create_index(
        "uq_memory_note_meta_window",
        "memory_note_meta",
        ["stream_id", "level", "wall_start"],
        unique=True,
        postgresql_where=sa.text("level > 0"),
    )
    op.create_index("ix_memory_notes_keyframe_id", "memory_notes", ["keyframe_id"])
    op.create_index("ix_events_frame_id", "events", ["frame_id"])
    for table, key, parent in (
        ("memory_note_vectors", "note_id", "memory_notes"),
        ("frame_vectors", "frame_id", "frames"),
    ):
        op.create_table(
            table,
            sa.Column(key, sa.Text, nullable=False),
            sa.Column("embedder", sa.Text, nullable=False),
            sa.Column("dim", sa.Integer, nullable=False),
            sa.Column("embedding", Vector(), nullable=False),
            sa.PrimaryKeyConstraint(key, "embedder", "dim", name=f"pk_{table}"),
            sa.ForeignKeyConstraint(
                [key], [f"{parent}.id"], ondelete="CASCADE", name=f"fk_{table}_{key}_{parent}"
            ),
            sa.CheckConstraint("vector_dims(embedding) = dim", name=f"ck_{table}_dim"),
        )


def downgrade() -> None:
    op.drop_table("frame_vectors")
    op.drop_table("memory_note_vectors")
    op.drop_index("uq_memory_note_meta_window", table_name="memory_note_meta")
    op.drop_index("ix_memory_note_meta_stream_id", table_name="memory_note_meta")
    op.drop_table("memory_note_meta")
    op.drop_index("ix_events_frame_id", table_name="events")
    op.drop_index("ix_memory_notes_keyframe_id", table_name="memory_notes")
