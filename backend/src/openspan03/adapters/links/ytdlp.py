"""yt-dlp link resolver (optional: `pip install 'openspan03[webcams]'`).

yt-dlp (Unlicense) looks up the live video address behind a YouTube Live link or another
supported page. It is never imported by Open-Span-03: it runs as a child process of this
Python (`python -c <boot> ...` with yt_dlp.main), which gives the isolation below, and
its absence is a coded problem (`resolver_missing`), not an import error.

What the child may do:

- no shell, a fixed argument list; the link follows `--`, so it cannot be read as an option;
- `--ignore-config` (no config file is read), no cookies, no login, no plugins, no cache
  directory, no media: `--skip-download --dump-single-json` prints the page's metadata only;
- the generic extractor (any page, any embedded player) is switched off: only yt-dlp's
  site extractors run (or the ones named in `extractors`, the allow-list setting);
- a minimal environment (no proxy variables, no credentials, an empty throw-away HOME
  and working directory), its own process group, killed on timeout;
- resource limits set in the child before yt-dlp is loaded: address space, CPU seconds,
  open files, and no file larger than zero bytes (so it cannot write anything);
- the output is read through a cap (`max_output_bytes`) and the run has a deadline
  (`timeout_s`); the blocking read runs in a named, bounded worker pool
  (`openspan03-resolve_N`).

yt-dlp makes its own network requests (the page, redirects, the extractor's API). They go
through the egress proxy (`--proxy`), which resolves each name once, applies the URL policy
of page links (the LAN ranges are refused too) and connects to the address it checked. The
pasted link and the address it resolves to are checked by the caller as well.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import os
import re
import selectors
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

from openspan03.adapters.links.scrub import scrub_resolved
from openspan03.ports.links import LinkProblem, ResolvedLink

THREAD_PREFIX: Final = "openspan03-resolve"
STDERR_CAP: Final = 64 * 1024
HLS_PROTOCOLS: Final = frozenset({"m3u8", "m3u8_native"})

# Runs in the child before yt-dlp is imported: limits first, then yt-dlp's own main().
BOOT: Final = (
    "import resource, sys\n"
    "def lim(r, v):\n"
    "    resource.setrlimit(r, (v, v))\n"
    "lim(resource.RLIMIT_AS, int(sys.argv[1]))\n"
    "lim(resource.RLIMIT_CPU, int(sys.argv[2]))\n"
    "lim(resource.RLIMIT_NOFILE, 128)\n"
    "lim(resource.RLIMIT_FSIZE, 0)\n"
    "import yt_dlp\n"
    "yt_dlp.main(sys.argv[3:])\n"
)

_EXPIRE: Final = re.compile(r"(?:/expire/|[?&]expires?=)(\d{9,11})(?![\d])")


@dataclass(frozen=True, slots=True)
class YtdlpOptions:
    timeout_s: float = 45.0
    max_output_bytes: int = 4 * 1024 * 1024
    min_side: int = 448
    max_memory_bytes: int = 1024 * 1024 * 1024
    cpu_s: int = 40
    socket_timeout_s: int = 15
    extractors: tuple[str, ...] = ()  # allow-list (names or regexes); empty: all but `generic`
    workers: int = 2
    # Replaces `python -c BOOT`: a test double that prints yt-dlp's JSON.
    command: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        if self.timeout_s <= 0 or self.max_output_bytes < 1024 or self.workers < 1:
            raise ValueError("invalid resolver limits")


def available() -> bool:
    """yt-dlp is installed (found without importing it)."""
    try:
        return importlib.util.find_spec("yt_dlp") is not None
    except ImportError, ValueError:
        return False


def build_argv(link: str, options: YtdlpOptions, proxy: str | None = None) -> list[str]:
    """The child's argument list (no shell). The link comes after `--`. `proxy`: the egress
    proxy (adapters/sources/egress.py) every request of the child goes through, so the URL
    policy sees each address it connects to, redirects and API calls included."""
    extractors = ",".join(options.extractors) if options.extractors else "default,-generic"
    flags = [
        "--ignore-config",
        "--no-plugin-dirs",
        "--no-cache-dir",
        "--no-playlist",
        "--no-progress",
        "--skip-download",
        "--dump-single-json",
        "--use-extractors",
        extractors,
        "--socket-timeout",
        str(options.socket_timeout_s),
        "--retries",
        "1",
        "--extractor-retries",
        "1",
    ]
    if proxy is not None:
        flags += ["--proxy", proxy]
    if options.command is not None:
        return [*options.command, *flags, "--", link]
    boot = [str(options.max_memory_bytes), str(options.cpu_s)]
    return [sys.executable, "-I", "-c", BOOT, *boot, *flags, "--", link]


def child_env(home: str) -> dict[str, str]:
    """A minimal environment: no proxy, credentials or config locations of the app."""
    return {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": home,
        "XDG_CONFIG_HOME": home,
        "XDG_CACHE_HOME": home,
        "LANG": "C.UTF-8",
        "PYTHONIOENCODING": "utf-8",
        "NO_COLOR": "1",
    }


def run_bounded(argv: list[str], options: YtdlpOptions) -> tuple[int, bytes, bytes]:
    """Run the child with a deadline and an output cap. Blocking: call from a worker thread.

    Raises LinkProblem `resolver_timeout` (deadline; the process group is killed) or
    `resolver_failed` (output over the cap, or the child cannot start).
    """
    with tempfile.TemporaryDirectory(prefix="openspan03-resolve-") as home:
        try:
            proc = subprocess.Popen(  # noqa: S603  # fixed argv, no shell
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=child_env(home),
                cwd=home,
                close_fds=True,
                start_new_session=True,
            )
        except OSError as exc:
            raise LinkProblem("resolver_failed", raw=f"cannot start the resolver: {exc.strerror}") from None
        assert proc.stdout is not None  # noqa: S101
        assert proc.stderr is not None  # noqa: S101
        out, err = bytearray(), bytearray()
        deadline = time.monotonic() + options.timeout_s
        problem: LinkProblem | None = None
        with selectors.DefaultSelector() as sel:
            sel.register(proc.stdout, selectors.EVENT_READ, out)
            sel.register(proc.stderr, selectors.EVENT_READ, err)
            while sel.get_map() and problem is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    problem = LinkProblem("resolver_timeout")
                    break
                for key, _ in sel.select(min(remaining, 1.0)):
                    chunk = os.read(key.fd, 65536)
                    if not chunk:
                        sel.unregister(key.fileobj)
                        continue
                    buf: bytearray = key.data
                    if buf is out and len(out) + len(chunk) > options.max_output_bytes:
                        problem = LinkProblem("resolver_failed", raw="the resolver's output was too large")
                        break
                    buf += chunk
                    if buf is err and len(err) > STDERR_CAP:
                        del err[: len(err) - STDERR_CAP]  # keep the end: the error is the last line
        if problem is not None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
        try:
            code = proc.wait(timeout=5)
        except subprocess.TimeoutExpired:  # pragma: no cover  # SIGKILL to the group cannot be ignored
            proc.kill()
            code = proc.wait()
        for stream in (proc.stdout, proc.stderr):
            stream.close()
        if problem is not None:
            raise problem
        return code, bytes(out), bytes(err)


# --- reading yt-dlp's answer ---------------------------------------------------------------

_ERRORS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("unsupported_link", ("unsupported url", "no suitable extractor")),
    (
        "feed_scheduled",
        ("will begin in", "live event will begin", "premieres in", "is scheduled", "upcoming"),
    ),
    (
        "feed_ended",
        ("live stream recording is not available", "live event has ended", "has ended", "stream has ended"),
    ),
    ("feed_private", ("private video", "video is private", "this video is private", "is private")),
    (
        "feed_geo_blocked",
        ("not available in your country", "geo restrict", "in your country", "from your location"),
    ),
    (
        "feed_login_required",
        (
            "sign in to confirm",
            "confirm your age",
            "age-restricted",
            "login required",
            "log in",
            "members-only",
            "join this channel",
            "sign in",
        ),
    ),
    (
        "feed_removed",
        (
            "video unavailable",
            "has been removed",
            "no longer available",
            "does not exist",
            "has been terminated",
            "has been deleted",
            "http error 404",
            "not found",
        ),
    ),
    ("unreachable", ("unable to download", "urlopen error", "name or service", "connection", "timed out")),
)


def classify_error(stderr: str) -> str:
    """The problem code for yt-dlp's error text."""
    lines = [ln for ln in stderr.splitlines() if ln.startswith("ERROR")]
    text = (lines[-1] if lines else stderr).lower()
    for code, needles in _ERRORS:
        if any(n in text for n in needles):
            return code
    return "resolver_failed"


