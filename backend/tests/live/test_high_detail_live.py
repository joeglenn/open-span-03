"""Live: per-stream High detail on the real servers (`./x test-live`).

Skipped unless OPENSPAN03_FAST_URL, OPENSPAN03_FAST_HD_URL and OPENSPAN03_LIVE_CLIP are set. Two
streams run in real time on real clips (OPENSPAN03_LIVE_CLIP, and OPENSPAN03_LIVE_CLIP2 for the
second one when set): one on the standard fast server, one set to High detail. The test
checks where each stream's requests went from the backend's own records (the run's counters
and the prompt tokens each server evaluated for the first ask of a request: about twice as
many on the 512-token server as on the 256-token one), prints a one-line status per second and
no timings assertion (the GPU is shared; the rates are measured separately, on an idle GPU:
bench/scripts/hd_rates.py).

An outage drill: with OPENSPAN03_LIVE_HD_OUTAGE=1 the person running it stops the high-detail
server for a few seconds mid-run and starts it again; the test then insists that the
high-detail stream was marked `high_detail_unavailable` meanwhile, was never lost, and that
the note cleared once the server answered again.
"""

from __future__ import annotations

import asyncio
import os
import time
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
from openspan03.domain.models import Ask, RunMode, Stream, StreamKind, new_id
from openspan03.ports.sources import FrameSource
from openspan03.services.executors import Executors
from openspan03.services.inference_scheduler import InferenceScheduler
from openspan03.services.stream_manager import StreamManager
from openspan03.services.stream_runtime import RuntimeConfig
from tests.runtime_support import T0

CLIP = os.environ.get("OPENSPAN03_LIVE_CLIP", "")
CLIP2 = os.environ.get("OPENSPAN03_LIVE_CLIP2", "") or CLIP
SECONDS = float(os.environ.get("OPENSPAN03_LIVE_SECONDS", "30"))
OUTAGE = os.environ.get("OPENSPAN03_LIVE_HD_OUTAGE") == "1"
pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(not os.environ.get("OPENSPAN03_FAST_URL"), reason="OPENSPAN03_FAST_URL not set"),
    pytest.mark.skipif(not os.environ.get("OPENSPAN03_FAST_HD_URL"), reason="OPENSPAN03_FAST_HD_URL not set"),
    pytest.mark.skipif(
        not CLIP or not Path(CLIP).is_file(), reason="OPENSPAN03_LIVE_CLIP not set or missing"
    ),
]
PERSON = AskSpec(
    kind="bool",
    probe="Is there a person in the frame?",
    options=[
        AskOption(label="A", key="yes", description="at least one person is visible"),
        AskOption(label="B", key="no", description="no person is visible"),
    ],
    cadence_hz=5.0,
    escalate=Escalation(on_transition=False, low_confidence_streak=1000),
)


class FirstSeconds:
    """The first `media_ms` of a source."""

    def __init__(self, source: FfmpegFileSource, media_ms: int) -> None:
        self._source = source
        self._media_ms = media_ms

    @property
    def live(self) -> bool:
        return self._source.live

    async def frames(self) -> Any:
        async for frame in self._source.frames():
            if frame.t_media_ms >= self._media_ms:
                return
            yield frame

    async def close(self) -> None:
        await self._source.close()


def realtime_clip(path: str, media_ms: int) -> Any:
    def make(start_ms: int) -> FrameSource:
        options = FfmpegOptions(realtime=True, start_ms=start_ms)
        return FirstSeconds(FfmpegFileSource(Path(path), options=options), media_ms)

    return make


