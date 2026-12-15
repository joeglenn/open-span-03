"""Assisted guide mode: guides become processing jobs with a recording and settings, and
guide steps become reviewable candidates (kind, score, origin, state, text state, crop).

`guides.status` becomes `guides.state` (queued, processing, ready, failed). Existing rows
are finished guides: they become `ready`. Existing steps get an id (they are `kept`
detected steps) and the primary key moves from (guide_id, index) to `id`; positions stay
unique per guide.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-09
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

# The columns keep their defaults on purpose: a row written without them (a seed of an older
# revision in the upgrade tests, a hand-written INSERT) is a finished, kept, detected step.
_NEW_ID = "replace(gen_random_uuid()::text, '-', '')"


def upgrade() -> None:
    # guides
    op.alter_column("guides", "status", new_column_name="state")
    op.execute("UPDATE guides SET state = 'ready'")
    op.add_column("guides", sa.Column("problem_code", sa.Text))
    op.add_column("guides", sa.Column("progress", sa.Double, nullable=False, server_default="1"))
    op.add_column("guides", sa.Column("upload_id", sa.Text))
    op.add_column("guides", sa.Column("owns_upload", sa.Boolean, nullable=False, server_default=sa.false()))
    op.add_column("guides", sa.Column("duration_ms", sa.BigInteger))
    op.add_column("guides", sa.Column("width", sa.Integer))
    op.add_column("guides", sa.Column("height", sa.Integer))
    op.add_column(
        "guides",
        sa.Column("settings", postgresql.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    )
    op.add_column("guides", sa.Column("frame_seq", sa.Integer, nullable=False, server_default="0"))
    op.create_foreign_key(
        "fk_guides_upload_id_uploads", "guides", "uploads", ["upload_id"], ["id"], ondelete="SET NULL"
    )
    op.create_check_constraint(
        "ck_guides_state", "guides", "state IN ('queued', 'processing', 'ready', 'failed')"
    )
    op.create_check_constraint("ck_guides_progress", "guides", "progress BETWEEN 0 AND 1")
    op.create_index("ix_guides_state", "guides", ["state"])

    # guide_steps
    op.add_column("guide_steps", sa.Column("id", sa.Text, server_default=sa.text(_NEW_ID)))
    op.alter_column("guide_steps", "id", nullable=False)
    op.drop_constraint("pk_guide_steps", "guide_steps", type_="primary")
    op.create_primary_key("pk_guide_steps", "guide_steps", ["id"])
    op.create_unique_constraint("uq_guide_steps_guide_id", "guide_steps", ["guide_id", "index"])
    op.add_column("guide_steps", sa.Column("kind", sa.Text, nullable=False, server_default="click"))
    op.add_column("guide_steps", sa.Column("score", sa.Double))
    op.add_column("guide_steps", sa.Column("p_clicked", sa.Double))
    op.add_column("guide_steps", sa.Column("origin", sa.Text, nullable=False, server_default="detected"))
    op.add_column("guide_steps", sa.Column("state", sa.Text, nullable=False, server_default="kept"))
    op.add_column("guide_steps", sa.Column("text_state", sa.Text, nullable=False, server_default="written"))
    op.add_column("guide_steps", sa.Column("crop_frame_id", sa.Text))
    op.add_column("guide_steps", sa.Column("crop_box", postgresql.JSONB))
    op.create_check_constraint(
        "ck_guide_steps_kind", "guide_steps", "kind IN ('click', 'drag', 'scroll', 'other')"
    )
    op.create_check_constraint("ck_guide_steps_origin", "guide_steps", "origin IN ('detected', 'manual')")
    op.create_check_constraint(
        "ck_guide_steps_state", "guide_steps", "state IN ('kept', 'suggested', 'deleted')"
    )
    op.create_check_constraint(
        "ck_guide_steps_text_state",
        "guide_steps",
        "text_state IN ('none', 'queued', 'written', 'fallback', 'edited')",
    )
    op.create_index("ix_guide_steps_guide_id", "guide_steps", ["guide_id", "state"])


def downgrade() -> None:
    op.drop_index("ix_guide_steps_guide_id", table_name="guide_steps")
    for name in ("text_state", "state", "origin", "kind"):
        op.drop_constraint(f"ck_guide_steps_{name}", "guide_steps", type_="check")
    for column in (
        "crop_box",
        "crop_frame_id",
        "text_state",
        "state",
        "origin",
        "p_clicked",
        "score",
        "kind",
    ):
        op.drop_column("guide_steps", column)
    op.drop_constraint("uq_guide_steps_guide_id", "guide_steps", type_="unique")
    op.drop_constraint("pk_guide_steps", "guide_steps", type_="primary")
    op.create_primary_key("pk_guide_steps", "guide_steps", ["guide_id", "index"])
    op.drop_column("guide_steps", "id")

    op.drop_index("ix_guides_state", table_name="guides")
    op.drop_constraint("ck_guides_progress", "guides", type_="check")
    op.drop_constraint("ck_guides_state", "guides", type_="check")
    op.drop_constraint("fk_guides_upload_id_uploads", "guides", type_="foreignkey")
    for column in (
        "frame_seq", "settings", "height", "width", "duration_ms", "owns_upload", "upload_id", "progress",
        "problem_code",
    ):  # fmt: skip
        op.drop_column("guides", column)
    op.alter_column("guides", "state", new_column_name="status")
    op.execute("UPDATE guides SET status = 'draft'")
