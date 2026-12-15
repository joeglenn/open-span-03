"""Scrubbing for text that may carry a resolved address (resolver errors, ffmpeg errors).

A resolved video address is short-lived and often holds a token, in the query or in the
path (`/expire/1700000000/.../hls_playlist/...`). So for text about a resolved link every
URL is cut down to `scheme://host/...`, the secrets of the URLs we know are masked, and
`redact()` masks passwords and bearer tokens as everywhere else.
"""

from __future__ import annotations

import re
from typing import Final
from urllib.parse import urlsplit

from openspan03.adapters.sources.url_policy import secrets_of
from openspan03.logging import redact

_URL: Final = re.compile(r"https?://[^\s'\"<>)\]]+", re.IGNORECASE)
_LONG_SEGMENT: Final = 16  # a path segment this long is treated as a token


def host_label(url: str) -> str:
    """`scheme://host/...`: where a resolved address points, with nothing secret in it."""
    try:
        parts = urlsplit(url.strip())
        host = parts.hostname or ""
    except ValueError:
        return "<invalid url>"
    if ":" in host:
        host = f"[{host}]"
    return f"{parts.scheme.lower()}://{host}/..." if host else "<invalid url>"


def path_secrets(url: str) -> list[str]:
    """Long path segments of `url`: tokens in the path count as secrets."""
    try:
        path = urlsplit(url).path
    except ValueError:
        return []
    return [seg for seg in path.split("/") if len(seg) >= _LONG_SEGMENT]


def scrub_resolved(text: str, *urls: str) -> str:
    """`text` with every URL cut to its host and every secret of `urls` masked."""
    for url in urls:
        for secret in (*secrets_of(url), *path_secrets(url)):
            text = text.replace(secret, "***")
        text = text.replace(url, host_label(url))
    return redact(_URL.sub(lambda m: host_label(m.group(0)), text))
