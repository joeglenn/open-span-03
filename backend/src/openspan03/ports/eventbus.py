"""Event bus port: in-process pub-sub (WebSocket hub, webhooks, memory writer)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class Subscription(Protocol):
    """Messages of one topic, in publish order.

    The queue is bounded: when a slow subscriber falls behind, the oldest messages are
    dropped (latest wins) and `dropped` counts them. Publishers never block.
    """

    @property
    def dropped(self) -> int: ...

    def __aiter__(self) -> AsyncIterator[Any]: ...

    async def get(self) -> Any:  # noqa: ANN401  # messages are arbitrary
        """Next message; waits while none is queued; raises StopAsyncIteration once closed."""
        ...

    def close(self) -> None:
        """Unsubscribe; idempotent. Iteration ends after the queued messages."""
        ...


@runtime_checkable
class EventBus(Protocol):
    def publish(self, topic: str, message: Any) -> int:  # noqa: ANN401  # topics carry different message types
        """Deliver to every current subscriber of `topic`; returns how many got it."""
        ...

    def subscribe(self, topic: str, *, maxsize: int = 256) -> Subscription: ...
