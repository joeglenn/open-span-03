"""Uploaded video files: one row per upload, attached to the `file` stream created from
it and deleted with that stream (task 2.14).

Revision ID: 0003
Revises: 0004
Create Date: 2026-12-08
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0004"  # after the memory migration
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "uploads",
        sa.Column("id", sa.Text, nullable=False),
        sa.Column("stream_id", sa.Text),
        sa.Column("original_name", sa.Text, nullable=False),
        sa.Column("stored_name", sa.Text, nullable=False),
        sa.Column("size_bytes", sa.BigInteger, nullable=False),
        sa.Column("format_name", sa.Text, nullable=False),
        sa.Column("video_codec", sa.Text),
        sa.Column("width", sa.Integer),
        sa.Column("height", sa.Integer),
        sa.Column("duration_ms", sa.BigInteger),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_uploads"),
        sa.UniqueConstraint("stored_name", name="uq_uploads_stored_name"),
        sa.ForeignKeyConstraint(
            ["stream_id"], ["streams.id"], ondelete="CASCADE", name="fk_uploads_stream_id_streams"
        ),
    )
    op.create_index("ix_uploads_stream_id", "uploads", ["stream_id"])


def downgrade() -> None:
    op.drop_index("ix_uploads_stream_id", table_name="uploads")
    op.drop_table("uploads")
