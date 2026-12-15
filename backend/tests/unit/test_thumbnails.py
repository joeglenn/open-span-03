"""max_px pictures, their cache and the per-credential request limiter (services/thumbnails.py)."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pytest

from openspan03.services.thumbnails import SIZE_LADDER, RequestLimiter, ThumbnailCache, shrink, step_for
from tests.runtime_support import draw, jpeg_of

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "camera_trap_heron.webm"


def size_of(jpeg: bytes) -> tuple[int, int]:
    img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    assert img is not None
    return img.shape[1], img.shape[0]


def real_frame() -> bytes:
    cap = cv2.VideoCapture(str(FIXTURE))
    try:
        ok, img = cap.read()
    finally:
        cap.release()
    assert ok, "OpenCV cannot read the VP9 fixture: the decoder of this image is broken, not the test"
    return jpeg_of(np.asarray(img, dtype=np.uint8))


def test_the_largest_step_not_above_the_request() -> None:
    assert [step_for(n) for n in (32, 33, 159, 160, 300, 320, 2048, 5000)] == [
        32,
        32,
        128,
        160,
        240,
        320,
        2048,
        2048,
    ]
    assert step_for(1) == SIZE_LADDER[0]  # below the ladder: the smallest step


def test_shrink_keeps_the_aspect_ratio_and_never_enlarges() -> None:
    wide = jpeg_of(draw(1000, w=640, h=360))
    w, h = size_of(shrink(wide, 300))  # 300 -> step 240
    assert (w, h) == (240, 135)
    assert shrink(wide, 1024) is wide  # already within the step: the same bytes, no re-encode
    assert size_of(shrink(wide, 2048)) == (640, 360)


def test_shrink_of_a_real_camera_trap_frame() -> None:
    frame = real_frame()
    fw, fh = size_of(frame)
    small = shrink(frame, 160)
    w, h = size_of(small)
    assert max(w, h) == 160
    assert abs(w / h - fw / fh) < 0.02
    assert len(small) < len(frame)


def test_shrink_refuses_what_is_not_an_image() -> None:
    with pytest.raises(ValueError, match="decodable"):
        shrink(b"not a jpeg", 128)


def test_cache_hits_by_step_and_stays_bounded() -> None:
    cache = ThumbnailCache(max_entries=3, max_bytes=1000)
    cache.put("a", 300, b"x" * 100)  # step 240
    assert cache.get("a", 250) == b"x" * 100  # the same step
    assert cache.get("a", 320) is None  # another step
    for key in "bcd":
        cache.put(key, 128, b"y" * 100)
    assert cache.get("a", 240) is None  # the oldest went when the fourth came
    entries, size = cache.stats()
    assert entries == 3
    assert size <= 1000
    cache.put("big", 128, b"z" * 500)  # a quarter of the cache at most
    assert cache.get("big", 128) is None
    assert (cache.hits, cache.misses) == (1, 3)


def test_limiter_is_a_token_bucket_per_credential() -> None:
    limiter = RequestLimiter(rate=2.0, burst=3)
    assert [limiter.take("t1", 0.0) for _ in range(3)] == [0.0, 0.0, 0.0]
    wait = limiter.take("t1", 0.0)
    assert wait == pytest.approx(0.5)  # one token takes half a second at 2 a second
    assert limiter.take("t2", 0.0) == 0.0  # another credential has its own bucket
    assert limiter.take("t1", 0.6) == 0.0  # refilled by then
    assert limiter.take("t1", 0.6) > 0.0


def test_limiter_forgets_the_idlest_keys() -> None:
    limiter = RequestLimiter(rate=1.0, burst=1, max_keys=3)
    for i in range(10):
        limiter.take(f"k{i}", float(i))
    assert len(limiter._state) == 3
