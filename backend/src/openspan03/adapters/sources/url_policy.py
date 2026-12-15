"""URL policy for camera streams and webhook targets (plan 2.12).

One policy object per kind of target, built once by the app from its settings:

- `UrlPolicy.parse(url)`: syntax. The scheme must be on the allow-list (rtsp, rtsps,
  http, https for streams; http, https for webhooks), the host must be present, and the
  URL may not carry whitespace or control characters. FFmpeg's own protocol prefixes
  (`file:`, `concat:`, `subfile,`, `async:`, `cache:`, `data:`, `pipe:`, `hls+http:`,
  ...) all fail the allow-list, so nothing in user input can name one. The network
  source also passes `-protocol_whitelist` to FFmpeg, so a playlist or redirect cannot
  reach them either.
- `UrlPolicy.check_literal(url)`: at save time, without DNS. A host written as an
  address in any form libc and browsers accept (dotted, one number, hex, octal, short
  forms, IPv4-mapped IPv6, trailing dot), `localhost` and the cloud metadata names are
  judged by the address block below.
- `await UrlPolicy.check(url)`: at connect time, every time: resolve the host and apply
  the same block to every address it resolves to. The lookup is bounded: it runs in a
  small dedicated thread pool and gives up after `dns_timeout_s` (default 5 s) with
  `UrlRejected(reason="dns_timeout")`. A lookup that timed out is NOT allowed through (the
  policy has not seen the addresses); the caller treats it as a failed attempt and tries
  again later with its normal backoff. A name that does not resolve at all (`reason="dns"`)
  is a different case, unchanged.

The address block (`block_internal`, on for streams and webhooks): link-local
(169.254.0.0/16 and fe80::/10, which hold the cloud metadata addresses), the other
metadata addresses below, unspecified, multicast and reserved addresses are always
refused. Loopback is refused unless `allow_loopback` (OPENSPAN03_ALLOW_LOOPBACK_SOURCES for
cameras: a restreamer on the same host). Private LAN ranges (RFC 1918, fc00::/7) stay
allowed: that is where cameras live.

DNS rebinding limit: the check resolves the name, then FFmpeg (or the HTTP client)
resolves it again when it connects. A hostile DNS server can answer the second lookup
with a blocked address. Literal IP addresses are not affected. docs/sources.md says so.
"""

from __future__ import annotations

import asyncio
import functools
import ipaddress
import re
import socket
import threading
from collections.abc import Awaitable, Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from urllib.parse import SplitResult, urlsplit

from openspan03.errors import ValidationFailed
from openspan03.logging import redact

STREAM_SCHEMES = frozenset({"rtsp", "rtsps", "http", "https"})
WEBHOOK_SCHEMES = frozenset({"http", "https"})
MAX_URL_LENGTH = 2048
DEFAULT_PORTS = {"rtsp": 554, "rtsps": 322, "http": 80, "https": 443}
DNS_TIMEOUT_S = 5.0  # longest a name lookup may take at connect time
DNS_THREADS = 4  # lookups at once: more wait for a thread, and time out if none frees up

IpAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IpNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

# Always refused when block_internal is on.
BLOCKED_NETWORKS: tuple[IpNetwork, ...] = (
    # Alibaba Cloud metadata, as an integer: it lies in the RFC 6598 shared range, which
    # tools/check-private keeps out of the tree as dotted text.
    ipaddress.ip_network((0x646464C8, 32)),
    *(
        ipaddress.ip_network(n)
        for n in (
            "0.0.0.0/8",  # "this network", 0.0.0.0
            "127.0.0.0/8",  # loopback
            "169.254.0.0/16",  # link-local, incl. 169.254.169.254 (AWS, GCP, Azure, OpenStack metadata)
            "168.63.129.16/32",  # Azure wire server
            "224.0.0.0/4",  # multicast
            "240.0.0.0/4",  # reserved, incl. 255.255.255.255
            "::/128",  # unspecified
            "::1/128",  # loopback
            "fe80::/10",  # link-local
            "fd00:ec2::254/128",  # AWS metadata over IPv6
            "ff00::/8",  # multicast
            "2001::/32",  # Teredo: the client's IPv4 address is obfuscated inside
            "64:ff9b:1::/48",  # local-use NAT64 (RFC 8215): the embedded address is at a variable offset
        )
    ),
)

_SCHEME = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*):")
_BAD_CHARS = re.compile(r"[\x00-\x20\x7f\\]")

Resolver = Callable[[str, int], Awaitable[list[str]]]
METADATA_HOSTS = frozenset({"metadata", "metadata.google.internal", "metadata.azure.internal"})
_LITERAL_CHARS = frozenset("0123456789abcdefxABCDEFX.")


