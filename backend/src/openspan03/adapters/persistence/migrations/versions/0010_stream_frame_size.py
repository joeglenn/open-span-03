"""Per-stream picture size: `streams.frame_max_side` is the longest side, in pixels, the
frames of the stream are scaled to before a model sees them; null means the install default
(`OPENSPAN03_FRAME_MAX_SIDE`).

Existing streams stay null, so nothing changes for them. The column carries no check on the
allowed steps: the list lives in the application (domain/frame_side.py) and can grow without
a migration; the API refuses values outside it.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-10
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("streams", sa.Column("frame_max_side", sa.Integer, nullable=True))


def downgrade() -> None:
    op.drop_column("streams", "frame_max_side")
