"""Live: localization on a real clip, the real fast endpoint and a real perception service
with a detector (`./x test-live`).

Skipped unless OPENSPAN03_FAST_URL, OPENSPAN03_PERCEPTION_URL and OPENSPAN03_LIVE_CLIP are set.
The real ffmpeg source decodes the clip; a bool ask and a count ask with the target
OPENSPAN03_LIVE_TARGET (default "person") run through the real beat loop for
OPENSPAN03_LIVE_SECONDS (default 12) of media, the localizer beside it. Checks that boxes
with track ids appear in beats, that counts are stored (detector count in the
localizations, VLM answer in the decisions), and prints the measured rates.
"""

from __future__ import annotations

import os
import statistics
import time
from collections.abc import AsyncIterator, Mapping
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
from openspan03.services.stream_manager import StreamManager
from openspan03.services.stream_runtime import RuntimeConfig, beat_topic
from tests.runtime_support import read_all, seed, stream_and_asks

CLIP = os.environ.get("OPENSPAN03_LIVE_CLIP", "")
TARGET = os.environ.get("OPENSPAN03_LIVE_TARGET", "person")
MEDIA_MS = int(float(os.environ.get("OPENSPAN03_LIVE_SECONDS", "12")) * 1000)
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
    probe=f"Is there a {TARGET} in the frame?",
    options=[AskOption(label="A", key="yes", description=f"at least one {TARGET} is visible"),
             AskOption(label="B", key="no", description=f"no {TARGET} is visible")],
    target=TARGET,
    cadence_hz=5.0,
    escalate=NO_ESCALATION,
)  # fmt: skip
COUNT = AskSpec(
    kind="count",
    probe=f"How many {TARGET}s are in the frame?",
    options=[AskOption(label=chr(65 + i), key=str(i), description=f"{i} visible") for i in range(4)]
    + [AskOption(label="E", key="4", description="4 or more visible")],
    target=TARGET,
    cadence_hz=5.0,
    escalate=NO_ESCALATION,
)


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


async def test_boxes_tracks_and_counts_on_a_real_clip() -> None:
    clock = SystemClock()
    registry = EndpointRegistry.from_settings(Settings(), clock=clock)
    await registry.probe_all()
    for name in ("fast", "perception"):
        ep = registry.require(name)
        assert ep.state is not None, ep.detail
        assert ep.state.value == "ready", ep.detail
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
        config=replace(RuntimeConfig(), max_carry_s=0.0),
    )
    stream, asks = stream_and_asks((SEEN, COUNT))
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
    rows = await read_all(store, lambda u: u.localizations.list_for_run(status.run_id))
    await registry.aclose()
    executors.shutdown()
    st: Mapping[str, Any] = final.stats
    seen_id, count_id = asks[0].id, asks[1].id
    locs = [(b.t_ms, loc) for b in beats for loc in b.loc]
    with_tracks = [loc for _, loc in locs if loc.tracks]
    ids = {tr.id for loc in with_tracks for tr in loc.tracks}
    lag = [b_t - loc.t_ms for b_t, loc in locs if loc.t_ms is not None]
    det_counts = [r.count for r in rows if r.ask_id == count_id and r.count is not None]
    vlm_counts = [d.answer for d in decisions if d.ask_id == count_id and d.answer is not None]
    states = [d.state for d in decisions if d.ask_id == count_id and d.state is not None]
    seen_yes = sum(1 for d in decisions if d.ask_id == seen_id and d.state == "on")
    print(
        f"\nlive localization: clip {Path(CLIP).name}, target {TARGET!r}, {st['frames']} frames, "
        f"{st['beats']} beats in {elapsed:.1f} s ({st['beats'] / elapsed:.2f} beats/s)\n"
        f"  beats with loc {len({t for t, _ in locs})}/{len(beats)}, with tracks {len(with_tracks)}, "
        f"distinct track ids {sorted(ids)}\n"
        f"  loc lag behind the beat: median {statistics.median(lag) if lag else 0:.0f} ms, "
        f"max {max(lag, default=0)} ms\n"
        f"  localizer: processed {st['loc_processed']}, skipped {st['loc_skipped']}, "
        f"cache hits {st['loc_cache_hits']}, detect calls {st['loc_detect_calls']}, "
        f"heatmap calls {st['loc_heatmap_calls']}, failures {st['loc_failures']}, "
        f"rows {st['loc_rows_written']} written / {st['loc_rows_dropped']} dropped\n"
        f"  bool ask ON in {seen_yes} of {sum(1 for d in decisions if d.ask_id == seen_id)} decisions\n"
        f"  count ask: detector counts {sorted(set(det_counts))} ({len(det_counts)} rows), "
        f"VLM answers {sorted(set(vlm_counts))}, states {sorted(set(states))}; "
        f"final {final.state.value} {final.reason or ''}"
    )
    assert final.state.value in ("stopped", "degraded"), final.reason
    assert with_tracks, "no tracked boxes in any beat"
    assert all(tr.id >= 1 for loc in with_tracks for tr in loc.tracks)
    assert det_counts, "no detector count stored"
    assert vlm_counts, "no VLM count stored"
    assert rows
