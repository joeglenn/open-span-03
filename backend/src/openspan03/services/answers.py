"""The current answer of every ask of a stream, in one place (GET /streams/{id}/answers, the
`include=asks` of the stream list and the `snapshot` of /ws/runs/{id}).

Built from the newest decision row of each ask and the newest state change of each ask in
the run: two queries for one run, two for any number of runs (no query per ask or per
stream). `build_answers` is pure so its rules are tested with exact numbers.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from openspan03.domain.models import Ask, Decision, Event, Run
from openspan03.domain.vocabulary import value_of_state
from openspan03.ports.repositories import UnitOfWork

AnswerStatus = Literal["current", "stale", "run_not_active", "no_readings"]
STALE_FLOOR_MS = 5000  # a reading is never called stale before this age
STALE_READINGS = 3.0  # ... nor before this many periods of the ask's cadence
_MS = timedelta(milliseconds=1)


@dataclass(frozen=True, slots=True)
class AskAnswer:
    ask_id: str
    question: str
    kind: str | None
    enabled: bool
    archived: bool
    value: str | None  # the state in one vocabulary: yes/no, a count, an option key, null: unknown
    state: str | None  # the stored state: on/off/unknown, a count or an option key
    answer: str | None  # the latest reading's option key; null: it abstained or none yet
    confidence: float | None
    no_clear_reading: bool  # the latest reading abstained: the model could not tell
    carried: bool
    t_ms: int | None  # media time of the latest reading
    read_at: datetime | None  # wall time of the latest reading
    age_ms: int | None  # server time minus read_at
    since_ms: int | None  # media time the current state began (null: no change is stored yet)
    since: datetime | None
    status: AnswerStatus
    stale_after_ms: int  # the age after which an active run's reading is called stale


def stale_after_ms(cadence_hz: float | None) -> int:
    """How old a reading may be while the run is active before it is called `stale`."""
    period_ms = 1000.0 / cadence_hz if cadence_hz and cadence_hz > 0 else 1000.0
    return max(STALE_FLOOR_MS, round(STALE_READINGS * period_ms))


def build_answers(
    asks: Iterable[Ask],
    decisions: Mapping[str, Decision],
    changes: Mapping[str, Event],
    *,
    run_active: bool,
    now: datetime,
) -> list[AskAnswer]:
    """One `AskAnswer` per ask, in the order given. `decisions` and `changes` are by ask id."""
    out: list[AskAnswer] = []
    for ask in asks:
        d = decisions.get(ask.id)
        spec = ask.spec
        if d is None:
            out.append(
                AskAnswer(
                    ask.id, ask.question, spec.kind if spec else None, ask.enabled,
                    ask.archived_at is not None, None, None, None, None, False, False,
                    None, None, None, None, None,
                    "run_not_active" if not run_active else "no_readings",
                    stale_after_ms(spec.cadence_hz if spec else None),
                )
            )  # fmt: skip
            continue
        age_ms = max(0, round((now - d.wall_time).total_seconds() * 1000))
        change = changes.get(ask.id)
        since_ms = change.start_ms if change is not None and change.to_state == d.state else None
        since = (
            d.wall_time - (d.t_media_ms - since_ms) * _MS
            if since_ms is not None and since_ms <= d.t_media_ms
            else None
        )
        if not run_active:
            status: AnswerStatus = "run_not_active"
        elif age_ms > stale_after_ms(spec.cadence_hz if spec else None):
            status = "stale"
        else:
            status = "current"
        out.append(
            AskAnswer(
                ask.id, ask.question, spec.kind if spec else None, ask.enabled, ask.archived_at is not None,
                value_of_state(d.state), d.state, d.answer, d.confidence, d.answer is None, d.carried,
                d.t_media_ms, d.wall_time, age_ms, since_ms, since, status,
                stale_after_ms(spec.cadence_hz if spec else None),
            )
        )  # fmt: skip
    return out


async def load_answers(
    uow: UnitOfWork,
    asks_by_run: Mapping[str, Sequence[Ask]],
    runs: Sequence[Run],
    *,
    active_run_ids: frozenset[str],
    now: datetime,
) -> dict[str, list[AskAnswer]]:
    """The answers of many runs: two queries however many runs and asks there are.
    `asks_by_run` maps a run id to the asks of its stream."""
    run_ids = [r.id for r in runs]
    last = await uow.decisions.last_for_runs(run_ids)
    changes = await uow.events.latest_state_changes(run_ids)
    by_run_changes: dict[str, dict[str, Event]] = {}
    for e in changes:
        if e.ask_id is not None:
            by_run_changes.setdefault(e.run_id, {})[e.ask_id] = e
    return {
        run_id: build_answers(
            asks_by_run.get(run_id, ()),
            {d.ask_id: d for d in last.get(run_id, ())},
            by_run_changes.get(run_id, {}),
            run_active=run_id in active_run_ids,
            now=now,
        )
        for run_id in run_ids
    }
