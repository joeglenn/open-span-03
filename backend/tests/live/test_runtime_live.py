"""Live: the stream runtime on a real h264 clip and the real endpoints (`./x test-live`).

Skipped unless OPENSPAN03_FAST_URL and OPENSPAN03_LIVE_CLIP are set (./x test-live mounts the
clip read-only); the escalation test also needs OPENSPAN03_DEEP_URL. The real ffmpeg
source decodes the clip (this also proves h264 with the shipped LGPL FFmpeg).

- Two asks on every beat of the first 10 s (or the whole clip when shorter): the frame
  count follows the clip's real length, and the later ask of a beat must not evaluate
  the image again (prefix reuse), measured against the image's own token count from a
  request with the prompt cache off.
- "Is there a car or other vehicle in the frame?" compiles to a yes/no ask and answers
  yes/no on the clip (review H4).
- Live: a state change is published pending and the real deep model's verdict arrives
  later (review M2).
- Live: an ask edit swaps the asks into the running stream: same run, same source, the
  new ask's beats follow (review H3).
Prints what it measured; no timing assertions (the GPU is shared).
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest

from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.adapters.inference.endpoints import EndpointRegistry
from openspan03.adapters.inference.llama_chat import LlamaDecisionBackend, jpeg_data_url, parse_timings
from openspan03.adapters.inference.prompts import profile_for
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.sources.ffmpeg import FfmpegFileSource, FfmpegOptions
from openspan03.adapters.storage.fake import InMemoryFrameStore
from openspan03.clock import SystemClock
from openspan03.config import Settings
from openspan03.domain.asks import AskOption, AskSpec, Escalation
from openspan03.domain.models import Ask, Beat, RunMode, Stream, StreamKind, new_id
from openspan03.ports.inference import DecisionRequest
from openspan03.ports.sources import Frame, FrameSource
from openspan03.services.executors import Executors
from openspan03.services.inference_scheduler import InferenceScheduler
from openspan03.services.stream_manager import StreamManager, ask_compiler
from openspan03.services.stream_runtime import RuntimeConfig, beat_topic
from tests.runtime_support import T0, read_all, seed, stream_and_asks

CLIP = os.environ.get("OPENSPAN03_LIVE_CLIP", "")
pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(not os.environ.get("OPENSPAN03_FAST_URL"), reason="OPENSPAN03_FAST_URL not set"),
    pytest.mark.skipif(
        not CLIP or not Path(CLIP).is_file(), reason="OPENSPAN03_LIVE_CLIP not set or missing"
    ),
]
MEDIA_MS = 10_000
BEAT_MS = 200
OR_OTHER = "Is there a car or other vehicle in the frame?"
ANIMAL = AskSpec(
    kind="bool",
    probe="Is there an animal in the frame?",
    options=[AskOption(label="A", key="yes", description="an animal is visible"),
             AskOption(label="B", key="no", description="no animal is visible")],
    cadence_hz=5.0,
)  # fmt: skip

NO_ESCALATION = Escalation(on_transition=False, low_confidence_streak=1000)
PERSON = AskSpec(
    kind="bool",
    probe="Is there a person in the frame?",
    options=[AskOption(label="A", key="yes", description="at least one person is visible"),
             AskOption(label="B", key="no", description="no person is visible")],
    cadence_hz=5.0,
    escalate=NO_ESCALATION,
)  # fmt: skip
VEHICLE = AskSpec(
    kind="bool",
    probe=OR_OTHER,
    options=[AskOption(label="A", key="yes", description="a vehicle is visible"),
             AskOption(label="B", key="no", description="no vehicle is visible")],
    cadence_hz=5.0,
    escalate=NO_ESCALATION,
)  # fmt: skip


def clip_ms() -> int:
    """The clip's real duration (ffprobe)."""
    out = subprocess.run(  # noqa: S603  # fixed arguments, the mounted clip
        [shutil.which("ffprobe") or "ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", CLIP],
        capture_output=True, text=True, check=True, timeout=30,
    )  # fmt: skip
    return int(float(out.stdout.strip()) * 1000)


