"""In-memory frame store for tests."""

from __future__ import annotations

import re
from collections.abc import Set

from openspan03.clock import Clock, SystemClock
from openspan03.errors import NotFound
from openspan03.ports.storage import frame_key

_KEY = re.compile(r"(?P<run>[A-Za-z0-9][A-Za-z0-9_-]{0,63})/\d{12}\.jpg")


class InMemoryFrameStore:
    def __init__(self, *, clock: Clock | None = None) -> None:
        self._clock = clock or SystemClock()
        self._frames: dict[str, bytes] = {}
        self._written: dict[str, float] = {}  # key -> clock time of the last write
        self.pinned: set[str] = set()

    async def put(self, run_id: str, t_media_ms: int, jpeg: bytes) -> str:
        key = frame_key(run_id, t_media_ms)
        self._frames[key] = jpeg
        self._written[key] = self._clock.now().timestamp()
        return key

    async def get(self, key: str) -> bytes:
        try:
            return self._frames[key]
        except KeyError:
            raise NotFound(f"frame {key}") from None

    async def delete(self, key: str) -> None:
        self._frames.pop(key, None)
        self._written.pop(key, None)
        self.pinned.discard(key)

    async def delete_run(self, run_id: str) -> int:
        keys = [k for k in self._frames if k.startswith(f"{run_id}/")]
        for k in keys:
            await self.delete(k)
        return len(keys)

    async def pin(self, key: str) -> bool:
        if key not in self._frames:
            return False
        self.pinned.add(key)
        return True

    async def sweep(self, *, max_age_s: float, keep: Set[str] = frozenset()) -> int:
        cutoff = self._clock.now().timestamp() - max_age_s
        newest: dict[str, float] = {}
        for key, at in self._written.items():
            match = _KEY.fullmatch(key)
            if match:
                newest[match["run"]] = max(at, newest.get(match["run"], at))
        removed = 0
        for run_id, at in newest.items():
            if run_id not in keep and at < cutoff:
                removed += await self.delete_run(run_id)
        return removed
