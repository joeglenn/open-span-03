"""Turn API answers into the compact, honest shapes the tools return. Pure functions, no I/O.

Text that came out of a video frame, a page or a model reading of one is untrusted data:
every such value is returned in a field whose name starts with `untrusted_`.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

UNTRUSTED = "untrusted_"
ACTIVE_STATES = frozenset({"running", "degraded"})
ENDED_STATES = frozenset({"stopped", "failed"})
ASKS_CHANGED_TEXT = "restarting with the changed asks"
KIND_NAMES = {"bool": "yes_no", "count": "count", "choice": "choice", "window": "window"}


def parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def option_keys(spec: dict[str, Any] | None) -> list[str]:
    options = (spec or {}).get("options") or []
    return [
        str(o.get("key")) for o in options if isinstance(o, dict) and o.get("key") not in (None, "abstain")
    ]


def ask_kind(spec: dict[str, Any] | None) -> str:
    """The plain kind of an ask: yes_no, count, choice. A window ask reads like the kind it answers with."""
    raw = str((spec or {}).get("kind") or "choice")
    if raw == "window":
        keys = set(option_keys(spec))
        return "yes_no" if keys == {"yes", "no"} else "choice"
    return KIND_NAMES.get(raw, raw)


def understood(ask: dict[str, Any]) -> dict[str, Any]:
    """How the API understood a question: kind, options, what it looks for, how often it checks."""
    spec = ask.get("spec") or {}
    out: dict[str, Any] = {
        "ask_id": ask.get("id"),
        "question": ask.get("question"),
        "kind": ask_kind(spec),
        "options": option_keys(spec),
        "checks_per_second": spec.get("cadence_hz"),
        "summary": ask.get("preview"),
        "enabled": ask.get("enabled", True),
    }
    target = spec.get("target")
    if target:
        out["target"] = target
        out["where"] = f"locates '{target}' (boxes and heatmap when the server has a perception service)"
    else:
        out["where"] = None
    if spec.get("window_s"):
        out["window_s"] = spec["window_s"]
    alert = spec.get("alert")
    if alert:
        out["alert_on"] = alert.get("on")
    return out


def normalise(kind: str, state: str | None, answer: str | None) -> tuple[Any, bool]:
    """(value, no_clear_reading) from the debounced state of an ask.

    yes_no: "yes" / "no". count: an int (11 means 11 or more). choice: the option key.
    No value means no clear reading: the model abstained, has not settled yet, or has not seen
    the evidence for long enough.
    """
    if state is None or state in ("unknown", "waiting", "abstain", ""):
        return None, True
    if kind == "yes_no":
        mapped = {"on": "yes", "off": "no", "yes": "yes", "no": "no"}.get(state)
        return mapped, mapped is None
    if kind == "count":
        if state == "11_plus":
            return 11, False
        try:
            return int(state), False
        except ValueError:
            return None, True
    return state, False


def count_note(state: str | None) -> bool:
    return state == "11_plus"


def stale_after_s(spec: dict[str, Any] | None) -> float:
    """After this many seconds without a new reading, an answer is no longer current."""
    hz = float((spec or {}).get("cadence_hz") or 1.0)
    return round(max(5.0, 3.0 / max(hz, 0.05)), 1)


def stream_block(status: dict[str, Any]) -> dict[str, Any]:
    """What the run is doing, in codes and one sentence (never the raw ffmpeg text)."""
    out: dict[str, Any] = {
        "state": status.get("state"),
        "mode": status.get("mode"),
        "run_id": status.get("run_id"),
        "reason_code": status.get("reason_code"),
        "detail": status.get("detail"),
        "followable": status.get("followable"),
        "head_ms": status.get("head_ms"),
        "readings_per_second": status.get("answers_hz"),
        "beats_per_second": status.get("effective_hz"),
    }
    notes = status.get("notes") or []
    if notes:
        out["notes"] = [n.get("code") for n in notes if isinstance(n, dict)]
    if "healthy" in status:  # newer servers: false only when something is actually wrong
        out["healthy"] = bool(status["healthy"])
    if status.get("limited_by") not in (None, "none"):
        out["limited_by"] = status["limited_by"]
    return out


def run_is_active(status: dict[str, Any]) -> bool:
    return status.get("run_id") is not None and status.get("state") in ACTIVE_STATES


def run_ended(status: dict[str, Any]) -> bool:
    """A stopped or failed run; a restart for changed asks is not an end.

    Newer servers say so with `reason_code: asks_changed`; older ones only in the text of `reason`.
    """
    if status.get("state") not in ENDED_STATES:
        return False
    if status.get("reason_code") == "asks_changed":
        return False
    return ASKS_CHANGED_TEXT not in str(status.get("reason") or "")


def answer_entry(
    ask: dict[str, Any],
    row: dict[str, Any] | None,
    *,
    status: dict[str, Any],
    now: datetime,
    last_change: dict[str, Any] | None,
) -> dict[str, Any]:
    """One ask's current answer, with how old it is and whether it can be read as current."""
    spec = ask.get("spec") or {}
    kind = ask_kind(spec)
    limit_s = stale_after_s(spec)
    entry: dict[str, Any] = {
        "ask_id": ask.get("id"),
        "question": ask.get("question"),
        "kind": kind,
        "enabled": ask.get("enabled", True),
    }
    if row is None:
        entry.update(
            value=None,
            no_clear_reading=True,
            status="no_readings",
            current=False,
            note="No reading of this question yet"
            + (" in the recent past." if status.get("run_id") else "."),
        )
        return entry
    state = row.get("state")
    value, unclear = normalise(kind, state, row.get("answer"))
    wall = parse_time(row.get("wall_time"))
    age = round(max((now - wall).total_seconds(), 0.0), 1) if wall else None
    active = run_is_active(status)
    if not active:
        verdict = "run_not_active"
    elif age is not None and age > limit_s:
        verdict = "stale"
    else:
        verdict = "current"
    entry.update(
        value=value,
        no_clear_reading=unclear,
        confidence=round(float(row.get("confidence") or 0.0), 3),
        last_reading={
            "answer": row.get("answer"),
            "abstained": row.get("answer") is None,
            "confidence": round(float(row.get("confidence") or 0.0), 3),
            "carried": bool(row.get("carried")),
            "t_ms": row.get("t_ms"),
            "at": iso(wall) if wall else None,
        },
        age_s=age,
        stale_after_s=limit_s,
        status=verdict,
        current=verdict == "current",
    )
    if count_note(state):
        entry["value_note"] = "11 means 11 or more"
    if verdict == "stale":
        entry["note"] = (
            f"STALE: the newest reading is {age} s old (limit {limit_s} s). Do not treat the value as the "
            "scene now."
        )
    elif verdict == "run_not_active":
        entry["note"] = (
            f"The run is {status.get('state')} ({status.get('reason_code') or 'no reason given'}): this is "
            "the last reading it made, not the scene now."
        )
    if last_change:
        change_to = last_change.get("to_state")
        entry["last_change_at"] = last_change.get("at")
        entry["since"] = (
            last_change.get("at") if change_to == state or change_to == entry.get("value") else None
        )
    else:
        entry["since"] = None
        entry["last_change_at"] = None
    return entry


