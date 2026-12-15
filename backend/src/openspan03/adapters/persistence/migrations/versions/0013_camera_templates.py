"""Camera templates: the user's own sets of asks for a kind of camera.

Adds one table, `camera_templates` (id, name, `name_key` unique per install, description, the
asks as JSON, created and updated times). Nothing existing changes and nothing is copied: the
four built-in templates are code, and the demo clips keep their own routes and storage. An
install upgraded to this revision has no user templates until someone makes one.

The downgrade drops the table with whatever templates it holds (the backup that
`tools/deploy` takes before a migration still has them: docs/upgrade.md).

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-15
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

_TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "camera_templates",
        sa.Column("id", sa.Text, nullable=False),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("name_key", sa.Text, nullable=False),
        sa.Column("description", sa.Text, nullable=False, server_default=""),
        sa.Column("asks", postgresql.JSONB, nullable=False),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("updated_at", _TS, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_camera_templates"),
        sa.UniqueConstraint("name_key", name="uq_camera_templates_name_key"),
    )


def downgrade() -> None:
    op.drop_table("camera_templates")
