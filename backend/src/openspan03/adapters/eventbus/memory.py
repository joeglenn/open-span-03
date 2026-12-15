"""In-process event bus: bounded per-subscriber queues, latest wins, publishers never block."""

from __future__ import annotations

import asyncio
from collections import defaultdict, deque
from collections.abc import AsyncIterator
from typing import Any


class _Subscription:
    def __init__(self, bus: InMemoryEventBus, topic: str, maxsize: int) -> None:
        if maxsize < 1:
            raise ValueError("maxsize must be >= 1")
        self._bus = bus
        self._topic = topic
        self._queue: deque[Any] = deque(maxlen=maxsize)
        self._dropped = 0
        self._closed = False
        self._wakeup = asyncio.Event()

    @property
    def dropped(self) -> int:
        return self._dropped

    def _deliver(self, message: Any) -> None:  # noqa: ANN401  # topics carry different message types
        if len(self._queue) == self._queue.maxlen:
            self._dropped += 1  # deque(maxlen) drops the oldest
        self._queue.append(message)
        self._wakeup.set()

    async def get(self) -> Any:  # noqa: ANN401  # topics carry different message types
        while not self._queue:
            if self._closed:
                raise StopAsyncIteration
            self._wakeup.clear()
            await self._wakeup.wait()
        return self._queue.popleft()

    def __aiter__(self) -> AsyncIterator[Any]:
        return self

    async def __anext__(self) -> Any:  # noqa: ANN401  # topics carry different message types
        return await self.get()

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._bus._unsubscribe(self._topic, self)
            self._wakeup.set()


class InMemoryEventBus:
    def __init__(self) -> None:
        self._subs: defaultdict[str, list[_Subscription]] = defaultdict(list)

    def publish(self, topic: str, message: Any) -> int:  # noqa: ANN401  # topics carry different message types
        subs = list(self._subs.get(topic, ()))
        for sub in subs:
            sub._deliver(message)
        return len(subs)

    def subscribe(self, topic: str, *, maxsize: int = 256) -> _Subscription:
        sub = _Subscription(self, topic, maxsize)
        self._subs[topic].append(sub)
        return sub

    def _unsubscribe(self, topic: str, sub: _Subscription) -> None:
        subs = self._subs.get(topic)
        if subs is not None and sub in subs:
            subs.remove(sub)
            if not subs:
                del self._subs[topic]
