"""Guide mode is removed: drop `guides` and `guide_steps`, and the click events no code writes.

Removed on 2026-12-14. Every guide on an install, its steps and its settings are
deleted by this upgrade (the backup that `tools/deploy` takes before a migration still holds
them: docs/upgrade.md). The recordings that guides uploaded stay as uploads no stream uses;
the unattached-upload sweep deletes them (OPENSPAN03_UNATTACHED_UPLOAD_HOURS), and the
pictures of the steps on disk are removed by the app at its next start
(adapters/storage/guide_leftovers.py).

`events.kind = 'click'` is no longer a kind; the table never held such a row written by
the app, and any that a hand-made import added is removed so the rows still load.

The downgrade recreates the two tables, empty, with the structure revision 0011 had.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-14
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

_TS = sa.DateTime(timezone=True)
_NEW_ID = "replace(gen_random_uuid()::text, '-', '')"


def upgrade() -> None:
    op.execute("DELETE FROM events WHERE kind = 'click'")
    op.drop_table("guide_steps")  # its index and constraints go with it
    op.drop_table("guides")


def downgrade() -> None:
    op.create_table(
        "guides",
        sa.Column("id", sa.Text, nullable=False),
        sa.Column("run_id", sa.Text),
        sa.Column("title", sa.Text, nullable=False),
        sa.Column("state", sa.Text, nullable=False),
        sa.Column("problem_code", sa.Text),
        sa.Column("progress", sa.Double, nullable=False, server_default="1"),
        sa.Column("upload_id", sa.Text),
        sa.Column("owns_upload", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("duration_ms", sa.BigInteger),
        sa.Column("width", sa.Integer),
        sa.Column("height", sa.Integer),
        sa.Column("video_codec", sa.Text),
        sa.Column("settings", postgresql.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("frame_seq", sa.Integer, nullable=False, server_default="0"),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("updated_at", _TS, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_guides"),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], ondelete="SET NULL", name="fk_guides_run_id_runs"),
        sa.ForeignKeyConstraint(
            ["upload_id"], ["uploads.id"], ondelete="SET NULL", name="fk_guides_upload_id_uploads"
        ),
        sa.CheckConstraint("state IN ('queued', 'processing', 'ready', 'failed')", name="ck_guides_state"),
        sa.CheckConstraint("progress BETWEEN 0 AND 1", name="ck_guides_progress"),
    )
    op.create_index("ix_guides_state", "guides", ["state"])
    op.create_table(
        "guide_steps",
        sa.Column("id", sa.Text, nullable=False, server_default=sa.text(_NEW_ID)),
        sa.Column("guide_id", sa.Text, nullable=False),
        sa.Column("index", sa.Integer, nullable=False),
        sa.Column("t_ms", sa.BigInteger, nullable=False),
        sa.Column("kind", sa.Text, nullable=False, server_default="click"),
        sa.Column("x", sa.Double),
        sa.Column("y", sa.Double),
        sa.Column("score", sa.Double),
        sa.Column("p_clicked", sa.Double),
        sa.Column("origin", sa.Text, nullable=False, server_default="detected"),
        sa.Column("state", sa.Text, nullable=False, server_default="kept"),
        sa.Column("title", sa.Text, nullable=False),
        sa.Column("body", sa.Text, nullable=False),
        sa.Column("text_state", sa.Text, nullable=False, server_default="written"),
        sa.Column("before_frame_id", sa.Text),
        sa.Column("after_frame_id", sa.Text),
        sa.Column("crop_frame_id", sa.Text),
        sa.Column("crop_box", postgresql.JSONB),
        sa.PrimaryKeyConstraint("id", name="pk_guide_steps"),
        sa.ForeignKeyConstraint(
            ["guide_id"], ["guides.id"], ondelete="CASCADE", name="fk_guide_steps_guide_id_guides"
        ),
        sa.UniqueConstraint("guide_id", "index", name="uq_guide_steps_guide_id"),
        sa.CheckConstraint("kind IN ('click', 'drag', 'scroll', 'other')", name="ck_guide_steps_kind"),
        sa.CheckConstraint("origin IN ('detected', 'manual')", name="ck_guide_steps_origin"),
        sa.CheckConstraint("state IN ('kept', 'suggested', 'deleted')", name="ck_guide_steps_state"),
        sa.CheckConstraint(
            "text_state IN ('none', 'queued', 'written', 'fallback', 'edited')",
            name="ck_guide_steps_text_state",
        ),
    )
    op.create_index("ix_guide_steps_guide_id", "guide_steps", ["guide_id", "state"])