class FirstSeconds:
    """The first `media_ms` of a source."""

    def __init__(self, source: FfmpegFileSource, media_ms: int) -> None:
        self._source = source
        self._media_ms = media_ms

    @property
    def live(self) -> bool:
        return self._source.live

    async def frames(self) -> AsyncIterator[Frame]:
        async for frame in self._source.frames():
            if frame.t_media_ms >= self._media_ms:
                return
            yield frame

    async def close(self) -> None:
        await self._source.close()


def clip_source(*, realtime: bool = False, media_ms: int = MEDIA_MS) -> Callable[[int], FrameSource]:
    return lambda s: FirstSeconds(
        FfmpegFileSource(Path(CLIP), options=FfmpegOptions(start_ms=s, realtime=realtime)), media_ms
    )


@dataclass
class Live:
    registry: EndpointRegistry
    manager: StreamManager
    store: InMemoryStore
    bus: InMemoryEventBus


@asynccontextmanager
async def live_engine(config: RuntimeConfig, *, deep: bool = False) -> AsyncIterator[Live]:
    clock = SystemClock()
    registry = EndpointRegistry.from_settings(Settings(), clock=clock)
    await registry.probe_all()
    for name in ("fast", "deep") if deep else ("fast",):
        endpoint = registry.require(name)
        assert endpoint.state is not None, endpoint.detail
        assert endpoint.state.value == "ready", endpoint.detail
    executors = Executors.create()
    store = InMemoryStore()
    bus = InMemoryEventBus()
    manager = StreamManager.from_registry(
        registry,
        scheduler=InferenceScheduler(clock, concurrency={"fast": 1, "deep": 1}),
        bus=bus,
        frame_store=InMemoryFrameStore(),
        executors=executors,
        clock=clock,
        store=store,
        config=config,
    )
    try:
        yield Live(registry, manager, store, bus)
    finally:
        await manager.shutdown()
        await registry.aclose()
        executors.shutdown()


async def first_frame() -> Frame:
    source = FfmpegFileSource(Path(CLIP), options=FfmpegOptions())
    try:
        async for frame in source.frames():
            return frame
    finally:
        await source.close()
    raise AssertionError("the clip has no frames")


