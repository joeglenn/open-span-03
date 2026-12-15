"""Shared helpers for the stream runtime tests (unit, integration, chaos, live).

The truth scene: a black 320x240 picture; a red square is in the upper part from
t = 2 s to t = 6 s; white boxes in the lower strip count 0 before 3 s, 1 from 3 s,
3 from 5 s. `TruthBackend` answers from the pixels of the frame it is sent, so the
expected decisions, states and events follow from the scene alone.
"""

from __future__ import annotations

import asyncio
import math
import random
import subprocess
import threading
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.storage.fake import InMemoryFrameStore
from openspan03.clock import Clock, SystemClock
from openspan03.domain.asks import AskOption, AskSpec, Escalation, HysteresisAggregate, MedianAggregate
from openspan03.domain.models import Ask, Run, RunMode, Stream, StreamKind, new_id
from openspan03.domain.readout import readout_from_logprobs
from openspan03.errors import InferenceUnavailable
from openspan03.ports.inference import DecisionRequest, DecisionResult
from openspan03.ports.repositories import Store, UnitOfWork
from openspan03.ports.sources import Frame
from openspan03.services.executors import Executors
from openspan03.services.inference_scheduler import InferenceScheduler
from openspan03.services.persistence_writer import WriterConfig
from openspan03.services.stream_runtime import RuntimeAsk, RuntimeConfig, RuntimeDeps

W, H = 320, 240
SECONDS = 8
T0 = datetime(2026, 1, 1, tzinfo=UTC)

RED = AskSpec(
    kind="bool",
    probe="Is there a red square in the frame?",
    options=[
        AskOption(label="A", key="yes", description="a red square is visible"),
        AskOption(label="B", key="no", description="no red square"),
    ],
    cadence_hz=5.0,
    aggregate=HysteresisAggregate(
        enter_p=0.7, exit_p=0.4, enter_beats=2, exit_beats=3, exit_s=None
    ),  # the pre-benchmark counts
    escalate=Escalation(on_transition=False, low_confidence_streak=50),
)
BOXES = AskSpec(
    kind="count",
    probe="How many white boxes are in the strip at the bottom?",
    options=[AskOption(label=chr(65 + n), key=str(n)) for n in range(5)],
    cadence_hz=1.0,
    aggregate=MedianAggregate(window=3),
    escalate=Escalation(on_transition=False, low_confidence_streak=50),
)


def red_on(t_ms: int) -> bool:
    return 2000 <= t_ms < 6000


def boxes_at(t_ms: int) -> int:
    return 0 if t_ms < 3000 else 1 if t_ms < 5000 else 3


def draw(t_ms: int, *, w: int = W, h: int = H) -> np.ndarray[Any, np.dtype[np.uint8]]:
    """The scene at t_ms as a BGR image (same layout as the ffmpeg clip)."""
    img = np.zeros((h, w, 3), np.uint8)
    if red_on(t_ms):
        img[40:120, 40:120] = (0, 0, 255)
    for i in range(boxes_at(t_ms)):
        x = 20 + 60 * i
        img[170:200, x : x + 30] = (255, 255, 255)
    return img


def jpeg_of(img: np.ndarray[Any, np.dtype[np.uint8]], quality: int = 90) -> bytes:
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    assert ok
    return buf.tobytes()


def scene_frames(seconds: float = SECONDS, *, start_ms: int = 0) -> list[Frame]:
    out = []
    for i, t in enumerate(range(start_ms, int(seconds * 1000), 200)):
        out.append(
            Frame(
                seq=i,
                t_media_ms=t,
                wall_time=T0 + timedelta(milliseconds=t),
                width=W,
                height=H,
                jpeg=jpeg_of(draw(t)),
            )
        )
    return out


