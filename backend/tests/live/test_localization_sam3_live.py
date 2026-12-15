"""Live: OWLv2-only vs SAM 3 routing on a real clip (`./x test-live`), SAM 3 round task 6.

Skipped unless OPENSPAN03_FAST_URL, OPENSPAN03_PERCEPTION_URL and OPENSPAN03_LIVE_CLIP are set,
and the perception service offers the sam3 detector. The real ffmpeg source decodes the
first 12 s of the clip; a bool ask ("a person?") and two count asks (people, cars) run
through the real beat loop twice: once with OWLv2 alone (counts from OWLv2, no SAM 3),
once with the default routing (SAM 3 counts at 0.5 Hz, OWLv2 boxes). Then
`Localizer.confirm()` asks SAM 3 about a person, a car and an elephant in frames at 1 s
steps. Prints both count timelines and the confirmations as JSON lines.
"""

from __future__ import annotations

import json
import os
import statistics
import time
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.adapters.inference.endpoints import EndpointRegistry
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.sources.ffmpeg import FfmpegFileSource, FfmpegOptions
from openspan03.adapters.storage.fake import InMemoryFrameStore
from openspan03.clock import SystemClock
from openspan03.config import Settings
from openspan03.domain.asks import AskOption, AskSpec, Escalation
from openspan03.domain.models import Beat, RunMode
from openspan03.ports.sources import Frame
from openspan03.services.executors import Executors
from openspan03.services.inference_scheduler import InferenceScheduler
from openspan03.services.localization import LocalizationConfig, Localizer
from openspan03.services.stream_manager import StreamManager, perception_client
from openspan03.services.stream_runtime import RuntimeConfig, beat_topic
from tests.runtime_support import read_all, seed, stream_and_asks

CLIP = os.environ.get("OPENSPAN03_LIVE_CLIP", "")
MEDIA_MS = 12_000
TARGETS = ("person", "car")
pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(not os.environ.get("OPENSPAN03_FAST_URL"), reason="OPENSPAN03_FAST_URL not set"),
    pytest.mark.skipif(
        not os.environ.get("OPENSPAN03_PERCEPTION_URL"), reason="OPENSPAN03_PERCEPTION_URL not set"
    ),
    pytest.mark.skipif(
        not CLIP or not Path(CLIP).is_file(), reason="OPENSPAN03_LIVE_CLIP not set or missing"
    ),
]
NO_ESCALATION = Escalation(on_transition=False, low_confidence_streak=1000)
SEEN = AskSpec(
    kind="bool",
    probe="Is there a person in the frame?",
    options=[AskOption(label="A", key="yes", description="at least one person is visible"),
             AskOption(label="B", key="no", description="no person is visible")],
    target="person",
    cadence_hz=5.0,
    escalate=NO_ESCALATION,
)  # fmt: skip


def count_ask(target: str) -> AskSpec:
    return AskSpec(
        kind="count",
        probe=f"How many {target}s are in the frame?",
        options=[AskOption(label=chr(65 + i), key=str(i), description=f"{i} visible") for i in range(20)]
        + [AskOption(label="U", key="20", description="20 or more visible")],
        target=target,
        cadence_hz=5.0,
        escalate=NO_ESCALATION,
    )


COUNTS = tuple(count_ask(t) for t in TARGETS)
OWL_ONLY = LocalizationConfig(count_detector=None, confirm_detector=None)
ROUTED = LocalizationConfig()


class FirstSeconds:
    def __init__(self, source: FfmpegFileSource) -> None:
        self._source = source

    @property
    def live(self) -> bool:
        return self._source.live

    async def frames(self) -> AsyncIterator[Frame]:
        async for frame in self._source.frames():
            if frame.t_media_ms >= MEDIA_MS:
                return
            yield frame

    async def close(self) -> None:
        await self._source.close()


