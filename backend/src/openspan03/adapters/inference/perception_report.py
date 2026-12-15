"""What the perception service's `/health` says about itself, bounded for the System page.

The answer comes from another machine and is treated as untrusted input: every field is
checked for its type, every string is cut and stripped of control characters, every list has a
size cap, and a field that is missing or of the wrong type is left out (an older or newer
service must never break the status). File-system paths and addresses a service puts in its
words are replaced (`<path>`, `<address>`), and a model is shown by its name and revision,
never by a directory. Reading `/health` loads nothing: the service answers it from its own
counters (`docs/perception.md`).
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any, Final, Literal

from openspan03.domain.model_names import safe_model_name

ModelRole = Literal["heatmaps", "boxes", "masks"]
ModelState = Literal["loaded", "not_loaded", "loading", "failed", "unknown"]

MAX_MODELS: Final = 8
MAX_PROBLEMS: Final = 8
MAX_CAPABILITIES: Final = 16
MAX_PROBLEM_CHARS: Final = 200
MAX_DEVICE_CHARS: Final = 80
MAX_REVISION_CHARS: Final = 64
MAX_NAME_CHARS: Final = 120
MAX_ID_CHARS: Final = 32

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]+")
_URL = re.compile(r"\b[A-Za-z][A-Za-z0-9+.-]*://[^\s'\",;)]+")
_IPV4 = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b")
# `/models/x`, `~/x`, `./x`, `../x`, `C:\x`: a path in a sentence. `google/owlv2` (no leading
# slash) is a model id and stays.
_PATH = re.compile(r"(?<![\w/.~-])(?:[A-Za-z]:[\\/]|~[\\/]|\.{1,2}[\\/]|[\\/])[^\s'\",;:)]+")
_ID = re.compile(r"[a-z][a-z0-9_.-]{0,31}")
_REVISION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
Status = Literal["ready", "idle-unloaded", "loading", "failed"]
_STATUS_WORDS: Final[dict[str, Status]] = {
    "ready": "ready",
    "idle-unloaded": "idle-unloaded",
    "loading": "loading",
    "failed": "failed",
}
_KNOWN_STATES: Final = {
    "ready": "loaded",
    "idle-unloaded": "not_loaded",
    "loading": "loading",
    "failed": "failed",
}


@dataclass(frozen=True, slots=True)
class PerceptionModel:
    id: str
    role: ModelRole
    name: str | None
    revision: str | None
    state: ModelState
    device: str | None = None
    dtype: str | None = None
    default: bool = False
    licence: str | None = None


@dataclass(frozen=True, slots=True)
class PerceptionReport:
    """One reading of the service's `/health`, in the shape the System page shows."""

    status: Status
    # False when the service answered with the status word only (it gives the rest to its key).
    detailed: bool = False
    version: str | None = None
    runtime: str | None = None
    idle_unload_seconds: float | None = None
    gpu_memory_mb: float | None = None
    queue: int | None = None
    models: tuple[PerceptionModel, ...] = ()
    problems: tuple[str, ...] = ()
    capabilities: tuple[str, ...] = ()
    not_installed: tuple[str, ...] = ()


def clean_text(value: object, limit: int) -> str | None:
    """A short single-line string, or None: control characters, paths and addresses removed."""
    if not isinstance(value, str):
        return None
    text = _CONTROL.sub(" ", value)
    text = _URL.sub("<address>", text)
    text = _IPV4.sub("<address>", text)
    text = _PATH.sub("<path>", text)
    text = " ".join(text.split())
    if not text:
        return None
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _name(value: object) -> str | None:
    if not isinstance(value, str) or len(value) > 400:
        return None
    name = safe_model_name(_CONTROL.sub(" ", value))
    return name[:MAX_NAME_CHARS] if name else None


def _revision(value: object) -> str | None:
    return value if isinstance(value, str) and _REVISION.fullmatch(value) else None


def _identifier(value: object) -> str | None:
    return value if isinstance(value, str) and _ID.fullmatch(value) else None


def _number(value: object, *, high: float) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    return number if math.isfinite(number) and 0 <= number <= high else None


def _state(item: Mapping[str, Any]) -> ModelState:
    loaded = item.get("loaded")
    status = item.get("status")
    if status == "failed":
        return "failed"
    if status == "loading":
        return "loading"
    if isinstance(loaded, bool):
        return "loaded" if loaded else "not_loaded"
    mapped = _KNOWN_STATES.get(status) if isinstance(status, str) else None
    return mapped if mapped is not None else "unknown"  # type: ignore[return-value]