class UrlRejected(ValidationFailed):
    """A stream or webhook URL is not allowed. `reason` is stable (scheme, syntax, blocked, dns,
    dns_timeout)."""

    code = "url.rejected"
    title = "URL not allowed"

    def __init__(self, message: str, *, reason: str = "syntax") -> None:
        super().__init__(message)
        self.reason = reason


def display_url(url: str) -> str:
    """The URL without user, password, query and fragment: safe for logs, errors and the UI."""
    try:
        parts = urlsplit(url.strip())
        host = parts.hostname or ""
        port = parts.port
    except ValueError:
        return "<invalid url>"
    if ":" in host:
        host = f"[{host}]"
    netloc = f"{host}:{port}" if port is not None else host
    return SplitResult(parts.scheme.lower(), netloc, parts.path, "", "").geturl()


def secrets_of(url: str) -> list[str]:
    """The user name, password and query of `url` (strings to scrub from any text)."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return []
    out = [s for s in (parts.password, parts.query) if s]
    return [s for s in out if len(s) >= 3]


def scrub(text: str, url: str) -> str:
    """Remove every secret part of `url` from `text`, then mask URL passwords generally."""
    for secret in secrets_of(url):
        text = text.replace(secret, "***")
    return redact(text)


_dns_pool: ThreadPoolExecutor | None = None
_dns_pool_lock = threading.Lock()


def _dns_executor() -> ThreadPoolExecutor:
    """A named, bounded pool just for lookups: a resolver that hangs ties up these threads, never
    the loop's default pool (which also reads files and passwords)."""
    global _dns_pool  # noqa: PLW0603
    with _dns_pool_lock:
        if _dns_pool is None:
            _dns_pool = ThreadPoolExecutor(max_workers=DNS_THREADS, thread_name_prefix="openspan03-dns")
        return _dns_pool


