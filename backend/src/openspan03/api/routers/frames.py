"""Kept frames as JPEG: GET /api/v1/frames/{id}.jpg (event thumbnails, keyframes)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Path, Query, Request, Response

from openspan03.api.deps import AppStore, Frames, Pools, Thumbs, problem_responses
from openspan03.errors import NotFound, ValidationFailed
from openspan03.services.thumbnails import MAX_PX_LIMIT, SIZE_LADDER, shrink, step_for

MaxPx = Annotated[
    int | None,
    Query(
        ge=32,
        le=MAX_PX_LIMIT,
        description="Longest side at most this many pixels; the size is the largest of "
        + ", ".join(map(str, SIZE_LADDER))
        + " not above it (cached). Omitted: the frame as kept.",
    ),
]

router = APIRouter(prefix="/api/v1", tags=["frames"], responses=problem_responses(401, 403))

# A frame id names one picture for good (it derives from the run and the media time), so
# browsers may keep it; private because it is behind sign-in.
FRAME_CACHE = "private, max-age=31536000, immutable"

FrameId = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$", description="Frame id (32 hex digits).")]


@router.get(
    "/frames/{frame_id}.jpg",
    response_class=Response,
    responses={
        200: {"content": {"image/jpeg": {}}},
        304: {"description": "Not modified"},
        **problem_responses(404, 422),
    },
)
async def get_frame(
    frame_id: FrameId,
    *,
    request: Request,
    store: AppStore,
    frames: Frames,
    pools: Pools,
    thumbs: Thumbs,
    max_px: MaxPx = None,
) -> Response:
    """A kept frame (the frame of an event), whole or as a thumbnail (`max_px`). The file is read
    in the I/O pool, a thumbnail is made in the image pool once and cached."""
    etag = f'"{frame_id}"' if max_px is None else f'"{frame_id}-{step_for(max_px)}"'
    async with store.unit_of_work() as uow:
        record = await uow.frames.get(frame_id)
    if record is None:
        raise NotFound(f"frame {frame_id}")
    headers = {"Cache-Control": FRAME_CACHE, "ETag": etag}
    if etag in {t.strip() for t in request.headers.get("if-none-match", "").split(",")}:
        return Response(status_code=304, headers=headers)
    if max_px is not None and (data := thumbs.get(frame_id, max_px)) is not None:
        return Response(data, media_type="image/jpeg", headers=headers)
    data = await frames.get(record.path)  # NotFound when retention removed the file
    if max_px is not None:
        try:
            data = await pools.run_image(shrink, data, max_px)
        except ValueError:
            raise ValidationFailed("the stored frame cannot be decoded") from None
        thumbs.put(frame_id, max_px, data)
    return Response(data, media_type="image/jpeg", headers=headers)
