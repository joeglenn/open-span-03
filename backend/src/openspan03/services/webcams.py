"""The starter list of public webcams (demos/webcams.json).

A cam on the list is a pointer, not redistributed footage: the link to the owner's
stream or page, who the owner is, the statement that permits open viewing (quoted, with the
page it is on), when it was read, and asks compiled with the heuristic compiler. The file
is read once, off the event loop, validated, and served by api/routers/webcams.py. An
invalid file is logged and gives an empty list; it never stops the app.

An install can add its own cams: `<data dir>/webcams.d/*.json` (the same schema, but the
owner's terms are optional and the asks may be plain questions). They are merged with the
shipped list, marked `source: "local"`, never replace it, and are read again when the
files change. A bad entry is reported per entry and logged; the others still load.

Whether a feed is live today is not in the file: feeds go offline and move
(docs/webcams.md). The opt-in test tests/live/test_public_feeds.py checks each one.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Annotated, Final, Literal, NamedTuple, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from openspan03.adapters.sources.url_policy import UrlPolicy, UrlRejected
from openspan03.domain.ask_rules import analyse
from openspan03.domain.asks import AskSpec
from openspan03.services.links import path_hint

_log = logging.getLogger(__name__)

WEBCAMS_NAME: Final = "webcams.json"
LOCAL_DIR_NAME: Final = "webcams.d"
_ID: Final = r"^[a-z0-9][a-z0-9-]{1,63}$"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


TermsStatus = Literal["permits", "unclear", "restricts"]


class WebcamTerms(_Frozen):
    statement: Annotated[str, Field(min_length=20, max_length=1200)]
    url: Annotated[str, Field(pattern=r"^https://\S+$", max_length=500)]
    gist: Annotated[str, Field(max_length=500)] | None = None  # English gist of a quote in another language
    note: Annotated[str, Field(max_length=700)] | None = None  # what to know about these terms


class WebcamAsk(_Frozen):
    question: Annotated[str, Field(min_length=1, max_length=500)]
    spec: AskSpec


def _compile_questions(value: object) -> object:
    """A plain question is compiled with the heuristic compiler (a full `{question, spec}` is kept)."""
    if not isinstance(value, list):
        return value
    return [
        WebcamAsk(question=v, spec=analyse(v).spec) if isinstance(v, str) and v.strip() else v for v in value
    ]


class Webcam(_Frozen):
    id: Annotated[str, Field(pattern=_ID)]
    title: Annotated[str, Field(min_length=1, max_length=120)]
    place: Annotated[str, Field(min_length=1, max_length=120)]
    category: Annotated[str, Field(pattern=r"^[a-z]{3,20}$")]
    shows: Annotated[str, Field(min_length=1, max_length=400)]
    link: Annotated[str, Field(max_length=500)]
    link_kind: Literal["direct", "resolved"]
    source_page: Annotated[str, Field(pattern=r"^https://\S+$", max_length=500)]
    owner: Annotated[str, Field(min_length=1, max_length=160)]
    terms: WebcamTerms
    terms_status: TermsStatus  # what the terms say about this use, so the list can be filtered
    checked_on: date
    asks: Annotated[list[WebcamAsk], Field(min_length=2, max_length=4)]
    caveat: Annotated[str, Field(max_length=500)] | None = None
    timezone: Annotated[str, Field(max_length=64)] | None = None

    _questions = field_validator("asks", mode="before")(staticmethod(_compile_questions))

    @model_validator(mode="after")
    def _check_link(self) -> Self:
        if not self.link.startswith("https://"):
            raise ValueError(f"{self.id}: the link must be https")
        try:
            UrlPolicy.for_streams().check_literal(self.link)
        except UrlRejected as exc:
            raise ValueError(f"{self.id}: the link is not allowed: {exc}") from None
        return self


class LocalTerms(_Frozen):
    statement: Annotated[str, Field(min_length=1, max_length=1200)]
    url: Annotated[str, Field(pattern=r"^https?://\S+$", max_length=500)] | None = None
    gist: Annotated[str, Field(max_length=500)] | None = None
    note: Annotated[str, Field(max_length=700)] | None = None


class LocalWebcam(_Frozen):
    """An entry of an install's own list: the shipped schema, with what is optional there
    optional here (owner, terms, the page, the date) and asks that may be plain questions."""

    id: Annotated[str, Field(pattern=_ID)]
    title: Annotated[str, Field(min_length=1, max_length=120)]
    place: Annotated[str, Field(min_length=1, max_length=120)]
    category: Annotated[str, Field(pattern=r"^[a-z]{3,20}$")]
    link: Annotated[str, Field(max_length=500)]
    asks: Annotated[list[WebcamAsk], Field(min_length=1, max_length=4)]
    shows: Annotated[str, Field(max_length=400)] = ""
    link_kind: Literal["direct", "resolved"] | None = None
    source_page: Annotated[str, Field(pattern=r"^https?://\S+$", max_length=500)] | None = None
    owner: Annotated[str, Field(max_length=160)] | None = None
    terms: LocalTerms | None = None
    terms_status: TermsStatus = "unclear"
    checked_on: date | None = None
    caveat: Annotated[str, Field(max_length=500)] | None = None
    timezone: Annotated[str, Field(max_length=64)] | None = None

    _questions = field_validator("asks", mode="before")(staticmethod(_compile_questions))

    @model_validator(mode="after")
    def _check_link(self) -> Self:
        try:
            UrlPolicy.for_streams().check_literal(self.link)
        except UrlRejected as exc:
            raise ValueError(f"the link is not allowed: {exc}") from None
        if self.link_kind is None:
            object.__setattr__(self, "link_kind", "direct" if path_hint(self.link) else "resolved")
        return self


class Listed(NamedTuple):
    """A cam as served: where it came from, and a note when it replaced another entry."""

    cam: Webcam | LocalWebcam
    source: Literal["shipped", "local"]
    note: str | None = None


@dataclass(frozen=True)
class LocalProblem:
    """What is wrong with one local file (`entry` None) or one entry of it."""

    file: str
    entry: int | None
    id: str | None
    error: str


class WebcamManifest(_Frozen):
    version: Literal[1]
    checked_on: date
    cams: Annotated[list[Webcam], Field(min_length=1)]

    @model_validator(mode="after")
    def _unique(self) -> Self:
        ids = [c.id for c in self.cams]
        if len(set(ids)) != len(ids):
            raise ValueError("webcam ids must be unique")
        return self


def load_webcams(path: Path) -> WebcamManifest:
    """Read and validate the list (blocking: call it in a worker thread). ValueError with
    pydantic's message when anything in it is invalid."""
    try:
        return WebcamManifest.model_validate_json(path.read_bytes())
    except ValidationError as exc:
        raise ValueError(f"{path}: {exc}") from None


