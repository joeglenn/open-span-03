"""Boxes, heatmaps and the detector count must survive slow beats (review 2, finding 1).

Each beat shows the location result of the PREVIOUS beat (the current frame is located
after the beat is sent), so a result is always about one beat gap old when it is used.
Tests call the localizer in the runtime's own order: read, then submit, then the result
of that frame arrives before the next beat.
"""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import Iterator

import pytest

from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.adapters.perception.fake import FakePerceptionClient
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.clock import FakeClock
from openspan03.domain.models import Beat, RunMode
from openspan03.ports.perception import ScoredBox
from openspan03.services.executors import Executors
from openspan03.services.localization import LocalizationConfig, Localizer, LocJob, LocTarget
from openspan03.services.stream_runtime import StreamRuntime, beat_topic
from tests.runtime_support import (
    BOXES,
    FAST_CONFIG,
    ListSource,
    TruthBackend,
    make_deps,
    new_run,
    read_all,
    runtime_asks,
    scene_frames,
    seed,
    stream_and_asks,
)


@pytest.fixture
def executors() -> Iterator[Executors]:
    pools = Executors.create(image_threads=2, io_threads=1)
    yield pools
    pools.shutdown()


def three(jpeg: bytes, target: str) -> list[ScoredBox]:
    return [ScoredBox(box=(0.1 + 0.2 * i, 0.3, 0.2 + 0.2 * i, 0.5), score=0.9) for i in range(3)]


TARGET = LocTarget(ask_id="a1", target="a deer", count=True)


async def runtime_order_beats(
    executors: Executors, gap_ms: int, beats: int = 6
) -> list[tuple[int, int | None, int | None]]:
    """(t, count the beat would use, count of the box it would show) per beat, read the way
    the runtime reads them: before this frame is submitted."""
    loc = Localizer(
        lambda: FakePerceptionClient(scene=three), run_id="r1", executors=executors, clock=FakeClock()
    )
    loc.start()
    out = []
    for i in range(beats):
        t = i * gap_ms
        if hasattr(loc, "note_beat"):
            loc.note_beat(t)  # the runtime tells the localizer about every beat
        used = loc.count_for("a1", t)
        shown = loc.beat_loc("a1", t)
        out.append((t, used, None if shown is None else shown.count))
        loc.processed_event.clear()
        loc.submit(
            LocJob(t_ms=t, jpeg=b"\xff\xd8\xff" + t.to_bytes(4, "big"), changed=True, targets=(TARGET,))
        )
        await asyncio.wait_for(loc.processed_event.wait(), 5)
    await loc.close()
    return out


@pytest.mark.parametrize("gap_ms", [400, 2400, 5000])
async def test_boxes_and_counts_are_used_from_the_second_beat_whatever_the_gap(
    executors: Executors, gap_ms: int
) -> None:
    rows = await runtime_order_beats(executors, gap_ms)
    assert rows[0][1:] == (None, None)  # nothing has been located before the first beat
    for t, used, shown in rows[1:]:
        assert shown == 3, f"no box shown at {t} ms with beats {gap_ms} ms apart"
        assert used == 3, f"detector count not used at {t} ms with beats {gap_ms} ms apart"


async def test_a_result_older_than_the_hard_cap_is_never_used(executors: Executors) -> None:
    """Beats 20 s apart: the object has long moved, nothing is shown and the model counts."""
    rows = await runtime_order_beats(executors, 20_000, beats=4)
    assert all(used is None and shown is None for _, used, shown in rows)


async def test_a_gap_that_grows_is_followed_and_a_long_silence_hits_the_cap(
    executors: Executors,
) -> None:
    cfg = LocalizationConfig()
    loc = Localizer(
        lambda: FakePerceptionClient(scene=three), run_id="r1", executors=executors, clock=FakeClock()
    )
    loc.start()

    async def beat(t: int) -> tuple[int | None, bool]:
        loc.note_beat(t)
        got = loc.count_for("a1", t), loc.beat_loc("a1", t) is not None
        loc.processed_event.clear()
        loc.submit(
            LocJob(t_ms=t, jpeg=b"\xff\xd8\xff" + t.to_bytes(4, "big"), changed=True, targets=(TARGET,))
        )
        await asyncio.wait_for(loc.processed_event.wait(), 5)
        return got

    for t in range(0, 2000, 200):  # a fast stream first
        await beat(t)
    assert await beat(2000 + 400) == (3, True)  # a first slower beat (0.4 s late)
    # the stream goes quiet for a minute; the box left from before is not shown
    loc.note_beat(62_000)
    assert loc.beat_loc("a1", 62_000) is None
    assert loc.count_for("a1", 62_000) is None
    assert cfg.max_age_cap_s <= 10.0  # the stated hard upper bound
    await loc.close()


# --- the real engine, a slow model ---------------------------------------------------------


async def test_slow_model_boxes_reach_the_live_view_and_the_row_says_where_the_count_came_from(
    executors: Executors,
) -> None:
    """The decision model takes 2.3 s per beat (six cameras on one GPU), so beats are over
    2 s apart. Boxes and the detector count must still reach the beat message and the
    decision row must say the detector drove the count."""
    store = InMemoryStore()
    stream, asks = stream_and_asks((BOXES.model_copy(update={"target": "a white box"}),))
    await seed(store, stream, asks)
    bus = InMemoryEventBus()
    client = FakePerceptionClient(
        scene=lambda jpeg, target: [
            ScoredBox(box=(0.06 + 0.2 * i, 0.7, 0.16 + 0.2 * i, 0.83), score=0.8) for i in range(2)
        ]
    )
    backend = TruthBackend(delay_s=2.3)
    deps = make_deps(backend, executors=executors, store=store, bus=bus, perception=lambda: client)
    run = new_run(stream, RunMode.LIVE)
    beats = bus.subscribe(beat_topic(run.id), maxsize=10_000)
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=run,
        asks=runtime_asks(asks),
        source_factory=lambda start: ListSource(scene_frames(), start_ms=start, live=True, interval_s=0.2),
        deps=deps,
        config=FAST_CONFIG,
    )
    await runtime.start()
    await asyncio.wait_for(runtime.wait(), 60)
    got: list[Beat] = []
    while beats._queue:
        got.append(beats._queue.popleft())
    times = [b.t_ms for b in got]
    assert len(times) >= 3
    assert min(b - a for a, b in itertools.pairwise(times[:-1])) > 2000, (
        times
    )  # slow (the last beat is the clip's end)
    with_boxes = [b for b in got if any(loc.boxes for loc in b.loc)]
    assert len(with_boxes) >= len(got) - 2, [(b.t_ms, len(b.loc)) for b in got]
    for b in with_boxes:  # each result names the frame it was computed on, an earlier beat's
        for loc in b.loc:
            assert loc.t_ms is not None
            assert loc.t_ms < b.t_ms
            assert loc.count == 2
    decisions = await read_all(store, lambda u: u.decisions.in_range(runtime.run_id))
    late = [d for d in decisions if d.t_media_ms >= times[2]]
    assert late
    assert {d.state_source for d in late} == {"detector"}
    assert {d.state for d in late} == {"2"}  # the detector's 2, not the model's count