def answer_from_api(item: dict[str, Any], *, status: dict[str, Any]) -> dict[str, Any]:
    """One entry of `GET /streams/{id}/answers`, in the shape `answer_entry` gives (same fields).

    The server did the work: the reading, its age and the verdict.
    """
    raw_kind = item.get("kind")
    value_text = item.get("value")
    kind = KIND_NAMES.get(str(raw_kind), str(raw_kind)) if raw_kind else "choice"
    if raw_kind == "window":
        kind = "yes_no" if value_text in ("yes", "no") else "choice"
    value: Any = value_text
    if kind == "count" and value_text is not None:
        try:
            value = 11 if value_text == "11_plus" else int(value_text)
        except ValueError:
            value = None
    elif kind == "yes_no" and value_text not in ("yes", "no"):
        value = None
    if value_text in ("waiting", "unknown", "abstain"):
        value = None
    entry: dict[str, Any] = {
        "ask_id": item.get("ask_id"),
        "question": item.get("question"),
        "kind": kind,
        "enabled": item.get("enabled", True),
    }
    verdict = str(item.get("status"))
    age_ms = item.get("age_ms")
    age = round(max(age_ms, 0) / 1000.0, 1) if isinstance(age_ms, int) else None
    if verdict == "no_readings":
        entry.update(
            value=None,
            no_clear_reading=True,
            status="no_readings",
            current=False,
            note="No reading of this question yet"
            + (" in the recent past." if status.get("run_id") else "."),
        )
        return entry
    entry.update(
        value=value,
        no_clear_reading=value is None,
        confidence=round(float(item.get("confidence") or 0.0), 3),
        last_reading={
            "answer": item.get("answer"),
            "abstained": item.get("answer") is None,
            "confidence": round(float(item.get("confidence") or 0.0), 3),
            "carried": bool(item.get("carried")),
            "t_ms": item.get("t_ms"),
            "at": item.get("read_at"),
        },
        age_s=age,
        stale_after_s=round(item["stale_after_ms"] / 1000.0, 1) if item.get("stale_after_ms") else None,
        status=verdict,
        current=verdict == "current",
    )
    if kind == "count" and value_text == "11_plus":
        entry["value_note"] = "11 means 11 or more"
    if verdict == "stale":
        entry["note"] = (
            f"STALE: the newest reading is {age} s old (limit {entry['stale_after_s']} s). Do not treat the "
            "value as the scene now."
        )
    elif verdict == "run_not_active":
        entry["note"] = (
            f"The run is {status.get('state')} ({status.get('reason_code') or 'no reason given'}): this is "
            "the last reading it made, not the scene now."
        )
    entry["since"] = item.get("since")
    entry["last_change_at"] = item.get("since")
    return entry


