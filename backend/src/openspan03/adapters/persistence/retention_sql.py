"""The check every deleting retention statement makes itself (S1): the stream named by `:s`
still keeps a retention, and the cutoff `:before` the caller computed is not later than what that
setting allows at `:now` (domain.retention.removal_cutoff, in SQL: the 1-day floor and the
36500-day ceiling, and during a cooling-off the setting it had before). A setting cleared while a
pass runs, or a statement called for a stream that keeps everything, removes nothing.
"""

from __future__ import annotations

from openspan03.domain.retention import MAX_RETENTION_DAYS, MIN_RETENTION_DAYS

# N x 24 hours, the same arithmetic as the Python cutoff (`now - timedelta(days=N)`): a `days`
# interval would follow the session's daylight-saving changes (23 or 25 hours).
_DAYS = "make_interval(hours => 24 * LEAST(GREATEST({col}, {lo}), {hi}))"
_ALLOWED = "CAST(:before AS timestamptz) <= CAST(:now AS timestamptz) - " + _DAYS

STREAM_ALLOWS = (  # constant SQL: the numbers are module constants, values bound
    "EXISTS (SELECT 1 FROM streams gs WHERE gs.id = :s AND gs.retention_days IS NOT NULL AND "  # noqa: S608
    + _ALLOWED.format(col="gs.retention_days", lo=MIN_RETENTION_DAYS, hi=MAX_RETENTION_DAYS)
    + " AND (gs.retention_hold_until IS NULL OR gs.retention_hold_until <= CAST(:now AS timestamptz) "
    "OR (gs.retention_held_days IS NOT NULL AND "
    + _ALLOWED.format(col="gs.retention_held_days", lo=MIN_RETENTION_DAYS, hi=MAX_RETENTION_DAYS)
    + ")))"
)
