"""Which database errors mean "the database cannot serve this request now" (a 503 with
Retry-After) and which are bugs (a 500 that is logged).

A connection that dies in the middle of a request raises different things depending on the
moment: the driver's own error, SQLAlchemy's wrapper (`OperationalError`, `InterfaceError`)
with `connection_invalidated` set, or a plain `OSError`. They are told apart here, once, for
the engine hook (`translate_timeout`), the unit of work and the API's error handlers.
"""

from __future__ import annotations

import re

from sqlalchemy.exc import DBAPIError

# SQLSTATE classes and codes of a database that is away, going away or out of room.
_UNAVAILABLE_CLASSES = (
    "08",
    "53",
)  # connection exception; insufficient resources (full disk, too many connections)
_UNAVAILABLE_STATES = frozenset(
    {
        "57P01",  # admin_shutdown
        "57P02",  # crash_shutdown
        "57P03",  # cannot_connect_now (starting up)
        "57014",  # query_canceled (statement_timeout)
        "55P03",  # lock_not_available (lock_timeout)
    }
)
# Driver errors of a closed connection that carry no SQLSTATE (asyncpg.InterfaceError).
_CLOSED = re.compile(
    r"connection is closed|connection was closed|connection has been released|"
    r"connection is being closed|connection_lost|terminating connection",
    re.IGNORECASE,
)


def _sqlstate(error: BaseException) -> str | None:
    state = getattr(error, "sqlstate", None) or getattr(error, "pgcode", None)
    return state if isinstance(state, str) else None


def database_failure(error: BaseException) -> bool:
    """True when `error` (or what it wraps) says the database could not be used: a lost,
    refused or closed connection, a shutdown, a timeout, a full server. False for anything
    that is the code's own fault (constraint violations, bad SQL, bad parameters)."""
    seen: set[int] = set()
    pending: list[BaseException | None] = [error]
    while pending:
        current = pending.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, OSError):  # ConnectionError, BrokenPipeError, TimeoutError ...
            return True
        if isinstance(current, DBAPIError) and current.connection_invalidated:
            return True
        state = _sqlstate(current)
        if state is not None and (state.startswith(_UNAVAILABLE_CLASSES) or state in _UNAVAILABLE_STATES):
            return True
        if state is None and _CLOSED.search(str(current)) and _is_driver_level(current):
            return True
        pending += [getattr(current, "orig", None), current.__cause__]
    return False


def _is_driver_level(error: BaseException) -> bool:
    """The message test is only for the driver's interface errors, not for any exception
    whose text happens to mention a connection."""
    return isinstance(error, DBAPIError) or type(error).__name__ in {
        "InterfaceError",
        "ConnectionDoesNotExistError",
    }
