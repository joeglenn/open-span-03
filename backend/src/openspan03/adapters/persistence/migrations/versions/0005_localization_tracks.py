"""Localizations carry tracked instances and the detector's count (Phase 3 instances).

`tracks`: [{"id", "box", "score"}] of the tracker at that frame; `count`: the
detector's instance count (NULL when only a heatmap was available).

Revision ID: 0005
Revises: 0003
Create Date: 2026-12-09
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0005"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "localizations", sa.Column("tracks", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb"))
    )
    op.add_column("localizations", sa.Column("count", sa.Integer))


def downgrade() -> None:
    op.drop_column("localizations", "count")
    op.drop_column("localizations", "tracks")
