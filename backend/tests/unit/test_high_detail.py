# ruff: noqa: PT018  # one fact per tuple in the asserts
"""Per-stream High detail in the stream runtime: routing of a stream's fast-model asks to the
second fast server, the fall back to the standard one with a coded health note and a retry
with backoff, a change of the setting on a running stream, separate concurrency limits and the
capacity the status reports."""

from __future__ import annotations

import asyncio
import inspect
import itertools
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest

import openspan03
from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.adapters.inference.prompts import DECISION_PROFILE, GENERIC_PROFILE, QWEN_PROFILE, profile_for
from openspan03.clock import SystemClock
from openspan03.domain.models import RunMode
from openspan03.services.executors import Executors
from openspan03.services.inference_scheduler import InferenceScheduler
from openspan03.services.stream_runtime import (
    HIGH_DETAIL,
    HighDetail,
    Lifecycle,
    StreamRuntime,
    StreamStatus,
    status_topic,
)
from tests.runtime_support import (
    FAST_CONFIG,
    RED,
    ListSource,
    TruthBackend,
    make_deps,
    new_run,
    runtime_asks,
    scene_frames,
    stream_and_asks,
)

CONFIG = replace(FAST_CONFIG, high_detail_backoff_s=0.05, high_detail_backoff_max_s=0.2)


@pytest.fixture
def executors() -> Iterator[Executors]:
    pools = Executors.create(image_threads=4, io_threads=2)
    yield pools
    pools.shutdown()


@dataclass
class Rig:
    runtime: StreamRuntime
    standard: TruthBackend
    high: TruthBackend
    bus: InMemoryEventBus
    statuses: Any
    scheduler: InferenceScheduler

    def codes(self) -> list[str | None]:
        """reason_code of every status the runtime published, in order."""
        return [s.cause.code for s in _drain(self.statuses)]


def _drain(sub: Any) -> list[StreamStatus]:
    out = []
    while sub._queue:
        out.append(sub._queue.popleft())
    return out


def rig(
    executors: Executors,
    *,
    detail: str = "high",
    with_hd: bool = True,
    interval_s: float = 0.02,
    standard: TruthBackend | None = None,
    high: TruthBackend | None = None,
    scheduler: InferenceScheduler | None = None,
    hd_usable: Any = None,
    hd_capacity: Any = None,
    standard_capacity: Any = None,
) -> Rig:
    standard = standard or TruthBackend()
    high = high or TruthBackend()
    stream, asks = stream_and_asks((RED,))
    bus = InMemoryEventBus()
    kw: dict[str, Any] = {}
    if with_hd:
        hd = HighDetail(backend=high)
        if hd_usable is not None:
            hd.usable = hd_usable
        if hd_capacity is not None:
            hd.capacity = hd_capacity
        kw["high_detail"] = hd
    if standard_capacity is not None:
        kw["capacity"] = standard_capacity
    scheduler = scheduler or InferenceScheduler(SystemClock(), concurrency={"fast": 2, HIGH_DETAIL: 1})
    deps = make_deps(standard, executors=executors, bus=bus, scheduler=scheduler, **kw)
    run = new_run(stream)
    statuses = bus.subscribe(status_topic(stream.id), maxsize=1000)
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=run,
        asks=runtime_asks(asks),
        source_factory=lambda start: ListSource(scene_frames(), interval_s=interval_s, start_ms=start),
        deps=deps,
        config=CONFIG,
        detail=detail,
    )
    return Rig(runtime, standard, high, bus, statuses, scheduler)


