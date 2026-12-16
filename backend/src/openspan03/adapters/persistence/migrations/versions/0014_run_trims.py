"""Retention on live runs: where each run's trimmed beginning ends.

Adds one table, `run_trims` (one row per run whose oldest data retention has removed):
`trimmed_to_ms`, the media time up to which (inclusive) the run's decisions, events,
localizations and frames may be gone, and `trimmed_to_at`, the wall time of that point. It is
written in the same transaction as the decisions retention deletes, so a pass that stops
half-way leaves a mark the next pass (and every reader) can trust. Nothing existing changes
and nothing is copied: an upgraded install has no rows until the first retention pass after it.

The downgrade drops the table. Data already removed stays removed; the older code simply does
not know where a run's history now starts (the backup that `tools/deploy` takes before a
migration still has everything: docs/upgrade.md).

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-16
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None

_TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "run_trims",
        sa.Column("run_id", sa.Text, nullable=False),
        sa.Column("trimmed_to_ms", sa.BigInteger, nullable=False),
        sa.Column("trimmed_to_at", _TS, nullable=False),
        sa.Column("updated_at", _TS, nullable=False),
        sa.PrimaryKeyConstraint("run_id", name="pk_run_trims"),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], name="fk_run_trims_run_id_runs", ondelete="CASCADE"),
    )
    # The cooling-off after a stream's retention was shortened (domain.retention.next_hold).
    op.add_column("streams", sa.Column("retention_held_days", sa.Integer, nullable=True))
    op.add_column("streams", sa.Column("retention_hold_until", _TS, nullable=True))
    # The newest standing change of each ask and state is kept: retention probes this index once
    # per candidate event instead of sorting every event of the stream.
    op.create_index(
        "ix_events_standing",
        "events",
        ["run_id", "ask_id", "to_state", "start_ms", "id"],
        postgresql_where=sa.text("kind = 'state_change' AND confirmed IS NOT FALSE"),
    )


def downgrade() -> None:
    # The upgrade grace, the clock-jump pause and the last pass are this version's settings: a
    # later upgrade starts its grace again (docs/upgrade.md). So is the first run of the time limit
    # on unacknowledged alerts (1.2.1, a settings row and no migration of its own).
    op.execute(
        "DELETE FROM settings WHERE key IN "
        "('retention.live_since', 'retention.clock_hold_until', 'retention.last_pass', "
        "'retention.unacked_since')"
    )
    op.drop_index("ix_events_standing", table_name="events")
    op.drop_column("streams", "retention_hold_until")
    op.drop_column("streams", "retention_held_days")
    op.drop_table("run_trims")
