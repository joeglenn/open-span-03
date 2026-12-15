# ruff: noqa: PT018
"""A slow name server must not delay a camera for ever, and must not let it through unchecked
(docs/sources.md and the "Name lookups" part of docs/operations.md). The fake resolvers answer
at a time the test chooses, as in test_network_links.py: no real DNS."""

from __future__ import annotations

import asyncio
import dataclasses
import time
from pathlib import Path

import pytest

from openspan03.adapters.sources.network import NetworkSource
from openspan03.adapters.sources.url_policy import DNS_TIMEOUT_S, UrlPolicy, UrlRejected
from openspan03.config import Settings
from openspan03.ports.sources import SourceStatus
from openspan03.services.health_cause import SOURCE_DETAILS
from tests.unit.test_network_source import FakeFfmpeg, fast_options, take

PUBLIC = "93.184.216.34"
URL = "rtsp://cam.example/stream1"


def slow_resolver(seconds: float, address: str = PUBLIC):
    calls: list[str] = []

    async def resolve(host: str, port: int) -> list[str]:
        calls.append(host)
        await asyncio.sleep(seconds)
        return [address]

    resolve.calls = calls  # type: ignore[attr-defined]
    return resolve


def test_the_default_limit_is_five_seconds() -> None:
    assert DNS_TIMEOUT_S == 5.0
    assert UrlPolicy.for_streams().dns_timeout_s == 5.0
    assert UrlPolicy.for_webhooks().dns_timeout_s == 5.0
    assert Settings(fast_url="http://f").dns_timeout_s == 5.0


async def test_a_lookup_that_takes_too_long_is_its_own_reason() -> None:
    policy = UrlPolicy.for_streams(dns_timeout_s=0.1)
    policy = dataclasses.replace(policy, resolver=slow_resolver(30))
    started = time.monotonic()
    with pytest.raises(UrlRejected) as info:
        await policy.check(URL)
    assert time.monotonic() - started < 2.0
    assert info.value.reason == "dns_timeout"  # not "dns" (no such name) and not "blocked"


async def test_a_lookup_in_time_is_unchanged() -> None:
    policy = dataclasses.replace(UrlPolicy.for_streams(dns_timeout_s=2.0), resolver=slow_resolver(0.01))
    assert await policy.check(URL) == [PUBLIC]


async def test_a_timeout_does_not_let_an_unchecked_address_through() -> None:
    """The slow answer would have been a blocked address: the policy never sees it, and the
    check still raises, so there is no path from a timeout to a connection."""
    blocked = "169.254.169.254"
    policy = dataclasses.replace(
        UrlPolicy.for_streams(dns_timeout_s=0.05), resolver=slow_resolver(0.5, address=blocked)
    )
    with pytest.raises(UrlRejected) as info:
        await policy.check(URL)
    assert info.value.reason == "dns_timeout"
    await asyncio.sleep(0.6)  # the late answer changes nothing
    with pytest.raises(UrlRejected):
        await policy.check(URL)


async def test_a_camera_whose_lookup_times_out_is_not_opened_and_is_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeFfmpeg(tmp_path, monkeypatch)
    fake.set_plan({"frames": 4, "interval": 0.11, "hang": True})
    answers = [30.0, 0.0]  # the first lookup hangs, the second answers at once
    calls: list[float] = []

    async def resolve(host: str, port: int) -> list[str]:
        delay = answers.pop(0) if answers else 0.0
        calls.append(delay)
        await asyncio.sleep(delay)
        return [PUBLIC]

    policy = dataclasses.replace(UrlPolicy.for_streams(dns_timeout_s=0.2), resolver=resolve)
    statuses: list[SourceStatus] = []
    source = NetworkSource(URL, options=fast_options(fake), policy=policy, on_status=statuses.append)
    frames = await take(source, 2, timeout=10)
    await source.close()
    assert len(frames) == 2
    degraded = [s for s in statuses if s.state == "degraded"]
    assert degraded and degraded[0].reason == "dns_timeout"
    assert degraded[0].retry_in_s is not None  # the normal backoff, not a failure for good
    assert calls[:2] == [30.0, 0.0]  # asked again
    assert len(fake.runs()) == 1, "ffmpeg ran only after the lookup was checked"


def test_the_stream_gets_a_sentence_for_the_code() -> None:
    assert "name" in SOURCE_DETAILS["dns_timeout"]
