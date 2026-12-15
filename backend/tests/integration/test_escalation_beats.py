"""Does live escalation cost beats? Same real clip, same asks, escalation off against on.

The live suite saw 45 to 66 dropped beats per run with three asks and background
confirmation on a shared GPU, and put them down to real-time pacing without separating
them from escalation. This is the controlled comparison with the model taken out:

- A real clip (general/gen007, 720p H.264 camera footage) is decoded by the real ffmpeg
  source in real time (`-re`) and watched in `live` mode.
- The fast model is a truth-free fake (`PacedBackend`): it answers every ask of a beat after
  a fixed delay (first ask 200 ms, each further ask 55 ms: the measured shape of the fast
  model with the image prefix reused, docs/benchmarks/phase0-engine.md) and flips each
  ask's answer on a wall-clock schedule, so state changes happen whatever the clip shows.
  It does not read the frame.
- The deep model is a fake confirmer that takes 550 ms (the measured p50 of a one-token
  check, docs/benchmarks/phase0-deep.md) and always agrees.
- Both runs use the same scheduler (one fast slot, one deep slot, as the live suite did),
  the same asks at 5 Hz and the same configuration; only `escalate.on_transition` differs.

A fake does not share a GPU: any extra cost of escalation on a shared GPU is outside this
test (docs/benchmarks/escalation-beats.md has the run against the real models).
Raise SECONDS and REPEATS for the full measurement; the defaults keep the gate short.
"""

from __future__ import annotations

import asyncio
import math
import os
import statistics
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.sources.ffmpeg import FfmpegFileSource, FfmpegOptions
from openspan03.adapters.storage.fake import InMemoryFrameStore
from openspan03.clock import SystemClock
from openspan03.domain.asks import AskOption, AskSpec, Escalation
from openspan03.domain.models import RunMode
from openspan03.domain.readout import readout_from_logprobs
from openspan03.ports.inference import DecisionRequest, DecisionResult
from openspan03.ports.sources import Frame, FrameSource
from openspan03.services.escalation import ConfirmRequest
from openspan03.services.executors import Executors
from openspan03.services.inference_scheduler import InferenceScheduler
from openspan03.services.stream_manager import StreamManager
from openspan03.services.stream_runtime import RuntimeConfig, StreamStatus
from tests.runtime_support import seed, stream_and_asks

CLIP = Path("/bench/general/clips/gen007.mp4")  # 1280x720 H.264, 70.9 s, real camera footage
SECONDS = int(os.environ.get("OPENSPAN03_ESCALATION_SECONDS", "10"))
REPEATS = int(os.environ.get("OPENSPAN03_ESCALATION_REPEATS", "1"))
FIRST_ASK_S, LATER_ASK_S = 0.200, 0.055
DEEP_S = 0.550
FLIP_EVERY_S = 3.0  # each ask changes state about every 3 s, offset from the others

pytestmark = pytest.mark.skipif(not CLIP.is_file(), reason="no real footage mounted at /bench")


@dataclass
class PacedBackend:
    """A fixed delay per beat and answers that flip on the wall clock; never reads the image."""

    started: float | None = None
    calls: int = 0
    asked: list[int] = field(default_factory=list)

    async def decide(self, request: DecisionRequest) -> DecisionResult:
        self.calls += 1
        self.asked.append(len(request.asks))
        await asyncio.sleep(FIRST_ASK_S + LATER_ASK_S * (len(request.asks) - 1))
        if self.started is None:
            self.started = time.monotonic()
        elapsed = time.monotonic() - self.started
        readouts, tokens = [], [300]
        for i, spec in enumerate(request.asks):
            yes = int(elapsed / FLIP_EVERY_S + i / 3) % 2 == 0
            p = 0.95 if yes else 0.05
            readouts.append(readout_from_logprobs({"A": math.log(p), "B": math.log(1 - p)}, spec.labels()))
            tokens.append(70)
        return DecisionResult(
            readouts=readouts,
            latency_ms=1000 * (FIRST_ASK_S + LATER_ASK_S * (len(request.asks) - 1)),
            model="paced",
            abstained=[False] * len(readouts),
            prompt_tokens=tokens[: len(readouts)],
        )


