"""services/localization.py on a scene the change gate calls unchanged while it does change.

Seen on the demo clip of a front door (448 px frames, 5 fps): a person walks up at 59 s and
stays, but the change gate (a 32 x 32 grey thumbnail against the last evaluated frame) never
calls a frame changed, because the person covers a few thumbnail pixels. The localizer reused
its count from the empty scene of the first second and stamped it as fresh on every frame, so
the count ask's state stayed 0 to the end of the clip (and on a 215 s loop of the same scene)
while the language model read 1 on every beat; the second detector, asked by hand on those
frames, counted 1 on every one. A second-detector count that did come back was dropped as
"stale" because the reused one had been stamped with a later time.

Drawn frames (exact logic only); the frame bytes carry the media time, the fake detectors put
a person there from 59 s: SAM 3 at 0.9 (counted), OWLv2 at 0.31 (under its count threshold),
as the detectors answered on the real frames.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from openspan03.adapters.perception.fake import FakePerceptionClient
from openspan03.clock import FakeClock
from openspan03.ports.perception import ScoredBox
from openspan03.services.executors import Executors
from openspan03.services.localization import LocalizationConfig, Localizer, LocJob, LocTarget

ARRIVES_MS = 59_000


@pytest.fixture
def executors() -> Iterator[Executors]:
    pools = Executors.create(image_threads=2, io_threads=1)
    yield pools
    pools.shutdown()


def frame(t_ms: int) -> bytes:
    return b"\xff\xd8\xff" + t_ms.to_bytes(4, "big")


def person(score: float) -> Callable[[bytes, str], list[ScoredBox]]:
    def scene(jpeg: bytes, target: str) -> list[ScoredBox]:
        t = int.from_bytes(jpeg[3:7], "big")
        return [ScoredBox(box=(0.40, 0.54, 0.46, 0.79), score=score)] if t >= ARRIVES_MS else []

    return scene


COUNT = LocTarget(ask_id="c1", target="person", count=True)


def client(**kw: Any) -> FakePerceptionClient:
    kw.setdefault("scene", person(0.31))
    kw.setdefault("extra", ("sam3",))
    kw.setdefault("scenes", {"sam3": person(0.9)})
    return FakePerceptionClient(**kw)


def make(executors: Executors, c: FakePerceptionClient, **cfg: Any) -> Localizer:
    loc = Localizer(
        lambda: c, run_id="r1", executors=executors, clock=FakeClock(), config=LocalizationConfig(**cfg)
    )
    loc.start()
    return loc


async def play(loc: Localizer, until_ms: int, *, changed_at: tuple[int, ...] = (0,)) -> None:
    """5 fps from 0 to until_ms; the gate calls only `changed_at` changed. The runtime's order:
    note the beat, read the count, submit the frame."""
    for t in range(0, until_ms + 1, 200):
        loc.note_beat(t)
        loc.processed_event.clear()
        loc.submit(LocJob(t_ms=t, jpeg=frame(t), changed=t in changed_at, targets=(COUNT,)))
        await asyncio.wait_for(loc.processed_event.wait(), 5)
        await asyncio.sleep(0.002)  # let the second detector's worker run
    await asyncio.sleep(0.05)


async def test_a_person_who_arrives_on_an_unchanged_scene_is_counted(executors: Executors) -> None:
    """The recorded case: changed only at the first frame; the count must follow by 64 s."""
    c = client()
    loc = make(executors, c)
    await play(loc, 64_000)
    assert loc.count_for("c1", 64_000) == 1
    await loc.close()


async def test_the_count_before_the_arrival_stays_zero(executors: Executors) -> None:
    c = client()
    loc = make(executors, c)
    await play(loc, 58_000)
    assert loc.count_for("c1", 58_000) == 0
    await loc.close()


async def test_a_reused_count_is_never_older_than_its_age_limit(executors: Executors) -> None:
    """The detectors look again at their own cadence even when the gate sees no change, so a
    count that drives the state comes from a frame at most about the age limit old."""
    c = client()
    loc = make(executors, c)
    await play(loc, 20_000)
    owl = [n for n, _ in c.detect_calls].count("fake")
    sam = [n for n, _ in c.detect_calls].count("sam3")
    assert 9 <= owl <= 11  # every 2 s (the count age limit), not once
    assert 9 <= sam <= 11  # SAM 3 at count_hz (0.5 Hz)
    st = loc._asks["c1"]
    assert st.last_detect_ms is not None
    assert 20_000 - st.last_detect_ms <= 2_000
    await loc.close()


async def test_a_still_scene_without_count_asks_is_not_detected_again(executors: Executors) -> None:
    """Only count asks are refreshed: a yes/no ask's boxes on an unchanged scene stay reused."""
    c = client()
    loc = make(executors, c)
    box = LocTarget(ask_id="b1", target="person")
    for t in range(0, 10_001, 200):
        loc.processed_event.clear()
        loc.submit(LocJob(t_ms=t, jpeg=frame(t), changed=t == 0, targets=(box,)))
        await asyncio.wait_for(loc.processed_event.wait(), 5)
    assert [n for n, _ in c.detect_calls] == ["fake"]
    await loc.close()


