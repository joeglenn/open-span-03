"""Decisions of a count ask say what drove their state: `decisions.state_source`.

"detector" (the perception service's count) or "vlm" (the language model's readout, which wins
when it says more than ten and the detector counted fewer: domain/tracker.py). NULL for other
asks and for rows written before this revision.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-11
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("decisions", sa.Column("state_source", sa.Text))


def downgrade() -> None:
    op.drop_column("decisions", "state_source")
