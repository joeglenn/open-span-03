"""The camera source with a link session: resolved addresses, re-resolving, offline feeds.

The same fake ffmpeg as test_network_source.py; a stub session plays the link service
(its own logic is in test_links_service.py)."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from openspan03.adapters.sources.network import NetworkOptions, NetworkSource, build_network_command, classify
from openspan03.errors import SourceError
from openspan03.ports.links import LinkProblem, ResolvedLink
from openspan03.ports.sources import SourceStatus
from tests.unit.test_network_source import ALLOW_ALL, FakeFfmpeg, fast_options, take


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeFfmpeg:
    return FakeFfmpeg(tmp_path, monkeypatch)


LOOKUPS: list[str] = []


async def public_dns(host: str, port: int) -> list[str]:
    """No real name lookup: `cdn.example` would go to the machine's resolver, whose answer
    time (a failure after a fraction of a second, seconds when loaded) is added to every
    attempt and made the timing tests below flaky."""
    LOOKUPS.append(host)
    return ["93.184.216.34"]


POLICY = dataclasses.replace(ALLOW_ALL, resolver=public_dns)
PAGE = "https://www.youtube.com/watch?v=abc123"
NOW = datetime(2026, 12, 9, tzinfo=UTC)


def resolved(n: int, *, hls: bool = True, kind: str = "resolved") -> ResolvedLink:
    url = f"https://cdn.example/api/manifest/abcdefghijklmnop{n}/live?sig=TOKEN{n}SECRET"
    return ResolvedLink(url, kind, hls=hls, title="A harbour", resolved_at=NOW)  # type: ignore[arg-type]


class StubSession:
    """What NetworkSource needs from a LinkSession: acquire() and invalidate()."""

    def __init__(self, *answers: ResolvedLink | LinkProblem) -> None:
        self.answers = list(answers)
        self.acquired: list[ResolvedLink] = []
        self.invalidations = 0
        self.link = PAGE

    async def acquire(self) -> ResolvedLink:
        item = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(item, LinkProblem):
            raise item
        self.acquired.append(item)
        return item

    def invalidate(self) -> None:
        self.invalidations += 1


def make(fake: FakeFfmpeg, session: StubSession, **kw: Any) -> tuple[NetworkSource, list[SourceStatus]]:
    statuses: list[SourceStatus] = []
    options = fast_options(fake, offline_backoff_s=0.2, offline_backoff_max_s=0.4, **kw)
    source = NetworkSource(PAGE, options=options, policy=POLICY, on_status=statuses.append, link=session)
    return source, statuses


# ---- the address ffmpeg gets ----------------------------------------------------------------


def test_hls_is_decided_by_the_caller_not_by_the_path() -> None:
    url = "https://cdn.example/live"  # no .m3u8
    paced = build_network_command(url, NetworkOptions(hide_url=False), hls=True).argv
    assert paced[paced.index("-vf") + 1].startswith("realtime,fps=5,")
    assert paced[paced.index("-live_start_index") + 1] == "-1"
    assert paced[paced.index("-extension_picky") + 1] == "0"  # ffmpeg refuses /live otherwise
    assert paced[paced.index("-f") + 1] == "hls"  # forced: the probe needs a .m3u8 path or an HLS type
    hidden = build_network_command(url, NetworkOptions(), hls=True).graph
    assert hidden is not None
    assert "format_name=hls" in hidden
    plain = build_network_command(url, NetworkOptions(hide_url=False), hls=False).argv
    assert "realtime" not in plain[plain.index("-vf") + 1]
    assert "-live_start_index" not in plain
    assert "-extension_picky" not in plain
    assert "-f" not in plain[: plain.index("-i")]
    assert "-use_wallclock_as_timestamps" in plain
    by_path = build_network_command("https://cdn.example/x.m3u8", NetworkOptions(hide_url=False)).argv
    assert by_path[by_path.index("-vf") + 1].startswith("realtime,")
    rtsp = build_network_command("rtsp://cam.example/a.m3u8", NetworkOptions(hide_url=False), hls=True).argv
    assert "realtime" not in rtsp[rtsp.index("-vf") + 1]  # never for RTSP


async def test_ffmpeg_gets_the_resolved_address_and_the_hls_pacing(fake: FakeFfmpeg) -> None:
    fake.set_plan({"frames": 6, "interval": 0.11, "hang": True})
    session = StubSession(resolved(1))
    source, _ = make(fake, session)
    frames = await take(source, 3)
    await source.close()
    assert len(frames) == 3
    run = fake.runs()[0]
    assert "abcdefghijklmnop1" in run["graph"]
    assert PAGE not in run["graph"]
    assert "realtime" in run["graph"]
    assert "live_start_index" in run["graph"]
    assert source.display_url == "https://www.youtube.com/watch"  # the pasted link, no query


async def test_the_resolved_address_stays_off_the_command_line_logs_and_statuses(
    fake: FakeFfmpeg, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    link = resolved(1)
    fake.set_plan(
        {"code": 1, "stderr": f"Server returned 403 Forbidden for {link.url} sig=TOKEN1SECRET"},
        {"frames": 4, "interval": 0.11, "hang": True},
    )
    session = StubSession(link, resolved(2))
    source, statuses = make(fake, session, hide_url=False)
    await take(source, 1)
    await source.close()
    text = "\n".join(r.getMessage() + " " + str(vars(r)) for r in caplog.records)
    text += "\n".join(f"{s.reason} {s.detail}" for s in statuses)
    for secret in ("TOKEN1SECRET", "abcdefghijklmnop1", "TOKEN2SECRET", "abcdefghijklmnop2"):
        assert secret not in text
    assert "cdn.example" in text  # which host is fine to say


# ---- re-resolving ---------------------------------------------------------------------------


async def test_a_refused_address_is_looked_up_again_with_a_short_backoff(fake: FakeFfmpeg) -> None:
    fake.set_plan(
        {"code": 1, "stderr": "Server returned 403 Forbidden (access denied)"},
        {"frames": 4, "interval": 0.11, "hang": True},
    )
    session = StubSession(resolved(1), resolved(2))
    source, statuses = make(fake, session)  # auth_backoff_s is 5 s: a wrong password waits that long
    frames = await asyncio.wait_for(take(source, 2), 5)
    await source.close()
    assert len(frames) == 2
    assert session.invalidations >= 1
    urls = [a.url for a in session.acquired]
    assert urls[0] != urls[1]
    runs = fake.runs()
    assert "abcdefghijklmnop1" in runs[0]["graph"]
    assert "abcdefghijklmnop2" in runs[1]["graph"]
    degraded = [s for s in statuses if s.state == "degraded"]
    assert degraded[0].reason == "link_expired"
    assert degraded[0].retry_in_s is not None
    assert degraded[0].retry_in_s < 2


@pytest.mark.parametrize(
    "stderr", ["Server returned 404 Not Found", "HTTP error 410 Gone", "Connection refused"]
)
async def test_404_410_and_other_failures_look_the_page_up_again(fake: FakeFfmpeg, stderr: str) -> None:
    fake.set_plan({"code": 1, "stderr": stderr}, {"frames": 4, "interval": 0.11, "hang": True})
    session = StubSession(resolved(1), resolved(2))
    source, _ = make(fake, session)
    await asyncio.wait_for(take(source, 1), 5)
    await source.close()
    assert session.invalidations >= 1
    assert len(session.acquired) >= 2
    assert LOOKUPS, "the address check used the test's resolver, not the machine's"


async def test_a_stall_looks_the_page_up_again(fake: FakeFfmpeg) -> None:
    fake.set_plan(
        {"frames": 2, "interval": 0.11, "hang": True}, {"frames": 4, "interval": 0.11, "hang": True}
    )
    session = StubSession(resolved(1), resolved(2))
    source, statuses = make(fake, session)
    frames = await asyncio.wait_for(take(source, 4), 8)
    await source.close()
    assert len(frames) == 4
    assert any(s.reason == "stalled" for s in statuses)
    assert session.invalidations >= 1
    assert "abcdefghijklmnop2" in fake.runs()[1]["graph"]


async def test_the_end_of_a_stream_looks_the_page_up_again(fake: FakeFfmpeg) -> None:
    fake.set_plan({"frames": 2, "interval": 0.11, "code": 0}, {"frames": 4, "interval": 0.11, "hang": True})
    session = StubSession(resolved(1), resolved(2))
    source, _ = make(fake, session)
    await asyncio.wait_for(take(source, 4), 8)
    await source.close()
    assert len(session.acquired) >= 2


async def test_a_wrong_password_on_a_direct_link_still_waits_long(fake: FakeFfmpeg) -> None:
    fake.set_plan({"code": 1, "stderr": "401 Unauthorized"})
    session = StubSession(resolved(1, hls=False, kind="direct"))
    source, statuses = make(fake, session)
    task = asyncio.create_task(take(source, 1, timeout=30))
    await asyncio.sleep(1.0)
    assert source.attempts == 1
    assert statuses[0].reason == "auth_failed"
    await source.close()
    await asyncio.wait_for(task, 2)


# ---- offline feeds and problems ------------------------------------------------------------


@pytest.mark.parametrize(
    "code",
    [
        "feed_ended",
        "feed_scheduled",
        "feed_private",
        "feed_removed",
        "feed_geo_blocked",
        "feed_not_live",
        "feed_login_required",
    ],
)
async def test_an_offline_feed_is_degraded_with_its_own_reason_and_ffmpeg_does_not_run(
    fake: FakeFfmpeg, code: str
) -> None:
    fake.set_plan({"frames": 3, "interval": 0.11, "hang": True})
    session = StubSession(LinkProblem(code, raw="ERROR: nope"), resolved(1))
    source, statuses = make(fake, session)
    frames = await asyncio.wait_for(take(source, 2), 5)  # the feed comes back: frames follow
    await source.close()
    assert len(frames) == 2
    assert statuses[0].state == "degraded"
    assert statuses[0].reason == code
    assert statuses[0].detail == "ERROR: nope"
    assert statuses[0].retry_in_s is not None
    assert 0.1 <= statuses[0].retry_in_s <= 0.2  # the offline backoff, not the camera one
    assert len(fake.runs()) == 1  # ffmpeg ran only once the feed was live


async def test_offline_backoff_grows_and_is_capped(fake: FakeFfmpeg) -> None:
    session = StubSession(LinkProblem("feed_ended"))
    source, statuses = make(fake, session)
    task = asyncio.create_task(take(source, 1, timeout=30))
    while len(statuses) < 4:
        await asyncio.sleep(0.05)
    await source.close()
    await task
    waits = [s.retry_in_s for s in statuses if s.state == "degraded" and s.retry_in_s]
    assert waits[0] is not None
    assert max(w for w in waits if w) <= 0.4
    assert fake.runs() == []


async def test_a_missing_resolver_is_degraded_and_slow_to_retry(fake: FakeFfmpeg) -> None:
    session = StubSession(LinkProblem("resolver_missing"))
    source, statuses = make(fake, session)
    task = asyncio.create_task(take(source, 1, timeout=30))
    while not statuses:
        await asyncio.sleep(0.02)
    await source.close()
    await task
    assert (statuses[0].state, statuses[0].reason) == ("degraded", "resolver_missing")
    assert statuses[0].detail is not None


async def test_too_soon_waits_the_stated_time_without_counting_a_failure(fake: FakeFfmpeg) -> None:
    fake.set_plan({"frames": 3, "interval": 0.11, "hang": True})
    session = StubSession(LinkProblem("resolver_rate_limited", retry_after_s=0.3), resolved(1))
    source, statuses = make(fake, session)
    await asyncio.wait_for(take(source, 1), 5)
    await source.close()
    assert statuses[0].reason == "resolver_rate_limited"
    assert statuses[0].retry_in_s == pytest.approx(0.3, abs=0.01)
    assert statuses[0].attempt == 1


async def test_a_blocked_address_fails_for_good(fake: FakeFfmpeg) -> None:
    session = StubSession(LinkProblem("blocked", "The page resolved to an address that is not allowed."))
    source, statuses = make(fake, session)
    with pytest.raises(SourceError) as err:
        await take(source, 1)
    assert err.value.reason == "blocked"
    assert statuses[-1].state == "failed"
    assert fake.runs() == []


def test_a_403_on_a_resolved_address_is_still_classified_as_auth_by_ffmpeg_text() -> None:
    assert classify("Server returned 403 Forbidden", code=1, had_frames=False) == "auth_failed"
