"""Push source (task 5.2): JPEG frames pushed in by a producer (browser webcam or screen).

The WebSocket endpoint (`/ws/push/{stream}`, wired later) is the producer: it calls
`await PushHub.push(stream_id, data)` for each binary message and sends the verdict
back. The stream runtime is the consumer: its source factory opens a `PushSource`
through the hub and iterates `frames()`.

Each pushed frame passes, in this order (cheap checks first, on the event loop):

1. the source is open                         -> else `not_watching` / `closed`
2. size cap (`max_bytes`)                     -> `too_large`
3. rate cap (token bucket, `max_fps`)         -> `too_fast`
4. in a worker thread (the image pool): one complete JPEG with a size header and no
   trailing bytes, inside the dimension cap, and decodable    -> `not_jpeg`,
   `bad_dimensions`; frames larger than `max_side` are scaled down and re-encoded there
   so pushed frames look like camera frames.

Accepted frames go into a one-slot buffer: the newest wins, a frame the consumer did not
take yet is dropped and counted. Media time is wall-clock (`Timebase`). No frame for
`idle_timeout_s` ends `frames()` (status `idle`), as the end of a file would.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from concurrent.futures import Executor
from dataclasses import dataclass, replace
from typing import Final

import cv2
import numpy as np

from openspan03.adapters.sources.ffmpeg import JpegFrame, MjpegError, MjpegParser
from openspan03.adapters.sources.network import Timebase
from openspan03.clock import Clock, SystemClock
from openspan03.ports.sources import Frame, SourceStatus, StatusListener

log = logging.getLogger("openspan03.sources.push")

# Stable rejection reasons (sent back to the producer).
REJECTIONS: Final = frozenset(
    {"not_watching", "closed", "too_large", "too_fast", "not_jpeg", "bad_dimensions"}
)


@dataclass(frozen=True, slots=True)
class PushLimits:
    max_bytes: int = 2 * 1024 * 1024
    max_fps: float = 10.0  # sustained frames per second a producer may send
    burst: int = 5  # frames it may send at once above that rate
    max_width: int = 3840
    max_height: int = 2160
    min_side: int = 16
    max_side: int = 448  # larger frames are scaled down to this (as the camera source does)
    quality: int = 90  # JPEG quality of re-encoded frames
    idle_timeout_s: float = 30.0

    def __post_init__(self) -> None:
        if self.max_bytes < 1024:
            raise ValueError("max_bytes must be at least 1024")
        if self.max_fps <= 0 or self.burst < 1:
            raise ValueError("max_fps must be positive and burst at least 1")
        if self.min_side < 1 or self.max_width < self.min_side or self.max_height < self.min_side:
            raise ValueError("dimension limits are inconsistent")
        if self.max_side < 16:
            raise ValueError("max_side must be at least 16")
        if self.idle_timeout_s <= 0:
            raise ValueError("idle_timeout_s must be positive")


@dataclass(frozen=True, slots=True)
class PushVerdict:
    accepted: bool
    reason: str | None = None  # one of REJECTIONS when not accepted
    detail: str | None = None

    @classmethod
    def reject(cls, reason: str, detail: str) -> PushVerdict:
        if reason not in REJECTIONS:
            raise ValueError(f"unknown rejection {reason!r}")
        return cls(False, reason, detail)


ACCEPTED: Final = PushVerdict(True)


class _Invalid(ValueError):
    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason


def validate_jpeg(data: bytes, limits: PushLimits) -> JpegFrame:
    """One JPEG within the limits, scaled down to max_side (runs in a worker thread)."""
    parser = MjpegParser(max_frame_bytes=limits.max_bytes)
    try:
        frames = parser.feed(data)
    except MjpegError as exc:
        raise _Invalid("too_large", str(exc)) from None
    if len(frames) != 1 or parser.pending_bytes or parser.skipped_bytes or frames[0].jpeg != data:
        raise _Invalid("not_jpeg", "the message is not exactly one complete JPEG image")
    w, h = frames[0].width, frames[0].height
    if min(w, h) < limits.min_side or w > limits.max_width or h > limits.max_height:
        raise _Invalid(
            "bad_dimensions",
            f"{w}x{h} is outside {limits.min_side}..{limits.max_width}x{limits.max_height}",
        )
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if img is None or img.shape[1] != w or img.shape[0] != h:
        raise _Invalid("not_jpeg", "the JPEG image cannot be decoded")
    if max(w, h) <= limits.max_side:
        return frames[0]
    scale = limits.max_side / max(w, h)
    nw, nh = max(1, round(w * scale)), max(1, round(h * scale))
    small = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, limits.quality])
    if not ok:  # pragma: no cover  # OpenCV encodes any BGR image
        raise _Invalid("not_jpeg", "the frame cannot be re-encoded")
    return JpegFrame(buf.tobytes(), nw, nh)


class _TokenBucket:
    def __init__(self, rate: float, burst: int, clock: Clock) -> None:
        self._rate, self._burst, self._clock = rate, float(burst), clock
        self._tokens = float(burst)
        self._at = clock.monotonic()

    def take(self) -> bool:
        now = self._clock.monotonic()
        self._tokens = min(self._burst, self._tokens + (now - self._at) * self._rate)
        self._at = now
        if self._tokens >= 1.0:
            self._tokens -= 1.0
            return True
        return False


class PushSource:
    """A live FrameSource fed by `push()`; latest wins; ends after `idle_timeout_s` without frames."""

    supervises_stalls: Final = True  # the idle timeout is its watchdog

    def __init__(
        self,
        *,
        limits: PushLimits | None = None,
        executor: Executor | None = None,
        clock: Clock | None = None,
        timebase: Timebase | None = None,
        start_ms: int = 0,
        on_status: StatusListener | None = None,
    ) -> None:
        self.limits = limits or PushLimits()
        self._executor = executor
        self._clock = clock or SystemClock()
        self._timebase = timebase or Timebase(self._clock, start_ms)
        self._start_ms = start_ms
        self._bucket = _TokenBucket(self.limits.max_fps, self.limits.burst, self._clock)
        self._listener = on_status
        self._status = SourceStatus("connecting", "connecting", "waiting for the first pushed frame")
        self._slot: JpegFrame | None = None
        self._slot_n = -1  # submission number of the frame in the slot
        self._submitted = 0
        self._wake = asyncio.Event()
        self._ended = False
        self._closed = False
        self._started = False
        self.accepted = 0
        self.dropped = 0  # accepted frames replaced before the consumer took them
        self.rejected: dict[str, int] = {}

    @property
    def live(self) -> bool:
        return True

    @property
    def status(self) -> SourceStatus:
        return self._status

    def set_status_listener(self, listener: StatusListener | None) -> None:
        self._listener = listener

    def _reject(self, reason: str, detail: str) -> PushVerdict:
        self.rejected[reason] = self.rejected.get(reason, 0) + 1
        return PushVerdict.reject(reason, detail)

    async def push(self, data: bytes) -> PushVerdict:
        """Offer one JPEG frame; the verdict says whether it was taken and why not."""
        if self._closed or self._ended:
            return self._reject("closed", "the source is closed")
        if len(data) > self.limits.max_bytes:
            return self._reject("too_large", f"{len(data)} bytes; the limit is {self.limits.max_bytes}")
        if not self._bucket.take():
            return self._reject("too_fast", f"more than {self.limits.max_fps:g} frames per second")
        n = self._submitted
        self._submitted += 1
        loop = asyncio.get_running_loop()
        try:
            frame = await loop.run_in_executor(self._executor, validate_jpeg, data, self.limits)
        except _Invalid as exc:
            return self._reject(exc.reason, str(exc))
        if self._closed or self._ended:
            return self._reject("closed", "the source is closed")
        if n > self._slot_n:  # validated out of order: an older frame never replaces a newer one
            if self._slot is not None:
                self.dropped += 1
            self._slot, self._slot_n = frame, n
            self._wake.set()
        else:
            self.dropped += 1
        self.accepted += 1
        return ACCEPTED

    def end(self) -> None:
        """The producer is done: `frames()` delivers what is waiting, then ends."""
        self._ended = True
        self._wake.set()

    async def close(self) -> None:
        self._closed = True
        self._wake.set()
        self._set_status(SourceStatus("closed"))

    async def frames(self) -> AsyncIterator[Frame]:
        if self._started:
            raise RuntimeError("frames() may be iterated once")
        self._started = True
        seq = 0
        last_t = self._start_ms - 1
        loop = asyncio.get_running_loop()
        while not self._closed:
            if self._slot is not None:
                frame, self._slot = self._slot, None
                t_ms = self._timebase.now_ms(last_t + 1 if seq else self._start_ms)
                last_t = t_ms
                if seq == 0 or self._status.state != "running":
                    self._set_status(SourceStatus("running"))
                yield Frame(seq, t_ms, self._clock.now(), frame.width, frame.height, frame.jpeg)
                seq += 1
                continue
            if self._ended:
                return
            self._wake.clear()
            deadline = loop.time() + self.limits.idle_timeout_s
            try:
                async with asyncio.timeout_at(deadline):
                    await self._wake.wait()
            except TimeoutError:
                detail = f"no frame pushed for {self.limits.idle_timeout_s:g} s"
                self._set_status(SourceStatus("degraded", "idle", detail))
                log.info("push source: %s; ending", detail)
                return

    def _set_status(self, status: SourceStatus) -> None:
        if status == self._status:
            return
        self._status = status
        if self._listener is not None:
            try:
                self._listener(status)
            except Exception:
                log.exception("source status listener failed")


class PushHub:
    """The push sources of the running streams, by stream id (one each).

    The source factory opens a source here when a run (re)starts; the WebSocket endpoint
    pushes into whatever source is current for the stream.
    """

    def __init__(
        self,
        *,
        limits: PushLimits | None = None,
        executor: Executor | None = None,
        clock: Clock | None = None,
    ) -> None:
        self.limits = limits or PushLimits()
        self._executor = executor
        self._clock = clock or SystemClock()
        self._sources: dict[str, PushSource] = {}

    def open(
        self,
        stream_id: str,
        *,
        start_ms: int = 0,
        timebase: Timebase | None = None,
        max_side: int | None = None,
    ) -> PushSource:
        """A new source for the stream; a previous one is ended (its run is restarting).
        `max_side`: the stream's own frame size (frames above it are scaled down; the client
        still chooses what it sends, and a smaller frame is never enlarged)."""
        old = self._sources.pop(stream_id, None)
        if old is not None:
            old.end()
        source = PushSource(
            limits=self.limits if max_side is None else replace(self.limits, max_side=max_side),
            executor=self._executor,
            clock=self._clock,
            timebase=timebase,
            start_ms=start_ms,
        )
        self._sources[stream_id] = source
        return source

    def source(self, stream_id: str) -> PushSource | None:
        source = self._sources.get(stream_id)
        if source is not None and source._closed:  # same module
            del self._sources[stream_id]
            return None
        return source

    async def push(self, stream_id: str, data: bytes) -> PushVerdict:
        source = self.source(stream_id)
        if source is None:
            return PushVerdict.reject("not_watching", "the stream is not being watched")
        return await source.push(data)

    async def close(self, stream_id: str) -> None:
        source = self._sources.pop(stream_id, None)
        if source is not None:
            with contextlib.suppress(Exception):
                await source.close()
