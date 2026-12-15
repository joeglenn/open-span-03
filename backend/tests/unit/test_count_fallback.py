"""A count ask on a crowd: the detector's count against the language model's readout.

Seen on a real install (tools/acceptance's probe, backend/tests/live/test_count_readout_live.py):
on a crowded crossing the language model put 1.00 on "11_plus" at every picture size, while the
detector counted 1 (448 px), 3 (896 px) or 10 (1344 px) people and the ask answered "3". A count
drives its state from the detector when it has a fresh count. When the readout's top option is the
open-ended top bucket with high probability and the detector's count lands in another option,
the readout wins and the decision row says so (`state_source`).
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Iterator
from dataclasses import dataclass

import pytest

from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.adapters.perception.fake import FakePerceptionClient
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.domain.asks import AskOption, AskSpec, MedianAggregate
from openspan03.domain.models import RunMode
from openspan03.domain.readout import readout_from_logprobs
from openspan03.domain.tracker import OPEN_TOP_MIN_P, Reading, readout_overrides_detector
from openspan03.ports.inference import DecisionRequest, DecisionResult
from openspan03.services.executors import Executors
from openspan03.services.stream_runtime import StreamRuntime
from tests.runtime_support import (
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
from tests.unit.test_localization import red_scene

KEYS = [*(str(n) for n in range(11)), "11_plus"]
CROWD = AskSpec(
    kind="count",
    probe="How many people are visible in this frame?",
    options=[AskOption(label=chr(65 + i), key=k) for i, k in enumerate(KEYS)],
    cadence_hz=1.0,
    aggregate=MedianAggregate(window=3),
    target="white boxes",
)


def reading(key: str, p: float) -> Reading:
    rest = (1 - p) / (len(KEYS) - 1)
    return Reading(answer=key, confidence=p, probs={k: (p if k == key else rest) for k in KEYS})


def test_the_readout_wins_when_it_says_more_than_ten_and_the_detector_counted_fewer() -> None:
    assert readout_overrides_detector(CROWD, reading("11_plus", 0.99), reading("3", 1.0))
    assert readout_overrides_detector(CROWD, reading("11_plus", 0.96), reading("10", 1.0))


def test_the_threshold_is_the_one_the_probe_data_gave() -> None:
    """Probe on a crowd of dozens: 11_plus p = 1.00 at 448, 672, 896 and 1344 px and 0.96 with the
    options in the opposite order (the lowest seen). The limit sits under that, well over the
    mass a doubtful readout puts on a bucket."""
    assert OPEN_TOP_MIN_P == 0.9
    assert readout_overrides_detector(CROWD, reading("11_plus", 0.9), reading("2", 1.0))
    assert not readout_overrides_detector(CROWD, reading("11_plus", 0.89), reading("2", 1.0))


@pytest.mark.parametrize(
    ("vlm", "detector"),
    [
        (reading("3", 0.99), reading("2", 1.0)),  # ordinary small counts: the detector keeps driving
        (reading("5", 0.99), reading("5", 1.0)),
        (reading("10", 0.99), reading("4", 1.0)),  # 10 is not the open-ended bucket
        (reading("11_plus", 0.99), reading("11_plus", 1.0)),  # they agree
        (None, reading("2", 1.0)),  # no fresh readout
        (Reading(answer=None, confidence=0.0, probs={}), reading("2", 1.0)),  # the readout abstained
    ],
)
def test_ordinary_counts_are_left_to_the_detector(vlm: Reading | None, detector: Reading) -> None:
    assert not readout_overrides_detector(CROWD, vlm, detector)


def test_an_ask_without_an_open_ended_bucket_is_left_alone() -> None:
    small = CROWD.model_copy(update={"options": CROWD.options[:5]})
    assert not readout_overrides_detector(small, reading("4", 0.99), reading("2", 1.0))


# --- through the runtime ----------------------------------------------------------------------


@dataclass
class SaysCrowd(TruthBackend):
    """A language model that answers every count with `key` at probability `p`."""

    key: str = "11_plus"
    p: float = 0.97

    async def decide(self, request: DecisionRequest) -> DecisionResult:
        readouts = []
        for spec in request.asks:
            labels = spec.labels()
            want = next(o.label for o in spec.options if o.key == self.key)
            rest = math.log((1 - self.p) / (len(labels) - 1))
            readouts.append(
                readout_from_logprobs(
                    {label: (math.log(self.p) if label == want else rest) for label in labels}, labels
                )
            )
        return DecisionResult(
            readouts=readouts, latency_ms=1.0, model="truth", abstained=[False] * len(readouts)
        )


@pytest.fixture
def executors() -> Iterator[Executors]:
    pools = Executors.create(image_threads=2, io_threads=2)
    yield pools
    pools.shutdown()


async def run_count(
    executors: Executors, backend: TruthBackend
) -> list[tuple[str | None, str | None, str | None]]:
    store = InMemoryStore()
    stream, asks = stream_and_asks((CROWD,))
    await seed(store, stream, asks)
    deps = make_deps(
        backend,
        executors=executors,
        store=store,
        bus=InMemoryEventBus(),
        perception=lambda: FakePerceptionClient(scene=red_scene),
    )
    run = new_run(stream, RunMode.LIVE)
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
    rows = await read_all(store, lambda u: u.decisions.in_range(run.id))
    return [(d.answer, d.state, d.state_source) for d in rows if d.t_media_ms >= 6000 and not d.carried]


async def test_the_crowd_readout_wins_and_the_row_says_so(executors: Executors) -> None:
    rows = await run_count(executors, SaysCrowd())
    assert rows
    assert {(a, s, src) for a, s, src in rows} == {("11_plus", "11_plus", "vlm")}


async def test_a_small_count_is_still_the_detectors(executors: Executors) -> None:
    rows = await run_count(executors, SaysCrowd(key="3", p=0.97))
    assert rows
    assert {(a, s, src) for a, s, src in rows} == {("3", "2", "detector")}  # two boxes in the scene
