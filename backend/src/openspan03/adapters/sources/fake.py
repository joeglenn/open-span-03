"""In-memory frame source for tests: plays a fixed list of frames."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime, timedelta

from openspan03.ports.sources import Frame

# A valid 1x1 JPEG; fake frames only need to look like JPEG.
_JPEG = bytes.fromhex(
    "ffd8ffe000104a46494600010100000100010000ffdb004300080606070605080707070909080a0c140d0c0b0b0c1912130f"
    "141d1a1f1e1d1a1c1c20242e2720222c231c1c2837292c30313434341f27393d38323c2e333432ffc0000b080001000101011100"
    "ffc4001f0000010501010101010100000000000000000102030405060708090a0bffc400b5100002010303020403050504040000"
    "017d01020300041105122131410613516107227114328191a1082342b1c11552d1f02433627282090a161718191a2526272829"
    "2a3435363738393a434445464748494a535455565758595a636465666768696a737475767778797a838485868788898a9293"
    "9495969798999aa2a3a4a5a6a7a8a9aab2b3b4b5b6b7b8b9bac2c3c4c5c6c7c8c9cad2d3d4d5d6d7d8d9dae1e2e3e4e5e6e7"
    "e8e9eaf1f2f3f4f5f6f7f8f9faffda0008010100003f00fbd3ffd9"
)


class FakeFrameSource:
    def __init__(self, frames: Sequence[Frame], *, live: bool = False) -> None:
        self._frames = list(frames)
        self._live = live
        self._closed = False

    @classmethod
    def of_count(
        cls, count: int, *, fps: float = 5.0, start: datetime | None = None, live: bool = False
    ) -> FakeFrameSource:
        """`count` frames at `fps`, each the same tiny JPEG."""
        t0 = start or datetime(2026, 1, 1, tzinfo=UTC)
        step_ms = round(1000 / fps)
        frames = [
            Frame(
                seq=i,
                t_media_ms=i * step_ms,
                wall_time=t0 + timedelta(milliseconds=i * step_ms),
                width=1,
                height=1,
                jpeg=_JPEG,
            )
            for i in range(count)
        ]
        return cls(frames, live=live)

    @property
    def live(self) -> bool:
        return self._live

    async def frames(self) -> AsyncIterator[Frame]:
        for frame in self._frames:
            if self._closed:
                return
            yield frame

    async def close(self) -> None:
        self._closed = True
