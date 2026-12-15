"""An edited ask must not keep its old location state (review 2, finding 13)."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator

import pytest

from openspan03.adapters.perception.fake import FakePerceptionClient
from openspan03.clock import FakeClock
from openspan03.ports.perception import ScoredBox
from openspan03.services.executors import Executors
from openspan03.services.localization import Localizer, LocJob, LocTarget


@pytest.fixture
def executors() -> Iterator[Executors]:
    pools = Executors.create(image_threads=2, io_threads=1)
    yield pools
    pools.shutdown()


def frame(t_ms: int) -> bytes:
    return b"\xff\xd8\xff" + t_ms.to_bytes(4, "big")


def scene(jpeg: bytes, target: str) -> list[ScoredBox]:
    n = 3 if "deer" in target else 1
    return [ScoredBox(box=(0.1 * i, 0.1, 0.1 * i + 0.05, 0.2), score=0.9) for i in range(n)]


def make(executors: Executors, client: FakePerceptionClient) -> Localizer:
    loc = Localizer(lambda: client, run_id="r1", executors=executors, clock=FakeClock())
    loc.start()
    return loc


async def step(loc: Localizer, t_ms: int, *targets: LocTarget) -> None:
    loc.processed_event.clear()
    loc.submit(LocJob(t_ms=t_ms, jpeg=frame(t_ms), changed=True, targets=targets))
    await asyncio.wait_for(loc.processed_event.wait(), 5)


async def test_a_new_target_does_not_inherit_the_old_tracks_and_count(executors: Executors) -> None:
    loc = make(executors, FakePerceptionClient(scene=scene))
    deer = LocTarget(ask_id="a1", target="deer", count=True)
    await step(loc, 0, deer)
    shown = loc.beat_loc("a1", 200)
    assert shown is not None
    assert len(shown.tracks) == 3
    assert loc.count_for("a1", 200) == 3
    # the ask is edited to count birds; the next frame is 200 ms later (the detector is not due)
    bird = LocTarget(ask_id="a1", target="bird", count=True)
    await step(loc, 200, bird)
    shown = loc.beat_loc("a1", 400)
    assert shown is None or len(shown.tracks) <= 1, "boxes of the old target still drawn"
    assert loc.count_for("a1", 400) in (None, 1), "the old target's count still drives the state"
    await loc.close()


async def test_a_former_count_ask_stops_getting_second_detector_calls(executors: Executors) -> None:
    client = FakePerceptionClient(scene=scene, extra=("sam3",), scenes={"sam3": scene})
    loc = make(executors, client)
    count = LocTarget(ask_id="a1", target="deer", count=True)
    await step(loc, 0, count)
    await asyncio.sleep(0.05)
    assert [n for n, _ in client.detect_calls].count("sam3") == 1
    plain = LocTarget(ask_id="a1", target="deer")  # edited into a yes/no ask on the same target
    for t in range(2000, 8200, 2000):
        await step(loc, t, plain)
        await asyncio.sleep(0.05)
    assert [n for n, _ in client.detect_calls].count("sam3") == 1, "a yes/no ask still gets count calls"
    await loc.close()


async def test_the_beat_that_sees_the_edit_first_does_not_read_the_old_result(executors: Executors) -> None:
    """The runtime reads results before it submits the frame, so the read itself must know
    the ask's phrase now."""
    loc = make(executors, FakePerceptionClient(scene=scene))
    await step(loc, 0, LocTarget(ask_id="a1", target="deer", count=True))
    assert loc.beat_loc("a1", 200, "deer") is not None
    assert loc.count_for("a1", 200, None, "deer") == 3
    assert loc.beat_loc("a1", 200, "bird") is None
    assert loc.count_for("a1", 200, None, "bird") is None
    await loc.close()
