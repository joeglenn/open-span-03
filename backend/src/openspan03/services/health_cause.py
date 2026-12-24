"""Why a stream or monitor is not simply running, as data instead of one mixed string.

A `Cause` has four parts, all free of credentials:

- `code`: a short stable code for the main cause (`auth_failed`, `unreachable`, `stalled`,
  `bad_stream`, `ended`, `blocked`, `ffmpeg_missing` from a camera; `resolver_missing`,
  `feed_ended`, `feed_scheduled`, `feed_private`, ... from a pasted link; `fast_endpoint_down`,
  `database_down`, `stage_restarting`, `reduced`, `failed`, `stopped`, ... from the engine;
  `high_detail_unavailable` and `high_detail_not_configured` for a stream set to High detail
  whose server is not answering or not set up; `disk_full` when frames cannot be written (the
  cause when nothing worse is wrong, else a note); `deep_endpoint_slow` when deep confirmations
  missed their deadline (the cause when nothing worse is wrong, else a note);
  `fast_endpoint_slow` when the fast model missed its deadline on a few beats in a row;
  `fast_endpoint_refused` when its server answered a few beats in a row with an HTTP 4xx,
  `raw` holding the server's cleaned message);
- `detail`: one short sentence for people, never a dump of ffmpeg's output;
- `raw`: the trimmed, scrubbed text of the underlying error, at most `RAW_MAX` characters,
  for a "Details" disclosure;
- `notes`: things that are true but are not the cause, such as a model endpoint that is not
  configured. Each has its own code.

The legacy one-line `reason` of the stream status is unchanged and still built by the
runtime; this module only adds the structure beside it.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from openspan03.logging import redact
from openspan03.ports.links import LINK_DETAILS

RAW_MAX = 500

_CAMERA_DETAILS = {
    "connecting": "Connecting to the camera.",
    "auth_failed": "The camera refused the user name or password.",
    "unreachable": "The camera cannot be reached.",
    "dns_timeout": "Looking up the camera's name took too long; trying again.",
    "stalled": "The camera stopped sending frames.",
    "bad_stream": "The camera sends video that cannot be decoded.",
    "ended": "The stream ended.",
    "blocked": "This address is not allowed by the camera URL policy.",
    "ffmpeg_missing": "ffmpeg is not available on the server.",
}
# Links (pages, offline feeds; ports/links.py): the camera sentences above win where a code
# is shared (`unreachable`, `blocked`).
SOURCE_DETAILS = {
    **LINK_DETAILS,
    "link_expired": "The video address expired or was refused; the page is being looked up again.",
    **_CAMERA_DETAILS,
}


@dataclass(frozen=True, slots=True)
class HealthNote:
    """Something worth knowing that is not the cause (a model endpoint that is missing)."""

    code: str
    text: str
    raw: str | None = None  # the scrubbed technical detail, for a "Details" disclosure


@dataclass(frozen=True, slots=True)
class Cause:
    code: str | None = None
    detail: str | None = None
    raw: str | None = None
    notes: tuple[HealthNote, ...] = ()


NO_CAUSE = Cause()


_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def trim_raw(text: str | None) -> str | None:
    """Scrubbed text of an underlying error (a server's own message may hold anything), control
    characters and whitespace collapsed, cut to RAW_MAX characters."""
    if not text:
        return None
    clean = " ".join(_CONTROL.sub(" ", redact(text)).split())
    if not clean:
        return None
    return clean if len(clean) <= RAW_MAX else clean[: RAW_MAX - 1].rstrip() + "…"


def source_detail(reason: str | None) -> str:
    return SOURCE_DETAILS.get(reason or "", "The video source has a problem.")


_ENDPOINT = re.compile(r"^(deep|perception|fast|embed) endpoint (not configured|down)\b(?P<rest>.*)$")
# One sentence for the slow deep model, as the cause (when it is the only trouble) and as a note.
DEEP_SLOW_DETAIL = (
    "The deep model answered too slowly, so some changes stand unconfirmed; "
    "answers from the fast model continue."
)
_NOTE_TEXT = {
    "deep_not_configured": "The deep model is not configured: state changes are not confirmed.",
    "deep_down": "The deep model is down: state changes are not confirmed.",
    "deep_endpoint_slow": DEEP_SLOW_DETAIL,
    "perception_not_configured": "The perception service is not configured: no heatmaps or boxes.",
    "perception_down": "The perception service is down: no heatmaps or boxes.",
    "perception_unavailable": "The perception service did not answer: boxes are paused for now.",
    "heatmaps_unavailable": "The heatmap model did not answer: boxes go on without heatmaps for now.",
    "perception_no_detector": "The perception service has no detector: heatmaps only, no boxes.",
    "high_detail_not_configured": "High detail is not set up on this install; the standard model is used.",
    "high_detail_unavailable": (
        "The high-detail server is not answering; the standard model is used meanwhile."
    ),
}


def note_for_problem(problem: str) -> HealthNote:
    """The note for one optional-endpoint problem line (EndpointView.problems, the
    localizer's `problem`)."""
    match = _ENDPOINT.match(problem)
    if match:
        code = f"{match.group(1)}_{match.group(2).replace(' ', '_')}"
    elif problem.startswith("perception unavailable"):
        code = "perception_unavailable"
    elif problem.startswith("heatmaps unavailable"):
        code = "heatmaps_unavailable"
    elif problem.startswith("perception has no detector"):
        code = "perception_no_detector"
    elif problem.startswith("high detail not configured"):
        code = "high_detail_not_configured"
    elif problem.startswith("high detail unavailable"):
        code = "high_detail_unavailable"
    else:
        code = "endpoint_note"
    return HealthNote(code, _NOTE_TEXT.get(code, problem))


def notes_for(problems: Sequence[str]) -> tuple[HealthNote, ...]:
    seen: dict[str, HealthNote] = {}
    for problem in problems:
        note = note_for_problem(problem)
        seen.setdefault(note.code, note)
    return tuple(seen.values())


# The stop reason of a run that resumes at once with a changed ask list (stream_runtime.ASKS_CHANGED;
# a test keeps the two equal: this module may not import the runtime).
ASKS_CHANGED_REASON = "restarting with the changed asks"

# What is not a fault when a stream is `degraded`: the cause `reduced` (an optional part is not
# set up or is down) or a stream set to High detail on an install without that server, and notes
# that only say an optional service was never set up. A service that is set up and not answering
# (`deep_down`, `perception_down`, `perception_unavailable`, `heatmaps_unavailable`, `deep_endpoint_slow`,
# `high_detail_unavailable`), the database,
# the disk and any source or stage trouble are faults.
NOT_FAULT_CAUSES = frozenset({"reduced", "high_detail_not_configured"})
NOT_FAULT_NOTES = frozenset(
    {
        "deep_not_configured",
        "perception_not_configured",
        "perception_no_detector",
        "high_detail_not_configured",
    }
)


def is_healthy(state: str, cause: Cause) -> bool:
    """The stream's `healthy` flag: it is `running`, or `degraded` only because an optional
    service is not set up. The state machine itself is unchanged."""
    if state == "running":
        return True
    if state != "degraded":
        return False
    return (cause.code in NOT_FAULT_CAUSES) and all(n.code in NOT_FAULT_NOTES for n in cause.notes)


def terminal_cause(failed: bool, reason: str | None) -> Cause:
    """The cause of a stopped or failed run, from the reason the runtime recorded."""
    if not failed and reason == ASKS_CHANGED_REASON:
        return Cause("asks_changed", "Restarting with the changed asks.")
    if failed:
        match = re.match(r"^(\w+) failed after", reason or "")
        stage = f" ({match.group(1)} stage)" if match else ""
        detail = f"The run failed{stage}: a part of the engine kept crashing."
        return Cause("failed", detail, trim_raw(reason))
    if reason == "end of media":
        return Cause("ended", "The video ended.")
    return Cause("stopped", f"Stopped: {reason}." if reason else "Stopped.")