def make_truth_clip(path: Path, *, seconds: int = SECONDS) -> Path:
    """The scene as an mpeg4 clip at 5 fps (nothing committed).

    The frames are drawn with OpenCV and encoded by the shipped ffmpeg: its LGPL build
    has no drawbox filter, so lavfi cannot draw the boxes itself.
    """
    frames = path.parent / f"{path.stem}-frames"
    frames.mkdir(exist_ok=True)
    for i, t in enumerate(range(0, seconds * 1000, 200)):
        cv2.imwrite(str(frames / f"{i:04d}.png"), draw(t))
    subprocess.run(  # noqa: S603
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-framerate", "5",  # noqa: S607
         "-i", str(frames / "%04d.png"), "-c:v", "mpeg4", "-q:v", "2", "-pix_fmt", "yuv420p", str(path)],
        check=True,
    )  # fmt: skip
    return path


def truth_of(jpeg: bytes) -> tuple[bool, int]:
    """(red square visible, white boxes in the strip) read from the pixels."""
    img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    assert img is not None
    h = img.shape[0]
    top, bottom = img[: int(h * 0.66)], img[int(h * 0.66) :]
    b, g, r = (top[:, :, i].astype(np.int16) for i in range(3))
    red = bool(np.mean((r > 150) & (g < 100) & (b < 100)) > 0.02)
    white = (bottom.min(axis=2) > 180).astype(np.uint8)
    n, _, stats, _ = cv2.connectedComponentsWithStats(white)
    boxes = sum(1 for i in range(1, n) if stats[i, cv2.CC_STAT_AREA] > 100)
    return red, boxes


@dataclass
class TruthBackend:
    """A DecisionBackend that computes the true answer from the frame pixels.

    `flip(i)` inverts the i-th red answer (flicker); `abstain(i)` makes the i-th red
    answer an abstention; `fail` raises InferenceUnavailable while set; `delay_s`
    simulates inference time (on the event loop: it is I/O for the runtime); `gate` (an
    unset threading.Event) holds every decision until the test sets it: a test that must be
    connected, or must have added all its asks, before the first beat waits for that, not for a time.
    """

    flip: Callable[[int], bool] = lambda i: False
    abstain: Callable[[int], bool] = lambda i: False
    delay_s: float = 0.0
    gate: threading.Event | None = None
    fail: bool = False
    calls: int = 0
    red_calls: int = 0
    requests: list[DecisionRequest] = field(default_factory=list)
    request_times: list[float] = field(default_factory=list)  # `stamp_with` time of each call
    stamp_with: Clock | None = None
    threads: set[str] = field(default_factory=set)

    async def decide(self, request: DecisionRequest) -> DecisionResult:
        if self.fail:
            raise InferenceUnavailable("fast: test says down")
        self.calls += 1
        self.requests.append(request)
        if self.stamp_with is not None:
            self.request_times.append(self.stamp_with.monotonic())
        while self.gate is not None and not self.gate.is_set():
            await asyncio.sleep(0.005)
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        red, boxes = truth_of(request.images[-1])
        readouts, abstained = [], []
        for spec in request.asks:
            labels = spec.labels()
            if {"yes", "no"} <= {o.key for o in spec.options}:
                i = self.red_calls
                self.red_calls += 1
                value = red != self.flip(i)
                p = 0.95 if value else 0.05
                logprobs = {"A": math.log(p), "B": math.log(1 - p)}
                abstained.append(self.abstain(i))
            else:
                key = str(min(boxes, len(labels) - 1))
                want = next(o.label for o in spec.options if o.key == key)
                logprobs = {label: (-0.02 if label == want else -6.0) for label in labels}
                abstained.append(False)
            readouts.append(readout_from_logprobs(logprobs, labels))
        tokens = [300] + [70] * (len(readouts) - 1)
        return DecisionResult(
            readouts=readouts, latency_ms=1.0, model="truth", abstained=abstained, prompt_tokens=tokens
        )


def isolated_flips(n: int, *, rate: float = 0.2, seed: int = 7) -> set[int]:
    """Random single-beat flips, never two in a row (what hysteresis must absorb)."""
    rng = random.Random(seed)  # noqa: S311
    out: set[int] = set()
    for i in range(n):
        if rng.random() < rate and i - 1 not in out:
            out.add(i)
    return out