def find_webcams(configured: Path | None = None) -> Path | None:
    """The configured list, else `demos/webcams.json` in the source tree or next to the
    installed package (production image: /app/demos/webcams.json)."""
    if configured is not None:
        return configured if configured.is_file() else None
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "demos" / WEBCAMS_NAME
        if candidate.is_file():
            return candidate
    return None


def local_signature(directory: Path) -> tuple[tuple[str, int, int], ...]:
    """Name, mtime and size of each `*.json` of the directory: changes when a list does."""
    try:
        files = sorted(p for p in directory.glob("*.json") if p.is_file())
        return tuple((p.name, p.stat().st_mtime_ns, p.stat().st_size) for p in files)
    except OSError:
        return ()


def _why(exc: ValidationError) -> str:
    return "; ".join(f"{'.'.join(str(x) for x in e['loc']) or 'entry'}: {e['msg']}" for e in exc.errors())[
        :600
    ]


def _local_file(path: Path) -> tuple[list[tuple[int, LocalWebcam]], list[LocalProblem]]:
    name = path.name
    try:
        data = json.loads(path.read_bytes())
    except (OSError, ValueError) as exc:
        return [], [LocalProblem(name, None, None, f"cannot read the file: {exc}"[:300])]
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("cams"), list):
        return [], [LocalProblem(name, None, None, 'expected {"version": 1, "cams": [...]}')]
    cams: list[tuple[int, LocalWebcam]] = []
    problems: list[LocalProblem] = []
    for index, entry in enumerate(data["cams"]):
        cam_id = entry.get("id") if isinstance(entry, dict) and isinstance(entry.get("id"), str) else None
        try:
            cams.append((index, LocalWebcam.model_validate(entry)))
        except ValidationError as exc:
            problems.append(LocalProblem(name, index, cam_id, _why(exc)))
    return cams, problems


def load_local_webcams(directory: Path) -> tuple[list[Listed], list[LocalProblem]]:
    """Every valid entry of `<directory>/*.json` (blocking: call it in a worker thread) and
    one problem per bad entry or file. Files are read in name order; an id that appears twice
    is won by the later one, with a note."""
    found: dict[str, Listed] = {}
    origin: dict[str, str] = {}
    problems: list[LocalProblem] = []
    files = sorted(directory.glob("*.json")) if directory.is_dir() else []
    for path in files:
        cams, bad = _local_file(path)
        problems += bad
        for _, cam in cams:
            earlier = origin.get(cam.id)
            note = f"replaces the entry of the same id in {earlier}" if earlier else None
            found.pop(cam.id, None)
            origin[cam.id] = path.name
            found[cam.id] = Listed(cam, "local", note)
    for p in problems:
        where = p.file if p.entry is None else f"{p.file} entry {p.entry}"
        _log.warning("webcams: %s%s: %s", where, f" ({p.id})" if p.id else "", p.error)
    return list(found.values()), problems


def merge_webcams(shipped: list[Webcam], local: list[Listed]) -> list[Listed]:
    """Shipped cams first, then the local ones. A local id that is also shipped replaces the
    shipped entry (the local one wins) and says so."""
    local_ids = {item.cam.id for item in local}
    merged = [Listed(c, "shipped") for c in shipped if c.id not in local_ids]
    shipped_ids = {c.id for c in shipped}
    for item in local:
        if item.cam.id not in shipped_ids:
            merged.append(item)
            continue
        note = "replaces the shipped entry of the same id"
        if item.note:
            note = f"{item.note}; and the shipped entry"
        merged.append(Listed(item.cam, "local", note))
    return merged