async def test_two_real_streams_each_go_to_their_own_server() -> None:  # noqa: PLR0915 - one long scenario
    clock = SystemClock()
    registry = EndpointRegistry.from_settings(Settings(), clock=clock)
    await registry.probe_all()
    for name in ("fast", "fast_hd"):
        endpoint = registry.require(name)
        assert endpoint.state is not None, endpoint.detail
        assert endpoint.state.value == "ready", f"{name}: {endpoint.detail}"
    hd = registry.high_detail_status()
    print(f"\nhigh detail server: model={hd.model} sleeping={hd.sleeping} image_tokens={hd.image_tokens}")
    executors = Executors.create()
    store = InMemoryStore()
    manager = StreamManager.from_registry(
        registry,
        scheduler=InferenceScheduler(clock, concurrency={"fast": 1, "fast_hd": 1}),
        bus=InMemoryEventBus(),
        frame_store=InMemoryFrameStore(),
        executors=executors,
        clock=clock,
        store=store,
        config=RuntimeConfig(),
    )
    try:
        streams: dict[str, Stream] = {}
        for label, detail, clip in (("standard", "standard", CLIP), ("high", "high", CLIP2)):
            stream = Stream(
                id=new_id(),
                name=f"{label}-{new_id()[-6:]}",
                kind=StreamKind.FILE,
                uri=clip,
                detail=detail,
                created_at=T0,
            )
            ask = Ask(id=new_id(), stream_id=stream.id, question=PERSON.probe, spec=PERSON, created_at=T0)
            async with store.unit_of_work() as uow:
                await uow.streams.add(stream)
                await uow.asks.add(ask)
                await uow.commit()
            await manager.start(
                stream,
                [ask],
                mode=RunMode.LIVE,
                source_factory=realtime_clip(clip, int(SECONDS * 1000)),
            )
            streams[label] = stream
        started = time.monotonic()
        seen: dict[str, set[str | None]] = {"standard": set(), "high": set()}
        while any(not (r := manager.runtime(s.id)) or not r.done for s in streams.values()):
            await asyncio.sleep(1.0)
            t = time.monotonic() - started
            cells = []
            for label, stream in streams.items():
                status = manager.status(stream.id)
                assert status is not None
                seen[label].add(status.cause.code)
                cells.append(
                    f"{label}: {status.state.value} in_effect={status.detail_in_effect}"
                    f" code={status.cause.code} beats={status.stats['evaluated_beats']}"
                    f" hd_requests={status.stats['high_detail_requests']}"
                    f" fallbacks={status.stats['high_detail_fallbacks']}"
                )
            print(f"t={t:5.1f}s  " + "  |  ".join(cells))
        final = {label: manager.status(s.id) for label, s in streams.items()}
    finally:
        await manager.shutdown()
        await registry.aclose()
        executors.shutdown()

    std, high = final["standard"], final["high"]
    assert std is not None
    assert high is not None
    for label, status in (("standard", std), ("high", high)):
        first = status.stats["prompt_tokens_first"] / max(1, status.stats["requests"])
        print(
            f"{label}: requests={status.stats['requests']} evaluated_beats={status.stats['evaluated_beats']}"
            f" failed_beats={status.stats['failed_beats']}"
            f" high_detail_requests={status.stats['high_detail_requests']}"
            f" fallbacks={status.stats['high_detail_fallbacks']} first-ask prompt tokens (mean)={first:.0f}"
        )
    assert std.stats["high_detail_requests"] == 0  # the standard stream never touched the second server
    assert std.stats["high_detail_fallbacks"] == 0
    assert high.stats["high_detail_requests"] > 0  # the high-detail stream used it
    std_first = std.stats["prompt_tokens_first"] / max(1, std.stats["requests"])
    hd_first = high.stats["prompt_tokens_first"] / max(1, high.stats["requests"])
    # Without an outage every request of the high-detail stream was answered by the 512-token
    # server: about twice the first-ask tokens. After an outage some were the standard server's.
    floor = 1.1 if OUTAGE else 1.4
    assert hd_first > std_first * floor, (
        "the high-detail server evaluated about as many tokens as the standard"
    )
    assert high.state.value == "stopped"  # both ran to the end of their clip: nothing was lost
    assert std.state.value == "stopped"
    if OUTAGE:
        assert "high_detail_unavailable" in seen["high"], seen
        assert high.cause.code != "high_detail_unavailable", "the note did not clear"
        assert high.stats["high_detail_fallbacks"] > 0
        assert high.stats["failed_beats"] <= 3  # a beat or two may be lost at the moment of the failure
    assert "high_detail_unavailable" not in seen["standard"]
