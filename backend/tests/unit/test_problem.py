import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from openspan03 import errors
from openspan03.api.problem import PROBLEM_MEDIA_TYPE, install_problem_handlers, problem_for
from openspan03.errors import OpenSpan03Error


def all_error_classes() -> list[type[OpenSpan03Error]]:
    found: list[type[OpenSpan03Error]] = []
    stack: list[type[OpenSpan03Error]] = [OpenSpan03Error]
    while stack:
        cls = stack.pop()
        found.append(cls)
        stack.extend(cls.__subclasses__())
    return found


EXPECTED = {
    "OpenSpan03Error": (500, "internal"),
    "ConfigError": (500, "config.invalid"),
    "DatabaseUnavailable": (503, "database.unavailable"),
    "SourceError": (502, "stream.source_unreachable"),
    "InferenceUnavailable": (503, "inference.unavailable"),
    "InferenceTimeout": (504, "inference.timeout"),
    "InferenceProtocolError": (502, "inference.protocol_error"),
    "AuthRequired": (401, "auth.required"),
    "InvalidCredentials": (401, "auth.invalid_credentials"),
    "PermissionDenied": (403, "auth.forbidden"),
    "RateLimited": (429, "auth.rate_limited"),
    "ValidationFailed": (422, "request.invalid"),
    "NotFound": (404, "resource.not_found"),
    "Conflict": (409, "resource.conflict"),
    "AskCompileFailed": (422, "ask.compile_failed"),
    "UploadTooLarge": (413, "upload.too_large"),
    "NoEvidence": (404, "memory.no_evidence"),
}


def test_every_expected_class_exists_and_derives_from_root() -> None:
    names = {cls.__name__ for cls in all_error_classes()}
    assert set(EXPECTED) <= names
    for name in EXPECTED:
        assert issubclass(getattr(errors, name), OpenSpan03Error)


def test_inference_errors_share_a_base() -> None:
    for cls in (errors.InferenceUnavailable, errors.InferenceTimeout, errors.InferenceProtocolError):
        assert issubclass(cls, errors.InferenceError)


@pytest.mark.parametrize("cls", all_error_classes(), ids=lambda c: c.__name__)
def test_each_class_maps_to_one_status_and_code(cls: type[OpenSpan03Error]) -> None:
    err = errors.ConfigError("OPENSPAN03_X", "bad") if cls is errors.ConfigError else cls("boom")
    problem = problem_for(err)
    assert (problem.status, problem.code) == (cls.status, cls.code)
    if cls.__name__ in EXPECTED:
        assert (problem.status, problem.code) == EXPECTED[cls.__name__]
    assert problem.type == f"urn:openspan03:problem:{cls.code}"


def test_codes_are_unique_per_class() -> None:
    codes = [cls.code for cls in all_error_classes()]
    assert len(codes) == len(set(codes))


def test_internal_details_are_not_exposed() -> None:
    problem = problem_for(errors.ConfigError("OPENSPAN03_DATABASE_URL", "postgresql://u:secret@db"))
    assert "secret" not in (problem.detail or "")
    assert problem_for(errors.NotFound("stream 7 not found")).detail == "stream 7 not found"


class Body(BaseModel):
    n: int


def make_client() -> TestClient:
    app = FastAPI()
    install_problem_handlers(app)

    @app.get("/raise/{name}")
    def raise_it(name: str) -> None:
        raise getattr(errors, name)("it went wrong")

    @app.get("/limited")
    def limited() -> None:
        raise errors.RateLimited.after(5)

    @app.get("/crash")
    def crash() -> None:
        raise RuntimeError("password=hunter2")

    @app.post("/body")
    def body(b: Body) -> int:
        return b.n

    return TestClient(app, raise_server_exceptions=False)


def test_handler_returns_problem_json() -> None:
    r = make_client().get("/raise/AuthRequired")
    assert r.status_code == 401
    assert r.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    body = r.json()
    assert body["code"] == "auth.required"
    assert body["status"] == 401
    assert body["title"]
    assert body["detail"] == "it went wrong"
    assert body["instance"] == "/raise/AuthRequired"


def test_unknown_exception_is_a_generic_500() -> None:
    r = make_client().get("/crash")
    assert r.status_code == 500
    assert r.json()["code"] == "internal"
    assert "hunter2" not in r.text


def test_request_validation_is_request_invalid() -> None:
    r = make_client().post("/body", json={"n": "x"})
    assert r.status_code == 422
    body = r.json()
    assert body["code"] == "request.invalid"
    assert body["errors"][0]["loc"] == ["body", "n"]


def test_unknown_route_is_not_found_problem() -> None:
    r = make_client().get("/nope")
    assert r.status_code == 404
    assert r.json()["code"] == "resource.not_found"
    json.dumps(r.json())


def test_rate_limited_from_any_route_carries_retry_after() -> None:
    r = make_client().get("/limited")
    assert r.status_code == 429
    assert r.json()["code"] == "auth.rate_limited"
    assert r.headers["retry-after"] == "5"
