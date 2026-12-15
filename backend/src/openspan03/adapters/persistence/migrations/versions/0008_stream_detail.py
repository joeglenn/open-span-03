"""Per-stream image detail: `streams.detail` is `standard` (the default fast server) or
`high` (the optional high-detail server, docs/models.md).

Existing streams stay `standard`. The column is plain text with a default, like the other
settings of a stream, so a row written without it (an older seed, a hand-written INSERT)
reads as `standard`.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-09
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("streams", sa.Column("detail", sa.Text, nullable=False, server_default="standard"))
    op.create_check_constraint("ck_streams_detail", "streams", "detail IN ('standard', 'high')")


def downgrade() -> None:
    op.drop_constraint("ck_streams_detail", "streams", type_="check")
    op.drop_column("streams", "detail")