async def until(predicate: Any, timeout_s: float = 10.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout_s
    while not predicate():
        assert asyncio.get_running_loop().time() < deadline, "condition not reached in time"
        await asyncio.sleep(0.01)


# --- routing -------------------------------------------------------------------------------------


async def test_a_high_detail_stream_asks_the_high_detail_server_only(executors: Executors) -> None:
    r = rig(executors, detail="high")
    await r.runtime.start()
    status = await asyncio.wait_for(r.runtime.wait(), 30)
    assert status.state is Lifecycle.STOPPED and status.reason == "end of media"
    assert r.high.calls > 0
    assert r.standard.calls == 0  # nothing of this stream went to the standard server
    assert (status.detail, status.detail_in_effect) == ("high", "high")
    assert status.cause.code == "ended" and status.cause.notes == ()
    assert r.runtime.stats.high_detail_requests == r.high.calls
    assert r.runtime.stats.high_detail_fallbacks == 0
    assert status.stats["high_detail_requests"] == r.high.calls  # the run's own record


async def test_a_standard_stream_never_touches_the_high_detail_server(executors: Executors) -> None:
    r = rig(executors, detail="standard")
    await r.runtime.start()
    status = await asyncio.wait_for(r.runtime.wait(), 30)
    assert r.standard.calls > 0
    assert r.high.calls == 0
    assert (status.detail, status.detail_in_effect) == ("standard", "standard")
    assert status.stats["high_detail_requests"] == 0


async def test_two_streams_each_go_to_their_own_server(executors: Executors) -> None:
    standard, high = TruthBackend(), TruthBackend()
    scheduler = InferenceScheduler(SystemClock(), concurrency={"fast": 2, HIGH_DETAIL: 1})
    a = rig(executors, detail="standard", standard=standard, high=high, scheduler=scheduler)
    b = rig(executors, detail="high", standard=standard, high=high, scheduler=scheduler)
    await a.runtime.start()
    await b.runtime.start()
    await asyncio.wait_for(asyncio.gather(a.runtime.wait(), b.runtime.wait()), 30)
    assert a.runtime.stats.high_detail_requests == 0
    assert b.runtime.stats.high_detail_requests == high.calls > 0
    assert standard.calls == a.runtime.stats.requests == a.runtime.stats.evaluated_beats


async def test_the_two_servers_have_separate_concurrency_limits(executors: Executors) -> None:
    """A slow high-detail server holds only its own slot: a standard stream is not made to wait."""
    slow = TruthBackend(delay_s=0.25)
    scheduler = InferenceScheduler(SystemClock(), concurrency={"fast": 1, HIGH_DETAIL: 1})
    hd_stream = rig(executors, detail="high", high=slow, scheduler=scheduler, interval_s=0.0)
    std_stream = rig(executors, detail="standard", scheduler=scheduler, interval_s=0.0)
    await hd_stream.runtime.start()
    await std_stream.runtime.start()
    await asyncio.wait_for(std_stream.runtime.wait(), 5)  # 40 frames in well under 40 x 0.25 s
    assert not hd_stream.runtime.done  # the high-detail stream is still on its slow server
    assert scheduler.running(HIGH_DETAIL) <= 1
    await hd_stream.runtime.stop()


# --- the model profile ---------------------------------------------------------------------------


def test_the_high_detail_alias_gets_the_same_model_profile() -> None:
    assert profile_for("decision-4b-hd") is DECISION_PROFILE
    assert profile_for("decision-4b") is DECISION_PROFILE
    assert profile_for("qwen3.5-2b-hd") is QWEN_PROFILE
    assert (
        profile_for("fast_hd") is GENERIC_PROFILE
    )  # the unprobed name: the manager looks up the fast model's


def test_no_threshold_or_prompt_depends_on_the_image_token_count() -> None:
    """The calibration (temperatures, covered-mass floor) and the prompts are per model family:
    the profile's image-token fields are information, and nothing reads them."""
    assert DECISION_PROFILE.min_covered_mass == 0.5
    assert dict(DECISION_PROFILE.temperatures) == {}
    assert DECISION_PROFILE.image_min_tokens is None and DECISION_PROFILE.image_max_tokens is None
    root = inspect.getsourcefile(openspan03)
    assert root is not None

    uses = [
        p.name
        for p in Path(root).parent.rglob("*.py")
        if p.name != "prompts.py"
        and ("image_min_tokens" in p.read_text() or "image_max_tokens" in p.read_text())
    ]
    assert uses == []


# --- fallback and retry --------------------------------------------------------------------------


async def test_a_failing_high_detail_server_falls_back_without_dropping_the_stream(
    executors: Executors,
) -> None:
    r = rig(executors, detail="high", high=TruthBackend(fail=True))
    await r.runtime.start()
    status = await asyncio.wait_for(r.runtime.wait(), 30)
    assert status.state is Lifecycle.STOPPED and status.reason == "end of media"
    assert status.stats["beats"] == 40  # every beat was answered
    assert status.stats["failed_beats"] == 0
    assert r.standard.calls > 0  # by the standard server
    assert r.runtime.stats.high_detail_fallbacks == r.standard.calls
    assert r.runtime.stats.high_detail_requests == 0
    seen = [s for s in _drain(r.statuses) if s.cause.code == "high_detail_unavailable"]
    assert seen, "the fallback was never published"
    note = seen[0]
    assert note.state is Lifecycle.DEGRADED
    assert (
        note.cause.detail == "The high-detail server is not answering; the standard model is used meanwhile."
    )
    assert note.cause.raw is not None and "test says down" in note.cause.raw
    assert (note.detail, note.detail_in_effect) == ("high", "standard")


async def test_the_fallback_note_clears_when_the_server_comes_back(executors: Executors) -> None:
    high = TruthBackend(fail=True)
    r = rig(executors, detail="high", high=high, interval_s=0.03)
    await r.runtime.start()
    await until(lambda: r.runtime.status().cause.code == "high_detail_unavailable")
    assert r.runtime.detail_in_effect == "standard"
    high.fail = False
    await until(lambda: r.runtime.status().cause.code is None)  # tried again after the backoff
    assert r.runtime.detail_in_effect == "high"
    assert r.runtime.status().state is Lifecycle.RUNNING
    served = high.calls
    await until(lambda: high.calls > served)  # and it keeps using it
    status = await asyncio.wait_for(r.runtime.wait(), 30)
    assert status.stats["failed_beats"] == 0
    assert "high_detail_unavailable" in r.codes()


async def test_a_failing_server_is_retried_with_backoff_not_on_every_beat(executors: Executors) -> None:
    attempts: list[float] = []

    class Counting(TruthBackend):
        async def decide(self, request: Any) -> Any:
            attempts.append(asyncio.get_running_loop().time())
            return await super().decide(request)

    r = rig(executors, detail="high", high=Counting(fail=True), interval_s=0.02)
    await r.runtime.start()
    await asyncio.wait_for(r.runtime.wait(), 30)
    beats = r.runtime.stats.evaluated_beats
    assert 1 <= len(attempts) < beats / 2  # the standard server served most beats
    gaps = [b - a for a, b in itertools.pairwise(attempts)]
    assert all(g >= 0.04 for g in gaps), gaps  # never closer than the first backoff step (0.05 s)


async def test_a_server_the_health_monitor_reports_down_is_not_even_tried(executors: Executors) -> None:
    up = {"ok": False}
    high = TruthBackend()
    r = rig(executors, detail="high", high=high, hd_usable=lambda: up["ok"], interval_s=0.03)
    await r.runtime.start()
    await until(lambda: r.runtime.status().cause.code == "high_detail_unavailable")
    assert high.calls == 0
    up["ok"] = True
    await until(lambda: high.calls > 0)
    await until(lambda: r.runtime.status().cause.code is None)
    await asyncio.wait_for(r.runtime.wait(), 30)


async def test_a_high_detail_stream_without_a_server_says_so_and_runs_standard(executors: Executors) -> None:
    r = rig(executors, detail="high", with_hd=False)
    await r.runtime.start()
    status = await asyncio.wait_for(r.runtime.wait(), 30)
    assert r.standard.calls > 0 and r.high.calls == 0
    seen = [s for s in _drain(r.statuses) if s.cause.code == "high_detail_not_configured"]
    assert seen and seen[0].detail_in_effect == "standard" and seen[0].detail == "high"
    assert status.stats["beats"] == 40


async def test_a_beat_lost_on_a_slow_high_detail_server_still_falls_back_in_live_mode(
    executors: Executors,
) -> None:
    stream, asks = stream_and_asks((RED,))
    high = TruthBackend(delay_s=5.0)  # slower than the live deadline
    standard = TruthBackend()
    bus = InMemoryEventBus()
    scheduler = InferenceScheduler(SystemClock(), concurrency={"fast": 1, HIGH_DETAIL: 1})
    deps = make_deps(
        standard, executors=executors, bus=bus, scheduler=scheduler, high_detail=HighDetail(backend=high)
    )
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=new_run(stream, RunMode.LIVE),
        asks=runtime_asks(asks),
        source_factory=lambda start: ListSource(scene_frames(), live=True, interval_s=0.05, start_ms=start),
        deps=deps,
        config=replace(CONFIG, live_deadline_s=0.1),
    )
    runtime.set_detail("high")
    await runtime.start()
    await until(lambda: standard.calls > 0)
    assert runtime.status().cause.code == "high_detail_unavailable"
    assert "deadline" in (runtime.status().cause.raw or "")
    await runtime.stop()