def error_summary(stderr: str) -> str:
    lines = [ln for ln in stderr.splitlines() if ln.startswith("ERROR")]
    return (lines[-1] if lines else stderr.strip().splitlines()[-1] if stderr.strip() else "no output")[:400]


def _side(fmt: dict[str, Any]) -> int | None:
    sides = [v for v in (fmt.get("width"), fmt.get("height")) if isinstance(v, int)]
    return max(sides) if sides else None


def pick_format(formats: list[dict[str, Any]], min_side: int) -> dict[str, Any] | None:
    """The live HLS variant to watch: the smallest picture at or above `min_side` pixels on
    the long side (video only where there is a choice, then the lower bit rate); if none
    reaches it, the largest there is. Pictures of unknown size come last."""
    cands = [
        f
        for f in formats
        if isinstance(f.get("url"), str)
        and f.get("protocol") in HLS_PROTOCOLS
        and f.get("vcodec") != "none"
        and f.get("format_note") != "storyboard"
    ]
    if not cands:
        return None

    def key(f: dict[str, Any]) -> tuple[int, int, int, float]:
        side = _side(f)
        tbr = float(f.get("tbr") or 0)
        video_only = 0 if f.get("acodec") == "none" else 1
        if side is None:
            return (2, 0, video_only, tbr)
        if side >= min_side:
            return (0, side, video_only, tbr)
        return (1, -side, video_only, tbr)

    return min(cands, key=key)


