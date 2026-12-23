"""Link service: pasted link -> something ffmpeg can open, with the safety around it.

`LinkService.resolve(link)`:

1. The URL policy checks the pasted link (syntax, scheme, every address it resolves to).
2. `rtsp://`, and `http(s)` links whose path says what they are (`.m3u8`, `.mjpg`), are
   `direct` at once. Other `http(s)` links are sniffed (adapters/links/sniff.py): a
   playlist (HLS) or an MJPEG feed is `direct` too, a web page goes to the resolver.
3. The resolver (yt-dlp) looks the page up. The address it returns is checked by the same
   policy and sniffed (redirects followed by hand, each target checked, the playlist's
   hosts checked), so a public page cannot lead ffmpeg to a private or loopback address
   unless the loopback setting allows it.

Limits: at most `max_concurrent` page lookups at once per install, and a minimum interval
per key (the stream) between two lookups of the same link; the preview has its own rate
limit. A resolved address lives in a `LinkSession` (one per stream run), is never logged
and is never the stream's identity: the stream keeps the link it was given.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
from collections import OrderedDict, deque
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Final
from urllib.parse import urlsplit

import httpx

from openspan03.adapters.links.scrub import scrub_resolved
from openspan03.adapters.links.sniff import SniffResult, sniff
from openspan03.adapters.sources.url_policy import UrlPolicy, UrlRejected
from openspan03.clock import Clock, SystemClock
from openspan03.ports.links import LinkKind, LinkProblem, LinkResolver, ResolvedLink

# A page must lead to the public internet: the private LAN ranges that cameras may use
# are refused for anything a page resolves to (and for the page itself).
PRIVATE_NETWORKS: Final = tuple(
    ipaddress.ip_network(n)
    for n in (
        (0x0A000000, 8),
        (0xAC100000, 12),
        (0xC0A80000, 16),
        (0x64400000, 10),
        "fc00::/7",
    )
)
HLS_SUFFIXES: Final = (".m3u8", ".m3u")
FEED_HINTS: Final = (".mjpg", ".mjpeg", ".mjpg?", "mjpeg", "videostream", "video.cgi", "mjpg/video")
MAX_INFO: Final = 256
MAX_HOLD_S: Final = 6 * 3600.0


def path_hint(url: str) -> str | None:
    """`hls` or `feed` when the path alone says what the link is, else None (sniff it)."""
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme in ("rtsp", "rtsps"):
        return "feed"
    path = parts.path.lower()
    if path.endswith(HLS_SUFFIXES):
        return "hls"
    if path.endswith((".mjpg", ".mjpeg")) or any(h in path for h in ("mjpeg", "mjpg", "videostream")):
        return "feed"
    return None


def static_kind(url: str | None) -> LinkKind | None:
    """What a stored link is when its text is enough to tell; None: known only at connect."""
    if not url:
        return None
    try:
        return "direct" if path_hint(url) is not None else None
    except ValueError:
        return None


@dataclass(frozen=True, slots=True)
class LinkSettings:
    max_concurrent: int = 2
    min_interval_s: float = 10.0  # same link, same key: not looked up again sooner
    preview_per_minute: int = 12
    hold_s: float = 3600.0  # how long a resolved address is held when it carries no expiry
    expiry_margin_s: float = 120.0
    verify_direct_tls: bool = False  # cameras mostly have self-signed certificates
    sniff_timeout_s: float = 8.0

    def __post_init__(self) -> None:
        if self.max_concurrent < 1 or self.min_interval_s < 0 or self.preview_per_minute < 1:
            raise ValueError("invalid link limits")


@dataclass(frozen=True, slots=True)
class LinkInfo:
    """What the app remembers about a stream's link (memory only: never the address)."""

    kind: LinkKind
    title: str | None
    resolved_at: datetime
    live: bool | None = None
    width: int | None = None
    height: int | None = None
    extractor: str | None = None


@dataclass(slots=True)
class _Cached:
    link: ResolvedLink | None  # None: the lookup failed
    at: float  # monotonic


