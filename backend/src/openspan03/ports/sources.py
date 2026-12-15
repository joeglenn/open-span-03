"""Frame source port: where frames come from (file, RTSP, HTTP, browser push, demo)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class Frame:
    """One decoded frame, JPEG-encoded. `t_media_ms` is the position in the media."""

    seq: int  # 0, 1, 2, ... in delivery order
    t_media_ms: int
    wall_time: datetime
    width: int
    height: int
    jpeg: bytes


@runtime_checkable
class FrameSource(Protocol):
    """Delivers frames in media order (t_media_ms never decreases).

    `frames()` may be iterated once. A finite source (file) ends the iteration at the
    end of the media; a live source runs until close(). Errors opening or reading the
    source raise openspan03.errors.SourceError.
    """

    @property
    def live(self) -> bool:
        """True for live sources (drop frames to stay real time), False for files."""
        ...

    def frames(self) -> AsyncIterator[Frame]: ...

    async def close(self) -> None:
        """Stop delivering; idempotent. A running `frames()` iteration ends."""
        ...


# --- Live sources that supervise themselves (Phase 5) -------------------------------------
# Camera and push sources reconnect on their own and run their own stall watchdog. The
# stream runtime then skips its watchdog for them and shows their status as `degraded`.

SourceState = Literal["connecting", "running", "degraded", "closed", "failed"]


@dataclass(frozen=True, slots=True)
class SourceStatus:
    """Where a self-supervised source stands.

    `reason` is stable (connecting, auth_failed, unreachable, stalled, bad_stream, ended,
    blocked, idle, ...); `detail` is a short text with no credentials in it.
    """

    state: SourceState
    reason: str | None = None
    detail: str | None = None
    attempt: int = 0  # connection attempts since the last frame
    retry_in_s: float | None = None


StatusListener = Callable[[SourceStatus], None]


@runtime_checkable
class SupervisedSource(Protocol):
    @property
    def status(self) -> SourceStatus: ...

    def set_status_listener(self, listener: StatusListener | None) -> None:
        """Called (on the event loop) with each new status; replaces the previous one."""
        ...
