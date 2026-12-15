"""At most one admin user: a partial unique index on users.is_admin.

Two first-run setups that race each other both see no user yet; with this index only
one insert commits and the other fails with a unique violation (Conflict).

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-08
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "uq_users_single_admin", "users", ["is_admin"], unique=True, postgresql_where=sa.text("is_admin")
    )


def downgrade() -> None:
    op.drop_index("uq_users_single_admin", table_name="users")