class ListSource:
    """A FrameSource over a list; `interval_s` paces it like a camera, `fail_at` raises
    once at that index, `stall_at` stops delivering (until closed) at that index."""

    def __init__(
        self,
        frames: Sequence[Frame],
        *,
        live: bool = False,
        interval_s: float = 0.0,
        fail_at: int | None = None,
        stall_at: int | None = None,
        start_ms: int = 0,
    ) -> None:
        self._frames = [f for f in frames if f.t_media_ms >= start_ms]
        self._live = live
        self._interval = interval_s
        self._fail_at = fail_at
        self._stall_at = stall_at
        self._closed = asyncio.Event()
        self.closed = False

    @property
    def live(self) -> bool:
        return self._live

    async def frames(self) -> AsyncIterator[Frame]:
        for i, frame in enumerate(self._frames):
            if self.closed:
                return
            if i == self._fail_at:
                raise RuntimeError("source broke")
            if i == self._stall_at:
                await self._closed.wait()
                return
            if self._interval:
                await asyncio.sleep(self._interval)
            yield frame

    async def close(self) -> None:
        self.closed = True
        self._closed.set()


def stream_and_asks(
    specs: Sequence[AskSpec] = (RED, BOXES), *, kind: StreamKind = StreamKind.FILE
) -> tuple[Stream, list[Ask]]:
    stream = Stream(id=new_id(), name=f"s-{new_id()[-12:]}", kind=kind, uri="/clips/x.mp4", created_at=T0)
    asks = [
        Ask(id=new_id(), stream_id=stream.id, question=s.probe, spec=s, position=i, created_at=T0)
        for i, s in enumerate(specs)
    ]
    return stream, asks


async def seed(store: Store, stream: Stream, asks: Sequence[Ask]) -> None:
    async with store.unit_of_work() as uow:
        await uow.streams.add(stream)
        for ask in asks:
            await uow.asks.add(ask)
        await uow.commit()


def new_run(stream: Stream, mode: RunMode = RunMode.BATCH) -> Run:
    return Run(id=new_id(), stream_id=stream.id, mode=mode, started_at=T0)


def runtime_asks(asks: Sequence[Ask]) -> list[RuntimeAsk]:
    return [RuntimeAsk(a.id, a.spec) for a in asks if a.spec is not None]


FAST_CONFIG = RuntimeConfig(
    backoff_base_s=0.01,
    backoff_max_s=0.05,
    pause_poll_s=0.01,
    stall_s=2.0,
    writer=WriterConfig(flush_interval_s=0.05),
)


def make_deps(
    backend: Any,  # any DecisionBackend
    *,
    executors: Executors,
    store: Store | None = None,
    clock: Clock | None = None,
    **kw: Any,
) -> RuntimeDeps:
    clock = clock or SystemClock()
    return RuntimeDeps(
        scheduler=kw.pop("scheduler", None) or InferenceScheduler(clock, concurrency={"fast": 4, "deep": 1}),
        backend=backend,
        bus=kw.pop("bus", None) or InMemoryEventBus(),
        frame_store=kw.pop("frame_store", None) or InMemoryFrameStore(),
        executors=executors,
        clock=clock,
        store=store,
        **kw,
    )


async def read_all(store: Store, fn: Callable[[UnitOfWork], Any]) -> Any:
    async with store.unit_of_work() as uow:
        return await fn(uow)


def openspan03_threads() -> list[str]:
    """Threads of the engine's pools still alive (the auth pool is owned elsewhere)."""
    return [t.name for t in threading.enumerate() if t.name.startswith(("openspan03-image", "openspan03-io"))]


__all__ = ["InMemoryStore"]


def queued(sub: Any) -> int:  # the in-memory bus's subscription
    """Messages waiting in an in-memory bus subscription."""
    return len(sub._queue)
