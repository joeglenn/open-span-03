"""Errors an agent sees: the API's coded reasons, in plain words, never a token or a URL password."""

from __future__ import annotations

import re
from typing import Any

# What each coded reason means for someone who only has the tools. The API's own `detail`
# (one sentence, no credentials) is appended when it adds something.
PLAIN: dict[str, str] = {
    "auth.required": "The API token is missing, wrong, expired or was deleted. Ask the owner for a new one.",
    "auth.forbidden": "This API token may not do that (tokens cannot manage tokens or the password).",
    "resource.not_found": "There is no such stream, ask, run, event or frame (it may have been deleted).",
    "resource.conflict": "That conflicts with the current state of the object.",
    "request.invalid": "The API refused the input as invalid.",
    "stream.kind_unsupported": "That kind of stream cannot be watched this way.",
    "stream.running": "The stream is running; stop it first.",
    "stream.not_running": "The stream is not running.",
    "stream.no_asks": "The stream has no enabled question yet; add one with `ask` first.",
    "memory.no_evidence": "Nothing in memory answers that yet.",
    "inference.unavailable": "The model server is not reachable right now; try again later.",
    "link.rate_limited": "Too many link checks in a minute; wait and try again.",
    "webcam.not_found": "There is no public cam with that id (see `list_public_cams`).",
    "resolver_missing": "The page needs the optional link resolver (yt-dlp), which is not installed on the server; give a direct stream address instead.",
    "resolver_failed": "The link resolver could not read that page.",
    "resolver_timeout": "The link resolver took too long; try again.",
    "resolver_busy": "The server is already resolving as many links as it allows; try again shortly.",
    "resolver_rate_limited": "That link was looked up a moment ago; wait and try again.",
    "unsupported_link": "That page is not a video feed Open-Span-03 can read; give a direct stream (RTSP, HLS, MJPEG) or a YouTube Live link.",
    "site_not_allowed": "That site is not on the server's list of allowed sites.",
    "no_live_format": "The page has no live stream the server can read.",
    "feed_ended": "The broadcast at that link has ended.",
    "feed_scheduled": "The broadcast at that link has not started yet.",
    "feed_not_live": "That link is a recording, not a live feed.",
    "feed_private": "That feed is private.",
    "feed_removed": "The feed was taken down.",
    "feed_geo_blocked": "That feed is not available in the server's country.",
    "feed_login_required": "That feed asks for a sign-in or an age check, which Open-Span-03 does not do.",
    "link_expired": "The looked-up video address expired.",
    "unreachable": "The address cannot be reached.",
    "auth_failed": "The camera refused the login given in the address.",
    "bad_stream": "The address answers, but not with video the server can decode.",
    "blocked": "The address is refused by the server's URL policy (link-local, reserved and, unless allowed, loopback addresses).",
}

_USERINFO = re.compile(r"(?P<scheme>[a-zA-Z][a-zA-Z0-9+.-]*://)[^/@\s]+@")
_BEARER = re.compile(r"(?i)\b(bearer\s+)\S+")
_OSP_TOKEN = re.compile(r"\bosp_[A-Za-z0-9_-]{8,}")


def scrub(text: str, secrets: tuple[str, ...] = ()) -> str:
    """Remove anything that looks like a credential: URL passwords, bearer values, tokens."""
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    text = _USERINFO.sub(r"\g<scheme>***@", text)
    text = _BEARER.sub(r"\1***", text)
    return _OSP_TOKEN.sub("osp_***", text)


class OpenSpan03Error(Exception):
    """A failure with a plain message for the model. `code` is the API's stable code when it has one."""

    def __init__(self, message: str, *, code: str | None = None, status: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


class ApiProblem(OpenSpan03Error):
    """An RFC 9457 problem answer of the API."""

    def __init__(
        self, status: int, code: str, title: str, detail: str | None, retry_after: str | None
    ) -> None:
        plain = PLAIN.get(code)
        parts = [f"{code}: {plain}" if plain else f"{code}: {title}"]
        if detail and detail not in (title, plain):
            parts.append(f"Detail: {detail}")
        if retry_after:
            parts.append(f"Retry after {retry_after} s.")
        super().__init__(" ".join(parts), code=code, status=status)
        self.detail = detail


def problem_from(status: int, body: Any, retry_after: str | None = None) -> ApiProblem:
    """Build the error of a non-2xx answer; tolerant of bodies that are not problem+json."""
    code = f"http.{status}"
    title = f"The API answered HTTP {status}."
    detail: str | None = None
    if isinstance(body, dict):
        code = str(body.get("code") or code)
        title = str(body.get("title") or title)
        raw = body.get("detail")
        detail = raw if isinstance(raw, str) else None
        errors = body.get("errors")
        if isinstance(errors, list) and errors:
            first = errors[0]
            if isinstance(first, dict):
                where = ".".join(str(p) for p in first.get("loc", []) if p not in ("body", "query"))
                detail = f"{where}: {first.get('msg')}" if where else str(first.get("msg"))
    return ApiProblem(status, code, title, scrub(detail) if detail else None, retry_after)
