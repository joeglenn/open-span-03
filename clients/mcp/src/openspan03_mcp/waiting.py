"""`wait_for`: block on the run's WebSocket until an ask's answer changes or meets a condition."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

from openspan03_mcp import shape
from openspan03_mcp.client import parse_ws_json
from openspan03_mcp.errors import OpenSpan03Error
from openspan03_mcp.service import Service

TICK_S = 10.0  # progress notifications keep a patient client from timing out
RECONNECTS = 3
Tick = Callable[[float, float], Awaitable[None]]

UNTIL = (
    "change",
    "yes",
    "no",
    "count_at_least",
    "count_at_most",
    "count_equals",
    "choice_is",
    "choice_is_not",
)


def check_arguments(until: str, value: int | str | None) -> int | str | None:
    """Validate the condition and its value; returns the value in the type the condition needs."""
    if until not in UNTIL:
        raise OpenSpan03Error(f"`until` must be one of: {', '.join(UNTIL)}.")
    if until.startswith("count_"):
        if value is None or isinstance(value, bool):
            raise OpenSpan03Error(f"`until={until}` needs a whole number in `value`.")
        try:
            return int(value)
        except (TypeError, ValueError):
            raise OpenSpan03Error(f"`until={until}` needs a whole number in `value`.") from None
    if until.startswith("choice_"):
        if value is None or str(value) == "":
            raise OpenSpan03Error(f"`until={until}` needs an option key in `value` (see `list_asks`).")
        return str(value)
    return None


async def wait_for(
    svc: Service,
    *,
    stream_id: str,
    ask_id: str,
    until: str,
    value: int | str | None,
    baseline: int | str | None,
    timeout_s: float,
    tick: Tick | None = None,
) -> dict[str, Any]:
    target = check_arguments(until, value)
    started = time.monotonic()
    ask = await svc.api.get(f"/streams/{stream_id}/asks/{ask_id}")
    kind = shape.ask_kind(ask.get("spec"))
    if not _fits(kind, until):
        raise OpenSpan03Error(
            f"`until={until}` does not fit a {kind} question (see `list_asks` for its kind)."
        )
    status = await svc._status(stream_id)
    run_id = status.get("run_id")
    if not run_id or not (shape.run_is_active(status) or status.get("state") in ("starting", "idle")):
        return await _not_running(svc, stream_id, ask_id, status, until, target)
    seen: dict[str, Any] = {}
    cursor_ms: int | None = None
    attempts = 0
    deadline = started + timeout_s
    base: Any = _UNSET if baseline is None else _typed_baseline(kind, baseline)
    checked = False

    while True:
        try:
            async with svc.api.ws_connect(f"/ws/runs/{run_id}", since_ms=cursor_ms) as ws:
                while True:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        return _timed_out(svc, stream_id, ask_id, status, seen, timeout_s, started)
                    try:
                        raw = await asyncio.wait_for(ws.recv(), min(left, TICK_S))
                    except TimeoutError:
                        if tick:
                            await tick(time.monotonic() - started, timeout_s)
                        continue
                    msg = parse_ws_json(raw)
                    if msg is None:
                        continue
                    if msg.get("type") == "status":
                        status = {**status, **msg}
                        if shape.run_ended(msg):
                            seen_now = await _not_running(svc, stream_id, ask_id, status, until, target)
                            seen_now["waited_s"] = round(time.monotonic() - started, 1)
                            return seen_now
                        continue
                    if msg.get("type") != "beat":
                        continue
                    cursor_ms = int(msg.get("t_ms", 0))
                    mine = next((a for a in msg.get("asks", []) if a.get("ask_id") == ask_id), None)
                    if mine is None:
                        continue
                    current, unclear = shape.normalise(kind, mine.get("state"), mine.get("answer"))
                    seen = {
                        "value": current,
                        "no_clear_reading": unclear,
                        "confidence": round(float(mine.get("confidence") or 0.0), 3),
                        "t_ms": cursor_ms,
                        "observed_at": shape.iso(svc.api.server_now()),
                        "state": mine.get("state"),
                    }
                    if until == "change" and base is _UNSET:
                        base = current  # no baseline given: the first reading is the starting point
                        continue
                    first_beat = not checked
                    checked = True
                    if shape.condition_met(until, current, target, base):
                        event = next((e for e in msg.get("events", []) if e.get("ask_id") == ask_id), None)
                        return await _matched(
                            svc,
                            stream_id,
                            ask_id,
                            run_id,
                            until,
                            target,
                            base,
                            seen,
                            event,
                            already=first_beat and until != "change",
                            waited=time.monotonic() - started,
                        )
        except OpenSpan03Error:
            raise
        except TimeoutError:
            raise
        except Exception as exc:  # a dropped socket: reconnect from the last beat
            problem = svc.api.ws_problem(exc)
            attempts += 1
            if (
                problem.code in ("auth.required", "auth.forbidden", "resource.not_found")
                or attempts > RECONNECTS
            ):
                raise problem from None
            await asyncio.sleep(min(0.5 * attempts, 2.0))
            if time.monotonic() >= deadline:
                return _timed_out(svc, stream_id, ask_id, status, seen, timeout_s, started)


_UNSET: Any = object()


def _fits(kind: str, until: str) -> bool:
    if until == "change":
        return True
    if until in ("yes", "no"):
        return kind == "yes_no"
    if until.startswith("count_"):
        return kind == "count"
    return kind in ("choice", "yes_no")


def _typed_baseline(kind: str, baseline: int | str) -> Any:
    """The baseline the agent saw, in the type `normalise` gives (an int for counts, None for unknown)."""
    if str(baseline) == "unknown":
        return None
    if kind == "count":
        try:
            return int(baseline)
        except (TypeError, ValueError):
            raise OpenSpan03Error(
                "`baseline` for a count question must be a whole number or 'unknown'."
            ) from None
    return str(baseline)


def _public(seen: dict[str, Any]) -> dict[str, Any]:
    return dict(seen)


def _timed_out(
    svc: Service,
    stream_id: str,
    ask_id: str,
    status: dict[str, Any],
    seen: dict[str, Any],
    timeout_s: float,
    started: float,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "result": "timed_out",
        "waited_s": round(time.monotonic() - started, 1),
        "stream_id": stream_id,
        "ask_id": ask_id,
        "stream_at_start": shape.stream_block(status),
    }
    if seen:
        out["last_state"] = _public(seen)
        out["summary"] = (
            f"Timed out after {timeout_s:g} s; the condition never held. Last reading: {seen.get('value')!r}."
        )
    else:
        out["last_state"] = None
        out["summary"] = (
            f"Timed out after {timeout_s:g} s with no reading of this question at all "
            f"(stream state: {status.get('state')}, {status.get('reason_code') or 'no reason'})."
        )
    return out


async def _not_running(
    svc: Service, stream_id: str, ask_id: str, status: dict[str, Any], until: str, target: Any
) -> dict[str, Any]:
    """The run is not active (never started, stopped, failed): nothing can change, say so."""
    answers = await svc.get_answers(stream_id, ask_id)
    entry = answers["answers"][0] if answers["answers"] else None
    last = {k: entry.get(k) for k in ("value", "no_clear_reading", "confidence", "age_s")} if entry else None
    return {
        "result": "run_not_active",
        "stream_id": stream_id,
        "ask_id": ask_id,
        "stream": shape.stream_block(status),
        "last_state": last,
        "summary": f"The stream is {status.get('state')} ({status.get('reason_code') or 'no reason given'}): no new "
        "readings will come. Use `start_watching` first.",
    }


async def _matched(
    svc: Service,
    stream_id: str,
    ask_id: str,
    run_id: str,
    until: str,
    target: Any,
    baseline: Any,
    seen: dict[str, Any],
    event: dict[str, Any] | None,
    *,
    already: bool,
    waited: float,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "result": "already_true" if already else ("changed" if until == "change" else "matched"),
        "waited_s": round(waited, 1),
        "stream_id": stream_id,
        "ask_id": ask_id,
        "run_id": run_id,
        "condition": {"until": until, "value": target},
        "value": seen.get("value"),
        "previous_value": (None if baseline is _UNSET else baseline) if until == "change" else None,
        "confidence": seen.get("confidence"),
        "no_clear_reading": seen.get("no_clear_reading"),
        "observed_at": seen.get("observed_at"),
        "t_ms": seen.get("t_ms"),
    }
    stored = None
    if event is not None and not already:
        for delay in (0.0, 0.8):  # the event row is written a moment after the beat
            await asyncio.sleep(delay)
            page = await svc.api.get(
                "/events", stream_id=stream_id, ask_id=ask_id, kind="state_change", limit=3
            )
            stored = next((e for e in page.get("items", []) if e.get("id") == event.get("id")), None)
            if stored:
                break
    pending = bool(event is not None and event.get("pending"))
    confirmed = event.get("confirmed") if event is not None else None
    if stored:
        out["event"] = shape.event_entry(stored)
        if stored.get("confirmed") is not None:
            confirmed = stored.get("confirmed")
        out["frame"] = (
            {"frame_id": stored.get("frame_id"), "how": "get_frame(frame_id=...)"}
            if stored.get("frame_id")
            else None
        )
    elif event is not None:
        out["event"] = {
            "event_id": event.get("id"),
            "kind": event.get("kind"),
            "to": event.get("to"),
            "t_ms": event.get("t_ms"),
        }
    out["pending"] = pending  # shown at once; the deep model is still checking it
    out["confirmed"] = confirmed  # true / false once checked (false: taken back), else null
    if event is not None:
        out["event"]["pending"] = pending
    if pending:
        out["note"] = (
            "This change is not confirmed yet: the deep model is still checking it and may take it back. "
            "Treat it as provisional; to act on it, wait a few seconds and check `recent_events` for this "
            "event_id (`confirmed`: true keeps it, false means it was rolled back)."
        )
    if not out.get("frame"):
        out["frame"] = {
            "stream_id": stream_id,
            "t_ms": seen.get("t_ms"),
            "how": "get_frame(stream_id=..., t_ms=...)",
        }
    return out
