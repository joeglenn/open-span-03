"""A stand-in for ONE llama-server slot that costs time the way the real one does, and a
virtual-time event loop to run it in.

Why this exists: the fakes answered in milliseconds, had no queue and no prompt cache, so a
scheduler that wasted two thirds of the model's time looked healthy in every test. This one
keeps what matters for scheduling (measured on the real server, see
docs/benchmarks/phase0-engine.md and the scratch run described in docs/operations.md):

- ONE slot: requests are served one at a time, in the order they arrive;
- ONE prompt cache: it holds the prefix of the last prompt served (system + picture). An ask
  whose prefix is the cached one pays only for its task text; any other pays for the picture;
- a request abandoned by its client is still served to the end (llama-server notices the
  closed connection only between batches), so the slot stays busy and its cache is what that
  request left behind.

The default costs are the median wall time per ask measured on the scratch copy while three
cameras shared the model and nothing else ran on the deep model: 0.56 s for an ask that pays for
the picture, 0.17 s for one that reuses it. The deep model shares the GPU, and while it was
answering the same asks took 0.90 s and 0.25 s (1.6 times as long): `deep_busy` says when, as a
function of time, and `deep_factor` how much slower.
"""

from __future__ import annotations

import asyncio
import selectors
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from openspan03.clock import Clock

PICTURE_TOKENS = 437  # timings.prompt_n of an ask that pays for the picture, minus its task text
TASK_TOKENS = 40


@dataclass(slots=True)
class Served:
    """One ask as the server saw it."""

    stream: str
    beat: int
    ask: int
    prompt_n: int  # tokens evaluated (cache_n is the rest)
    cache_n: int
    started: float
    ended: float
    abandoned: bool = False  # the client had gone when the server finished


@dataclass(slots=True)
class SlotServer:
    clock: Clock
    picture_s: float = 0.56
    reuse_s: float = 0.17
    deep_busy: Callable[[float], bool] = lambda t: False
    deep_factor: float = 1.6
    served: list[Served] = field(default_factory=list)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    _cached: tuple[str, int] | None = None  # (stream, beat): the picture the slot holds

    async def decide(self, stream: str, beat: int, asks: int) -> list[Served]:
        """The asks of one request, one HTTP call each, back to back (llama_chat.decide)."""
        out: list[Served] = []
        for i in range(asks):
            work = asyncio.ensure_future(self._serve(stream, beat, i))
            try:
                out.append(await asyncio.shield(work))
            except asyncio.CancelledError:
                work.add_done_callback(lambda w: setattr(w.result(), "abandoned", True))
                raise
        return out

    async def _serve(self, stream: str, beat: int, ask: int) -> Served:
        async with self._lock:
            hit = self._cached == (stream, beat)
            started = self.clock.monotonic()
            cost = self.reuse_s if hit else self.picture_s
            await asyncio.sleep(cost * (self.deep_factor if self.deep_busy(started) else 1.0))
            self._cached = (stream, beat)
            row = Served(
                stream=stream,
                beat=beat,
                ask=ask,
                prompt_n=TASK_TOKENS if hit else PICTURE_TOKENS + TASK_TOKENS,
                cache_n=PICTURE_TOKENS if hit else 0,
                started=started,
                ended=self.clock.monotonic(),
            )
            self.served.append(row)
            return row


# --- virtual time ----------------------------------------------------------------------------


class _JumpingSelector(selectors.BaseSelector):
    """Never sleeps: when the loop would wait `timeout` seconds, time moves on by that much."""

    def __init__(self, loop: VirtualLoop) -> None:
        self._loop = loop
        self._real = selectors.DefaultSelector()

    def register(self, fileobj: Any, events: int, data: Any = None) -> Any:
        return self._real.register(fileobj, events, data)

    def unregister(self, fileobj: Any) -> Any:
        return self._real.unregister(fileobj)

    def modify(self, fileobj: Any, events: int, data: Any = None) -> Any:
        return self._real.modify(fileobj, events, data)

    def select(self, timeout: float | None = None) -> list[tuple[Any, int]]:
        ready = self._real.select(0)
        if not ready and timeout:
            self._loop.jump(timeout)
        return ready

    def close(self) -> None:
        self._real.close()

    def get_map(self) -> Any:
        return self._real.get_map()


class VirtualLoop(asyncio.SelectorEventLoop):
    """An asyncio loop on a virtual clock: `asyncio.sleep(5)` and `asyncio.timeout(5)` cost no real
    time and fire in order, so a three-minute scene of three cameras runs in milliseconds."""

    def __init__(self) -> None:
        self._now = 1000.0
        super().__init__(_JumpingSelector(self))

    def time(self) -> float:
        return self._now

    def jump(self, seconds: float) -> None:
        self._now += seconds


class LoopClock:
    """The app's Clock on the virtual loop."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def now(self) -> Any:  # pragma: no cover - the scheduler needs monotonic() only
        return datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=self._loop.time())

    def monotonic(self) -> float:
        return self._loop.time()

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


def run_virtual[T](scenario: Callable[[LoopClock], Coroutine[Any, Any, T]]) -> T:
    """Run `scenario(clock)` to its end on a virtual loop."""
    loop = VirtualLoop()
    try:
        asyncio.set_event_loop(loop)
        return loop.run_until_complete(scenario(LoopClock(loop)))
    finally:
        asyncio.set_event_loop(None)
        loop.close()
