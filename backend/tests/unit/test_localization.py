"""services/localization.py: cadence, latest-wins, change gate, degraded modes, counts,
persistence, and the runtime hook (with the fake perception client; drawn frames)."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest

from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.adapters.perception.fake import FakePerceptionClient
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.clock import FakeClock
from openspan03.domain.asks import AskSpec, Localize
from openspan03.domain.models import Beat, BeatLocalization, Localization, RunMode
from openspan03.errors import InferenceUnavailable
from openspan03.ports.perception import ScoredBox
from openspan03.services.executors import Executors
from openspan03.services.localization import (
    LocalizationConfig,
    Localizer,
    LocJob,
    LocTarget,
    singular_phrase,
)
from openspan03.services.stream_runtime import Lifecycle, StreamRuntime, _count_option, beat_topic
from tests.runtime_support import (
    BOXES,
    FAST_CONFIG,
    RED,
    ListSource,
    TruthBackend,
    make_deps,
    new_run,
    read_all,
    red_on,
    runtime_asks,
    scene_frames,
    seed,
    stream_and_asks,
    truth_of,
)


@pytest.fixture
def executors() -> Iterator[Executors]:
    pools = Executors.create(image_threads=2, io_threads=1)
    yield pools
    pools.shutdown()


# A moving object: frame bytes encode the media time; the fake detector puts the box there.
def frame(t_ms: int) -> bytes:
    return b"\xff\xd8\xff" + t_ms.to_bytes(4, "big")


def moving(jpeg: bytes, target: str) -> list[ScoredBox]:
    t = int.from_bytes(jpeg[3:7], "big") / 1000
    x = 0.1 + 0.1 * t
    return [ScoredBox(box=(x, 0.4, x + 0.1, 0.6), score=0.9)]


TARGET = LocTarget(ask_id="a1", target="a deer")


async def process(loc: Localizer, job: LocJob) -> None:
    loc.processed_event.clear()
    loc.submit(job)
    await asyncio.wait_for(loc.processed_event.wait(), 5)


def make(executors: Executors, client: Any, **kw: Any) -> Localizer:
    clock = kw.pop("clock", None) or FakeClock()
    loc = Localizer(lambda: client, run_id="r1", executors=executors, clock=clock, **kw)
    loc.start()
    return loc


async def test_detector_cadence_and_tracker_steps_on_every_frame(executors: Executors) -> None:
    client = FakePerceptionClient(scene=moving)
    loc = make(executors, client, config=LocalizationConfig(detect_hz=2.0))
    xs = []
    for t in range(0, 3000, 200):
        await process(loc, LocJob(t_ms=t, jpeg=frame(t), changed=True, targets=(TARGET,)))
        beat = loc.beat_loc("a1", t)
        assert beat is not None
        assert beat.t_ms == t
        assert beat.source == "detector"
        assert [tr.id for tr in beat.tracks] == [1]
        assert beat.boxes == [tr.box for tr in beat.tracks]
        assert beat.count == 1
        xs.append(beat.tracks[0].box[0])
    detects = [c for c in client.calls if c[0] == "detect"]
    assert len(detects) == 5  # t = 0, 600, 1200, 1800, 2400 (2 Hz: 500 ms apart at least)
    assert loc.stats.detect_calls == 5
    assert loc.stats.heatmap_calls == 5  # the heatmap follows the detector's cadence
    assert loc.stats.processed == 15
    assert xs == sorted(xs)  # predicted between detections: the box keeps moving
    assert xs[-1] > xs[0] + 0.2
    await loc.close()


@pytest.mark.parametrize(
    ("plural", "singular"),
    [
        ("birds", "bird"),
        ("people", "person"),
        ("cars", "car"),
        ("buses", "bus"),
        ("bus", "bus"),
        ("red cars", "red car"),
        ("women", "woman"),
        ("children", "child"),
        ("boxes", "box"),
        ("flies", "fly"),
        ("glass", "glass"),
        ("sheep", "sheep"),
        ("a deer", "a deer"),
        ("people in white coats", "person in white coats"),
    ],
)
def test_singular_phrase(plural: str, singular: str) -> None:
    assert singular_phrase(plural) == singular


async def test_a_count_target_is_looked_for_in_the_singular(executors: Executors) -> None:
    """Seen on a real install: the detector scores a plural phrase lower than the same thing in
    the singular ("birds" 0.25, "bird" 0.40 on the same photo), a track needs the count
    threshold, so a count ask of "How many birds ..." counted one bird and drew no box."""
    client = FakePerceptionClient(scene=moving)
    loc = make(executors, client, config=LocalizationConfig(detect_hz=2.0))
    target = LocTarget(ask_id="a1", target="birds", count=True)
    await process(loc, LocJob(t_ms=0, jpeg=frame(0), changed=True, targets=(target,)))
    assert [c for c in client.calls if c[0] == "detect"] == [("detect", "bird")]
    # the heatmap keeps the words
    assert [c for c in client.calls if c[0] == "heatmap"] == [("heatmap", "birds")]
    await loc.close()


async def test_every_frame_when_asked(executors: Executors) -> None:
    client = FakePerceptionClient(scene=moving)
    loc = make(executors, client)
    fast = LocTarget(ask_id="a1", target="a deer", detect_hz=5.0, heatmap=False)
    for t in range(0, 1000, 200):
        await process(loc, LocJob(t_ms=t, jpeg=frame(t), changed=True, targets=(fast,)))
    assert loc.stats.detect_calls == 5
    assert loc.stats.heatmap_calls == 0
    beat = loc.beat_loc("a1", 800)
    assert beat is not None
    assert (beat.w, beat.h) == (1, 1)  # no heatmap: a 1 x 1 zero grid
    await loc.close()


async def test_latest_wins_and_skips_are_counted(executors: Executors) -> None:
    gate = asyncio.Event()

    class Slow(FakePerceptionClient):
        async def detect(self, image: bytes, targets: Any, *, detector: str | None = None) -> Any:
            await gate.wait()
            return await super().detect(image, targets, detector=detector)

    client = Slow(scene=moving)
    loc = make(executors, client)
    loc.submit(LocJob(t_ms=0, jpeg=frame(0), changed=True, targets=(TARGET,)))
    await asyncio.sleep(0.05)  # the worker is inside the slow call
    for t in (200, 400, 600, 800):
        loc.submit(LocJob(t_ms=t, jpeg=frame(t), changed=True, targets=(TARGET,)))  # never waits
    assert loc.stats.skipped == 3
    gate.set()
    for _ in range(100):
        await asyncio.sleep(0.01)
        if loc.stats.processed == 2:
            break
    assert loc.stats.processed == 2
    beat = loc.beat_loc("a1", 800)
    assert beat is not None
    assert beat.t_ms == 800  # the newest frame, not the ones in between
    await loc.close()


async def test_a_changed_frame_that_was_replaced_still_counts_as_a_change(executors: Executors) -> None:
    """A held photo is five identical frames: the first of them is the one the change gate calls
    changed. While the worker was busy the next frame (unchanged against it) replaced it, and the
    worker then reused the PREVIOUS photo's boxes and heatmap for the new photo and wrote no row:
    in a 30 s run of five photos held 1 s each only the photos the worker happened to be free
    for got a localization row (two photos in five). A frame that replaces another inherits its
    change."""
    gate = asyncio.Event()

    class Slow(FakePerceptionClient):
        async def detect(self, image: bytes, targets: Any, *, detector: str | None = None) -> Any:
            await gate.wait()
            return await super().detect(image, targets, detector=detector)

    client = Slow(scene=moving)
    loc = make(executors, client)
    loc.submit(LocJob(t_ms=0, jpeg=frame(0), changed=True, targets=(TARGET,)))
    await asyncio.sleep(0.05)  # the worker is inside the slow call, photo 1 arrives meanwhile
    loc.submit(LocJob(t_ms=1000, jpeg=frame(1000), changed=True, targets=(TARGET,)))  # the new photo
    loc.submit(LocJob(t_ms=1200, jpeg=frame(1200), changed=False, targets=(TARGET,)))  # same photo, held
    gate.set()
    for _ in range(100):
        await asyncio.sleep(0.01)
        if loc.stats.processed == 2:
            break
    assert loc.stats.processed == 2
    assert loc.stats.cache_hits == 0  # not a reused result
    assert loc.stats.detect_calls == 2
    await loc.close()


async def test_unchanged_frames_reuse_the_last_result(executors: Executors) -> None:
    client = FakePerceptionClient(scene=moving)
    loc = make(executors, client)
    await process(loc, LocJob(t_ms=0, jpeg=frame(0), changed=True, targets=(TARGET,)))
    calls = len(client.calls)
    await process(loc, LocJob(t_ms=1000, jpeg=frame(1000), changed=False, targets=(TARGET,)))
    assert len(client.calls) == calls
    assert loc.stats.cache_hits == 1
    beat = loc.beat_loc("a1", 1000)
    assert beat is not None
    assert beat.t_ms == 1000
    assert loc.count_for("a1", 1000) == 1
    await loc.close()


async def test_without_a_detector_heatmap_boxes_are_used(executors: Executors) -> None:
    client = FakePerceptionClient(detector=False)
    loc = make(executors, client)
    await process(loc, LocJob(t_ms=0, jpeg=frame(0), changed=True, targets=(TARGET,)))
    beat = loc.beat_loc("a1", 0)
    assert beat is not None
    assert beat.source == "heatmap"
    assert (beat.tracks, beat.count) == ([], None)
    assert beat.boxes  # components of the fake grid
    assert (beat.w, beat.h) == (4, 4)
    assert loc.problem is not None
    assert "no detector" in loc.problem
    assert loc.count_for("a1", 0) is None
    assert not [c for c in client.calls if c[0] == "detect"]
    await loc.close()


async def test_endpoint_down_pauses_then_recovers(executors: Executors) -> None:
    clock = FakeClock()
    client = FakePerceptionClient(scene=moving)
    loc = make(executors, client, clock=clock, config=LocalizationConfig(retry_after_s=5.0))
    client.down = True
    await process(loc, LocJob(t_ms=0, jpeg=frame(0), changed=True, targets=(TARGET,)))
    assert loc.stats.failures == 1
    assert loc.problem is not None
    assert "unavailable" in loc.problem
    assert loc.beat_loc("a1", 0) is None
    client.down = False
    await process(loc, LocJob(t_ms=200, jpeg=frame(200), changed=True, targets=(TARGET,)))
    assert loc.beat_loc("a1", 200) is None  # still waiting out retry_after_s
    clock.advance(6.0)
    await process(loc, LocJob(t_ms=400, jpeg=frame(400), changed=True, targets=(TARGET,)))
    assert loc.beat_loc("a1", 400) is not None
    assert loc.problem is None
    await loc.close()


async def test_not_configured(executors: Executors) -> None:
    loc = Localizer(lambda: None, run_id="r1", executors=executors, clock=FakeClock())
    loc.start()
    await process(loc, LocJob(t_ms=0, jpeg=frame(0), changed=True, targets=(TARGET,)))
    assert loc.problem == "perception endpoint not configured: no localization"
    await loc.close()


async def test_counts_are_fresh_or_nothing(executors: Executors) -> None:
    def three(jpeg: bytes, target: str) -> list[ScoredBox]:
        return [ScoredBox(box=(0.1 * i, 0.1, 0.1 * i + 0.05, 0.2), score=0.9) for i in range(3)] + [
            ScoredBox(box=(0.8, 0.8, 0.9, 0.9), score=0.2)  # boxed, below the count threshold
        ]

    loc = make(executors, FakePerceptionClient(scene=three))
    await process(loc, LocJob(t_ms=1000, jpeg=frame(1000), changed=True, targets=(TARGET,)))
    assert loc.count_for("a1", 1000) == 3
    assert loc.count_for("a1", 2900) == 3
    assert loc.count_for("a1", 3100) is None  # older than count_max_age_s
    assert loc.count_for("a1", 500) is None  # from the future
    assert loc.count_for("a1", 1000, "vlm") is None
    assert loc.count_for("other", 1000) is None
    beat = loc.beat_loc("a1", 1000)
    assert beat is not None
    assert len(beat.tracks) == 3  # the 0.2 box is below the tracker's birth score too
    assert loc.beat_loc("a1", 3500) is None  # too old to show
    await loc.close()


async def test_small_targets_get_the_zoomed_grid(executors: Executors) -> None:
    loc = make(executors, FakePerceptionClient(scene=moving))
    small = LocTarget(ask_id="a1", target="a bird", small=True)
    await process(loc, LocJob(t_ms=0, jpeg=frame(0), changed=True, targets=(small,)))
    beat = loc.beat_loc("a1", 0)
    assert beat is not None
    assert (beat.w, beat.h) == (8, 8)
    await loc.close()


async def test_rows_are_written_in_batches_and_replays_do_not_break_it(executors: Executors) -> None:
    store = InMemoryStore()
    stream, asks = stream_and_asks((RED,))
    await seed(store, stream, asks)
    run = new_run(stream)
    async with store.unit_of_work() as uow:
        await uow.runs.add(run)
        await uow.commit()
    target = LocTarget(ask_id=asks[0].id, target="a red square")
    cfg = LocalizationConfig(flush_rows=3, flush_interval_s=60)
    loc = Localizer(lambda: FakePerceptionClient(scene=moving), run_id=run.id, executors=executors,
                    clock=FakeClock(), store=store, config=cfg)  # fmt: skip
    loc.start()
    for t in range(0, 2000, 200):  # detections at 0, 600, 1200, 1800: four rows
        await process(loc, LocJob(t_ms=t, jpeg=frame(t), changed=True, targets=(target,)))
    rows: list[Localization] = await read_all(store, lambda u: u.localizations.list_for_run(run.id))
    assert [r.t_media_ms for r in rows] == [0, 600, 1200]  # one batch of three so far
    await loc.close()
    rows = await read_all(store, lambda u: u.localizations.list_for_run(run.id))
    assert [r.t_media_ms for r in rows] == [0, 600, 1200, 1800]
    assert all(r.count == 1 and len(r.tracks) == 1 and r.tracks[0].id == 1 for r in rows)
    assert loc.stats.rows_written == 4
    # a replay of the same frames: the rows exist; they are dropped one by one, counted
    again = Localizer(lambda: FakePerceptionClient(scene=moving), run_id=run.id, executors=executors,
                      clock=FakeClock(), store=store, config=cfg)  # fmt: skip
    again.start()
    await process(again, LocJob(t_ms=0, jpeg=frame(0), changed=True, targets=(target,)))
    await again.close()
    assert again.stats.rows_dropped == 1
    assert len(await read_all(store, lambda u: u.localizations.list_for_run(run.id))) == 4


def test_config_is_checked() -> None:
    with pytest.raises(ValueError, match="detect_hz"):
        LocalizationConfig(detect_hz=0)
    with pytest.raises(ValueError, match="flush_rows"):
        LocalizationConfig(flush_rows=10, max_buffer=5)


# --- the runtime hook ---------------------------------------------------------------------


def red_scene(jpeg: bytes, target: str) -> list[ScoredBox]:
    """The detector sees the red square when it is there; it always counts 2 white boxes."""
    red, _ = truth_of(jpeg)
    if "red" in target:
        return [ScoredBox(box=(0.125, 0.167, 0.375, 0.5), score=0.95)] if red else []
    return [ScoredBox(box=(0.06 + 0.2 * i, 0.7, 0.16 + 0.2 * i, 0.83), score=0.8) for i in range(2)]


async def run_with_perception(
    executors: Executors, client: FakePerceptionClient, specs: tuple[AskSpec, ...]
) -> tuple[StreamRuntime, list[Beat], InMemoryStore, list[str]]:
    store = InMemoryStore()
    stream, asks = stream_and_asks(specs)
    await seed(store, stream, asks)
    bus = InMemoryEventBus()
    deps = make_deps(TruthBackend(), executors=executors, store=store, bus=bus, perception=lambda: client)
    run = new_run(stream, RunMode.LIVE)
    beats = bus.subscribe(beat_topic(run.id), maxsize=10_000)
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=run,
        asks=runtime_asks(asks),
        source_factory=lambda start: ListSource(scene_frames(), start_ms=start, live=True, interval_s=0.03),
        deps=deps,
        config=FAST_CONFIG,
    )
    await runtime.start()
    await asyncio.wait_for(runtime.wait(), 60)
    out = []
    while beats._queue:
        out.append(beats._queue.popleft())
    return runtime, out, store, [a.id for a in asks]


RED_T = RED.model_copy(update={"target": "a red square"})
BOXES_T = BOXES.model_copy(update={"target": "a white box"})


async def test_runtime_publishes_boxes_tracks_and_counts(executors: Executors) -> None:
    client = FakePerceptionClient(scene=red_scene)
    runtime, beats, store, (red_id, boxes_id) = await run_with_perception(executors, client, (RED_T, BOXES_T))
    red_locs = [(b.t_ms, loc) for b in beats for loc in b.loc if loc.ask_id == red_id]
    assert red_locs
    assert all(red_on(t) or red_on(t - 800) for t, _ in red_locs)  # only while the ask is ON (debounced)
    ids = {tr.id for _, loc in red_locs for tr in loc.tracks}
    assert ids == {1}  # one square, one stable id
    box_locs = [loc for b in beats for loc in b.loc if loc.ask_id == boxes_id]
    assert box_locs
    assert all(loc.count == 2 for loc in box_locs)
    stats = runtime.status().stats
    assert stats["loc_processed"] > 0
    assert stats["loc_detect_calls"] > 0
    rows = await read_all(store, lambda u: u.localizations.list_for_run(runtime.run_id))
    assert {r.ask_id for r in rows} == {red_id, boxes_id}
    assert all(r.count == 2 for r in rows if r.ask_id == boxes_id)
    # count asks: the detector count drives the state; the VLM answer is stored next to it
    decisions = await read_all(store, lambda u: u.decisions.in_range(runtime.run_id))
    late = [d for d in decisions if d.ask_id == boxes_id and d.t_media_ms >= 6000]
    assert late
    assert {d.state for d in late} == {"2"}
    assert {d.answer for d in late if not d.carried} == {"3"}  # what the VLM saw


async def test_runtime_asks_the_detector_for_one_instance_of_a_counted_plural(executors: Executors) -> None:
    client = FakePerceptionClient(scene=red_scene)
    plural = BOXES.model_copy(update={"target": "white boxes"})
    await run_with_perception(executors, client, (plural,))
    seen = {targets for _, targets in client.detect_calls}
    assert seen == {("white box",)}


async def test_runtime_count_source_vlm_keeps_the_vlm_state(executors: Executors) -> None:
    client = FakePerceptionClient(scene=red_scene)
    vlm = BOXES_T.model_copy(update={"localize": Localize(count_source="vlm", heatmap=False)})
    runtime, _, store, (boxes_id,) = await run_with_perception(executors, client, (vlm,))
    decisions = await read_all(store, lambda u: u.decisions.in_range(runtime.run_id))
    late = [d for d in decisions if d.ask_id == boxes_id and d.t_media_ms >= 6000]
    assert {d.state for d in late} == {"3"}


async def test_runtime_without_a_detector_runs_degraded_with_heatmap_boxes(executors: Executors) -> None:
    client = FakePerceptionClient(detector=False)
    runtime, beats, _, _ = await run_with_perception(executors, client, (RED_T,))
    locs: list[BeatLocalization] = [loc for b in beats for loc in b.loc]
    assert locs
    assert all(loc.source == "heatmap" and loc.tracks == [] and loc.count is None for loc in locs)
    assert runtime.state is Lifecycle.STOPPED
    assert runtime.localizer is not None
    assert runtime.localizer.problem is not None


async def test_no_localizer_without_targets_or_perception(executors: Executors) -> None:
    deps = make_deps(TruthBackend(), executors=executors, perception=FakePerceptionClient)
    stream, asks = stream_and_asks((RED,))
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=new_run(stream),
        asks=runtime_asks(asks),
        source_factory=lambda s: ListSource([]),
        deps=deps,
    )
    assert runtime.localizer is None


def test_detector_counts_map_onto_the_ask_options() -> None:
    assert _count_option(BOXES, 2) == "2"
    assert _count_option(BOXES, 9) == "4"  # options 0..4: the highest at or below
    capped = BOXES.model_copy(
        update={"options": [*BOXES.options[:3], BOXES.options[3].model_copy(update={"key": "11_plus"})]}
    )
    assert _count_option(capped, 30) == "11_plus"
    assert _count_option(capped, 1) == "1"


async def test_a_slow_perception_call_does_not_slow_the_beats(executors: Executors) -> None:
    """Part of the capacity finding: the heatmap/detector call of an ask that locates a target
    runs beside the beat (latest wins), so it never lowers the reading rate or counts as a
    loss of the model."""

    class Slow(FakePerceptionClient):
        async def detect(self, image: bytes, targets: Any, *, detector: str | None = None) -> Any:
            await asyncio.sleep(0.4)
            return await super().detect(image, targets, detector=detector)

    runtime, _, _, _ = await run_with_perception(executors, Slow(scene=red_scene), (RED_T,))
    assert runtime.stats.beats == len(scene_frames())  # every frame went through the beat stage
    assert runtime.stats.dropped_beats == 0
    assert runtime.stats.failed_beats == 0
    assert runtime.status().limited_by != "model"


class NoHeat(FakePerceptionClient):
    """The heatmap model cannot be loaded; the detector is fine."""

    no_heat = True

    async def heatmaps(self, *args: Any, **kw: Any) -> Any:
        if self.no_heat:
            raise InferenceUnavailable("the model could not be loaded")
        return await super().heatmaps(*args, **kw)


async def test_a_failing_heatmap_model_does_not_take_the_boxes_away(executors: Executors) -> None:
    clock = FakeClock()
    client = NoHeat(scene=moving)
    loc = make(executors, client, clock=clock, config=LocalizationConfig(retry_after_s=5.0, detect_hz=5.0))
    for t_ms in (0, 400, 800):
        await process(loc, LocJob(t_ms=t_ms, jpeg=frame(t_ms), changed=True, targets=(TARGET,)))
        beat = loc.beat_loc("a1", t_ms)
        assert beat is not None
        assert beat.boxes
    assert loc.stats.detect_calls == 3
    assert loc.stats.heatmap_calls == 1  # then it waits out retry_after_s
    assert loc.problem is not None
    assert "heatmaps unavailable" in loc.problem
    client.no_heat = False
    clock.advance(6.0)
    await process(loc, LocJob(t_ms=1200, jpeg=frame(1200), changed=True, targets=(TARGET,)))
    beat = loc.beat_loc("a1", 1200)
    assert beat is not None
    assert beat.grid
    assert loc.problem is None
    await loc.close()


async def test_a_heatmap_that_failed_comes_back_on_a_still_scene(executors: Executors) -> None:
    """An unchanged frame reuses the last result, but one without its heatmap is not finished: only a
    new request makes perception load the model again."""
    clock = FakeClock()
    client = NoHeat(scene=moving)
    loc = make(executors, client, clock=clock, config=LocalizationConfig(retry_after_s=5.0, detect_hz=5.0))
    late = LocTarget(ask_id="a2", target="a fox")  # its ask turns positive while heatmaps are paused

    async def still(t_ms: int, *targets: LocTarget) -> None:
        await process(loc, LocJob(t_ms=t_ms, jpeg=frame(0), changed=False, targets=targets))

    await still(0, TARGET)
    await still(400, TARGET)
    await still(800, TARGET, late)
    assert loc.stats.heatmap_calls == 1  # the pause lasts retry_after_s
    client.no_heat = False
    clock.advance(6.0)
    await still(1200, TARGET, late)
    assert loc.stats.heatmap_calls == 2
    assert loc.problem is None
    for ask_id in ("a1", "a2"):
        beat = loc.beat_loc(ask_id, 1200)
        assert beat is not None
        assert (beat.w, beat.h) != (1, 1)
    hits = loc.stats.cache_hits
    await still(1600, TARGET, late)
    assert (loc.stats.cache_hits, loc.stats.heatmap_calls) == (hits + 1, 2)  # and is reused again
    await loc.close()


async def test_a_scene_whose_call_failed_is_located_when_perception_is_back(executors: Executors) -> None:
    """The same for the whole call: the new scene stands still, and kept the last scene's boxes."""
    clock = FakeClock()
    client = FakePerceptionClient(scene=moving)
    loc = make(executors, client, clock=clock, config=LocalizationConfig(retry_after_s=5.0, detect_hz=5.0))
    await process(loc, LocJob(t_ms=0, jpeg=frame(0), changed=True, targets=(TARGET,)))
    detect = client.detect

    async def down(*args: Any, **kw: Any) -> Any:
        raise InferenceUnavailable("perception is restarting")

    client.detect = down  # type: ignore[method-assign]
    await process(loc, LocJob(t_ms=5000, jpeg=frame(5000), changed=True, targets=(TARGET,)))
    client.detect = detect  # type: ignore[method-assign]
    clock.advance(6.0)
    await process(loc, LocJob(t_ms=5400, jpeg=frame(5000), changed=False, targets=(TARGET,)))
    beat = loc.beat_loc("a1", 5400)
    assert beat is not None
    assert not beat.boxes  # not the last scene's box; the new one is a track from its second look on
    assert loc.stats.detect_calls == 3
    assert loc.problem is None
    await loc.close()


async def test_the_heatmap_note_does_not_come_and_go_while_heatmaps_fail(executors: Executors) -> None:
    clock = FakeClock()
    client = NoHeat(scene=moving)
    loc = make(executors, client, clock=clock)
    problems: list[str | None] = []

    async def run(beats: range, target: LocTarget) -> None:
        for i in beats:  # five frames a second of a moving scene
            clock.advance(0.2)
            job = LocJob(t_ms=i * 200, jpeg=frame(i * 10), changed=True, targets=(target,))
            await process(loc, job)
            if not problems or loc.problem != problems[-1]:
                problems.append(loc.problem)

    await run(range(400), TARGET)  # 80 s: the capabilities are read again every 30 s
    assert problems == ["heatmaps unavailable: the model could not be loaded"]
    await run(range(400, 402), LocTarget(ask_id="a1", target="a deer", heatmap=False))
    assert loc.problem is None  # nobody wants one any more
    await loc.close()
