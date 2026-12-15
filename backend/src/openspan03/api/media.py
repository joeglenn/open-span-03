"""Serving uploaded videos: a FileResponse whose Range errors are problem+json.

Starlette answers a malformed or unsatisfiable Range header with a text/plain 400 or
416. Every other error of the API is application/problem+json (RFC 9457), so the Range
header is checked here first, with Starlette's own parser, and its errors become
problems. A Range that If-Range switches off is not checked (the whole file is sent).
"""

from __future__ import annotations

from starlette.datastructures import Headers
from starlette.responses import FileResponse, MalformedRangeHeader, RangeNotSatisfiable
from starlette.types import Receive, Scope, Send

from openspan03.api.problem import problem_for, problem_response
from openspan03.errors import OpenSpan03Error


class MalformedRange(OpenSpan03Error):
    status = 400
    code = "media.malformed_range"
    title = "Malformed Range header"
    expose = True


class RangeUnsatisfiable(OpenSpan03Error):
    status = 416
    code = "media.range_not_satisfiable"
    title = "Range not satisfiable"
    expose = True


class MediaFileResponse(FileResponse):
    """FileResponse with problem+json Range errors. Pass `stat_result` (the route stats
    the file in a worker thread) so the size is known before the body is sent."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        error = self._range_error(scope)
        if error is not None:
            headers = None
            if isinstance(error, RangeUnsatisfiable) and self.stat_result is not None:
                headers = {"Content-Range": f"bytes */{self.stat_result.st_size}"}
            await problem_response(problem_for(error, instance=scope["path"]), headers=headers)(
                scope, receive, send
            )
            return
        await super().__call__(scope, receive, send)

    def _range_error(self, scope: Scope) -> OpenSpan03Error | None:
        headers = Headers(scope=scope)
        http_range, if_range = headers.get("range"), headers.get("if-range")
        if (
            scope["type"] != "http"
            or scope["method"].upper() not in ("GET", "HEAD")
            or self.stat_result is None
            or self.status_code != 200
            or http_range is None
            or (if_range is not None and not self._should_use_range(if_range))
        ):
            return None
        try:
            self._parse_range_header(http_range, self.stat_result.st_size)
        except MalformedRangeHeader as exc:
            return MalformedRange(exc.content or "the Range header is malformed")
        except RangeNotSatisfiable:
            return RangeUnsatisfiable(f"the file has {self.stat_result.st_size} bytes")
        return None