class SlowConfirmer:
    def __init__(self) -> None:
        self.calls = 0

    async def confirm(self, request: ConfirmRequest) -> bool | None:
        self.calls += 1
        await asyncio.sleep(DEEP_S)
        return True


class FirstSeconds:
    """The first `seconds` of a real-time file source."""

    def __init__(self, source: FfmpegFileSource, seconds: float) -> None:
        self._source, self._ms = source, seconds * 1000

    @property
    def live(self) -> bool:
        return self._source.live

    async def frames(self) -> AsyncIterator[Frame]:
        async for frame in self._source.frames():
            if frame.t_media_ms >= self._ms:
                return
            yield frame

    async def close(self) -> None:
        await self._source.close()


def ask_spec(n: int, escalate: bool) -> AskSpec:
    return AskSpec(
        kind="bool",
        probe=f"Is thing {n} in the frame?",
        options=[
            AskOption(label="A", key="yes", description="yes"),
            AskOption(label="B", key="no", description="no"),
        ],
        cadence_hz=5.0,
        escalate=Escalation(on_transition=escalate, low_confidence_streak=1000),
    )


async def one_run(escalate: bool) -> StreamStatus:
    clock = SystemClock()
    executors = Executors.create()
    scheduler = InferenceScheduler(clock, concurrency={"fast": 1, "deep": 1})
    store = InMemoryStore()
    confirmer = SlowConfirmer()
    manager = StreamManager(
        scheduler=scheduler,
        backend=PacedBackend(),
        bus=InMemoryEventBus(),
        frame_store=InMemoryFrameStore(),
        executors=executors,
        clock=clock,
        store=store,
        confirmer=confirmer,
        config=RuntimeConfig(),
    )
    try:
        stream, asks = stream_and_asks(tuple(ask_spec(n, escalate) for n in range(3)))
        await seed(store, stream, asks)

        def source(start_ms: int) -> FrameSource:
            return FirstSeconds(
                FfmpegFileSource(CLIP, options=FfmpegOptions(start_ms=start_ms, realtime=True)), SECONDS
            )

        await manager.start(stream, asks, mode=RunMode.LIVE, source_factory=source)
        runtime = manager.runtime(stream.id)
        assert runtime is not None
        final = await asyncio.wait_for(runtime.wait(), SECONDS + 60)
        assert final.state.value == "stopped", final.reason
        assert (confirmer.calls > 0) is escalate
        return final
    finally:
        await manager.shutdown()
        await scheduler.aclose()
        executors.shutdown()


async def test_escalation_costs_no_beats() -> None:
    rows: dict[bool, list[dict[str, int]]] = {False: [], True: []}
    for repeat in range(REPEATS):
        for escalate in (False, True) if repeat % 2 == 0 else (True, False):  # alternate the order
            final = await one_run(escalate)
            s = final.stats
            keys = (
                "frames",
                "beats",
                "evaluated_beats",
                "dropped_beats",
                "escalations",
                "confirmed",
                "events",
            )
            rows[escalate].append({k: int(s.get(k, 0)) for k in keys})
    for escalate, runs in rows.items():
        dropped = [r["dropped_beats"] for r in runs]
        print(
            f"\nescalation {'on ' if escalate else 'off'}: {SECONDS} s x {len(runs)}: "
            f"dropped beats {dropped} "
            f"(mean {statistics.mean(dropped):.1f}); beats {[r['beats'] for r in runs]}; "
            f"evaluated {[r['evaluated_beats'] for r in runs]}; "
            f"escalations {[r['escalations'] for r in runs]}; "
            f"confirmed {[r['confirmed'] for r in runs]}"
        )
    on = statistics.mean(r["dropped_beats"] for r in rows[True])
    off = statistics.mean(r["dropped_beats"] for r in rows[False])
    assert all(r["escalations"] > 0 for r in rows[True])  # the escalating runs did escalate
    assert all(r["escalations"] == 0 for r in rows[False])
    # Escalation runs in the background and must not take beats from the fast model: allow
    # the noise of real-time pacing (a few beats) but not a systematic loss.
    assert on <= off + max(3.0, 0.1 * off), f"escalation on dropped {on:.1f} beats, off {off:.1f}"
