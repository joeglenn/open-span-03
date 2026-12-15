"""Link resolver port: turn a link a person pasted into something ffmpeg can read.

A pasted link is one of:

- a stream (`direct`): `rtsp://`, an HLS playlist, an MJPEG feed, a file ffmpeg reads;
- a page (`resolved`): a YouTube Live link or a webcam page whose video address has to be
  looked up first. Optional adapters do the lookup (adapters/links/ytdlp.py).

The resolved address is short-lived and often carries a token: it is held in memory for
the run, never stored as the stream's identity and never logged. Problems are coded
(`LinkProblem.code`) and come with a sentence for people.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol, runtime_checkable

LinkKind = Literal["direct", "resolved"]

# Every code a link problem can carry, with the sentence people see (services/health_cause.py
# shows the same sentences for a stream or monitor that cannot get its feed).
LINK_DETAILS: dict[str, str] = {
    "resolver_missing": (
        "This link is a web page, and the optional link resolver is not installed on this server. "
        "Install the webcams extra (pip install 'openspan03[webcams]'; the Docker image has it) "
        "or paste a direct stream address (an .m3u8 or RTSP address)."
    ),
    "resolver_failed": "The link resolver could not read this page.",
    "resolver_timeout": "The link resolver took too long to answer.",
    "resolver_rate_limited": "This link was looked up a moment ago; waiting before looking it up again.",
    "resolver_busy": "The server is already resolving the most links it allows at once; trying again soon.",
    "unsupported_link": "This link is not a stream and no supported site is known for this page.",
    "site_not_allowed": "This site is not on the list of sites this server may resolve.",
    "feed_ended": "This live broadcast has ended.",
    "feed_scheduled": "This live broadcast has not started yet.",
    "feed_not_live": "This link is a recording, not a live feed.",
    "feed_private": "This feed is private.",
    "feed_removed": "This feed has been removed or no longer exists.",
    "feed_geo_blocked": "This feed is not available in this server's country.",
    "feed_login_required": "This feed asks for a sign-in or an age check, which Open-Span-03 does not do.",
    "no_live_format": "The page has no live video stream that Open-Span-03 can read.",
    "blocked": "This address is not allowed by the camera URL policy.",
    "unreachable": "The link cannot be reached.",
}

# Problems that mean "this feed is not live now": the source waits longer between tries.
OFFLINE_CODES = frozenset(
    {"feed_ended", "feed_scheduled", "feed_not_live", "feed_private", "feed_removed", "feed_geo_blocked"}
)


class LinkProblem(Exception):
    """A link cannot be resolved. `code` is stable (LINK_DETAILS); `raw` is scrubbed text."""

    def __init__(
        self,
        code: str,
        detail: str | None = None,
        *,
        raw: str | None = None,
        retry_after_s: float | None = None,
    ) -> None:
        self.code = code
        self.detail = detail or LINK_DETAILS.get(code, "The link cannot be resolved.")
        self.raw = raw
        self.retry_after_s = retry_after_s  # set when the cause is "too soon", not the feed
        super().__init__(f"{code}: {self.detail}")

    @property
    def permanent(self) -> bool:
        """No retry can help until the user changes something."""
        return self.code in {"blocked", "site_not_allowed", "unsupported_link", "resolver_missing"}


@dataclass(frozen=True, slots=True)
class ResolvedLink:
    """What ffmpeg should open. `url` is a secret: kept out of repr and never logged."""

    url: str = field(repr=False)
    kind: LinkKind
    hls: bool = False  # a playlist (HLS or DASH): segments arrive in bursts and are paced
    title: str | None = None
    live: bool | None = None  # None: the resolver cannot tell
    width: int | None = None
    height: int | None = None
    extractor: str | None = None
    resolved_at: datetime | None = None
    expires_at: datetime | None = None


@runtime_checkable
class LinkResolver(Protocol):
    """Looks up the video address behind a page link. Blocking work runs in a worker thread."""

    @property
    def available(self) -> bool:
        """False when the optional package behind it is not installed."""
        ...

    async def resolve(self, link: str) -> ResolvedLink:
        """Raises LinkProblem. `link` has passed the URL policy; the result's URL has not."""
        ...