async def one_run(registry: EndpointRegistry, loc_cfg: LocalizationConfig) -> dict[str, Any]:
    clock = SystemClock()
    executors = Executors.create()
    store = InMemoryStore()
    bus = InMemoryEventBus()
    manager = StreamManager.from_registry(
        registry,
        scheduler=InferenceScheduler(clock, concurrency={"fast": 2}),
        bus=bus,
        frame_store=InMemoryFrameStore(),
        executors=executors,
        clock=clock,
        store=store,
        config=replace(RuntimeConfig(), max_carry_s=0.0, localization=loc_cfg),
    )
    stream, asks = stream_and_asks((SEEN, *COUNTS))
    await seed(store, stream, asks)
    started = time.perf_counter()
    status = await manager.start(
        stream,
        asks,
        mode=RunMode.BATCH,
        source_factory=lambda s: FirstSeconds(
            FfmpegFileSource(Path(CLIP), options=FfmpegOptions(start_ms=s))
        ),
    )
    beats_sub = bus.subscribe(beat_topic(status.run_id), maxsize=100_000)
    final = await manager.runtime(stream.id).wait()  # type: ignore[union-attr]
    elapsed = time.perf_counter() - started
    beats: list[Beat] = []
    while beats_sub._queue:
        beats.append(beats_sub._queue.popleft())
    decisions = await read_all(store, lambda u: u.decisions.in_range(status.run_id))
    executors.shutdown()
    count_ids = {a.id: t for a, t in zip(asks[1:], TARGETS, strict=True)}
    by_t: dict[int, dict[str, Any]] = {}
    for d in decisions:
        if d.ask_id in count_ids:
            by_t.setdefault(d.t_media_ms, {})[f"vlm_{count_ids[d.ask_id]}"] = d.answer
    for b in beats:
        for loc in b.loc:
            if loc.ask_id in count_ids and loc.count is not None:
                by_t.setdefault(b.t_ms, {})[f"det_{count_ids[loc.ask_id]}"] = loc.count
    st = final.stats
    lag = [b.t_ms - loc.t_ms for b in beats for loc in b.loc if loc.t_ms is not None]
    return {
        "config": "owlv2-only" if loc_cfg.count_detector is None else "sam3-routing",
        "beats": st["beats"],
        "beats_per_s": round(st["beats"] / elapsed, 2),
        "loc_lag_ms_median": statistics.median(lag) if lag else None,
        "loc_lag_ms_max": max(lag, default=None),
        "stats": {k: v for k, v in st.items() if k.startswith("loc_")},
        "timeline": [{"t_ms": t, **v} for t, v in sorted(by_t.items())],
        "final": final.state.value,
    }


async def confirmations(registry: EndpointRegistry) -> list[dict[str, Any]]:
    executors = Executors.create()
    loc = Localizer(
        perception_client(registry, executors), run_id="confirm", executors=executors, clock=SystemClock()
    )
    loc.start()
    out: list[dict[str, Any]] = []
    source = FirstSeconds(FfmpegFileSource(Path(CLIP), options=FfmpegOptions(start_ms=0)))
    next_ms = 0
    async for frame in source.frames():
        if frame.t_media_ms < next_ms:
            continue
        next_ms += 1000
        for target in (*TARGETS, "elephant"):
            t0 = time.perf_counter()
            res = await loc.confirm("c", target, frame.jpeg, frame.t_media_ms)
            out.append({"t_ms": frame.t_media_ms, "target": target, "present": res.present,
                        "presence": res.presence, "boxes": len(res.boxes), "reason": res.reason,
                        "ms": round((time.perf_counter() - t0) * 1000)})  # fmt: skip
    await source.close()
    await loc.close()
    executors.shutdown()
    return out


async def test_owlv2_only_vs_sam3_routing_on_a_real_clip() -> None:
    registry = EndpointRegistry.from_settings(Settings(), clock=SystemClock())
    await registry.probe_all()
    client = perception_client(registry, Executors.create())()
    assert client is not None
    health = await client.health()
    if not health.offers("sam3"):
        pytest.skip("the perception service does not offer sam3")
    runs = [await one_run(registry, OWL_ONLY), await one_run(registry, ROUTED)]
    confirms = await confirmations(registry)
    await registry.aclose()
    print("\nLIVE-SAM3 " + json.dumps({"confirm": confirms}))
    for r in runs:
        print("LIVE-SAM3 " + json.dumps(r))
    owl, sam = runs
    assert owl["final"] in ("stopped", "degraded")
    assert sam["final"] in ("stopped", "degraded")
    assert owl["stats"].get("loc_second_calls", 0) == 0
    assert sam["stats"]["loc_second_calls"] > 0, "no SAM 3 count call"
    assert any(c["present"] is not None for c in confirms), "SAM 3 never answered a confirmation"
