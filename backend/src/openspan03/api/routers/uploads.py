"""Uploads: POST /api/v1/uploads streams a video to disk and creates a `file` stream."""

from __future__ import annotations

from fastapi import APIRouter, Request, status

from openspan03.api.deps import Uploads, problem_responses
from openspan03.api.routers.streams import upload_out
from openspan03.api.schemas import UploadOut

UPLOAD_PATH = "/api/v1/uploads"

router = APIRouter(prefix="/api/v1", tags=["uploads"], responses=problem_responses(401, 403))

_REQUEST_BODY = {
    "required": True,
    "content": {
        "multipart/form-data": {
            "schema": {
                "type": "object",
                "required": ["file"],
                "properties": {
                    "file": {"type": "string", "format": "binary", "description": "The video file."},
                },
            }
        }
    },
}


@router.post(
    "/uploads",
    status_code=status.HTTP_201_CREATED,
    response_model=UploadOut,
    responses=problem_responses(413, 415, 422, 507),
    openapi_extra={"requestBody": _REQUEST_BODY},
)
async def upload_video(request: Request, uploads: Uploads) -> UploadOut:
    """Upload a video (multipart/form-data, one part named `file`). Then create the
    stream with POST /streams `{"kind": "file", "name": ..., "upload_id": ...}`.

    The body streams to disk as it arrives, outside any web root, under a random name.
    The size cap (OPENSPAN03_MAX_UPLOAD_BYTES, default 2 GiB) is checked while it streams
    (`upload.too_large`); the type is checked by probing the content with ffprobe, not
    by the file name (`upload.unsupported_type`); a full disk gives `upload.no_space`.
    """
    raw_length = request.headers.get("content-length")
    length = int(raw_length) if raw_length is not None and raw_length.isdigit() else None
    upload = await uploads.receive(
        request.stream(), content_type=request.headers.get("content-type"), content_length=length
    )
    return upload_out(upload)


@router.delete(
    "/uploads/{upload_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problem_responses(404, 409),
)
async def discard_upload(upload_id: str, uploads: Uploads) -> None:
    """Delete an uploaded video that no stream uses (the form's "discard" after a
    failed create). One that belongs to a stream answers 409 `upload.attached`:
    delete the stream instead. Unattached uploads older than
    OPENSPAN03_UNATTACHED_UPLOAD_HOURS are deleted on their own."""
    await uploads.discard(upload_id)
