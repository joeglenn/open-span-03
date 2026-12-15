"""Circuit breaker: closed -> open after repeated failures, half-open trial, recovery."""

import asyncio

import pytest

from openspan03.adapters.inference.breaker import CircuitBreaker
from openspan03.clock import FakeClock
from openspan03.errors import InferenceProtocolError, InferenceTimeout, InferenceUnavailable
from openspan03.metrics import BreakerState


def state(b: CircuitBreaker) -> BreakerState:
    return b.state  # a call, so mypy does not narrow between asserts


def test_opens_after_consecutive_failures_only() -> None:
    clock = FakeClock()
    b = CircuitBreaker("fast", clock, failure_threshold=3, reset_after_s=10.0)
    assert state(b) is BreakerState.CLOSED
    b.record_failure()
    b.record_failure()
    b.record_success()  # a success resets the count
    b.record_failure()
    b.record_failure()
    assert b.allow()
    b.record_failure()
    assert state(b) is BreakerState.OPEN
    assert not b.allow()


def test_half_open_lets_one_trial_through() -> None:
    clock = FakeClock()
    changes: list[BreakerState] = []
    b = CircuitBreaker("fast", clock, failure_threshold=1, reset_after_s=10.0, on_change=changes.append)
    b.record_failure()
    clock.advance(9.9)
    assert not b.allow()
    clock.advance(0.1)
    assert state(b) is BreakerState.HALF_OPEN
    assert b.allow()  # the trial
    assert not b.allow()  # only one at a time
    b.record_failure()  # trial failed: open again for another reset_after_s
    assert state(b) is BreakerState.OPEN
    clock.advance(10.0)
    assert b.allow()
    b.record_success()
    assert state(b) is BreakerState.CLOSED
    o, h, c = BreakerState.OPEN, BreakerState.HALF_OPEN, BreakerState.CLOSED
    assert changes == [o, h, o, h, c]


def test_reset_and_trip() -> None:
    b = CircuitBreaker("deep", FakeClock(), failure_threshold=2)
    b.trip()
    assert state(b) is BreakerState.OPEN
    b.reset()
    assert state(b) is BreakerState.CLOSED
    assert b.allow()


async def test_call_counts_unavailable_and_timeout_but_not_protocol_errors() -> None:
    clock = FakeClock()
    b = CircuitBreaker("fast", clock, failure_threshold=2, reset_after_s=5.0)

    async def fail(exc: Exception) -> None:
        raise exc

    async def ok() -> int:
        return 7

    with pytest.raises(InferenceProtocolError):
        await b.call(lambda: fail(InferenceProtocolError("bad shape")))
    assert state(b) is BreakerState.CLOSED
    with pytest.raises(InferenceTimeout):
        await b.call(lambda: fail(InferenceTimeout("slow")))
    with pytest.raises(InferenceUnavailable):
        await b.call(lambda: fail(InferenceUnavailable("down")))
    assert state(b) is BreakerState.OPEN
    with pytest.raises(InferenceUnavailable, match="circuit open"):
        await b.call(ok)
    clock.advance(5.0)
    assert await b.call(ok) == 7
    assert state(b) is BreakerState.CLOSED


async def test_cancelled_trial_frees_the_half_open_slot() -> None:
    clock = FakeClock()
    b = CircuitBreaker("fast", clock, failure_threshold=1, reset_after_s=1.0)
    b.record_failure()
    clock.advance(1.0)

    async def hang() -> None:
        await asyncio.sleep(10)

    task = asyncio.ensure_future(b.call(hang))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert b.allow()  # the slot is free again


def test_validation() -> None:
    with pytest.raises(ValueError, match="failure_threshold"):
        CircuitBreaker("x", FakeClock(), failure_threshold=0)
    with pytest.raises(ValueError, match="reset_after_s"):
        CircuitBreaker("x", FakeClock(), reset_after_s=0)
