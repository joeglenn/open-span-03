"""Live preview (task 5.3): the analysis frames of running streams, for /ws/preview/{run}.

`PreviewTap` wraps the app's FrameStore. The stream runtime puts every analysis frame
there (the sampled, scaled JPEG it hands to the model) before the frame's beat; the tap
passes each call through unchanged and, on the way, notes:

- per run, when the newest frame arrived (monotonic clock): the monitors' "last frame
  age", kept for every run, a few bytes each;
- per run with at least one preview listener, the newest `keep` frames (the same bytes
  object, no copy) by media time, so the preview socket can send the exact frame of each
  beat when the beat is published. Runs without a listener keep no frames.

Nothing here blocks or copies image data; it runs on the event loop.

Binary preview message (`encode_preview`): a 20-byte header, then the JPEG.

| Bytes | Content                                                      |
|-------|--------------------------------------------------------------|
| 0-3   | magic `OSPF`                                                 |
| 4-11  | `t_ms`, unsigned 64-bit big-endian: media time of the frame  |
| 12-19 | `wall_ms`, unsigned 64-bit big-endian: Unix ms when the frame entered analysis |
| 20-   | the JPEG                                                     |
"""

from __future__ import annotations

import struct
from collections import OrderedDict
from collections.abc import Iterator, Set
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Final

import cv2
import numpy as np

from openspan03.adapters.sources.ffmpeg import MjpegParser
from openspan03.clock import Clock
from openspan03.ports.storage import FrameStore

PREVIEW_MAGIC: Final = b"OSPF"
_HEADER: Final = struct.Struct(">4sQQ")
PREVIEW_HEADER_BYTES: Final = _HEADER.size  # 20


# The preview is a picture for people, not what the model reads: a stream set to a larger
# picture size (docs/models.md, Picture size) is shrunk to this before it goes over the socket,
# so the bandwidth of a preview does not grow with the setting. 448 px is the default frame size.
PREVIEW_MAX_SIDE: Final = 448
PREVIEW_QUALITY: Final = 80


def fit_preview(jpeg: bytes, max_side: int = PREVIEW_MAX_SIDE) -> bytes:
    """`jpeg` unchanged when its long side is at most `max_side` (read from the header, no
    decode); else the picture scaled to that side. CPU work: run it in the image pool."""
    parser = MjpegParser(max_frame_bytes=max(len(jpeg), 1) + 1)
    frames = parser.feed(jpeg)
    if frames and max(frames[0].width, frames[0].height) <= max_side:
        return jpeg
    img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return jpeg
    h, w = img.shape[:2]
    scale = max_side / max(h, w)
    if scale >= 1.0:
        return jpeg
    small = cv2.resize(
        img, (max(1, round(w * scale)), max(1, round(h * scale))), interpolation=cv2.INTER_AREA
    )
    ok, buf = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, PREVIEW_QUALITY])
    return bytes(buf) if ok else jpeg


@dataclass(frozen=True, slots=True)
class PreviewFrame:
    t_ms: int
    wall_ms: int
    jpeg: bytes


def encode_preview(frame: PreviewFrame) -> bytes:
    return _HEADER.pack(PREVIEW_MAGIC, max(0, frame.t_ms), max(0, frame.wall_ms)) + frame.jpeg


def decode_preview(message: bytes) -> PreviewFrame:
    """The inverse of encode_preview (clients and tests)."""
    if len(message) < PREVIEW_HEADER_BYTES:
        raise ValueError("preview message shorter than its header")
    magic, t_ms, wall_ms = _HEADER.unpack_from(message)
    if magic != PREVIEW_MAGIC:
        raise ValueError("not a preview message")
    return PreviewFrame(t_ms, wall_ms, message[PREVIEW_HEADER_BYTES:])


class PreviewTap:
    """A FrameStore that records analysis frames for previews (module docstring)."""

    def __init__(self, inner: FrameStore, clock: Clock, *, keep: int = 32, max_runs: int = 4096) -> None:
        if keep < 1:
            raise ValueError("keep must be at least 1")
        self.inner = inner
        self._clock = clock
        self._keep = keep
        self._max_runs = max_runs
        self._listeners: dict[str, int] = {}
        self._frames: dict[str, OrderedDict[int, PreviewFrame]] = {}
        self._last: OrderedDict[str, float] = OrderedDict()  # run -> monotonic time of the newest frame

    # --- preview side ----------------------------------------------------------------------

    @contextmanager
    def listen(self, run_id: str) -> Iterator[None]:
        """Keep this run's newest frames while the block runs (one per preview socket)."""
        self._listeners[run_id] = self._listeners.get(run_id, 0) + 1
        try:
            yield
        finally:
            left = self._listeners.get(run_id, 1) - 1
            if left <= 0:
                self._listeners.pop(run_id, None)
                self._frames.pop(run_id, None)
            else:
                self._listeners[run_id] = left

    def frame(self, run_id: str, t_ms: int) -> PreviewFrame | None:
        """The analysis frame of the beat at `t_ms` (None if it was not kept)."""
        frames = self._frames.get(run_id)
        return None if frames is None else frames.get(t_ms)

    def latest(self, run_id: str) -> PreviewFrame | None:
        frames = self._frames.get(run_id)
        if not frames:
            return None
        return frames[next(reversed(frames))]

    def last_frame_age_s(self, run_id: str) -> float | None:
        """Seconds since the run's newest analysis frame (None: none since the app started)."""
        at = self._last.get(run_id)
        return None if at is None else max(0.0, self._clock.monotonic() - at)

    # --- FrameStore ----------------------------------------------------------------------------

    async def put(self, run_id: str, t_media_ms: int, jpeg: bytes) -> str:
        key = await self.inner.put(run_id, t_media_ms, jpeg)
        self._last[run_id] = self._clock.monotonic()
        self._last.move_to_end(run_id)
        while len(self._last) > self._max_runs:
            self._last.popitem(last=False)
        if run_id in self._listeners:
            frames = self._frames.setdefault(run_id, OrderedDict())
            wall_ms = round(self._clock.now().timestamp() * 1000)
            frames[t_media_ms] = PreviewFrame(t_media_ms, wall_ms, jpeg)
            frames.move_to_end(t_media_ms)
            while len(frames) > self._keep:
                frames.popitem(last=False)
        return key

    async def get(self, key: str) -> bytes:
        return await self.inner.get(key)

    async def delete(self, key: str) -> None:
        await self.inner.delete(key)

    async def delete_run(self, run_id: str) -> int:
        self._last.pop(run_id, None)
        self._frames.pop(run_id, None)
        return await self.inner.delete_run(run_id)

    async def pin(self, key: str) -> bool:
        return await self.inner.pin(key)

    async def sweep(self, *, max_age_s: float, keep: Set[str] = frozenset()) -> int:
        return await self.inner.sweep(max_age_s=max_age_s, keep=keep)
