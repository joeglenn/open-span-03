"""The truth clip through the real ffmpeg source (task 2.12).

A clip generated at test time (frames drawn with OpenCV, encoded by ffmpeg: a red square from 2 s to 6 s, a
count of white boxes 0/1/3) is decoded by the shipped FFmpeg and watched with a fake
backend that computes the true answer from the pixels it is sent. Expected decisions,
states and events follow from the scene alone, in batch mode and in real-time mode.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.sources.ffmpeg import FfmpegFileSource, FfmpegOptions
from openspan03.domain.models import RunMode
from openspan03.services.executors import Executors
from openspan03.services.stream_manager import StreamManager
from openspan03.services.stream_runtime import Lifecycle
from tests.runtime_support import (
    BOXES,
    FAST_CONFIG,
    RED,
    TruthBackend,
    boxes_at,
    make_deps,
    make_truth_clip,
    openspan03_threads,
    read_all,
    red_on,
    seed,
    stream_and_asks,
)


@pytest.fixture(scope="module")
def clip(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_truth_clip(tmp_path_factory.mktemp("truth") / "truth.mp4")


@pytest.fixture
def executors() -> Iterator[Executors]:
    pools = Executors.create(image_threads=4, io_threads=2)
    yield pools
    pools.shutdown()


def ffmpeg_children() -> list[int]:
    """ffmpeg processes that are children of this test process."""
    me = os.getpid()
    out = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/stat", encoding="utf-8") as fh:
                fields = fh.read().rsplit(")", 1)[1].split()
            with open(f"/proc/{entry}/comm", encoding="utf-8") as fh:
                name = fh.read().strip()
        except OSError:
            continue
        if name == "ffmpeg" and int(fields[1]) == me and fields[0] != "Z":
            out.append(int(entry))
    return out


async def watch(clip: Path, executors: Executors, mode: RunMode) -> tuple[InMemoryStore, str, dict[str, str]]:
    store = InMemoryStore()
    stream, asks = stream_and_asks((RED, BOXES))
    await seed(store, stream, asks)
    deps = make_deps(TruthBackend(), executors=executors, store=store, bus=InMemoryEventBus())
    manager = StreamManager(
        scheduler=deps.scheduler,
        backend=deps.backend,
        bus=deps.bus,
        frame_store=deps.frame_store,
        executors=executors,
        clock=deps.clock,
        store=store,
        config=FAST_CONFIG,
    )
    realtime = mode is RunMode.LIVE

    def source(start: int) -> FfmpegFileSource:
        return FfmpegFileSource(clip, options=FfmpegOptions(realtime=realtime, start_ms=start))

    status = await manager.start(stream, asks, mode=mode, source_factory=source)
    final = await asyncio.wait_for(manager.runtime(stream.id).wait(), 30)  # type: ignore[union-attr]
    assert final.state is Lifecycle.STOPPED, final.reason
    assert final.reason == "end of media"
    return store, status.run_id, {"red": asks[0].id, "boxes": asks[1].id}


@pytest.mark.parametrize("mode", [RunMode.BATCH, RunMode.LIVE], ids=["batch", "realtime"])
async def test_truth_clip_gives_the_expected_decisions_and_events(
    clip: Path, executors: Executors, mode: RunMode
) -> None:
    store, run_id, ids = await watch(clip, executors, mode)
    decisions = await read_all(store, lambda u: u.decisions.in_range(run_id))
    events = await read_all(store, lambda u: u.events.list_for_run(run_id))
    red = [d for d in decisions if d.ask_id == ids["red"]]
    boxes = [d for d in decisions if d.ask_id == ids["boxes"]]
    # Every decision matches the scene; batch mode covers every beat.
    assert all(d.answer == ("yes" if red_on(d.t_media_ms) else "no") for d in red)
    assert all(d.answer == str(boxes_at(d.t_media_ms)) for d in boxes)
    if mode is RunMode.BATCH:
        assert [d.t_media_ms for d in red] == list(range(0, 8000, 200))
        assert [d.t_media_ms for d in boxes] == list(range(0, 8000, 1000))
    else:
        assert len(red) >= 36  # real time: a dropped frame or two is allowed (latest wins)
    got = sorted(((e.ask_id, e.to_state), e.start_ms) for e in events)
    expected = sorted(
        [
            ((ids["red"], "on"), 2000),
            ((ids["boxes"], "1"), 3000),
            ((ids["boxes"], "3"), 5000),
            ((ids["red"], "off"), 6000),
        ]
    )
    assert [g[0] for g in got] == [e[0] for e in expected]
    for (_, start), (_, want) in zip(got, expected, strict=True):
        assert abs(start - want) <= 200  # within one beat
    assert ffmpeg_children() == []


async def test_stop_mid_clip_leaves_no_ffmpeg_threads_or_tasks(clip: Path, executors: Executors) -> None:
    stream, asks = stream_and_asks((RED,))
    deps = make_deps(TruthBackend(), executors=executors)
    manager = StreamManager(
        scheduler=deps.scheduler,
        backend=deps.backend,
        bus=deps.bus,
        frame_store=deps.frame_store,
        executors=executors,
        clock=deps.clock,
        config=FAST_CONFIG,
    )
    before = asyncio.all_tasks()
    await manager.start(
        stream,
        asks,
        mode=RunMode.LIVE,
        source_factory=lambda s: FfmpegFileSource(clip, options=FfmpegOptions(realtime=True, start_ms=s)),
    )
    await asyncio.sleep(1.0)
    assert len(ffmpeg_children()) == 1
    await manager.shutdown()
    assert ffmpeg_children() == []
    assert [t for t in asyncio.all_tasks() - before if not t.done()] == []
    executors.shutdown()
    assert openspan03_threads() == []
