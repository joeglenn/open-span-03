"""API polish: token scope, archived asks and the recording's codec on a guide.

`api_tokens.scope` is `write` (the default: every token made before this keeps working as
it did) or `read` (refused on every route that changes something). `asks.archived_at` is
set when an ask is archived (soft remove: switched off, hidden from the default lists,
history kept); null for every existing ask. `guides.video_codec` is the recording's codec (null
for guides made before), from which `browser_playable` is told.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-10
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("api_tokens", sa.Column("scope", sa.Text, nullable=False, server_default="write"))
    op.create_check_constraint("ck_api_tokens_scope", "api_tokens", "scope IN ('read', 'write')")
    op.add_column("asks", sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("guides", sa.Column("video_codec", sa.Text, nullable=True))


def downgrade() -> None:
    op.drop_column("guides", "video_codec")
    op.drop_column("asks", "archived_at")
    op.drop_constraint("ck_api_tokens_scope", "api_tokens", type_="check")
    op.drop_column("api_tokens", "scope")
