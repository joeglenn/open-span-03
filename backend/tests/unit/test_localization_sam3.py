"""services/localization.py with a second detector (SAM 3): counts at a slower cadence
off the box path, confirmation before alerts, SAM 3 as the only detector, and every
degraded case (fake perception client; drawn frames: exact routing logic only)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator
from typing import Any

import pytest

from openspan03.adapters.perception.fake import FakePerceptionClient
from openspan03.clock import FakeClock
from openspan03.ports.perception import ScoredBox
from openspan03.services.executors import Executors
from openspan03.services.localization import LocalizationConfig, Localizer, LocJob, LocTarget


@pytest.fixture
def executors() -> Iterator[Executors]:
    pools = Executors.create(image_threads=2, io_threads=1)
    yield pools
    pools.shutdown()


def frame(t_ms: int) -> bytes:
    return b"\xff\xd8\xff" + t_ms.to_bytes(4, "big")


def boxes(n: int, score: float = 0.9) -> list[ScoredBox]:
    return [ScoredBox(box=(0.1 * i, 0.1, 0.1 * i + 0.05, 0.2), score=score) for i in range(n)]


def owl_three(jpeg: bytes, target: str) -> list[ScoredBox]:
    return boxes(3)


def sam_five(jpeg: bytes, target: str) -> list[ScoredBox]:
    return boxes(5)


COUNT = LocTarget(ask_id="c1", target="sheep", count=True)
BOOL = LocTarget(ask_id="b1", target="a person")


def client(**kw: Any) -> FakePerceptionClient:
    kw.setdefault("scene", owl_three)
    kw.setdefault("extra", ("sam3",))
    kw.setdefault("scenes", {"sam3": sam_five})
    return FakePerceptionClient(**kw)


def make(executors: Executors, c: FakePerceptionClient | None, **cfg: Any) -> Localizer:
    loc = Localizer(
        lambda: c, run_id="r1", executors=executors, clock=FakeClock(), config=LocalizationConfig(**cfg)
    )
    loc.start()
    return loc


async def step(loc: Localizer, t_ms: int, *targets: LocTarget, changed: bool = True) -> None:
    loc.processed_event.clear()
    loc.submit(LocJob(t_ms=t_ms, jpeg=frame(t_ms), changed=changed, targets=targets))
    await asyncio.wait_for(loc.processed_event.wait(), 5)


async def test_count_asks_get_sam3_counts_at_their_own_cadence(executors: Executors) -> None:
    c = client()
    loc = make(executors, c)
    for t in range(0, 4200, 200):  # 5 fps for 4.2 s
        await step(loc, t, COUNT, BOOL)
        await asyncio.sleep(0.001)
    await asyncio.sleep(0.05)
    sam_calls = [targets for name, targets in c.detect_calls if name == "sam3"]
    owl_calls = [targets for name, targets in c.detect_calls if name == "fake"]
    assert len(owl_calls) == 7  # boxes: the default detector at 2 Hz (every 600 ms at 5 fps)
    assert len(sam_calls) == 3  # counts: SAM 3 at 0.5 Hz (0, 2000, 4000 ms), count ask only
    assert all(targets == ("sheep",) for targets in sam_calls)
    assert loc.count_for("c1", 4200) == 5  # SAM 3's count drives the count ask
    beat = loc.beat_loc("c1", 4000)
    assert beat is not None
    assert beat.count == 5
    assert len(beat.tracks) == 3  # boxes and tracks stay OWLv2's
    assert loc.stats.second_calls == 3
    assert loc.second_problem is None
    await loc.close()


async def test_a_count_ask_is_learnt_from_count_for(executors: Executors) -> None:
    c = client()
    loc = make(executors, c)
    plain = LocTarget(ask_id="c1", target="sheep")  # the runtime does not say it is a count ask
    await step(loc, 0, plain)
    assert loc.count_for("c1", 0) == 3  # from OWLv2; marks c1 as a count ask
    await step(loc, 2000, plain)
    await asyncio.sleep(0.05)
    assert [n for n, _ in c.detect_calls].count("sam3") == 1
    assert loc.count_for("c1", 2000) == 5
    await loc.close()


async def test_a_slow_sam3_never_holds_up_boxes(executors: Executors) -> None:
    c = client(delays={"sam3": 0.4})
    loc = make(executors, c, count_hz=5.0)
    t0 = time.perf_counter()
    for t in range(0, 2000, 200):
        await step(loc, t, COUNT)
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.4  # ten frames localized while the first SAM 3 call still runs
    assert loc.count_for("c1", 1800) == 3  # OWLv2's count meanwhile
    assert loc.stats.second_skipped >= 5  # latest wins: older count jobs were replaced
    await asyncio.sleep(0.9)
    assert loc.stats.second_calls == 2  # the first and the newest frame only
    assert loc.count_for("c1", 1800) == 5
    await loc.close()


async def test_stale_sam3_results_are_dropped(executors: Executors) -> None:
    c = client()
    loc = make(executors, c)
    await step(loc, 4000, COUNT)
    await asyncio.sleep(0.02)
    assert loc._asks["c1"].second_count_ms == 4000
    old = LocJob(t_ms=1000, jpeg=frame(1000), changed=True, targets=(COUNT,))
    c.scenes["sam3"] = lambda j, t: boxes(1)
    await loc._count_once(old, (COUNT,))
    assert loc.stats.second_stale == 1
    assert loc.count_for("c1", 4000) == 5
    await loc.close()


async def test_old_sam3_counts_stop_driving_and_owl_takes_over(executors: Executors) -> None:
    c = client()
    loc = make(executors, c, count_max_age_second_s=3.0)
    await step(loc, 0, COUNT)
    await asyncio.sleep(0.02)
    assert loc.count_for("c1", 0) == 5
    c.extra = ()  # SAM 3 goes away; the next health read notices
    loc._health_at = None
    for t in (1000, 2000, 3000, 3600):
        await step(loc, t, COUNT)
    assert loc.count_for("c1", 3000) == 5  # 3 s old: still fresh
    assert loc.count_for("c1", 3600) == 3  # older than 3 s: OWLv2's
    assert loc.second_problem is not None
    assert "does not offer sam3" in loc.second_problem
    await loc.close()


async def test_without_sam3_counts_come_from_the_default_detector(executors: Executors) -> None:
    c = client(extra=())
    loc = make(executors, c)
    for t in range(0, 3000, 500):
        await step(loc, t, COUNT)
    await asyncio.sleep(0.02)
    assert {n for n, _ in c.detect_calls} == {"fake"}
    assert loc.count_for("c1", 2500) == 3
    assert loc.second_problem == "perception does not offer sam3: using the default detector"
    await loc.close()


async def test_a_failing_sam3_pauses_and_falls_back(executors: Executors) -> None:
    c = client(broken=("sam3",))
    loc = make(executors, c)
    await step(loc, 0, COUNT)
    await asyncio.sleep(0.02)
    assert loc.stats.second_failures == 1
    assert loc.second_problem is not None
    assert "sam3 unavailable" in loc.second_problem
    assert loc.count_for("c1", 0) == 3
    assert loc.problem is None  # boxes are unaffected
    await step(loc, 2000, COUNT)  # within retry_after_s (FakeClock does not move): no call
    await asyncio.sleep(0.02)
    assert [n for n, _ in c.detect_calls].count("sam3") == 1
    c.broken.clear()
    loc._clock.advance(10)  # type: ignore[attr-defined]
    await step(loc, 4000, COUNT)
    await asyncio.sleep(0.02)
    assert loc.count_for("c1", 4000) == 5
    assert loc.second_problem is None
    await loc.close()


async def test_sam3_as_the_only_detector(executors: Executors) -> None:
    c = client()
    loc = make(executors, c, box_detector="sam3")
    for t in range(0, 2200, 200):
        await step(loc, t, COUNT, BOOL)
    await asyncio.sleep(0.02)
    assert {n for n, _ in c.detect_calls} == {"sam3"}
    assert loc.stats.second_calls == 0  # SAM 3 already counts on every detection
    beat = loc.beat_loc("c1", 2000)
    assert beat is not None
    assert (beat.count, len(beat.tracks)) == (5, 5)
    assert loc.count_for("c1", 2000) == 5
    assert loc._tracker_cfg.high_score == pytest.approx(0.6)  # SAM 3's thresholds
    assert loc._tracker_cfg.low_score == pytest.approx(0.5)
    await loc.close()


async def test_sam3_only_falls_back_when_not_offered(executors: Executors) -> None:
    c = client(extra=())
    loc = make(executors, c, box_detector="sam3")
    await step(loc, 0, COUNT)
    assert {n for n, _ in c.detect_calls} == {"fake"}
    assert loc.second_problem is not None
    assert loc.count_for("c1", 0) == 3
    await loc.close()


# --- confirmation before an alert ------------------------------------------------------------


async def test_confirm_says_present_or_absent(executors: Executors) -> None:
    def person_only(jpeg: bytes, target: str) -> list[ScoredBox]:
        return boxes(1, 0.8) if "person" in target else boxes(1, 0.3)  # 0.3 < SAM 3's 0.5

    c = client(scenes={"sam3": person_only})
    loc = make(executors, c)
    yes = await loc.confirm("b1", "a person", frame(0), 0)
    assert (yes.present, yes.detector) == (True, "sam3")
    assert yes.presence == pytest.approx(0.8)
    assert len(yes.boxes) == 1
    no = await loc.confirm("b1", "a dog", frame(0), 0)
    assert no.present is False
    assert no.max_score == pytest.approx(0.3)
    assert loc.stats.confirm_calls == 2
    assert loc.stats.confirm_unknown == 0
    await loc.close()


@pytest.mark.parametrize(
    ("kw", "cfg", "reason"),
    [
        ({"extra": ()}, {}, "does not offer sam3"),
        ({}, {"confirm_detector": None}, "confirmation is off"),
        ({"broken": ("sam3",)}, {}, "failed to load"),
    ],
)
async def test_confirm_is_unknown_when_it_cannot_check(
    executors: Executors, kw: dict[str, Any], cfg: dict[str, Any], reason: str
) -> None:
    loc = make(executors, client(**kw), **cfg)
    res = await loc.confirm("b1", "a person", frame(0), 0)
    assert res.present is None
    assert reason in res.reason
    assert loc.stats.confirm_unknown == 1
    await loc.close()


async def test_confirm_is_bounded_in_time(executors: Executors) -> None:
    loc = make(executors, client(delays={"sam3": 5.0}), confirm_timeout_s=0.1)
    t0 = time.perf_counter()
    res = await loc.confirm("b1", "a person", frame(0), 0)
    assert time.perf_counter() - t0 < 1.0
    assert res.present is None
    assert "did not answer within 0.1 s" in res.reason
    await loc.close()


async def test_confirm_without_an_endpoint(executors: Executors) -> None:
    loc = make(executors, None)
    res = await loc.confirm("b1", "a person", frame(0), 0)
    assert (res.present, res.reason) == (None, "perception endpoint not configured")
    await loc.close()


async def test_confirm_does_not_block_the_event_loop(executors: Executors) -> None:
    loc = make(executors, client(delays={"sam3": 0.3}))
    task = asyncio.create_task(loc.confirm("b1", "a person", frame(0), 0))
    gaps = []
    last = time.perf_counter()
    while not task.done():
        await asyncio.sleep(0.01)
        now = time.perf_counter()
        gaps.append(now - last)
        last = now
    assert max(gaps) < 0.1
    assert (await task).present is True
    await loc.close()


def test_second_detector_config_is_checked() -> None:
    with pytest.raises(ValueError, match="count_hz"):
        LocalizationConfig(count_hz=0)
    with pytest.raises(ValueError, match="confirm_timeout_s"):
        LocalizationConfig(confirm_timeout_s=0)
    cfg = LocalizationConfig()
    assert (cfg.box_detector, cfg.count_detector, cfg.confirm_detector) == (None, "sam3", "sam3")
    assert cfg.count_hz == 0.5
