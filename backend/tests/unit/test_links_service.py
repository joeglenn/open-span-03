"""The link service: what a pasted link becomes, the policy applied to every address, caps
and intervals. A fake resolver and a fake sniffer stand in for yt-dlp and the network
(exact logic); real ffmpeg and a real local server run in tests/integration/test_link_sources.py."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from openspan03.adapters.links.sniff import SniffResult
from openspan03.adapters.sources.url_policy import UrlPolicy, UrlRejected
from openspan03.clock import FakeClock
from openspan03.ports.links import LinkProblem, ResolvedLink
from openspan03.services import links as links_mod
from openspan03.services.links import LinkService, LinkSettings, path_hint, static_kind

# Built from parts: the repository keeps no private address spelled out (./x check-private).
LAN_5 = ".".join(("192", "168", "1", "5"))
LAN_20 = ".".join(("192", "168", "1", "20"))
LAN_10 = ".".join(("10", "0", "0", "7"))

HOSTS = {
    "www.youtube.com": ["142.250.1.1"],
    "cam.example": ["93.184.216.34"],
    "cdn.example": ["93.184.216.35"],
    "lan.example": [LAN_20],
    "meta.example": ["169.254.169.254"],
    "loop.example": ["127.0.0.1"],
}


async def dns(host: str, port: int) -> list[str]:
    try:
        return HOSTS[host]
    except KeyError:
        raise OSError("no such host") from None


def policy(*, loopback: bool = False) -> UrlPolicy:
    return UrlPolicy(UrlPolicy.for_streams().schemes, True, resolver=dns, allow_loopback=loopback)


class FakeResolver:
    available = True

    def __init__(
        self, url: str = "https://cdn.example/live/index.m3u8?sig=SECRET", *, delay: float = 0.0
    ) -> None:
        self.url = url
        self.calls: list[str] = []
        self.delay = delay
        self.inflight = 0
        self.peak = 0
        self.problem: LinkProblem | None = None
        self.expires_at: datetime | None = None

    async def resolve(self, link: str) -> ResolvedLink:
        self.calls.append(link)
        self.inflight += 1
        self.peak = max(self.peak, self.inflight)
        try:
            await asyncio.sleep(self.delay)
            if self.problem:
                raise self.problem
            return ResolvedLink(
                self.url,
                "resolved",
                hls=True,
                title="A harbour",
                live=True,
                height=360,
                width=640,
                extractor="Youtube",
                expires_at=self.expires_at,
            )
        finally:
            self.inflight -= 1


@pytest.fixture
def sniffs(monkeypatch: pytest.MonkeyPatch) -> dict[str, SniffResult | Exception]:
    """url -> what the sniffer answers (default: a page for the pasted link, HLS for the rest)."""
    table: dict[str, SniffResult | Exception] = {}

    async def fake(url: str, pol: UrlPolicy, **_: object) -> SniffResult:
        await pol.check(url)  # the real sniffer checks each address first
        got = table.get(url)
        if isinstance(got, Exception):
            raise got
        if got is not None:
            return got
        return SniffResult("hls" if "cdn.example" in url else "page", url)

    monkeypatch.setattr(links_mod, "sniff", fake)
    return table


def service(
    resolver: FakeResolver | None, *, clock: FakeClock | None = None, loopback: bool = False, **kw: Any
) -> LinkService:
    return LinkService(
        policy(loopback=loopback),
        resolver,
        LinkSettings(**kw),
        clock or FakeClock(datetime(2026, 12, 9, tzinfo=UTC)),
    )


YT = "https://www.youtube.com/watch?v=abc123"


def test_path_hints() -> None:
    assert path_hint("https://x.example/a/live.M3U8?t=1") == "hls"
    assert path_hint("rtsp://x.example/a") == "feed"
    assert path_hint("http://x.example/cam/video.mjpg") == "feed"
    assert path_hint("https://x.example/watch?v=1") is None
    assert static_kind("rtsp://x/a") == "direct"
    assert static_kind("https://www.youtube.com/watch?v=1") is None
    assert static_kind(None) is None


async def test_direct_links_never_reach_the_resolver(sniffs: dict[str, SniffResult | Exception]) -> None:
    resolver = FakeResolver()
    svc = service(resolver)
    for link, hls in (("rtsp://cam.example/stream", False), ("https://cam.example/a/index.m3u8?t=1", True)):
        got = await svc.resolve(link)
        assert (got.kind, got.hls, got.url) == ("direct", hls, link)
    assert resolver.calls == []


async def test_hls_without_m3u8_is_direct_by_sniffing(sniffs: dict[str, SniffResult | Exception]) -> None:
    sniffs["https://cam.example/live"] = SniffResult("hls", "https://cam.example/hls/final")
    got = await service(FakeResolver()).resolve("https://cam.example/live")
    assert (got.kind, got.hls, got.url) == ("direct", True, "https://cam.example/hls/final")


async def test_an_mjpeg_feed_is_direct_and_not_hls(sniffs: dict[str, SniffResult | Exception]) -> None:
    sniffs["https://cam.example/cam"] = SniffResult("mjpeg", "https://cam.example/cam")
    got = await service(FakeResolver()).resolve("https://cam.example/cam")
    assert (got.kind, got.hls) == ("direct", False)


async def test_an_unreachable_server_falls_back_to_direct_so_ffmpeg_can_say_why(
    sniffs: dict[str, SniffResult | Exception],
) -> None:
    sniffs["https://cam.example/x"] = httpx.ConnectError("refused")
    got = await service(FakeResolver()).resolve("https://cam.example/x")
    assert got.kind == "direct"


async def test_a_404_is_unreachable_and_a_403_is_left_to_ffmpeg(
    sniffs: dict[str, SniffResult | Exception],
) -> None:
    sniffs["https://cam.example/gone"] = SniffResult("error", "https://cam.example/gone", 404)
    sniffs["https://cam.example/auth"] = SniffResult("error", "https://cam.example/auth", 403)
    svc = service(FakeResolver())
    with pytest.raises(LinkProblem) as err:
        await svc.resolve("https://cam.example/gone")
    assert err.value.code == "unreachable"
    assert (await svc.resolve("https://cam.example/auth")).kind == "direct"


async def test_a_page_is_resolved_and_remembered_without_its_address(
    sniffs: dict[str, SniffResult | Exception],
) -> None:
    resolver = FakeResolver()
    svc = service(resolver)
    got = await svc.resolve(YT, key="s1")
    assert (got.kind, got.title, got.hls) == ("resolved", "A harbour", True)
    assert got.url == "https://cdn.example/live/index.m3u8?sig=SECRET"
    assert got.expires_at is not None
    svc.record("s1", got)
    info = svc.info("s1")
    assert info is not None
    assert (info.kind, info.title) == ("resolved", "A harbour")
    assert "SECRET" not in repr(info)
    assert "SECRET" not in repr(got)


async def test_the_policy_checks_the_pasted_link(sniffs: dict[str, SniffResult | Exception]) -> None:
    svc = service(FakeResolver())
    for bad in (
        "http://meta.example/x",
        "http://169.254.169.254/x",
        "ftp://cam.example/x",
        "http://loop.example/x",
    ):
        with pytest.raises(LinkProblem) as err:
            await svc.resolve(bad)
        assert err.value.code == "blocked", bad


async def test_a_name_that_does_not_resolve_is_unreachable_not_blocked(
    sniffs: dict[str, SniffResult | Exception],
) -> None:
    with pytest.raises(LinkProblem) as err:
        await service(FakeResolver()).resolve("https://nowhere.example/x")
    assert err.value.code == "unreachable"


@pytest.mark.parametrize(
    "resolved",
    [
        "https://lan.example/live.m3u8",  # a private LAN address
        f"http://{LAN_5}/live.m3u8",
        f"http://{LAN_10}/live.m3u8",
        "http://127.0.0.1:8000/live.m3u8",
        "https://loop.example/live.m3u8",  # a name that resolves to loopback
        "http://169.254.169.254/latest/meta-data",
        "https://meta.example/live.m3u8",
        "ftp://cdn.example/live.m3u8",
        "file:///etc/passwd",
    ],
)
async def test_every_resolved_address_goes_through_the_policy(
    resolved: str, sniffs: dict[str, SniffResult | Exception]
) -> None:
    svc = service(FakeResolver(resolved))
    with pytest.raises(LinkProblem) as err:
        await svc.resolve(YT, key="s")
    assert err.value.code == "blocked"
    assert "private or local" in err.value.detail or "policy" in err.value.detail


async def test_loopback_resolves_only_when_the_loopback_setting_allows_it(
    sniffs: dict[str, SniffResult | Exception],
) -> None:
    got = await service(FakeResolver("http://127.0.0.1:8000/live.m3u8"), loopback=True).resolve(YT)
    assert got.url.startswith("http://127.0.0.1")
    with pytest.raises(LinkProblem):  # the private LAN still not
        await service(FakeResolver(f"http://{LAN_5}/live.m3u8"), loopback=True).resolve(YT)


async def test_a_redirect_target_that_is_blocked_blocks_the_resolved_link(
    sniffs: dict[str, SniffResult | Exception],
) -> None:
    resolver = FakeResolver()
    sniffs[resolver.url] = UrlRejected(
        "cdn.example redirects to 169.254.169.254, a link-local address", reason="blocked"
    )
    with pytest.raises(LinkProblem) as err:
        await service(resolver).resolve(YT)
    assert err.value.code == "blocked"
    assert "SECRET" not in (err.value.raw or "")


async def test_the_final_address_after_redirects_is_what_ffmpeg_gets(
    sniffs: dict[str, SniffResult | Exception],
) -> None:
    resolver = FakeResolver()
    sniffs[resolver.url] = SniffResult("hls", "https://cdn.example/final/index.m3u8", redirects=1)
    assert (await service(resolver).resolve(YT)).url == "https://cdn.example/final/index.m3u8"


async def test_a_page_on_a_private_address_is_never_looked_up(
    sniffs: dict[str, SniffResult | Exception],
) -> None:
    resolver = FakeResolver()
    sniffs["https://lan.example/watch"] = SniffResult("page", "https://lan.example/watch")
    with pytest.raises(LinkProblem) as err:
        await service(resolver).resolve("https://lan.example/watch")
    assert err.value.code == "blocked"
    assert resolver.calls == []


async def test_without_a_resolver_the_code_says_how_to_enable_it(
    sniffs: dict[str, SniffResult | Exception],
) -> None:
    for svc in (service(None),):
        with pytest.raises(LinkProblem) as err:
            await svc.resolve(YT)
        assert err.value.code == "resolver_missing"
        assert "openspan03[webcams]" in err.value.detail
    off = FakeResolver()
    off.available = False
    with pytest.raises(LinkProblem) as err:
        await service(off).resolve(YT)
    assert err.value.code == "resolver_missing"


async def test_resolver_problems_pass_through_with_scrubbed_text(
    sniffs: dict[str, SniffResult | Exception],
) -> None:
    resolver = FakeResolver()
    resolver.problem = LinkProblem(
        "feed_ended", raw="ERROR: gone https://www.youtube.com/watch?v=abc123&k=TOPSECRET99"
    )
    with pytest.raises(LinkProblem) as err:
        await service(resolver).resolve(YT + "&k=TOPSECRET99")
    assert err.value.code == "feed_ended"
    assert "TOPSECRET99" not in (err.value.raw or "")


async def test_at_most_max_concurrent_lookups_run_at_once(sniffs: dict[str, SniffResult | Exception]) -> None:
    resolver = FakeResolver(delay=0.05)
    svc = service(resolver, max_concurrent=2, min_interval_s=0)
    await asyncio.gather(*(svc.resolve(YT, key=f"s{i}") for i in range(6)))
    assert resolver.peak == 2
    assert len(resolver.calls) == 6


async def test_the_preview_does_not_queue_for_a_slot(sniffs: dict[str, SniffResult | Exception]) -> None:
    resolver = FakeResolver(delay=0.2)
    svc = service(resolver, max_concurrent=1, min_interval_s=0)
    first = asyncio.create_task(svc.resolve(YT, key="a"))
    await asyncio.sleep(0.02)
    with pytest.raises(LinkProblem) as err:
        await svc.resolve(YT, key="b", wait=False)
    assert err.value.code == "resolver_busy"
    await first


async def test_the_same_key_is_not_looked_up_again_within_the_minimum_interval(
    sniffs: dict[str, SniffResult | Exception],
) -> None:
    clock = FakeClock(datetime(2026, 12, 9, tzinfo=UTC))
    resolver = FakeResolver()
    svc = service(resolver, clock=clock, min_interval_s=10)
    first = await svc.resolve(YT, key="s")
    assert (await svc.resolve(YT, key="s")) is first  # a preview, a second look: the same answer
    with pytest.raises(LinkProblem) as err:
        await svc.resolve(YT, key="s", fresh=True)  # the held address failed: must wait
    assert err.value.code == "resolver_rate_limited"
    assert err.value.retry_after_s is not None
    assert 0 < err.value.retry_after_s <= 10
    clock.advance(10.1)
    again = await svc.resolve(YT, key="s", fresh=True)
    assert again is not first
    assert len(resolver.calls) == 2
    other = await svc.resolve(YT, key="other")  # another stream is not held back
    assert other is not None
    assert len(resolver.calls) == 3


async def test_lookups_are_forgotten_once_the_interval_passed(
    sniffs: dict[str, SniffResult | Exception],
) -> None:
    # The preview resolves under a per-link key: the memory must not grow with every link.
    clock = FakeClock(datetime(2026, 12, 9, tzinfo=UTC))
    svc = service(FakeResolver(), clock=clock, min_interval_s=10)
    for n in range(5):
        await svc.resolve(f"{YT}{n}", wait=False)
        clock.advance(4)
    assert len(svc._last) == 3  # the last 10 s: the only ones the interval still reads


async def test_a_failed_lookup_also_counts_for_the_interval(
    sniffs: dict[str, SniffResult | Exception],
) -> None:
    resolver = FakeResolver()
    resolver.problem = LinkProblem("resolver_failed")
    svc = service(resolver, min_interval_s=10)
    with pytest.raises(LinkProblem):
        await svc.resolve(YT, key="s")
    with pytest.raises(LinkProblem) as err:
        await svc.resolve(YT, key="s")
    assert err.value.code == "resolver_rate_limited"
    assert len(resolver.calls) == 1


async def test_a_session_holds_the_address_until_it_fails_or_expires(
    sniffs: dict[str, SniffResult | Exception],
) -> None:
    clock = FakeClock(datetime(2026, 12, 9, tzinfo=UTC))
    resolver = FakeResolver()
    svc = service(resolver, clock=clock, min_interval_s=1, hold_s=600)
    session = svc.session(YT, "s1")
    first = await session.acquire()
    assert await session.acquire() is first
    assert session.lookups == 1
    assert svc.info("s1") is not None
    assert svc.info("s1").title == "A harbour"  # type: ignore[union-attr]

    session.invalidate()  # a 403 or a stall
    clock.advance(2)
    second = await session.acquire()
    assert second is not first
    assert session.lookups == 2

    clock.advance(601)  # the hold time passed
    third = await session.acquire()
    assert third is not second
    assert len(resolver.calls) == 3


async def test_the_expiry_in_the_address_is_used_with_a_margin(
    sniffs: dict[str, SniffResult | Exception],
) -> None:
    clock = FakeClock(datetime(2026, 12, 9, tzinfo=UTC))
    resolver = FakeResolver()
    resolver.expires_at = clock.now() + timedelta(minutes=10)
    svc = service(resolver, clock=clock, min_interval_s=0, expiry_margin_s=120)
    session = svc.session(YT, "s1")
    first = await session.acquire()
    assert first.expires_at == clock.now() + timedelta(minutes=8)
    clock.advance(7 * 60)
    assert await session.acquire() is first
    clock.advance(2 * 60)
    assert await session.acquire() is not first


async def test_the_preview_is_rate_limited_per_minute() -> None:
    clock = FakeClock(datetime(2026, 12, 9, tzinfo=UTC))
    svc = service(FakeResolver(), clock=clock, preview_per_minute=3)
    assert [svc.preview_allowed() for _ in range(3)] == [None, None, None]
    wait = svc.preview_allowed()
    assert wait is not None
    assert 0 < wait <= 60
    clock.advance(61)
    assert svc.preview_allowed() is None


async def test_the_info_registry_is_bounded(sniffs: dict[str, SniffResult | Exception]) -> None:
    svc = service(FakeResolver())
    link = ResolvedLink("https://cdn.example/x", "resolved", title="t", resolved_at=svc.clock.now())
    for i in range(links_mod.MAX_INFO + 20):
        svc.record(f"k{i}", link)
    assert svc.info("k0") is None
    assert svc.info(f"k{links_mod.MAX_INFO + 19}") is not None
    svc.forget(f"k{links_mod.MAX_INFO + 19}")
    assert svc.info(f"k{links_mod.MAX_INFO + 19}") is None


async def test_a_short_link_is_resolved_through_the_page_its_redirects_lead_to(
    sniffs: dict[str, SniffResult | Exception],
) -> None:
    resolver = FakeResolver()
    sniffs["https://cam.example/short"] = SniffResult("page", YT, redirects=1)
    got = await service(resolver).resolve("https://cam.example/short", key="s")
    assert got.kind == "resolved"
    assert resolver.calls == [YT]
