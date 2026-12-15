import io
import json
import logging
import logging.config
from collections.abc import Iterator
from pathlib import Path

import pytest

from openspan03.api.app import create_app
from openspan03.logging import JsonFormatter, RedactingFilter, configure_logging, log_context, redact

REPO = Path(__file__).resolve().parents[3]
LOGGERS = ("", "uvicorn", "uvicorn.error", "uvicorn.access")


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("rtsp://user:pass@cam.local:554/stream", "rtsp://user:***@cam.local:554/stream"),
        ("http://admin:s3cr%40t@203.0.113.9/x", "http://admin:***@203.0.113.9/x"),
        ("postgresql+asyncpg://openspan03:pw@db:5432/x", "postgresql+asyncpg://openspan03:***@db:5432/x"),
        ("rtsps://:onlypass@host/", "rtsps://:***@host/"),
        ("http://host/path?token=abc&x=1", "http://host/path?token=***&x=1"),
        ("api_key=abc password=hunter2", "api_key=*** password=***"),
        ("http://host:8101/v1/chat", "http://host:8101/v1/chat"),
        ("rtsp://user@cam/stream", "rtsp://user@cam/stream"),
        # finding 5: bearer and Open-Span-03 tokens, JSON and key: value forms, env pairs
        ("Authorization: Bearer abc.def-123", "Authorization: Bearer ***"),
        ("got osp_AbCdEf123_-x in the body", "got osp_*** in the body"),
        ('{"password": "two words", "token": "t1", "n": 2}', '{"password": "***", "token": "***", "n": 2}'),
        ("password: hunter2 rest", "password: *** rest"),
        ("PGPASSWORD=hunter2 ffmpeg -i x", "PGPASSWORD=*** ffmpeg -i x"),
        ("db_password=hunter2 access_token=q", "db_password=*** access_token=***"),
        ("max_tokens=1 monkey=2 tokens: 5", "max_tokens=1 monkey=2 tokens: 5"),
    ],
)
def test_redact(raw: str, clean: str) -> None:
    assert redact(raw) == clean


@pytest.fixture
def restore_logging() -> Iterator[None]:
    saved = [(n, list(logging.getLogger(n).handlers), logging.getLogger(n).propagate) for n in LOGGERS]
    level = logging.getLogger().level
    yield
    for name, handlers, propagate in saved:
        logger = logging.getLogger(name)
        logger.handlers[:] = handlers
        logger.propagate = propagate
    logging.getLogger().setLevel(level)


@pytest.fixture
def captured(restore_logging: None) -> io.StringIO:
    buf = io.StringIO()
    configure_logging(level="DEBUG", stream=buf)
    return buf


def lines(buf: io.StringIO) -> list[dict[str, object]]:
    return [json.loads(line) for line in buf.getvalue().splitlines()]


def test_password_in_url_is_redacted_in_log_line(captured: io.StringIO) -> None:
    logging.getLogger("openspan03.test").info("opening %s", "rtsp://user:pass@cam/stream")
    out = captured.getvalue()
    assert "pass@" not in out
    assert lines(captured)[0]["msg"] == "opening rtsp://user:***@cam/stream"


def test_password_in_exception_and_extra_is_redacted(captured: io.StringIO) -> None:
    log = logging.getLogger("openspan03.test")
    try:
        raise RuntimeError("cannot open http://u:topsecret@h/")
    except RuntimeError:
        log.exception("source failed", extra={"uri": "rtsp://u:topsecret@h/"})
    assert "topsecret" not in captured.getvalue()
    record = lines(captured)[0]
    assert record["uri"] == "rtsp://u:***@h/"
    assert "RuntimeError" in str(record["exc"])


def test_lines_are_json_with_run_and_stream_ids(captured: io.StringIO) -> None:
    log = logging.getLogger("openspan03.test")
    with log_context(run_id="r1", stream_id="s1"):
        log.warning("beat dropped")
        with log_context(run_id="r2"):
            log.info("nested")
    log.info("outside")
    first, nested, outside = lines(captured)
    assert first["level"] == "WARNING"
    assert first["logger"] == "openspan03.test"
    assert (first["run_id"], first["stream_id"]) == ("r1", "s1")
    assert (nested["run_id"], nested["stream_id"]) == ("r2", "s1")
    assert "run_id" not in outside
    assert "stream_id" not in outside
    assert isinstance(first["ts"], str)


def test_filter_leaves_clean_records_alone() -> None:
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "n=%d", (3,), None)
    assert RedactingFilter().filter(record)
    assert record.getMessage() == "n=3"


# -- finding 4: the filter is installed in production ---------------------------------


def _access_line(path: str) -> None:
    """What uvicorn's access logger writes for one request."""
    logging.getLogger("uvicorn.access").info(
        '%s - "%s %s HTTP/%s" %d', "203.0.113.5:51234", "GET", path, "1.1", 401
    )


@pytest.mark.usefixtures("restore_logging")
def test_factory_installs_json_redacting_handler(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENSPAN03_FAST_URL", "http://fast.example:8101")
    monkeypatch.setenv("OPENSPAN03_DATA_DIR", str(tmp_path))
    create_app()  # the production path: uvicorn --factory
    (handler,) = logging.getLogger().handlers
    assert isinstance(handler.formatter, JsonFormatter)
    assert any(isinstance(f, RedactingFilter) for f in handler.filters)
    for name in LOGGERS[1:]:  # uvicorn's loggers go through the same handler
        assert logging.getLogger(name).handlers == []
        assert logging.getLogger(name).propagate


def test_production_style_lines_are_redacted(captured: io.StringIO) -> None:
    _access_line("/api/v1/x?token=abc123secret&n=1")
    logging.getLogger("uvicorn.error").warning(
        "database url postgresql+asyncpg://openspan03:pw123@db/openspan03"
    )
    logging.getLogger("openspan03.api").info(
        "request headers %s", {"authorization": "Bearer osp_supersecret1"}
    )
    logging.getLogger("openspan03.sources").info(
        "ffmpeg env PGPASSWORD=pw123 body %s", '{"password": "pw123"}'
    )
    out = captured.getvalue()
    for secret in ("abc123secret", "pw123", "osp_supersecret1"):
        assert secret not in out
    records = lines(captured)
    assert records[0]["logger"] == "uvicorn.access"
    assert records[0]["msg"] == '203.0.113.5:51234 - "GET /api/v1/x?token=***&n=1 HTTP/1.1" 401'


@pytest.mark.usefixtures("restore_logging")
def test_uvicorn_log_config_of_the_start_script(capsys: pytest.CaptureFixture[str]) -> None:
    """deploy/log-config.json (passed to uvicorn by deploy/api-start.sh) writes redacted JSON."""
    config = json.loads((REPO / "deploy" / "log-config.json").read_text())
    logging.config.dictConfig(config)
    _access_line("/api/v1/x?token=abc123secret")
    logging.getLogger("uvicorn.error").info("Started server process [%d]", 7)
    err = capsys.readouterr().err
    assert "abc123secret" not in err
    entries = [json.loads(line) for line in err.splitlines()]
    assert [e["logger"] for e in entries] == ["uvicorn.access", "uvicorn.error"]
    assert "token=***" in entries[0]["msg"]
