"""Frame store port: kept frames (JPEG bytes) outside the database.

Recent frames live in a bounded ring per run; `pin` moves a frame (an event's frame,
a keyframe) out of the ring so eviction never removes it; `sweep` is retention.
"""

from __future__ import annotations

from collections.abc import Set
from typing import Protocol, runtime_checkable


def frame_key(run_id: str, t_media_ms: int) -> str:
    """The key (relative path) of a kept frame, shared by every frame store."""
    return f"{run_id}/{t_media_ms:012d}.jpg"


@runtime_checkable
class FrameStore(Protocol):
    async def put(self, run_id: str, t_media_ms: int, jpeg: bytes) -> str:
        """Store a frame; returns its key (a relative path). Same run and time: overwritten."""
        ...

    async def get(self, key: str) -> bytes:
        """The frame's bytes; raises openspan03.errors.NotFound for an unknown key."""
        ...

    async def delete(self, key: str) -> None:
        """Remove a frame; an unknown key is ignored."""
        ...

    async def delete_run(self, run_id: str) -> int:
        """Remove every frame of a run; returns how many were removed."""
        ...

    async def pin(self, key: str) -> bool:
        """Keep this frame until its run is deleted; the key does not change.

        True when the frame is pinned (now or already); False when it does not exist.
        """
        ...

    async def sweep(self, *, max_age_s: float, keep: Set[str] = frozenset()) -> int:
        """Retention: remove every run (ring and pinned frames) whose newest frame is
        older than `max_age_s`, except the runs in `keep`. Returns the frames removed."""
        ...