async def test_a_second_detector_count_that_arrives_after_reused_frames_is_kept(
    executors: Executors,
) -> None:
    """A SAM 3 count of frame t is kept when the frames after t only reused the result; it is
    dropped only when a count of a later frame is in already."""
    c = client()
    loc = make(executors, c)
    await play(loc, 1_000)
    job = LocJob(t_ms=600, jpeg=frame(ARRIVES_MS), changed=True, targets=(COUNT,))  # a person
    await loc._count_once(job, (COUNT,))
    assert loc.stats.second_stale == 0
    assert loc.count_for("c1", 1_000) == 1
    newer = LocJob(t_ms=1_000, jpeg=frame(0), changed=True, targets=(COUNT,))
    await loc._count_once(newer, (COUNT,))
    older = LocJob(t_ms=800, jpeg=frame(ARRIVES_MS), changed=True, targets=(COUNT,))
    await loc._count_once(older, (COUNT,))
    assert loc.stats.second_stale == 1  # a count of a later frame (1000) is in already
    assert loc.count_for("c1", 1_000) == 0
    await loc.close()


def shop(jpeg: bytes, target: str) -> list[ScoredBox]:
    """The shop clip: two people from 33 s to 52 s, then an empty room (SAM 3 by hand: 2, then 0)."""
    t = int.from_bytes(jpeg[3:7], "big")
    if 33_000 <= t < 53_000:
        return [ScoredBox(box=(0.2 * i, 0.3, 0.2 * i + 0.1, 0.8), score=0.95) for i in (1, 2)]
    return []


async def test_people_who_leave_a_room_the_gate_calls_unchanged_are_counted_out(executors: Executors) -> None:
    """The recorded shop run on 1.1.0: the gate called frames changed only while the people moved
    (here 44 to 52 s); after they left nothing changed for it, and the count stayed at the last
    reused value to the end. Now it is 0 within the age limit of their leaving."""
    c = client(scene=lambda j, t: [], scenes={"sam3": shop})
    loc = make(executors, c)
    await play(loc, 90_000, changed_at=tuple(range(44_000, 52_001, 200)))
    states = loc._asks["c1"]
    assert states.second_frame_ms is not None
    assert states.second_frame_ms >= 86_000  # counted again on recent frames, not frozen at 52 s
    assert loc.count_for("c1", 90_000) == 0
    await loc.close()


async def test_the_person_leaving_an_unchanged_scene_is_followed_too(executors: Executors) -> None:
    c = client()
    loc = make(executors, c)
    await play(loc, 62_000)
    assert loc.count_for("c1", 62_000) == 1
    c.scenes["sam3"] = lambda j, t: []  # gone, and the gate still sees nothing
    for t in range(62_200, 68_001, 200):
        loc.note_beat(t)
        loc.processed_event.clear()
        loc.submit(LocJob(t_ms=t, jpeg=frame(t), changed=False, targets=(COUNT,)))
        await asyncio.wait_for(loc.processed_event.wait(), 5)
        await asyncio.sleep(0.002)
    await asyncio.sleep(0.05)
    assert loc.count_for("c1", 68_000) == 0
    await loc.close()
