# ruff: noqa: PLC0415
"""Findings of the fault-injection suite (`./x fault-test`) that are proved here on the runtime itself,
without Docker: F8 (a restart note that stays) and F13 (a resumed run's counters). Both are fixed; more
cases for the same fixes are in test_runtime_fault_fixes.py."""

from __future__ import annotations

import errno
from collections.abc import Iterator
from dataclasses import replace

import pytest

from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.storage.fake import InMemoryFrameStore
from openspan03.services.executors import Executors
from openspan03.services.stream_runtime import Lifecycle, StreamStatus
from tests.runtime_support import FAST_CONFIG, TruthBackend
from tests.unit.test_stream_runtime import run_scene


@pytest.fixture
def executors() -> Iterator[Executors]:
    pools = Executors.create(image_threads=4, io_threads=2)
    yield pools
    pools.shutdown()


class FlakyFrames(InMemoryFrameStore):
    """The frame store fails once, as a full disk does."""

    def __init__(self) -> None:
        super().__init__()
        self.failures_left = 1

    async def put(self, run_id: str, t_media_ms: int, jpeg: bytes) -> str:
        if self.failures_left:
            self.failures_left -= 1
            raise OSError(errno.ENOSPC, "No space left on device")
        return await super().put(run_id, t_media_ms, jpeg)


async def test_a_stage_that_crashed_and_recovered_is_not_degraded_for_ever(executors: Executors) -> None:
    _, (_, _, statuses), ids = await run_scene(
        executors,
        InMemoryStore(),
        TruthBackend(),
        frame_store=FlakyFrames(),
        config=replace(FAST_CONFIG, restart_note_clear_s=0.0),
    )
    assert ids["status"].state is Lifecycle.STOPPED
    states: list[StreamStatus] = statuses
    first = next(
        i
        for i, s in enumerate(states)
        if s.state is Lifecycle.DEGRADED and "prepare restarting" in str(s.reason)
    )
    assert any(s.state is Lifecycle.RUNNING for s in states[first + 1 :]), [
        (s.state.value, s.reason) for s in states
    ]


async def test_a_resumed_run_with_dropped_beats_does_not_crash(executors: Executors) -> None:
    from openspan03.adapters.eventbus.memory import InMemoryEventBus
    from openspan03.domain.models import RunMode
    from openspan03.metrics import Metrics
    from openspan03.services.stream_runtime import ResumeState, StreamRuntime
    from tests.runtime_support import (
        FAST_CONFIG,
        ListSource,
        make_deps,
        new_run,
        runtime_asks,
        scene_frames,
        stream_and_asks,
    )

    stream, asks = stream_and_asks()
    run = new_run(stream, RunMode.BATCH).model_copy(
        update={"stats": {"dropped_beats": 50, "last_t_media_ms": 0}}
    )
    deps = make_deps(
        TruthBackend(), executors=executors, store=InMemoryStore(), bus=InMemoryEventBus(), metrics=Metrics()
    )
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=run,
        asks=runtime_asks(asks),
        source_factory=lambda start: ListSource(scene_frames(), start_ms=start),
        deps=deps,
        config=FAST_CONFIG,
        resume=ResumeState(run=run, last={}, open_events={}),
    )
    await runtime.start()
    await runtime.wait()
    assert runtime.stats.restarts == 0, runtime.stats.restarts