# --- changing the setting on a running stream ----------------------------------------------------


async def test_changing_detail_on_a_running_stream_takes_effect_without_a_restart(
    executors: Executors,
) -> None:
    r = rig(executors, detail="standard", interval_s=0.03)
    await r.runtime.start()
    await until(lambda: r.standard.calls >= 3)
    run_id, task = r.runtime.run_id, r.runtime._task
    stats_before = r.runtime.stats.beats
    assert r.high.calls == 0
    r.runtime.set_detail("high")
    assert r.runtime.detail == r.runtime.detail_in_effect == "high"
    await until(lambda: r.high.calls >= 3)  # within a few beats
    std_after_switch = r.standard.calls
    r.runtime.set_detail("standard")
    await until(lambda: r.standard.calls > std_after_switch + 2)
    status = await asyncio.wait_for(r.runtime.wait(), 30)
    assert (r.runtime.run_id, r.runtime._task) == (run_id, task)  # same run, same task: no restart
    assert status.stats["beats"] == 40 and status.stats["beats"] > stats_before
    assert status.state is Lifecycle.STOPPED and status.reason == "end of media"
    assert status.stats["failed_beats"] == 0 and status.stats["restarts"] == 0
    published = _drain(r.statuses)
    assert {s.detail for s in published} == {"standard", "high"}  # the UI is told on the status topic