def _model(
    item: Mapping[str, Any], *, key: str | None, role: ModelRole, default: bool
) -> PerceptionModel | None:
    ident = _identifier(item.get("id")) or _identifier(key)
    if ident is None:
        return None
    return PerceptionModel(
        id=ident,
        role=role,
        name=_name(item.get("model")),
        revision=_revision(item.get("revision")),
        state=_state(item),
        device=clean_text(item.get("device"), MAX_DEVICE_CHARS),
        dtype=clean_text(item.get("dtype"), 16),
        default=default,
        licence=clean_text(item.get("licence"), 80),
    )


def _problems(body: Mapping[str, Any], status: str) -> tuple[str, ...]:
    out: list[str] = []

    def add(text: object) -> None:
        cleaned = clean_text(text, MAX_PROBLEM_CHARS)
        if cleaned is not None and cleaned not in out and len(out) < MAX_PROBLEMS:
            out.append(cleaned)

    if status == "failed":
        add(body.get("last_error") or "The service reports that it failed")
    add(body.get("detector_problem"))
    listed = body.get("detectors_problems")
    if isinstance(listed, dict):
        for _, text in list(listed.items())[:MAX_PROBLEMS]:
            add(text)
    return tuple(out)


def _capabilities(value: object) -> tuple[tuple[str, ...], tuple[str, ...]]:
    if not isinstance(value, dict):
        return (), ()
    have: list[str] = []
    missing: list[str] = []
    for key, flag in list(value.items())[:MAX_CAPABILITIES]:
        ident = _identifier(key)
        if ident is None:
            continue
        if key == "detectors" and isinstance(flag, dict):
            for det, state in list(flag.items())[:MAX_CAPABILITIES]:
                det_id = _identifier(det)
                if det_id is None:
                    continue
                if state is True or state == "installed":
                    have.append(f"detector:{det_id}")
                elif isinstance(state, str):
                    missing.append(det_id)
        elif flag is True:
            have.append(ident)
    return tuple(have[:MAX_CAPABILITIES]), tuple(missing[:MAX_CAPABILITIES])


def parse_health(body: Mapping[str, Any]) -> PerceptionReport | None:
    """The report for a `/health` body, or None when it is not a perception answer
    (no known `status`)."""
    status = body.get("status")
    if not isinstance(status, str) or status not in _KNOWN_STATES:
        return None
    detailed = any(key in body for key in ("model", "detectors", "detector", "capabilities"))
    models: list[PerceptionModel] = []
    default_id: str | None = None
    default_item = body.get("detector")
    if isinstance(default_item, dict):
        default_id = _identifier(default_item.get("id"))
    if body.get("model") is not None:
        heatmap = _model(
            {
                "id": "tips",
                "status": status,
                "model": body.get("model"),
                "revision": body.get("revision"),
                "device": body.get("device"),
                "dtype": body.get("dtype"),
            },
            key=None,
            role="heatmaps",
            default=False,
        )
    else:
        heatmap = None
    if heatmap is not None:
        models.append(heatmap)
    detectors = body.get("detectors")
    items: list[tuple[str | None, Mapping[str, Any]]] = []
    if isinstance(detectors, dict):
        items = [(str(k), v) for k, v in list(detectors.items())[:MAX_MODELS] if isinstance(v, dict)]
    elif isinstance(default_item, dict):
        items = [(None, default_item)]
    for key, item in items:
        masks = item.get("masks") is True
        model = _model(item, key=key, role="masks" if masks else "boxes", default=False)
        if model is None:
            continue
        if default_id is None and len(items) == 1:
            default_id = model.id
        models.append(replace(model, default=model.id == default_id))
    detectors_only = sorted((m for m in models if m.role != "heatmaps"), key=lambda m: (not m.default, m.id))
    models = [m for m in models if m.role == "heatmaps"] + detectors_only
    have, missing = _capabilities(body.get("capabilities"))
    torch = clean_text(body.get("torch"), 40)
    return PerceptionReport(
        status=_STATUS_WORDS[status],
        detailed=detailed,
        version=clean_text(body.get("version") or body.get("service_version"), 40),
        runtime=f"PyTorch {torch}" if torch else None,
        idle_unload_seconds=_number(body.get("idle_unload_seconds"), high=1e9),
        gpu_memory_mb=_number(body.get("gpu_memory_allocated_mb"), high=1e9),
        queue=int(q) if (q := _number(body.get("queue"), high=1e9)) is not None else None,
        models=tuple(models[:MAX_MODELS]),
        problems=_problems(body, status),
        capabilities=have,
        not_installed=missing,
    )
