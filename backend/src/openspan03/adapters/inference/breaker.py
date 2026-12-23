"""One circuit breaker per inference endpoint (plan 2.11): closed, open, half-open.

Closed: requests pass; `failure_threshold` consecutive failures (unreachable or timed
out) open it. Open: requests fail at once with InferenceUnavailable, for
`reset_after_s`. Then half-open: one trial request passes; its success closes the
breaker, its failure opens it again. The health monitor also closes it when a probe
finds the endpoint ready, and opens it when a probe finds it down (not when a perception
service answers that its model load failed: only a request makes it try again).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from openspan03.clock import Clock
from openspan03.errors import InferenceError, InferenceTimeout, InferenceUnavailable
from openspan03.metrics import BreakerState


class CircuitBreaker:
    def __init__(
        self,
        name: str,
        clock: Clock,
        *,
        failure_threshold: int = 5,
        reset_after_s: float = 10.0,
        on_change: Callable[[BreakerState], None] | None = None,
    ) -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be >= 1")
        if reset_after_s <= 0:
            raise ValueError("reset_after_s must be positive")
        self.name = name
        self._clock = clock
        self._threshold = failure_threshold
        self._reset_after = reset_after_s
        self.on_change = on_change
        self._state = BreakerState.CLOSED
        self._failures = 0
        self._opened_at = 0.0
        self._trial = False

    @property
    def state(self) -> BreakerState:
        if (
            self._state is BreakerState.OPEN
            and self._clock.monotonic() - self._opened_at >= self._reset_after
        ):
            self._set(BreakerState.HALF_OPEN)
        return self._state

    def _set(self, state: BreakerState) -> None:
        if state is BreakerState.OPEN:
            self._opened_at = self._clock.monotonic()
        if state is not BreakerState.HALF_OPEN:
            self._trial = False
        if state is not self._state:
            self._state = state
            if self.on_change is not None:
                self.on_change(state)

    def allow(self) -> bool:
        """May a request go out now? In half-open state, True once (the trial)."""
        state = self.state
        if state is BreakerState.CLOSED:
            return True
        if state is BreakerState.HALF_OPEN and not self._trial:
            self._trial = True
            return True
        return False

    def record_success(self) -> None:
        self._failures = 0
        self._set(BreakerState.CLOSED)

    def record_failure(self) -> None:
        self._failures += 1
        if self.state is BreakerState.HALF_OPEN or self._failures >= self._threshold:
            self._set(BreakerState.OPEN)

    def reset(self) -> None:
        """The endpoint is known to be healthy again."""
        self.record_success()

    def trip(self) -> None:
        """The endpoint is known to be down."""
        self._failures = max(self._failures, self._threshold)
        self._set(BreakerState.OPEN)

    async def call[T](self, fn: Callable[[], Awaitable[T]]) -> T:
        """Run `fn` through the breaker; unreachable or timed out counts as a failure."""
        if not self.allow():
            raise InferenceUnavailable(f"{self.name}: circuit open after repeated failures")
        try:
            result = await fn()
        except InferenceUnavailable, InferenceTimeout:
            self.record_failure()
            raise
        except InferenceError:
            self.record_success()  # it answered, just not as expected
            raise
        except BaseException:
            self._trial = False  # cancelled or a bug: no verdict on the endpoint
            raise
        self.record_success()
        return result
