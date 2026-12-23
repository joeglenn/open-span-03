"""Look at the first bytes of an HTTP(S) link: is it a playlist, an MJPEG feed or a web page?

HLS detection must not depend on the path ending in `.m3u8` (live URLs are often
`/live`, `/stream?id=1` or `/index.m3u8?token=...` behind a redirect), so the source
asks the server: the content type, then the first bytes (`#EXTM3U` starts every HLS
playlist, `<MPD` a DASH manifest).

Every request, and every redirect target, goes through the URL policy first
(`UrlPolicy.check`: syntax, scheme, resolved addresses). Redirects are followed here, by
hand, at most `MAX_REDIRECTS` times, so ffmpeg is handed the final address that was
checked. A playlist is read up to `MAX_BYTES`; the hosts of its absolute entries must pass
the policy too (a public playlist cannot name a private segment address). The body is
read in a bounded way and the connection is closed: nothing is downloaded.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from typing import Final, Literal
from urllib.parse import urljoin, urlsplit

import httpx

from openspan03.adapters.sources.pinned import pinned_client
from openspan03.adapters.sources.url_policy import UrlPolicy, UrlRejected

# httpx logs every request at INFO with its full URL, query included. A resolved address
# holds a token, so those lines are not wanted (the app's log redaction would not catch
# a token in a path or in a query like `?t=...`).
logging.getLogger("httpx").setLevel(logging.WARNING)

MAX_REDIRECTS: Final = 5
MAX_BYTES: Final = 64 * 1024
MAX_PLAYLIST_HOSTS: Final = 16
SNIFF_TIMEOUT_S: Final = 8.0
USER_AGENT: Final = "Open-Span-03"

Sniffed = Literal["hls", "dash", "mjpeg", "page", "media", "error"]

HLS_TYPES: Final = (
    "application/vnd.apple.mpegurl",
    "application/x-mpegurl",
    "application/mpegurl",
    "audio/mpegurl",
    "audio/x-mpegurl",
)
_URI_ATTR: Final = re.compile(r'URI="([^"]+)"')
_PAGE_START: Final = re.compile(rb"^\s*(<!doctype html|<html|<head|<body)", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class SniffResult:
    kind: Sniffed
    url: str = field(repr=False)  # after redirects; a secret like any stream URL
    status: int = 200
    content_type: str = ""
    redirects: int = 0


def classify_body(content_type: str, head: bytes) -> Sniffed:
    """The kind of a 2xx response from its content type and first bytes."""
    ctype = content_type.split(";", 1)[0].strip().lower()
    text = head.lstrip(b"\xef\xbb\xbf \t\r\n")
    if ctype in HLS_TYPES or text.startswith(b"#EXTM3U"):
        return "hls"
    if ctype == "application/dash+xml" or text[:200].lower().find(b"<mpd") >= 0:
        return "dash"
    if ctype == "multipart/x-mixed-replace":
        return "mjpeg"
    if ctype in ("text/html", "application/xhtml+xml") or _PAGE_START.match(head):
        return "page"
    return "media"


def playlist_hosts(base: str, body: str) -> list[str]:
    """Absolute http(s)/other-scheme entries of a playlist, resolved against its own address."""
    found: list[str] = []
    for raw in body.splitlines():
        line = raw.strip()
        candidates = _URI_ATTR.findall(line) if line.startswith("#") else [line] if line else []
        for item in candidates:
            if item.startswith("#"):
                continue
            absolute = urljoin(base, item)
            if absolute not in found:
                found.append(absolute)
    return found


async def sniff(
    url: str,
    policy: UrlPolicy,
    *,
    timeout_s: float = SNIFF_TIMEOUT_S,
    verify_tls: bool = True,
    client: httpx.AsyncClient | None = None,
) -> SniffResult:
    """GET `url` (first `MAX_BYTES` only) and say what it is. Raises UrlRejected when the
    policy refuses the address or a redirect target; network errors raise httpx.HTTPError, and
    TimeoutError when all of it together takes longer than `timeout_s`."""
    own = client is None
    http = client or pinned_client(
        policy, verify=verify_tls, timeout=timeout_s, headers={"User-Agent": USER_AGENT}
    )
    try:
        # httpx's timeout is per read: a server that sends one byte at a time never trips it.
        async with asyncio.timeout(timeout_s):
            current = url
            for hop in range(MAX_REDIRECTS + 1):
                await policy.check(current)
                async with http.stream("GET", current) as resp:
                    if resp.is_redirect and resp.headers.get("location"):
                        if hop == MAX_REDIRECTS:
                            raise UrlRejected("too many redirects", reason="redirects")
                        current = urljoin(current, resp.headers["location"])
                        continue
                    ctype = resp.headers.get("content-type", "")
                    if resp.status_code >= 400:
                        return SniffResult("error", current, resp.status_code, ctype, hop)
                    head = b""
                    async for chunk in resp.aiter_bytes():
                        head += chunk
                        if len(head) >= MAX_BYTES:
                            break
                        if classify_body(ctype, head) != "hls" and len(head) >= 1024:
                            break  # not a playlist: a page or a feed is not read further
                    kind = classify_body(ctype, head)
                    if kind in ("hls", "dash"):
                        await _check_playlist(current, head.decode("utf-8", "replace"), policy)
                    return SniffResult(kind, current, resp.status_code, ctype, hop)
            raise UrlRejected("too many redirects", reason="redirects")  # pragma: no cover
    finally:
        if own:
            await http.aclose()


async def _check_playlist(base: str, body: str, policy: UrlPolicy) -> None:
    """The hosts a playlist points at must pass the policy as well."""
    checked: set[str] = set()
    for entry in playlist_hosts(base, body):
        parts = urlsplit(entry)
        if not parts.scheme:
            continue
        key = f"{parts.scheme}://{parts.hostname or ''}:{parts.port or ''}"
        if key in checked:
            continue
        if len(checked) >= MAX_PLAYLIST_HOSTS:
            raise UrlRejected("the playlist names too many different hosts", reason="blocked")
        checked.add(key)
        # Only the origin is checked (scheme allow-list, address block): a segment address
        # with a long token may exceed the URL length limit, which is not what this is for.
        host = f"[{parts.hostname}]" if ":" in (parts.hostname or "") else parts.hostname
        origin = f"{parts.scheme}://{host}{f':{parts.port}' if parts.port else ''}/" if host else entry
        await policy.check(origin)