async def test_changing_detail_keeps_the_answers_and_events(executors: Executors) -> None:
    """The truth scene's red square is seen whichever server answers across the switch."""
    r = rig(executors, detail="standard", interval_s=0.01)
    await r.runtime.start()
    await until(lambda: r.runtime.stats.beats >= 5)
    r.runtime.set_detail("high")
    status = await asyncio.wait_for(r.runtime.wait(), 30)
    assert status.stats["events"] >= 1  # the square appears at 2 s and leaves at 6 s
    assert status.stats["carried"] + status.stats["answers"] > 0


async def test_setting_the_same_detail_again_publishes_nothing(executors: Executors) -> None:
    r = rig(executors, detail="high", interval_s=0.05)
    await r.runtime.start()
    await until(lambda: r.high.calls >= 1)
    _drain(r.statuses)
    r.runtime.set_detail("high")
    assert _drain(r.statuses) == []
    await r.runtime.stop()


# --- capacity ------------------------------------------------------------------------------------


async def test_capacity_is_the_rate_of_the_server_the_stream_uses(executors: Executors) -> None:
    r = rig(
        executors, detail="high", interval_s=0.03, hd_capacity=lambda: 1.36, standard_capacity=lambda: 2.63
    )
    await r.runtime.start()
    await until(lambda: r.high.calls >= 1)
    assert r.runtime.status().capacity_hz == 1.36  # the high-detail server's own rate
    r.runtime.set_detail("standard")
    assert r.runtime.status().capacity_hz == 2.63
    await r.runtime.stop()


async def test_a_stream_that_fell_back_reports_the_standard_rate(executors: Executors) -> None:
    r = rig(
        executors,
        detail="high",
        high=TruthBackend(fail=True),
        interval_s=0.03,
        hd_capacity=lambda: 1.36,
        standard_capacity=lambda: 2.63,
    )
    await r.runtime.start()
    await until(lambda: r.runtime.status().detail_in_effect == "standard" and r.standard.calls > 0)
    assert r.runtime.status().capacity_hz == 2.63
    await r.runtime.stop()


async def test_a_high_detail_server_that_failed_a_thousand_times_does_not_stop_the_stream(
    executors: Executors,
) -> None:
    r = rig(executors, high=TruthBackend(fail=True))
    r.runtime._hd_failures = 1100
    await r.runtime.start()
    status = await asyncio.wait_for(r.runtime.wait(), 30)
    assert (status.state, status.reason) == (Lifecycle.STOPPED, "end of media")
    assert r.runtime.stats.restarts == 0
