"""Test hooks for every suite: the loop-timing marker (registered here so suites that import
marked unit tests, as the PostgreSQL route suite does, know it too).

Tests marked `loop_timing` assert wall-clock bounds on the event loop (a health request
answers within 100 ms while heavy work runs). They run in their own gate step without
coverage (`./x loop`) and are left out of the coverage run, and each starts with the
session's heap collected and frozen: a full (generation 2) garbage collection walks every
object the whole test session left behind and paused the loop for 112 ms in a measured
run, which is the test process's heap, not the code under test.
"""

from __future__ import annotations

import gc
from collections.abc import Iterator

import pytest

LOOP_TIMING = "loop_timing"


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", f"{LOOP_TIMING}: wall-clock event-loop bounds (./x loop runs them without coverage)"
    )


@pytest.fixture(autouse=True)
def _frozen_heap(request: pytest.FixtureRequest) -> Iterator[None]:
    if request.node.get_closest_marker(LOOP_TIMING) is None:
        yield
        return
    gc.collect()
    gc.freeze()  # objects from earlier tests move to the permanent generation
    try:
        yield
    finally:
        gc.unfreeze()