def expiry_of(url: str) -> datetime | None:
    match = _EXPIRE.search(url)
    if match is None:
        return None
    try:
        return datetime.fromtimestamp(int(match.group(1)), UTC)
    except OverflowError, OSError, ValueError:
        return None


_LIVE_STATUS: Final = {
    "is_upcoming": "feed_scheduled",
    "was_live": "feed_ended",
    "post_live": "feed_ended",
    "not_live": "feed_not_live",
}


def parse_info(info: dict[str, Any], options: YtdlpOptions, now: datetime) -> ResolvedLink:
    """yt-dlp's JSON -> ResolvedLink, or a LinkProblem for a feed that is not live."""
    entries = info.get("entries")
    if isinstance(entries, list):
        first = next((e for e in entries if isinstance(e, dict)), None)
        if first is None:
            raise LinkProblem("no_live_format")
        info = first
    extractor = str(info.get("extractor_key") or info.get("extractor") or "") or None
    if options.extractors and extractor and not _allowed(extractor, options.extractors):
        raise LinkProblem("site_not_allowed")
    status = info.get("live_status")
    if isinstance(status, str) and status in _LIVE_STATUS:
        raise LinkProblem(_LIVE_STATUS[status])
    formats = [f for f in info.get("formats") or [] if isinstance(f, dict)]
    chosen = pick_format(formats, options.min_side)
    if chosen is None:
        code = "feed_not_live" if info.get("is_live") is False else "no_live_format"
        raise LinkProblem(code)
    url = str(chosen["url"])
    title = info.get("title")
    return ResolvedLink(
        url=url,
        kind="resolved",
        hls=True,
        title=str(title)[:200] if title else None,
        live=True if info.get("is_live") else None,
        width=chosen.get("width") if isinstance(chosen.get("width"), int) else None,
        height=chosen.get("height") if isinstance(chosen.get("height"), int) else None,
        extractor=extractor,
        resolved_at=now,
        expires_at=expiry_of(url),
    )


def _allowed(extractor: str, names: tuple[str, ...]) -> bool:
    key = extractor.lower()
    for name in names:
        n = name.lower().lstrip("-")
        if name.startswith("-"):
            continue
        try:
            if re.search(n, key):
                return True
        except re.error:
            if n in key:
                return True
    return False


class YtdlpResolver:
    """LinkResolver for pages yt-dlp has an extractor for."""

    def __init__(self, options: YtdlpOptions | None = None) -> None:
        self._options = options or YtdlpOptions()
        self._pool: ThreadPoolExecutor | None = None
        self.proxy: Callable[[], str | None] | None = None  # the egress proxy of the child's requests

    @property
    def available(self) -> bool:
        return self._options.command is not None or available()

    def _executor(self) -> ThreadPoolExecutor:
        if self._pool is None:
            self._pool = ThreadPoolExecutor(
                max_workers=self._options.workers, thread_name_prefix=THREAD_PREFIX
            )
        return self._pool

    async def resolve(self, link: str, *, now: datetime | None = None) -> ResolvedLink:
        if not self.available:
            raise LinkProblem("resolver_missing")
        loop = asyncio.get_running_loop()
        stamp = now or datetime.now(UTC)
        return await loop.run_in_executor(self._executor(), self._resolve_blocking, link, stamp)

    def _resolve_blocking(self, link: str, now: datetime) -> ResolvedLink:
        argv = build_argv(link, self._options, self.proxy() if self.proxy is not None else None)
        code, out, err = run_bounded(argv, self._options)
        stderr = err.decode("utf-8", "replace")
        if code != 0:
            problem = classify_error(stderr)
            if problem == "unsupported_link" and self._options.extractors:
                problem = "site_not_allowed"
            raise LinkProblem(problem, raw=scrub_resolved(error_summary(stderr), link))
        try:
            info = json.loads(out)
        except ValueError:
            raise LinkProblem("resolver_failed", raw="the resolver's answer was not JSON") from None
        if not isinstance(info, dict):
            raise LinkProblem("resolver_failed", raw="the resolver's answer was not an object")
        return parse_info(info, self._options, now)

    def close(self) -> None:
        pool, self._pool = self._pool, None
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)
