"""Smaller JPEGs on request (`max_px` of the frame routes).

The size ladder bounds how many variants exist: a request for `max_px` gets the largest step
that is not above it (never a bigger picture than asked for), so a client that asks for 300
and one that asks for 320 share one cached entry. A picture that is already within the step
is returned as it is, without a re-encode. Resizing is CPU work: callers run `shrink` in the
image pool (`Executors.run_image`); the cache is a small, locked LRU bounded in entries and bytes.
"""

from __future__ import annotations

import threading
from collections import OrderedDict

import cv2
import numpy as np

SIZE_LADDER = (32, 64, 96, 128, 160, 240, 320, 480, 640, 800, 1024, 1280, 1600, 2048)
MAX_PX_LIMIT = SIZE_LADDER[-1]
QUALITY = 80


def step_for(max_px: int) -> int:
    """The largest ladder step not above `max_px` (the smallest step for anything below it)."""
    chosen = SIZE_LADDER[0]
    for step in SIZE_LADDER:
        if step <= max_px:
            chosen = step
    return chosen


def shrink(data: bytes, max_px: int) -> bytes:
    """`data` (a JPEG) scaled so its long side is at most the ladder step for `max_px`; `data`
    itself when it is small enough already. Raises ValueError for bytes that are not an image."""
    step = step_for(max_px)
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("not a decodable JPEG")
    h, w = img.shape[:2]
    long_side = max(h, w)
    if long_side <= step:
        return data
    scale = step / long_side
    size = (max(1, round(w * scale)), max(1, round(h * scale)))
    small = cv2.resize(img, size, interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, QUALITY])
    if not ok:  # pragma: no cover - encoding a small array does not fail
        raise ValueError("could not encode the thumbnail")
    return bytes(buf)


class ThumbnailCache:
    """A thread-safe LRU of finished thumbnails by (source key, step)."""

    def __init__(self, *, max_entries: int = 256, max_bytes: int = 24 * 1024 * 1024) -> None:
        self._max_entries = max_entries
        self._max_bytes = max_bytes
        self._items: OrderedDict[tuple[str, int], bytes] = OrderedDict()
        self._bytes = 0
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def get(self, key: str, max_px: int) -> bytes | None:
        with self._lock:
            found = self._items.get((key, step_for(max_px)))
            if found is None:
                self.misses += 1
                return None
            self._items.move_to_end((key, step_for(max_px)))
            self.hits += 1
            return found

    def put(self, key: str, max_px: int, data: bytes) -> None:
        if len(data) > self._max_bytes // 4:
            return  # never let one picture take a quarter of the cache
        with self._lock:
            slot = (key, step_for(max_px))
            old = self._items.pop(slot, None)
            if old is not None:
                self._bytes -= len(old)
            self._items[slot] = data
            self._bytes += len(data)
            while len(self._items) > self._max_entries or self._bytes > self._max_bytes:
                _, dropped = self._items.popitem(last=False)
                self._bytes -= len(dropped)

    def stats(self) -> tuple[int, int]:
        with self._lock:
            return len(self._items), self._bytes


class RequestLimiter:
    """A token bucket per credential: `rate` requests a second, bursts up to `burst`.

    `take(key, now)` returns 0.0 when the request may go on, else the seconds to wait. The
    table holds at most `max_keys` credentials (the idlest are forgotten), so it cannot grow
    without bound."""

    def __init__(self, *, rate: float, burst: int, max_keys: int = 1024) -> None:
        self._rate = rate
        self._burst = float(burst)
        self._max_keys = max_keys
        self._state: OrderedDict[str, tuple[float, float]] = OrderedDict()  # key -> (tokens, last)
        self._lock = threading.Lock()

    def take(self, key: str, now: float) -> float:
        with self._lock:
            tokens, last = self._state.pop(key, (self._burst, now))
            tokens = min(self._burst, tokens + (now - last) * self._rate)
            if tokens >= 1.0:
                self._state[key] = (tokens - 1.0, now)
                wait = 0.0
            else:
                self._state[key] = (tokens, now)
                wait = (1.0 - tokens) / self._rate
            while len(self._state) > self._max_keys:
                self._state.popitem(last=False)
            return wait