def event_entry(item: dict[str, Any]) -> dict[str, Any]:
    """An event of the feed, compact. `frame_id` goes to `get_frame`."""
    return {
        "event_id": item.get("id"),
        "kind": item.get("kind"),
        "at": item.get("at"),
        "stream_id": item.get("stream_id"),
        "stream_name": item.get("stream_name"),
        "ask_id": item.get("ask_id"),
        "question": item.get("question"),
        "from": item.get("from_state"),
        "to": item.get("to_state"),
        "start_ms": item.get("start_ms"),
        "end_ms": item.get("end_ms"),
        "confirmed": item.get("confirmed"),
        "frame_id": item.get("frame_id"),
        "run_id": item.get("run_id"),
    }


def frame_id_of(url: str | None) -> str | None:
    """`/api/v1/frames/<id>.jpg` -> `<id>`."""
    if not url:
        return None
    name = url.rsplit("/", 1)[-1]
    return name[: -len(".jpg")] if name.endswith(".jpg") else name


def condition_met(until: str, value: Any, target: Any, baseline: Any) -> bool:
    """Whether `value` satisfies the wait condition."""
    if until == "change":
        return bool(value != baseline)
    if until == "yes":
        return bool(value == "yes")
    if until == "no":
        return bool(value == "no")
    if until == "choice_is":
        return value is not None and str(value) == str(target)
    if until == "choice_is_not":
        return value is not None and str(value) != str(target)
    if value is None or isinstance(value, str):
        return False
    if until == "count_at_least":
        return bool(value >= target)
    if until == "count_at_most":
        return bool(value <= target)
    if until == "count_equals":
        return bool(value == target)
    return False
