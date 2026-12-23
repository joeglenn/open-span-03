import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from openspan03.clock import Clock, FakeClock, SystemClock, backoff_s


def test_system_clock_is_utc_and_monotonic() -> None:
    clock: Clock = SystemClock()
    now = clock.now()
    assert now.tzinfo is UTC
    assert abs(now - datetime.now(UTC)) < timedelta(seconds=5)
    a = clock.monotonic()
    assert clock.monotonic() >= a


async def test_system_clock_sleeps() -> None:
    clock = SystemClock()
    start = clock.monotonic()
    await clock.sleep(0.01)
    assert clock.monotonic() - start >= 0.009


def test_fake_clock_moves_only_when_told() -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    clock = FakeClock(start)
    assert clock.now() == start
    assert clock.monotonic() == 0.0
    clock.advance(1.5)
    assert clock.now() == start + timedelta(seconds=1.5)
    assert clock.monotonic() == 1.5


def test_fake_clock_rejects_naive_start_and_going_back() -> None:
    with pytest.raises(ValueError, match="timezone"):
        FakeClock(datetime(2026, 1, 1))
    with pytest.raises(ValueError, match="backwards"):
        FakeClock().advance(-1)


async def test_fake_sleep_advances_time_without_waiting() -> None:
    clock = FakeClock()
    loop = asyncio.get_running_loop()
    real = loop.time()
    await clock.sleep(3600)
    assert clock.monotonic() == 3600
    assert loop.time() - real < 1


def test_fake_clock_satisfies_protocol() -> None:
    clock: Clock = FakeClock()
    assert isinstance(clock, Clock)


def test_a_backoff_doubles_up_to_its_cap_and_survives_any_number_of_failures() -> None:
    assert [backoff_s(5.0, 300.0, n) for n in range(8)] == [5, 10, 20, 40, 80, 160, 300, 300]
    assert backoff_s(5.0, 300.0, 1024) == 300.0  # 2 ** 1024 does not fit a float
    assert backoff_s(0.2, 5.0, 10**9) == 5.0