@dataclass(slots=True)
class LinkService:
    policy: UrlPolicy
    resolver: LinkResolver | None = None
    settings: LinkSettings = field(default_factory=LinkSettings)
    clock: Clock = field(default_factory=SystemClock)
    _slots: asyncio.Semaphore = field(init=False)
    _last: dict[str, _Cached] = field(init=False, default_factory=dict)
    _infos: OrderedDict[str, LinkInfo] = field(init=False, default_factory=OrderedDict)
    _previews: deque[float] = field(init=False, default_factory=deque)
    resolves: int = field(init=False, default=0)  # page lookups started (a counter for tests)

    def __post_init__(self) -> None:
        self._slots = asyncio.Semaphore(self.settings.max_concurrent)

    @property
    def public_policy(self) -> UrlPolicy:
        """`policy` plus the private ranges: for pages and what they resolve to."""
        return self._public

    @property
    def _public(self) -> UrlPolicy:
        """`policy` plus the private ranges: for pages and what they resolve to."""
        return replace(self.policy, extra_blocked=(*self.policy.extra_blocked, *PRIVATE_NETWORKS))

    # --- what is remembered ------------------------------------------------------------------

    def info(self, key: str) -> LinkInfo | None:
        return self._infos.get(key)

    def record(self, key: str, link: ResolvedLink) -> None:
        stamp = link.resolved_at or self.clock.now()
        self._infos[key] = LinkInfo(
            link.kind, link.title, stamp, link.live, link.width, link.height, link.extractor
        )
        self._infos.move_to_end(key)
        while len(self._infos) > MAX_INFO:
            self._infos.popitem(last=False)

    def forget(self, key: str) -> None:
        self._infos.pop(key, None)
        self._last.pop(key, None)

    @property
    def resolver_available(self) -> bool:
        return self.resolver is not None and self.resolver.available

    # --- resolving ---------------------------------------------------------------------------

    async def resolve(
        self, link: str, *, key: str | None = None, fresh: bool = False, wait: bool = True
    ) -> ResolvedLink:
        """Raises LinkProblem. `fresh`: the held address failed, look the page up again (but
        not sooner than the minimum interval). `wait`: queue for a lookup slot (sources);
        False answers `resolver_busy` at once (the preview)."""
        now = self.clock.now()
        try:
            await self.policy.check(link)
        except UrlRejected as exc:
            raise _rejected(exc, link) from None
        hint = path_hint(link)
        if hint is not None:
            return ResolvedLink(link, "direct", hls=hint == "hls", resolved_at=now)
        try:
            seen = await sniff(
                link,
                self.policy,
                timeout_s=self.settings.sniff_timeout_s,
                verify_tls=self.settings.verify_direct_tls,
            )
        except UrlRejected as exc:
            raise _rejected(exc, link) from None
        except httpx.HTTPError, OSError:
            return ResolvedLink(link, "direct", resolved_at=now)  # ffmpeg will say what is wrong
        direct = self._direct(link, seen, now)
        if direct is not None:
            return direct
        # A short link redirects to the page: the resolver gets the page the redirects led to.
        return await self._resolve_page(seen.url, key or _hash(link), fresh=fresh, wait=wait)

    @staticmethod
    def _direct(link: str, seen: SniffResult, now: datetime) -> ResolvedLink | None:
        if seen.kind == "hls":
            return ResolvedLink(seen.url, "direct", hls=True, resolved_at=now)
        if seen.kind in ("mjpeg", "media", "dash"):  # a DASH manifest: ffmpeg detects it, not paced
            return ResolvedLink(seen.url, "direct", hls=False, resolved_at=now)
        if seen.kind == "error" and seen.status != 404:
            return ResolvedLink(link, "direct", resolved_at=now)  # 401/403/5xx: ffmpeg classifies
        if seen.kind == "error":
            raise LinkProblem("unreachable", "The link was not found (404).")
        return None  # a page

    async def _resolve_page(self, link: str, key: str, *, fresh: bool, wait: bool) -> ResolvedLink:
        resolver = self.resolver
        if resolver is None or not resolver.available:
            raise LinkProblem("resolver_missing")
        try:
            await self._public.check(link)  # a page on a private address is not looked up
        except UrlRejected as exc:
            raise _rejected(exc, link, page=True) from None
        mono = self.clock.monotonic()
        cached = self._last.get(key)
        if cached is not None and mono - cached.at < self.settings.min_interval_s:
            if not fresh and cached.link is not None and not self._expired(cached.link):
                return cached.link
            raise LinkProblem(
                "resolver_rate_limited",
                retry_after_s=round(self.settings.min_interval_s - (mono - cached.at), 1),
            )
        if not wait and self._slots.locked():
            raise LinkProblem("resolver_busy", retry_after_s=2.0)
        async with self._slots:
            self.resolves += 1
            # Entries are read only within the interval: drop older ones (preview keys never repeat).
            self._last = {k: c for k, c in self._last.items() if mono - c.at < self.settings.min_interval_s}
            self._last[key] = _Cached(None, mono)
            try:
                found = await resolver.resolve(link)
            except LinkProblem as exc:
                if exc.raw:
                    exc.raw = scrub_resolved(exc.raw, link)
                raise
            checked = await self._check_found(found, link)
        self._last[key] = _Cached(checked, self.clock.monotonic())
        return checked

    async def _check_found(self, found: ResolvedLink, link: str) -> ResolvedLink:
        """The resolved address goes through the same policy as the pasted link, and is
        sniffed: redirects are followed here, each target checked, so ffmpeg gets the final
        address."""
        try:
            self._public.parse(found.url)
            seen = await sniff(found.url, self._public, timeout_s=self.settings.sniff_timeout_s)
        except UrlRejected as exc:
            raise _rejected(exc, found.url, resolved=True) from None
        except (httpx.HTTPError, OSError) as exc:
            raise LinkProblem(
                "unreachable",
                "The page resolved to a video address that cannot be reached.",
                raw=scrub_resolved(f"{type(exc).__name__}", found.url),
            ) from None
        if seen.kind == "error":
            raise LinkProblem(
                "unreachable",
                "The page resolved to a video address that answers with an error.",
                raw=f"status {seen.status}",
            )
        now = self.clock.now()
        hold = timedelta(seconds=self.settings.hold_s)
        expires = (
            found.expires_at - timedelta(seconds=self.settings.expiry_margin_s) if found.expires_at else None
        )
        expires = min(expires, now + timedelta(seconds=MAX_HOLD_S)) if expires else now + hold
        return replace(
            found,
            url=seen.url,
            hls=seen.kind == "hls" or found.hls,
            resolved_at=found.resolved_at or now,
            expires_at=expires,
        )

    def _expired(self, link: ResolvedLink) -> bool:
        return link.expires_at is not None and link.expires_at <= self.clock.now()

    def expired(self, link: ResolvedLink) -> bool:
        return self._expired(link)

    # --- the preview's rate limit -----------------------------------------------------------

    def preview_allowed(self) -> float | None:
        """None when a preview may run now, else the seconds to wait."""
        now = self.clock.monotonic()
        while self._previews and now - self._previews[0] >= 60.0:
            self._previews.popleft()
        if len(self._previews) >= self.settings.preview_per_minute:
            return round(60.0 - (now - self._previews[0]), 1)
        self._previews.append(now)
        return None

    def session(self, link: str, key: str) -> LinkSession:
        return LinkSession(self, link, key)


