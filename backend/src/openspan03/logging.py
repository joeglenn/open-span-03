"""Structured JSON logs with run and stream ids, and credential redaction.

Stream URIs (rtsp://user:pass@camera/...) and database URLs end up in log
messages and exceptions. Every record passes RedactingFilter, and the formatter
redacts the final line once more, so a password never reaches a log sink.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import IO, Any

_run_id: ContextVar[str | None] = ContextVar("openspan03_run_id", default=None)
_stream_id: ContextVar[str | None] = ContextVar("openspan03_stream_id", default=None)

# scheme://user:password@  -> scheme://user:***@   (any scheme, incl. rtsp and postgresql+asyncpg)
# The lookbehind lets a match start only at the start of a run of scheme characters: with a bare
# \b the pattern started a scan at every dot of "a.a.a.a..." and was quadratic (log lines carry
# text an unauthenticated client chose, such as the request path).
_URL_PASSWORD = re.compile(r"(?P<head>(?<![a-zA-Z0-9+.-])[a-zA-Z][a-zA-Z0-9+.-]*://[^\s:/@]*:)[^\s/@]+(?=@)")
# Authorization: Bearer <token>
_BEARER = re.compile(r"(?P<head>\bBearer\s+)[^\s\"',;]+", re.IGNORECASE)
# Open-Span-03 API tokens anywhere (osp_ + url-safe base64)
_TOKEN = re.compile(r"\bosp_[A-Za-z0-9_-]{4,}")
# Secret-looking keys followed by = or :, in query strings, env pairs (PGPASSWORD=...),
# JSON ("password": "...") and YAML-ish text (password: ...). Keys ending in password,
# passwd, secret or token may have a prefix (PGPASSWORD, db_password, access_token).
_SENSITIVE_NAMES = r"(?:\w*?(?:password|passwd|secret|token)|pwd|api_key|apikey|key)"
_SECRET_PAIR = re.compile(
    r"(?P<head>(?P<q>[\"']?)\b" + _SENSITIVE_NAMES + r"(?P=q)\s*[:=]\s*)"
    r"(?P<value>\"[^\"]*\"|'[^']*'|[^\s&;,'\"}]+)",
    re.IGNORECASE,
)


def _mask_pair(match: re.Match[str]) -> str:
    value = match.group("value")
    quote = value[0] if value[:1] in {'"', "'"} else ""
    return f"{match.group('head')}{quote}***{quote}"


# LogRecord attributes that are not user-supplied `extra` fields.
_STANDARD_ATTRS = frozenset(
    vars(logging.LogRecord("", 0, "", 0, "", None, None)).keys() | {"message", "asctime", "taskName"}
)


def redact(text: str) -> str:
    """Replace passwords in URLs, bearer and Open-Span-03 tokens, and secret-looking
    key=value / key: value pairs (plain, quoted or JSON) with ***."""
    text = _URL_PASSWORD.sub(r"\g<head>***", text)
    text = _BEARER.sub(r"\g<head>***", text)
    text = _TOKEN.sub("osp_***", text)
    return _SECRET_PAIR.sub(_mask_pair, text)


def _redact_value(value: Any) -> Any:  # noqa: ANN401  # log extras are arbitrary
    if isinstance(value, str):
        return redact(value)
    return value


class RedactingFilter(logging.Filter):
    """Redacts the message, its arguments and string `extra` fields of each record."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        clean = redact(message)
        if clean != message:
            record.msg, record.args = clean, None
        for key, value in list(vars(record).items()):
            if key not in _STANDARD_ATTRS:
                setattr(record, key, _redact_value(value))
        return True


class JsonFormatter(logging.Formatter):
    """One JSON object per line: ts, level, logger, msg, run_id, stream_id, extras, exc."""

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        run_id, stream_id = _run_id.get(), _stream_id.get()
        if run_id is not None:
            entry["run_id"] = run_id
        if stream_id is not None:
            entry["stream_id"] = stream_id
        for key, value in vars(record).items():
            if key not in _STANDARD_ATTRS and key not in entry:
                entry[key] = value
        if record.exc_info:
            entry["exc"] = self.formatException(record.exc_info)
        return redact(json.dumps(entry, default=str, ensure_ascii=False))


@contextmanager
def log_context(run_id: str | None = None, stream_id: str | None = None) -> Iterator[None]:
    """Attach run and/or stream ids to every log line written inside the block."""
    tokens = []
    if run_id is not None:
        tokens.append((_run_id, _run_id.set(run_id)))
    if stream_id is not None:
        tokens.append((_stream_id, _stream_id.set(stream_id)))
    try:
        yield
    finally:
        for var, token in reversed(tokens):
            var.reset(token)


UVICORN_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")


def configure_logging(level: str | int = "INFO", stream: IO[str] | None = None) -> None:
    """Replace the root handlers with one JSON handler that redacts credentials.

    uvicorn's loggers lose their own handlers and propagate to it, so the access log
    (paths with query strings) is redacted and written as JSON too.
    """
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(RedactingFilter())
    root = logging.getLogger()
    for old in list(root.handlers):
        root.removeHandler(old)
    root.addHandler(handler)
    root.setLevel(level)
    for name in UVICORN_LOGGERS:
        logger = logging.getLogger(name)
        for old in list(logger.handlers):
            logger.removeHandler(old)
        logger.propagate = True
