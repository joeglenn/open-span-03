"""Starter list of public webcams: GET /webcams, GET /webcams/{id} (docs/webcams.md).

Read-only pointers to feeds their owners publish for open viewing (and this install's own
list, `<data dir>/webcams.d/*.json`): link, owner, the quoted terms, the date they were
read, and suggested asks. To watch one, the app creates an `http` stream with the cam's
`link` (POST /streams); nothing here fetches video.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from openspan03.api.deps import Pools, problem_responses
from openspan03.api.schemas import WebcamAskOut, WebcamOut, WebcamProblemOut, WebcamTermsOut
from openspan03.config import Settings
from openspan03.errors import NotFound
from openspan03.services.webcams import (
    LOCAL_DIR_NAME,
    Listed,
    LocalProblem,
    Webcam,
    find_webcams,
    load_local_webcams,
    load_webcams,
    local_signature,
    merge_webcams,
)

_log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["webcams"], responses=problem_responses(401, 403))


class WebcamNotFound(NotFound):
    code = "webcam.not_found"
    title = "No such webcam"


@dataclass
class _Loaded:
    """What the route serves, with the state of the local files it was made from."""

    shipped: list[Webcam]
    signature: tuple[tuple[str, int, int], ...]
    listed: list[Listed]
    problems: list[LocalProblem]


def _read(settings: Settings, previous: _Loaded | None) -> _Loaded:
    """Blocking: the shipped list (once) and the local lists (again when a file changed)."""
    directory = settings.webcams_dir or settings.data_dir / LOCAL_DIR_NAME
    signature = local_signature(directory)
    if previous is not None and previous.signature == signature:
        return previous
    shipped = previous.shipped if previous is not None else _read_shipped(settings)
    local, problems = load_local_webcams(directory)
    return _Loaded(shipped, signature, merge_webcams(shipped, local), problems)


def _read_shipped(settings: Settings) -> list[Webcam]:
    path = find_webcams(settings.webcams_file)
    if path is None:
        _log.warning("webcams: no demos/webcams.json found; the shipped list is empty")
        return []
    try:
        return load_webcams(path).cams
    except ValueError as exc:
        _log.error("webcams: invalid shipped list, it is empty: %s", exc)
        return []


async def get_loaded(request: Request, pools: Pools) -> _Loaded:
    """The merged list, read off the event loop on first use and whenever a local file changed
    (a missing or invalid shipped list is empty; it never stops the app)."""
    state = request.app.state
    loaded: _Loaded = await pools.run_io(_read, state.settings, getattr(state, "webcams_loaded", None))
    state.webcams_loaded = loaded
    return loaded


Loaded = Annotated[_Loaded, Depends(get_loaded)]


def webcam_out(item: Listed) -> WebcamOut:
    cam = item.cam
    terms = (
        None
        if cam.terms is None
        else WebcamTermsOut(
            statement=cam.terms.statement, url=cam.terms.url, gist=cam.terms.gist, note=cam.terms.note
        )
    )
    return WebcamOut(
        id=cam.id,
        title=cam.title,
        place=cam.place,
        category=cam.category,
        shows=cam.shows,
        link=cam.link,
        link_kind=cam.link_kind or "resolved",
        source_page=cam.source_page,
        owner=cam.owner,
        terms=terms,
        terms_status=cam.terms_status,
        checked_on=cam.checked_on,
        asks=[WebcamAskOut(question=a.question, spec=a.spec) for a in cam.asks],
        caveat=cam.caveat,
        timezone=cam.timezone,
        source=item.source,
        note=item.note,
    )


@router.get("/webcams", response_model=list[WebcamOut])
async def list_webcams(loaded: Loaded) -> list[WebcamOut]:
    """The shipped list (checked public cams, owner and quoted terms) and this install's own
    (`source: "local"`, from `<data dir>/webcams.d/*.json`). `link` goes into POST /streams
    (kind `http`); `link_kind` says whether the resolver is needed (`resolved`) or the link
    is a stream already (`direct`)."""
    return [webcam_out(i) for i in loaded.listed]


@router.get("/webcams/problems", response_model=list[WebcamProblemOut])
async def list_webcam_problems(loaded: Loaded) -> list[WebcamProblemOut]:
    """What is wrong in the install's own lists: one item per bad file or entry. The good
    entries are listed anyway."""
    return [WebcamProblemOut(file=p.file, entry=p.entry, id=p.id, error=p.error) for p in loaded.problems]


@router.get("/webcams/{webcam_id}", response_model=WebcamOut, responses=problem_responses(404))
async def get_webcam(webcam_id: str, loaded: Loaded) -> WebcamOut:
    for item in loaded.listed:
        if item.cam.id == webcam_id:
            return webcam_out(item)
    raise WebcamNotFound(f"webcam {webcam_id}")