def _hash(link: str) -> str:
    return "url:" + hashlib.sha256(link.encode()).hexdigest()[:16]


def _rejected(exc: UrlRejected, link: str, *, resolved: bool = False, page: bool = False) -> LinkProblem:
    if exc.reason in ("dns", "dns_timeout"):
        return LinkProblem("unreachable", raw=scrub_resolved(str(exc), link))
    if page:
        detail = (
            "A web page on a private or local address cannot be looked up; paste the stream address itself."
        )
        return LinkProblem("blocked", detail, raw=scrub_resolved(str(exc), link))
    if resolved:
        detail = "The page resolved to an address that this server's URL policy does not allow."
        return LinkProblem("blocked", detail, raw=scrub_resolved(str(exc), link))
    return LinkProblem("blocked", raw=scrub_resolved(str(exc), link))


class LinkSession:
    """The held address of one stream run. `acquire()` gives the address to open (looking
    it up if there is none, it expired or `invalidate()` was called); never logs it."""

    def __init__(self, service: LinkService, link: str, key: str) -> None:
        self._service = service
        self._link = link
        self._key = key
        self._current: ResolvedLink | None = None
        self._stale = False
        self.lookups = 0

    @property
    def link(self) -> str:
        return self._link

    @property
    def current(self) -> ResolvedLink | None:
        return self._current

    def invalidate(self) -> None:
        """The held address failed (403, 404, 410, a stall): look it up again next time."""
        self._stale = True

    async def acquire(self) -> ResolvedLink:
        held = self._current
        if held is not None and not self._stale and not self._service.expired(held):
            return held
        fresh = self._stale or held is not None
        found = await self._service.resolve(self._link, key=self._key, fresh=fresh)
        self.lookups += 1
        self._current, self._stale = found, False
        self._service.record(self._key, found)
        return found
