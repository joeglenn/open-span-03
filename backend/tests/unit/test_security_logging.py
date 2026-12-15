"""Security review (task 8.3): the log redaction runs on every log line, on the event loop,
so its cost must be linear in the length of the text it is given."""

from __future__ import annotations

import time

import pytest

from openspan03.logging import redact


@pytest.mark.parametrize(
    "unit", ["a.", "a-", "a+", "a:", "a=", "a ", "password=", "Bearer ", "osp_", "x://", "a:b@"]
)
def test_redact_takes_linear_time_on_hostile_text(unit: str) -> None:
    """A path of 16 KiB reaches the access log of an unauthenticated request. 'a.a.a.' made the
    URL-password pattern start a scan at every dot: quadratic, 11 s for 80 KB on the event loop."""
    text = unit * (40_000 // len(unit))
    started = time.perf_counter()
    redact(text)
    assert time.perf_counter() - started < 0.25