async def prompt_n(registry: EndpointRegistry, image: bytes | None) -> int:
    """Tokens one small request evaluates with the prompt cache off (to size the image)."""
    fast = registry.require("fast")
    content: list[dict[str, Any]] = [{"type": "text", "text": PERSON.probe + " Answer A or B."}]
    if image is not None:
        content.insert(0, {"type": "image_url", "image_url": {"url": jpeg_data_url(image)}})
    body = {
        "model": fast.capabilities.model or "fast",
        "messages": [{"role": "user", "content": content}],
        "max_tokens": 1,
        "cache_prompt": False,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    timings = parse_timings(await fast.client.post_json("/v1/chat/completions", body))
    assert timings is not None, "the fast endpoint reports no timings"
    return timings.prompt_n


async def no_reuse_decision(registry: EndpointRegistry, image: bytes) -> list[int]:
    """prompt_n per ask of the very decision requests the runtime sends, with the prompt
    cache off: what every ask would cost without image-prefix reuse."""
    fast = registry.require("fast")
    model = fast.capabilities.model or "fast"
    profile = profile_for(model)
    backend = LlamaDecisionBackend(
        fast.client,
        model=model,
        profile=replace(profile, extra={**profile.extra, "cache_prompt": False}),
        capabilities=lambda: fast.capabilities,
    )
    result = await backend.decide(DecisionRequest(images=[image], asks=[PERSON, VEHICLE]))
    return result.prompt_tokens


def drain_beats(sub: Any) -> list[Beat]:  # the in-memory bus subscription
    out = []
    while sub._queue:  # test drain of the in-memory bus
        message = sub._queue.popleft()
        if isinstance(message, Beat):
            out.append(message)
    return out


def ask(stream: Stream, spec: AskSpec, position: int) -> Ask:
    return Ask(
        id=new_id(), stream_id=stream.id, question=spec.probe, spec=spec, position=position, created_at=T0
    )


def escalating(spec: AskSpec) -> AskSpec:
    return spec.model_copy(update={"escalate": Escalation(on_transition=True, low_confidence_streak=1000)})


async def test_real_clip_on_the_real_fast_endpoint() -> None:
    media_ms = min(MEDIA_MS, clip_ms())
    expected = -(-media_ms // BEAT_MS)  # frames at 0, 200, ... below media_ms
    config = replace(RuntimeConfig(), max_carry_s=0.0)  # every beat to the model
    async with live_engine(config) as live:
        stream, asks = stream_and_asks((PERSON, VEHICLE))
        await seed(live.store, stream, asks)
        started = time.perf_counter()
        status = await live.manager.start(stream, asks, mode=RunMode.BATCH, source_factory=clip_source())
        final = await live.manager.runtime(stream.id).wait()  # type: ignore[union-attr]
        elapsed = time.perf_counter() - started
        decisions = await read_all(live.store, lambda u: u.decisions.in_range(status.run_id))
        frame = await first_frame()
        full = await prompt_n(live.registry, frame.jpeg)
        text_only = await prompt_n(live.registry, None)
        no_reuse = await no_reuse_decision(live.registry, frame.jpeg)
        model = live.registry.require("fast").capabilities.model
    stats = final.stats
    image_tokens = full - text_only
    first = stats["prompt_tokens_first"] / max(1, stats["requests"])
    later = stats["prompt_tokens_later"] / max(1, stats["later_asks"])
    print(
        f"\nlive runtime: model {model}, clip part {media_ms} ms, {stats['frames']} frames (expected "
        f"{expected}), {stats['answers']} answers in {elapsed:.1f} s; prompt_n first ask {first:.0f}, "
        f"later ask {later:.0f}; without reuse the same two asks evaluate {no_reuse}; the image is "
        f"{image_tokens} tokens ({full} with, {text_only} without it); abstained {stats['abstained']}, "
        f"failed beats {stats['failed_beats']}; final {final.state.value}"
    )
    yes = {a.id: sum(1 for d in decisions if d.ask_id == a.id and d.answer == "yes") for a in asks}
    print(f"yes answers: person {yes[asks[0].id]}, vehicle {yes[asks[1].id]} of {stats['beats']} beats")
    routes = {d.readout_route for d in decisions}
    masses = [d.covered_mass for d in decisions if d.covered_mass is not None]
    print(
        f"stored readout routes {routes}; covered mass min {min(masses, default=-1):.3f} ({len(masses)} rows)"
    )
    assert final.state.value == "stopped", final.reason
    assert abs(stats["frames"] - expected) <= 1
    assert stats["beats"] == stats["frames"]
    assert len(decisions) == 2 * stats["beats"]
    assert image_tokens > 0
    assert min(no_reuse) > image_tokens  # each ask alone evaluates the image
    # The later ask of a beat does not evaluate the image again: it saves at least most of
    # the image's tokens against the same request without reuse.
    assert later <= no_reuse[1] - 0.8 * image_tokens
    assert len(masses) == len(decisions)  # every fresh reading stores its covered mass
    assert None not in routes


async def test_x_or_other_y_answers_yes_or_no_on_the_real_clip() -> None:
    async with live_engine(RuntimeConfig()) as live:
        compiled = await ask_compiler(live.registry, SystemClock()).compile(OR_OTHER)
        spec = compiled.spec.model_copy(update={"escalate": NO_ESCALATION})
        stream, asks = stream_and_asks((spec,))
        await seed(live.store, stream, asks)
        status = await live.manager.start(stream, asks, mode=RunMode.BATCH, source_factory=clip_source())
        final = await live.manager.runtime(stream.id).wait()  # type: ignore[union-attr]
        decisions = await read_all(live.store, lambda u: u.decisions.in_range(status.run_id))
    answers = [d.answer for d in decisions]
    counts = {str(k): answers.count(k) for k in set(answers)}
    keys = [o.key for o in spec.options]
    print(
        f"\n{OR_OTHER!r}: compiled ({compiled.source}) to kind {spec.kind}, keys {keys}, target "
        f"{spec.target!r}; answers over {len(answers)} beats: {counts}; final {final.state.value}"
    )
    assert spec.kind == "bool"
    assert set(keys) - {"abstain"} == {"yes", "no"}  # yes/no (plus "cannot tell")
    assert decisions
    assert set(answers) <= {"yes", "no", None}
    assert answers.count(None) < len(answers)  # it answers; it does not abstain throughout


@pytest.mark.skipif(not os.environ.get("OPENSPAN03_DEEP_URL"), reason="OPENSPAN03_DEEP_URL not set")
async def test_live_escalation_on_the_real_deep_model() -> None:
    media_ms = min(clip_ms(), 30_000)
    async with live_engine(RuntimeConfig(), deep=True) as live:
        stream, asks = stream_and_asks((escalating(PERSON), escalating(VEHICLE), escalating(ANIMAL)))
        await seed(live.store, stream, asks)
        status = await live.manager.start(
            stream, asks, mode=RunMode.LIVE, source_factory=clip_source(realtime=True, media_ms=media_ms)
        )
        sub = live.bus.subscribe(beat_topic(status.run_id), maxsize=100_000)
        runtime = live.manager.runtime(stream.id)
        assert runtime is not None
        final = await asyncio.wait_for(runtime.wait(), media_ms / 1000 + 120)
        beats = drain_beats(sub)
        events = await read_all(live.store, lambda u: u.events.list_for_run(status.run_id))
    shown = [e for b in beats for e in b.events]
    names = {a.id: a.question for a in asks}
    yes = {names[a.ask_id]: 0 for b in beats for a in b.asks}
    for beat in beats:
        for answer in beat.asks:
            yes[names[answer.ask_id]] += answer.answer == "yes"
    print(f"\nyes answers per ask over {len(beats)} beats: {yes}")
    pending = [e for e in shown if e.pending]
    settled = [e for e in shown if not e.pending]
    print(
        f"\nlive escalation, real deep model: {len(beats)} beats; "
        f"pending {[(e.to, e.t_ms) for e in pending]}; "
        f"verdicts {[(e.to, e.t_ms, e.confirmed) for e in settled]}; stored events "
        f"{[(e.to_state, e.start_ms, e.confirmed) for e in events]}; dropped beats "
        f"{final.stats.get('dropped_beats')}; final {final.state.value} ({final.reason})"
    )
    if not pending:
        pytest.skip("no state change in this clip: nothing to escalate")
    assert final.state.value == "stopped", final.reason
    assert any(e.confirmed is not None for e in settled)  # the real deep model's verdict arrived
    assert {e.id for e in settled} <= {e.id for e in pending}  # each verdict settles a pending event


async def test_an_ask_edit_during_a_live_run_swaps_in_place() -> None:
    media_ms = min(clip_ms(), 20_000)
    async with live_engine(RuntimeConfig()) as live:
        stream = Stream(
            id=new_id(), name="live-edit", kind=StreamKind.FILE, uri="/clips/x.mp4", created_at=T0
        )
        person = ask(stream, PERSON, 0)
        await seed(live.store, stream, [person])
        status = await live.manager.start(
            stream, [person], mode=RunMode.LIVE, source_factory=clip_source(realtime=True, media_ms=media_ms)
        )
        sub = live.bus.subscribe(beat_topic(status.run_id), maxsize=100_000)
        runtime = live.manager.runtime(stream.id)
        assert runtime is not None
        await asyncio.sleep(3.0)
        vehicle = ask(stream, VEHICLE, 1)
        async with live.store.unit_of_work() as uow:
            await uow.asks.add(vehicle)
            await uow.commit()
        before = drain_beats(sub)
        edited_at = time.monotonic()
        outcome = await live.manager.apply_asks(
            stream, [person.model_copy(update={"enabled": False}), vehicle], status.run_id
        )
        after: list[Beat] = []
        first_new: float | None = None
        while time.monotonic() - edited_at < 6.0 and not runtime.done:
            for beat in drain_beats(sub):
                after.append(beat)
                if first_new is None and any(a.ask_id == vehicle.id for a in beat.asks):
                    first_new = time.monotonic() - edited_at
            await asyncio.sleep(0.05)
        same_runtime = live.manager.runtime(stream.id) is runtime
        await live.manager.stop(stream.id)
        decisions = await read_all(live.store, lambda u: u.decisions.in_range(status.run_id))
    edit_t = max((b.t_ms for b in before), default=-1)
    person_late = [b for b in after if b.t_ms > edit_t + 1000 and any(a.ask_id == person.id for a in b.asks)]
    vehicle_rows = [d for d in decisions if d.ask_id == vehicle.id]
    times = [b.t_ms for b in before + after]
    print(
        f"\nlive ask edit: outcome {outcome!r}, same runtime {same_runtime}, {len(before)} beats before and "
        f"{len(after)} after the edit; first beat with the new ask "
        f"{None if first_new is None else round(first_new, 2)} s after it; {len(vehicle_rows)} vehicle "
        f"decisions stored; beats with the disabled ask 1 s after the edit {len(person_late)}; beat times "
        f"strictly increasing {times == sorted(set(times))}"
    )
    assert outcome == "swapped"
    assert same_runtime
    assert first_new is not None
    assert vehicle_rows
    assert not person_late
    assert times == sorted(set(times))  # no beat lost to a restart, none twice


ESCALATION_SECONDS = int(os.environ.get("OPENSPAN03_ESCALATION_SECONDS", "30"))
ESCALATION_REPEATS = int(os.environ.get("OPENSPAN03_ESCALATION_REPEATS", "3"))


@pytest.mark.skipif(not os.environ.get("OPENSPAN03_DEEP_URL"), reason="OPENSPAN03_DEEP_URL not set")
async def test_escalation_on_against_off_on_the_real_models() -> None:
    """The same clip, asks and real-time pacing with escalation off and on, on the real fast
    and deep models (the controlled comparison with a fake model is
    tests/integration/test_escalation_beats.py). Prints dropped beats per run; the GPU is
    shared, so nothing is asserted about them. Run it under the GPU lock."""
    media_ms = min(clip_ms(), ESCALATION_SECONDS * 1000)
    table: dict[bool, list[dict[str, int]]] = {False: [], True: []}
    for repeat in range(ESCALATION_REPEATS):
        for escalate in (False, True) if repeat % 2 == 0 else (True, False):
            async with live_engine(RuntimeConfig(), deep=True) as live:
                specs = tuple(
                    s.model_copy(
                        update={"escalate": Escalation(on_transition=escalate, low_confidence_streak=1000)}
                    )
                    for s in (PERSON, VEHICLE, ANIMAL)
                )
                stream, asks = stream_and_asks(specs)
                await seed(live.store, stream, asks)
                await live.manager.start(
                    stream,
                    asks,
                    mode=RunMode.LIVE,
                    source_factory=clip_source(realtime=True, media_ms=media_ms),
                )
                runtime = live.manager.runtime(stream.id)
                assert runtime is not None
                final = await asyncio.wait_for(runtime.wait(), media_ms / 1000 + 120)
            keys = (
                "frames",
                "beats",
                "evaluated_beats",
                "dropped_beats",
                "escalations",
                "confirmed",
                "events",
            )
            table[escalate].append({k: int(final.stats.get(k, 0)) for k in keys})
            assert final.state.value == "stopped", final.reason
    for escalate, runs in table.items():
        print(
            f"\nreal models, escalation {'on ' if escalate else 'off'}: {media_ms // 1000} s x {len(runs)}: "
            + "; ".join(f"{k} {[r[k] for r in runs]}" for k in runs[0])
        )
