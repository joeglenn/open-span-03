from __future__ import annotations

import ipaddress

import pytest

from openspan03.adapters.sources.url_policy import (
    UrlPolicy,
    UrlRejected,
    display_url,
    is_blocked,
    scrub,
    secrets_of,
    system_resolver,
)


def ip(*parts: int) -> str:
    """A dotted address built at run time (tools/check-private keeps LAN literals out of git)."""
    return ".".join(str(p) for p in parts)


LAN = ip(10, 20, 30, 40)


def resolver(*addresses: str):
    async def resolve(host: str, port: int) -> list[str]:
        return list(addresses)

    return resolve


@pytest.mark.parametrize(
    "url",
    [
        "rtsp://cam.local/stream1",
        f"rtsps://user:pw@{ip(10, 0, 0, 5)}:322/live",
        f"http://{ip(172, 16, 1, 20)}/video.mjpg",
        "https://example.com/live/index.m3u8?token=abc",
        "RTSP://CAM/x",
        "rtsp://[fd00::1]:554/a",
    ],
)
def test_allowed_stream_urls(url: str) -> None:
    assert UrlPolicy.for_streams().parse(url).hostname


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("file:///etc/passwd", "scheme"),
        ("concat:rtsp://a/x|file:/etc/passwd", "scheme"),
        ("subfile,,start,0,end,0,,:rtsp://a/x", "scheme"),
        ("async:rtsp://a/x", "scheme"),
        ("cache:http://a/x", "scheme"),
        ("hls+http://a/x.m3u8", "scheme"),
        ("data:text/plain,hello", "scheme"),
        ("pipe:0", "scheme"),
        ("/etc/passwd", "scheme"),
        ("rtmp://a/live", "scheme"),
        ("ftp://a/x", "scheme"),
        ("rtsp:/cam/x", "syntax"),
        ("rtsp:///x", "syntax"),
        ("rtsp://cam /x", "syntax"),
        ("rtsp://cam/x\nfile:/etc/passwd", "syntax"),
        ("rtsp://cam\\x", "syntax"),
        ("rtsp://cam:99999/x", "syntax"),
        ("rtsp://" + "a" * 3000, "syntax"),
    ],
)
def test_rejected_stream_urls(url: str, reason: str) -> None:
    with pytest.raises(UrlRejected) as info:
        UrlPolicy.for_streams().parse(url)
    assert info.value.reason == reason
    assert info.value.code == "url.rejected"
    assert info.value.status == 422


def test_webhooks_take_only_http() -> None:
    policy = UrlPolicy.for_webhooks()
    assert policy.block_internal
    policy.parse("https://hooks.example.com/x")
    with pytest.raises(UrlRejected):
        policy.parse("rtsp://hooks.example.com/x")


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "127.9.9.9",
        "169.254.169.254",
        "0.0.0.0",  # noqa: S104
        "::1",
        "fe80::1",
        "::ffff:127.0.0.1",
        "::ffff:169.254.169.254",
        "fd00:ec2::254",
        ip(100, 100, 100, 200),
        "168.63.129.16",
        "224.0.0.1",
        "255.255.255.255",
    ],
)
def test_blocked_addresses(address: str) -> None:
    assert is_blocked(ipaddress.ip_address(address))


@pytest.mark.parametrize(
    "address", [ip(10, 0, 0, 5), ip(172, 31, 255, 1), ip(172, 16, 3, 4), "8.8.8.8", "fd12::5", "2001:db8::1"]
)
def test_lan_and_public_addresses_pass(address: str) -> None:
    assert not is_blocked(ipaddress.ip_address(address))


def test_extra_blocked_networks() -> None:
    nets = (ipaddress.ip_network(f"{ip(10, 0, 0, 0)}/8"),)
    assert is_blocked(ipaddress.ip_address(ip(10, 1, 2, 3)), nets)


async def test_check_resolves_at_connect_time() -> None:
    policy = UrlPolicy(block_internal=True, resolver=resolver(LAN))
    assert await policy.check("rtsp://cam.local/x") == [LAN]
    rebound = UrlPolicy(block_internal=True, resolver=resolver(LAN, "169.254.169.254"))
    with pytest.raises(UrlRejected) as info:
        await rebound.check("http://cam.local/x")
    assert info.value.reason == "blocked"
    # Without the block the same answer passes.
    open_policy = UrlPolicy(block_internal=False, resolver=resolver("127.0.0.1"))
    assert await open_policy.check("http://localhost/x") == ["127.0.0.1"]


async def test_literal_addresses_skip_dns() -> None:
    async def fail(host: str, port: int) -> list[str]:
        raise AssertionError("no lookup for a literal address")

    policy = UrlPolicy(block_internal=True, resolver=fail)
    with pytest.raises(UrlRejected):
        await policy.check("rtsp://127.0.0.1/x")
    with pytest.raises(UrlRejected):
        await policy.check("rtsp://[::1]/x")
    assert await policy.check(f"rtsp://{LAN}/x") == [LAN]


async def test_dns_failure() -> None:
    async def fail(host: str, port: int) -> list[str]:
        raise OSError("no such host")

    with pytest.raises(UrlRejected) as info:
        await UrlPolicy(resolver=fail).check("rtsp://nowhere.invalid/x")
    assert info.value.reason == "dns"
    with pytest.raises(UrlRejected):
        await UrlPolicy(resolver=resolver()).check("rtsp://nowhere.invalid/x")


async def test_system_resolver_on_localhost() -> None:
    assert "127.0.0.1" in await system_resolver("127.0.0.1", 80)


def test_display_url_drops_credentials_and_query() -> None:
    assert display_url("rtsp://admin:pw@cam.local:554/s1?token=x#f") == "rtsp://cam.local:554/s1"
    assert display_url("HTTPS://u@[fd00::1]/a") == "https://[fd00::1]/a"
    assert display_url("http://[bad") == "<invalid url>"


def test_scrub_removes_password_and_query_anywhere() -> None:
    url = "rtsp://admin:Sup3r%21pw@cam/s?auth=qqq-zzz"
    assert secrets_of(url) == ["Sup3r%21pw", "auth=qqq-zzz"]
    text = "error at Sup3r%21pw and auth=qqq-zzz and rtsp://other:hunter2@x/"
    clean = scrub(text, url)
    assert "Sup3r" not in clean
    assert "qqq-zzz" not in clean
    assert "hunter2" not in clean
    assert secrets_of("http://[bad") == []
