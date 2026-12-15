# ruff: noqa: PT022
"""Fixtures of the fault-injection suite. Everything here needs the stack that
`./x fault-test` starts; without it (FAULT_PROJECT unset) the tests are skipped."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.fault import support

HERE = Path(__file__).parent


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "fault: fault injection on the production images (./x fault-test)")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    wanted = os.environ.get("FAULT_SCENARIOS", "").split()
    cases = [c for c in os.environ.get("FAULT_CASES", "").split(",") if c]  # e.g. hang,slow_2x
    for item in items:
        path = Path(str(item.fspath))
        if HERE not in path.parents:
            continue
        item.add_marker(pytest.mark.fault)
        if not support.PROJECT:
            item.add_marker(pytest.mark.skip(reason="no fault stack (run ./x fault-test)"))
        elif wanted and not any(path.name.startswith(f"test_s{n}_") for n in wanted):
            item.add_marker(pytest.mark.skip(reason=f"scenario not selected ({' '.join(wanted)})"))
        elif cases and (callspec := getattr(item, "callspec", None)) is not None and callspec.id not in cases:
            item.add_marker(pytest.mark.skip(reason=f"case not selected ({','.join(cases)})"))


# --- what a run took (read by deploy/fault-test/report.py) -------------------------------------------
#
# Seconds per scenario file and per case (the id of the parametrised `episode` fixture, whose set-up
# is the fault itself and counts for the first test that uses it), and how the tests ended.

_TIMES: dict[str, dict[str, float]] = {}
_OUTCOMES: dict[str, int] = {}


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    module = report.nodeid.split("::", 1)[0].rsplit("/", 1)[-1].removesuffix(".py")
    if not module.startswith("test_s"):
        return
    case = report.nodeid.rsplit("[", 1)[-1].rstrip("]") if report.nodeid.endswith("]") else "-"
    times = _TIMES.setdefault(module, {})
    times[case] = times.get(case, 0.0) + report.duration
    times["total"] = times.get("total", 0.0) + report.duration
    if report.when == "call" or (report.when == "setup" and report.outcome != "passed"):
        outcome: str = report.outcome
        if hasattr(report, "wasxfail"):
            outcome = "xfailed" if report.outcome == "skipped" else "xpassed"
        _OUTCOMES[outcome] = _OUTCOMES.get(outcome, 0) + 1


def pytest_sessionfinish(session: pytest.Session) -> None:
    target = os.environ.get("FAULT_RESULTS")
    if not target or not _TIMES:
        return
    path = Path(target).with_name("timings.json")
    path.write_text(json.dumps({"scenarios": _TIMES, "outcomes": _OUTCOMES}, indent=1), encoding="utf-8")


@pytest.fixture(scope="session")
def stack() -> Iterator[support.Stack]:
    s = support.Stack()
    s.bootstrap()
    yield s
    s.rig.reset()
    if s.watcher is not None:
        s.watcher.stop()


@pytest.fixture(scope="module", autouse=True)
def healthy_module(request: pytest.FixtureRequest) -> Iterator[None]:
    """Before a scenario's own fixtures: a stack with no fault left over from the one before."""
    if support.PROJECT:
        s: support.Stack = request.getfixturevalue("stack")
        s.heal()
        s.rig.node_control(flip_period_s=20, latency_ms=40, deep_latency_ms=300)
    yield