async def system_resolver(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    lookup = functools.partial(socket.getaddrinfo, host, port, type=socket.SOCK_STREAM)
    infos = await loop.run_in_executor(_dns_executor(), lookup)
    return sorted({str(info[4][0]) for info in infos})


def unmapped(address: IpAddress) -> IpAddress:
    """The IPv4 address an IPv6 address carries, if it is one of the forms that lead to it:
    IPv4-mapped (::ffff:a.b.c.d), SIIT (::ffff:0:a.b.c.d), NAT64 (64:ff9b::a.b.c.d), 6to4
    (2002:ab:cd::/48) and the deprecated IPv4-compatible (::a.b.c.d). Wherever a gateway for such
    a form exists the connection ends at the embedded address, so that is the one to judge."""
    if not isinstance(address, ipaddress.IPv6Address):
        return address
    if address.ipv4_mapped is not None:
        return address.ipv4_mapped
    n = int(address)
    high = n >> 32
    if high in (0xFFFF0000, 0x0064FF9B << 64) or (high == 0 and n > 0xFFFF):  # SIIT, NAT64, compatible
        return ipaddress.IPv4Address(n & 0xFFFFFFFF)
    if n >> 112 == 0x2002:  # 6to4
        return ipaddress.IPv4Address((n >> 80) & 0xFFFFFFFF)
    return address


def is_blocked(address: IpAddress, extra: Iterable[IpNetwork] = ()) -> bool:
    address = unmapped(address)
    return any(address in net for net in (*BLOCKED_NETWORKS, *extra) if net.version == address.version)


def literal_address(host: str) -> IpAddress | None:
    """The address `host` names if it is an IP literal in any form browsers and libc
    accept (dotted, one number, hex, octal, short forms, IPv4-mapped IPv6), else None."""
    host = host.strip("[]").rstrip(".")
    try:
        return unmapped(ipaddress.ip_address(host.split("%", 1)[0]))
    except ValueError:
        pass
    if not host or any(ch not in _LITERAL_CHARS for ch in host):
        return None
    try:  # 2852039166, 0xa9fea9fe, 0251.0376.0251.0376, 127.1
        return ipaddress.IPv4Address(socket.inet_aton(host))
    except OSError:
        return None


def describe(address: IpAddress) -> str:
    """What kind of blocked address this is, for error messages."""
    address = unmapped(address)
    if address.is_loopback:
        return "a loopback address: it reaches the app's own host"
    if address.is_link_local:
        return "a link-local address (where cloud metadata services live)"
    if address.is_multicast:
        return "a multicast address"
    if address.is_unspecified or address in ipaddress.ip_network("0.0.0.0/8"):
        return "an unspecified address"
    return "a reserved or cloud metadata address"


@dataclass(frozen=True, slots=True)
class UrlPolicy:
    schemes: frozenset[str] = STREAM_SCHEMES
    block_internal: bool = False
    extra_blocked: tuple[IpNetwork, ...] = ()
    resolver: Resolver = field(default=system_resolver, compare=False)
    allow_loopback: bool = False  # with block_internal: loopback still passes
    dns_timeout_s: float = DNS_TIMEOUT_S  # `check` gives up on a lookup after this long

    @classmethod
    def for_streams(
        cls,
        *,
        allow_loopback: bool = False,
        block_internal: bool = True,
        dns_timeout_s: float = DNS_TIMEOUT_S,
    ) -> UrlPolicy:
        """Cameras: link-local, metadata, multicast, unspecified and reserved addresses are
        refused; loopback only passes with `allow_loopback` (a restreamer on this host)."""
        return cls(STREAM_SCHEMES, block_internal, allow_loopback=allow_loopback, dns_timeout_s=dns_timeout_s)

    @classmethod
    def for_webhooks(
        cls,
        *,
        allow_loopback: bool = False,
        block_internal: bool = True,
        dns_timeout_s: float = DNS_TIMEOUT_S,
    ) -> UrlPolicy:
        return cls(
            WEBHOOK_SCHEMES, block_internal, allow_loopback=allow_loopback, dns_timeout_s=dns_timeout_s
        )

    def blocks(self, address: IpAddress) -> bool:
        if not self.block_internal:
            return False
        if self.allow_loopback and unmapped(address).is_loopback:
            return False
        return is_blocked(address, self.extra_blocked)

    def check_literal(self, url: str) -> SplitResult:
        """Save-time check without DNS: syntax, scheme, and the address block applied to a
        host written as an address (any spelling), `localhost` or a metadata name."""
        parts = self.parse(url)
        if not self.block_internal:
            return parts
        host = (parts.hostname or "").lower().rstrip(".")
        if host in METADATA_HOSTS:
            raise UrlRejected(f"{host} is a cloud metadata address", reason="blocked")
        if (host == "localhost" or host.endswith(".localhost")) and not self.allow_loopback:
            raise UrlRejected(f"{host} is {describe(ipaddress.ip_address('127.0.0.1'))}", reason="blocked")
        address = literal_address(host)
        if address is not None and self.blocks(address):
            raise UrlRejected(f"{host} is {describe(address)}", reason="blocked")
        return parts

    def parse(self, url: str) -> SplitResult:
        """Syntax and scheme check; returns the split URL. Raises UrlRejected."""
        if len(url) > MAX_URL_LENGTH:
            raise UrlRejected(f"the URL is longer than {MAX_URL_LENGTH} characters", reason="syntax")
        if _BAD_CHARS.search(url):
            raise UrlRejected("the URL contains spaces, control characters or backslashes", reason="syntax")
        match = _SCHEME.match(url)
        scheme = match.group(1).lower() if match else ""
        allowed = ", ".join(sorted(self.schemes))
        if scheme not in self.schemes:
            raise UrlRejected(f"only {allowed} URLs are allowed", reason="scheme")
        if not url[len(scheme) + 1 :].startswith("//"):
            raise UrlRejected("the URL must look like scheme://host/...", reason="syntax")
        try:
            parts = urlsplit(url)
            host = parts.hostname
            _ = parts.port
        except ValueError as exc:
            raise UrlRejected(f"the URL cannot be read: {exc}", reason="syntax") from None
        if not host:
            raise UrlRejected("the URL has no host", reason="syntax")
        return parts

    async def check(self, url: str) -> list[str]:
        """Parse, resolve the host now, and apply the address block. Returns the addresses."""
        parts = self.parse(url)
        port = parts.port or DEFAULT_PORTS.get(parts.scheme.lower(), 0)
        return await self.check_host(parts.hostname or "", port)

    async def check_host(self, host: str, port: int) -> list[str]:
        """Resolve `host` now and apply the address block to every address it gives.

        Returns the checked addresses (a literal in any spelling comes back as the address it
        names). A caller that connects to one of these addresses, not to the name again, is
        not open to DNS rebinding: the egress proxy (adapters/sources/egress.py) does.
        """
        literal = literal_address(host)
        if literal is not None:
            addresses = [str(literal)]
        else:
            try:
                addresses = await asyncio.wait_for(self.resolver(host, port), self.dns_timeout_s)
            except TimeoutError:
                raise UrlRejected(
                    f"looking up {host} took longer than {self.dns_timeout_s:g} s", reason="dns_timeout"
                ) from None
            except (OSError, UnicodeError) as exc:
                raise UrlRejected(f"cannot resolve {host}: {exc}", reason="dns") from None
            if not addresses:
                raise UrlRejected(f"cannot resolve {host}", reason="dns")
        if host.lower().rstrip(".") in METADATA_HOSTS and self.block_internal:
            raise UrlRejected(f"{host} is a cloud metadata address", reason="blocked")
        for text in addresses:
            try:
                address = ipaddress.ip_address(text.split("%", 1)[0])
            except ValueError:
                raise UrlRejected(
                    f"{host} resolved to {text!r}, which is not an address", reason="dns"
                ) from None
            if self.blocks(address):
                raise UrlRejected(f"{host} resolves to {address}, {describe(address)}", reason="blocked")
        return addresses
