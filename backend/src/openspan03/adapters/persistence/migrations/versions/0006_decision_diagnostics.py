"""Decisions keep their readout diagnostics: covered mass and readout route.

Both NULL for carried beats and for rows written before this revision. They tell an ask
that abstains on every beat (the model's mass is on the listed labels, the answer is
"cannot tell") apart from a protocol problem (the mass is elsewhere).

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-09
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("decisions", sa.Column("covered_mass", sa.Double))
    op.add_column("decisions", sa.Column("readout_route", sa.Text))


def downgrade() -> None:
    op.drop_column("decisions", "readout_route")
    op.drop_column("decisions", "covered_mass")
