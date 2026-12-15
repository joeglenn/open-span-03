"""RFC 9457 problem details for every error the API returns."""

from __future__ import annotations

import logging
import math
from typing import TYPE_CHECKING, Any

from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.exc import DataError, DBAPIError
from starlette.exceptions import HTTPException as StarletteHTTPException

from openspan03.adapters.persistence.failures import database_failure
from openspan03.errors import (
    AuthRequired,
    Conflict,
    DatabaseUnavailable,
    NotFound,
    OpenSpan03Error,
    PermissionDenied,
    RateLimited,
    UploadTooLarge,
    ValidationFailed,
)

if TYPE_CHECKING:
    from fastapi import FastAPI, Request

PROBLEM_MEDIA_TYPE = "application/problem+json"
TYPE_PREFIX = "urn:openspan03:problem:"

_log = logging.getLogger(__name__)

# Framework HTTP errors (unknown route, wrong method, ...) mapped onto our classes.
_HTTP_STATUS_ERRORS: dict[int, type[OpenSpan03Error]] = {
    401: AuthRequired,
    403: PermissionDenied,
    404: NotFound,
    409: Conflict,
    413: UploadTooLarge,
    422: ValidationFailed,
    429: RateLimited,
}


class Problem(BaseModel):
    type: str
    title: str
    status: int
    code: str
    detail: str | None = None
    instance: str | None = None
    errors: list[dict[str, Any]] | None = None


def problem_for(
    error: OpenSpan03Error, instance: str | None = None, errors: list[dict[str, Any]] | None = None
) -> Problem:
    cls = type(error)
    detail = (str(error) or None) if cls.expose else None
    return Problem(
        type=f"{TYPE_PREFIX}{cls.code}",
        title=cls.title,
        status=cls.status,
        code=cls.code,
        detail=detail,
        instance=instance,
        errors=errors,
    )


def problem_response(problem: Problem, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse(
        problem.model_dump(exclude_none=True),
        status_code=problem.status,
        media_type=PROBLEM_MEDIA_TYPE,
        headers=headers,
    )


def error_headers(error: OpenSpan03Error) -> dict[str, str] | None:
    """Headers that belong to an error: Retry-After for RateLimited and DatabaseUnavailable."""
    if isinstance(error, RateLimited | DatabaseUnavailable) and error.retry_after_s:
        return {"Retry-After": str(max(1, math.ceil(error.retry_after_s)))}
    return None


async def _openspan03_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, OpenSpan03Error)  # noqa: S101  # registered for OpenSpan03Error only
    if exc.status >= 500:
        _log.warning("request failed: %s", exc.code, exc_info=exc)
    return problem_response(problem_for(exc, instance=request.url.path), headers=error_headers(exc))


async def _validation_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)  # noqa: S101  # registered for this exception type only
    details = [
        {"loc": list(e.get("loc", ())), "msg": str(e.get("msg", "")), "type": str(e.get("type", ""))}
        for e in exc.errors()
    ]
    problem = problem_for(ValidationFailed("request validation failed"), request.url.path, details)
    return problem_response(problem)


async def _http_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)  # noqa: S101  # registered for this exception type only
    cls = _HTTP_STATUS_ERRORS.get(exc.status_code)
    if cls is None:
        problem = Problem(
            type="about:blank",
            title=str(exc.detail),
            status=exc.status_code,
            code=f"http.{exc.status_code}",
            instance=request.url.path,
        )
    else:
        problem = problem_for(cls(str(exc.detail)), instance=request.url.path)
    return problem_response(problem, headers=dict(exc.headers or {}))


async def _data_error(request: Request, exc: Exception) -> JSONResponse:
    """PostgreSQL refused a value of the request (a NUL character in a text, a number out of
    range): that is the caller's input, a 422, not a server error."""
    _log.info("request %s: a value cannot be stored (%s)", request.url.path, type(exc).__name__)
    problem = problem_for(ValidationFailed("a value in the request cannot be stored"), request.url.path)
    return problem_response(problem)


def as_database_unavailable(exc: BaseException) -> DatabaseUnavailable | None:
    """The coded error for a SQLAlchemy driver error that no repository translated (a
    connection that died outside a store with limits); None for a bug. Only SQLAlchemy's
    own wrapper counts: a bare OSError of a route is not a database problem."""
    if isinstance(exc, DBAPIError) and database_failure(exc):
        return DatabaseUnavailable(f"database failure: {type(exc).__name__}")
    return None


async def _database_error(request: Request, exc: Exception) -> JSONResponse:
    unavailable = as_database_unavailable(exc)
    if unavailable is None:
        return await _unhandled(request, exc)
    unavailable.__cause__ = exc
    return await _openspan03_error(request, unavailable)


async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
    _log.error("unhandled error", exc_info=exc)
    return problem_response(problem_for(OpenSpan03Error(), instance=request.url.path))


def install_problem_handlers(app: FastAPI) -> None:
    app.add_exception_handler(OpenSpan03Error, _openspan03_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(StarletteHTTPException, _http_error)
    app.add_exception_handler(DBAPIError, _database_error)
    app.add_exception_handler(DataError, _data_error)
    app.add_exception_handler(Exception, _unhandled)
