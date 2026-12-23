"""Camera source (task 5.1): RTSP, RTSPS, HTTP and HTTPS (HLS, MJPEG over HTTP, ...).

Built on the file source's machinery (`MjpegParser`, a supervised ffmpeg child process
without a shell), with what a live camera needs on top:

- RTSP over TCP (`rtsp_transport=tcp`), socket I/O timeouts, a protocol whitelist
  (no `file:`, `concat:` or any other ffmpeg protocol is reachable from the URL, a
  playlist or a redirect), and the URL policy (scheme allow-list, optional address
  block) checked before every connection attempt.
- 5 fps sampling (`fps` filter; MJPEG over HTTP is stamped on arrival, HLS is paced
  by the `realtime` filter because its segments arrive in bursts) and latest wins: a
  reader task drains ffmpeg's pipe all the time and keeps only the newest frame, so the
  source never falls behind real time; frames the consumer did not take are dropped
  and counted (`dropped`). Frames closer together than half a sampling period (a burst
  after a network hiccup) are spaced out to that gap, and the newest frame at the end
  of the wait wins.
- Media time is wall-clock time (`Timebase`): milliseconds since the run started, so
  an outage shows as a gap.
- A supervisor in `frames()`: on failure it reconnects with jittered exponential
  backoff (much longer after an authentication failure, so a wrong password does not
  hammer the camera). States and reasons are explicit (`SourceStatus`): connecting,
  running, degraded with auth_failed / unreachable / stalled / bad_stream / ended.
- A stall watchdog: no frame for `stall_s` seconds restarts ffmpeg.

Credentials: the decrypted URL goes to ffmpeg only. With `hide_url` (the default) it
is not on ffmpeg's command line either: the input is a `movie` filter in a filter graph
that ffmpeg reads from an inherited pipe (`-/filter_complex /dev/fd/N`), so `ps` and
/proc/<pid>/cmdline show no URL. Log lines, error messages and statuses carry
`display_url()` (no user, password or query) and ffmpeg's stderr is scrubbed of the
URL's secrets before it is kept or logged. What stays visible is listed in
docs/sources.md.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import random
import re
from collections import deque
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, replace
from typing import Final, Literal, Protocol
from urllib.parse import urlsplit

from openspan03.adapters.links.scrub import host_label, scrub_resolved
from openspan03.adapters.sources.ffmpeg import JpegFrame, MjpegError, MjpegParser
from openspan03.adapters.sources.url_policy import STREAM_SCHEMES, UrlPolicy, UrlRejected, display_url, scrub
from openspan03.clock import Clock, SystemClock, backoff_s
from openspan03.errors import SourceError
from openspan03.ports.links import LINK_DETAILS, OFFLINE_CODES, LinkProblem, ResolvedLink
from openspan03.ports.sources import Frame, SourceStatus, StatusListener

log = logging.getLogger("openspan03.sources.network")

# Stable reasons in SourceStatus and SourceError raised by this source.
REASONS: Final = frozenset(
    {
        "connecting",
        "auth_failed",
        "unreachable",
        "stalled",
        "bad_stream",
        "ended",
        "blocked",
        "ffmpeg_missing",
        "dns_timeout",  # the name lookup took too long: nothing was opened, try again later
        "link_expired",  # a resolved address was refused or went away: it is looked up again
        *LINK_DETAILS,  # resolver_missing, feed_ended, feed_scheduled, ... (ports/links.py)
    }
)
# Protocols ffmpeg may open for each URL scheme (everything else is refused).
RTSP_PROTOCOLS: Final = "tcp,tls"
HTTP_PROTOCOLS: Final = "http,https,tcp,tls,crypto"

_POINTER: Final = re.compile(r"0x[0-9a-f]+")
_STATUS: Final = re.compile(r"(?<![\w.:])([45]\d\d)(?![\w.])")
_OTHER_4XX: Final = "4xx client error, but not one of"  # what ffmpeg says for the proxy's 451
_AUTH = ("status401", "status403", "unauthorized", "forbidden", "authorization failed", "authentication")
_BAD = (
    "invalid data found",
    "matches no streams",
    "could not find codec parameters",
    "does not contain any stream",
    "stream specifier",
    "no video",
    "decoding error",
    "error while decoding",
    "unsupported",
    "could not find tag",
)
_UNREACHABLE = (
    "connection refused",
    "timed out",
    "timeout",
    "no route to host",
    "network is unreachable",
    "host is unreachable",
    "name or service not known",
    "failed to resolve",
    "temporary failure in name resolution",
    "connection reset",
    "broken pipe",
    "404",
    "not found",
    "5xx",
    "server returned 5",
    "status503",
    "service unavailable",
    "end of file",
    "i/o error",
)


def classify(stderr: str, *, code: int | None, had_frames: bool, refused: bool = False) -> str:
    """A stable reason for a failed attempt, from ffmpeg's (scrubbed) stderr and exit status.
    `refused`: the egress proxy refused a destination while the attempt ran; with ffmpeg's
    generic text for such an answer (a 4xx other than 400, 401, 403, 404) that is `blocked`."""
    # Pointers ("@ 0x5c74403d7fc0") and ports hold digit runs that look like status codes.
    text = _STATUS.sub(lambda m: f" status{m.group(1)} ", _POINTER.sub(" ", stderr.lower()))
    if refused and _OTHER_4XX in text:
        return "blocked"
    if any(p in text for p in _AUTH):
        return "auth_failed"
    if any(p in text for p in _BAD):
        return "bad_stream"
    if any(p in text for p in _UNREACHABLE):
        return "stalled" if had_frames else "unreachable"
    if code == 0:
        return "ended"
    return "stalled" if had_frames else "unreachable"


@dataclass(frozen=True, slots=True)
class NetworkOptions:
    fps: int = 5
    max_side: int = 448
    quality: int = 5  # MJPEG -q:v, 2 (best) to 31
    ffmpeg: str = "ffmpeg"
    io_timeout_s: float = 10.0  # ffmpeg socket I/O timeout (connect and read)
    # Spawn to first frame. The first frame needs a key frame: real cameras send one
    # every 1 to 10 s (a 10 s GOP was measured on real footage), plus probing.
    connect_timeout_s: float = 20.0
    stall_s: float = 10.0  # no frame for this long after the first: restart
    backoff_base_s: float = 1.0
    backoff_max_s: float = 30.0
    auth_backoff_s: float = 60.0  # after a wrong password: wait this long, doubling
    auth_backoff_max_s: float = 600.0
    # A feed that is not live (ended, scheduled, private, ...) or a resolver that is not
    # installed: ask again this rarely, doubling to the maximum.
    offline_backoff_s: float = 30.0
    offline_backoff_max_s: float = 300.0
    on_end: Literal["reconnect", "finish"] = "reconnect"  # a stream that ends: reconnect (cameras)
    hide_url: bool = True  # pass the URL through a pipe, not on the command line
    tls_verify: bool = False  # cameras mostly use self-signed certificates
    ca_file: str | None = None
    # ffmpeg's `http_proxy` for http(s) inputs: the egress proxy that applies the URL policy
    # to every connection ffmpeg opens (redirects, playlist entries). None: ffmpeg connects itself.
    http_proxy: str | None = None
    decoder_threads: int = 2  # frame threading adds one frame of delay per thread
    stop_timeout_s: float = 2.0
    read_size: int = 64 * 1024
    stderr_tail: int = 8

    def __post_init__(self) -> None:
        if not 1 <= self.fps <= 30:
            raise ValueError("fps must be between 1 and 30")
        if self.max_side < 16:
            raise ValueError("max_side must be at least 16")
        if not 2 <= self.quality <= 31:
            raise ValueError("quality must be between 2 and 31")
        for name in (
            "io_timeout_s",
            "connect_timeout_s",
            "stall_s",
            "backoff_base_s",
            "auth_backoff_s",
            "offline_backoff_s",
        ):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive")
        if (
            self.backoff_max_s < self.backoff_base_s
            or self.auth_backoff_max_s < self.auth_backoff_s
            or self.offline_backoff_max_s < self.offline_backoff_s
        ):
            raise ValueError("a backoff maximum is below its base")
        if self.decoder_threads < 1:
            raise ValueError("decoder_threads must be at least 1")


class Timebase:
    """Wall-clock media time: ms since `origin` on the monotonic clock, never below `floor_ms`.

    One per run: the source factory hands the same timebase to every source it makes,
    so time keeps running through reconnects and an outage shows as a gap.
    """

    def __init__(self, clock: Clock, start_ms: int = 0) -> None:
        self._clock = clock
        self._origin = clock.monotonic() - start_ms / 1000

    def now_ms(self, floor_ms: int = 0) -> int:
        return max(floor_ms, round((self._clock.monotonic() - self._origin) * 1000))


# --- command line --------------------------------------------------------------------------


def _esc(text: str, special: str) -> str:
    """Backslash-escape `special`, backslash and quote (ffmpeg's av_get_token rules)."""
    return "".join("\\" + c if c in special or c in "\\'" else c for c in text)


def _input_options(url: str, options: NetworkOptions, hls: bool | None = None) -> dict[str, str]:
    """Demuxer and protocol options for the URL's scheme (format_opts / input options)."""
    scheme = urlsplit(url).scheme.lower()
    io_us = str(round(options.io_timeout_s * 1_000_000))
    opts: dict[str, str] = {}
    if scheme in ("rtsp", "rtsps"):
        opts |= {"rtsp_transport": "tcp", "timeout": io_us, "protocol_whitelist": RTSP_PROTOCOLS}
    else:
        opts |= {
            "timeout": io_us,
            "rw_timeout": io_us,
            "reconnect": "0",
            "protocol_whitelist": HTTP_PROTOCOLS,
        }
        if options.http_proxy:
            opts["http_proxy"] = options.http_proxy
            # ffmpeg tunnels https through the proxy with its `httpproxy` protocol, which the
            # whitelist then has to name (docs/sources.md says what that leaves open).
            opts["protocol_whitelist"] = f"{HTTP_PROTOCOLS},httpproxy"
        if _paced(url, hls):
            opts["live_start_index"] = "-1"  # start at the newest segment: least delay
            # The playlist was recognised by its content (a path like /live, a plain-text
            # type): ffmpeg's own checks of the extension (and, forced `-f hls`, of the
            # segment names) would refuse it.
            opts["extension_picky"] = "0"
        else:
            # MJPEG over HTTP carries no timestamps: stamp packets on arrival, so the
            # fps filter samples by wall clock (otherwise ffmpeg assumes 25 fps).
            opts["use_wallclock_as_timestamps"] = "1"
    if scheme in ("rtsps", "https"):
        opts["tls_verify"] = "1" if options.tls_verify else "0"
        if options.ca_file:
            opts["ca_file"] = options.ca_file
    return opts


def _output_args(options: NetworkOptions) -> list[str]:
    return [
        "-fps_mode", "passthrough", "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", str(options.quality),
        # Each frame leaves at once (without it small frames wait in a 32 KiB buffer).
        "-flush_packets", "1", "pipe:1",
    ]  # fmt: skip


def is_hls(url: str) -> bool:
    """An HLS playlist (by its path): segments arrive in bursts and are paced in real time."""
    parts = urlsplit(url)
    return parts.scheme.lower() in ("http", "https") and parts.path.lower().endswith((".m3u8", ".m3u"))


def _paced(url: str, hls: bool | None) -> bool:
    """HLS pacing: decided by the caller when it knows (the link was sniffed or resolved),
    else by the path. Never for RTSP."""
    if hls is None:
        return is_hls(url)
    return hls and urlsplit(url).scheme.lower() in ("http", "https")


def _filters(url: str, options: NetworkOptions, hls: bool | None = None) -> str:
    side = options.max_side
    scale = f"scale=w='min({side},iw)':h='min({side},ih)':force_original_aspect_ratio=decrease"
    # HLS downloads a segment at a time and decodes it at once: `realtime` releases its
    # frames at the pace of their timestamps, so latest-wins does not drop the burst.
    pace = "realtime," if _paced(url, hls) else ""
    return f"{pace}fps={options.fps},{scale}"


def filter_graph(url: str, options: NetworkOptions, hls: bool | None = None) -> str:
    """The filter graph with the URL inside a `movie` source (read by ffmpeg from a pipe).

    Three quoting levels: the format_opts dictionary, the filter's option string, and the
    graph itself; each is escaped with av_get_token's backslash rules.
    """
    scheme = urlsplit(url).scheme.lower()
    fmt = "rtsp" if scheme in ("rtsp", "rtsps") else "hls" if _paced(url, hls) else None
    dict_text = ":".join(f"{k}={_esc(v, '=:')}" for k, v in _input_options(url, options, hls).items())
    args = [f"filename={_esc(url, ':')}"]
    if fmt:
        args.append(f"format_name={fmt}")
    args += [f"format_opts={_esc(dict_text, ':')}", f"dec_threads={options.decoder_threads}"]
    movie = "movie=" + _esc(":".join(args), ",;[]")
    return f"{movie},{_filters(url, options, hls)}[out]"


@dataclass(frozen=True, slots=True)
class NetworkCommand:
    argv: list[str]
    graph: str | None  # with hide_url: the filter graph to hand over through a pipe


GRAPH_FD_PLACEHOLDER: Final = "{graph_fd}"


def build_network_command(url: str, options: NetworkOptions, hls: bool | None = None) -> NetworkCommand:
    """The ffmpeg argument list (no shell). With hide_url the URL is only in `graph`."""
    head = [options.ffmpeg, "-hide_banner", "-nostdin", "-nostats", "-loglevel", "error"]
    if options.hide_url:
        graph = filter_graph(url, options, hls)
        argv = [*head, "-/filter_complex", f"/dev/fd/{GRAPH_FD_PLACEHOLDER}", "-map", "[out]"]
        return NetworkCommand([*argv, *_output_args(options)], graph)
    argv = list(head)
    if urlsplit(url).scheme.lower() in ("rtsp", "rtsps"):
        argv += ["-f", "rtsp"]
    elif _paced(url, hls):
        argv += [
            "-f",
            "hls",
        ]  # not probed: ffmpeg's probe refuses a playlist without a .m3u8 path or an HLS type
    for key, value in _input_options(url, options, hls).items():
        argv += [f"-{key}", value]
    argv += ["-thread_type", "slice", "-threads", str(options.decoder_threads)]
    argv += ["-i", url, "-map", "0:v:0", "-an", "-sn", "-dn", "-vf", _filters(url, options, hls)]
    return NetworkCommand([*argv, *_output_args(options)], None)


def printable(argv: list[str], url: str, label: str | None = None) -> str:
    """The command for a log line: the URL replaced by its display form (or `label`)."""
    return " ".join((label or display_url(url)) if a == url else a for a in argv)


# --- the source ------------------------------------------------------------------------------


class LinkSessionLike(Protocol):
    """What the source needs from a services.links.LinkSession."""

    async def acquire(self) -> ResolvedLink: ...

    def invalidate(self) -> None: ...


class _Eof:
    pass


class _Timeout:
    pass


# Reasons that are about the feed or the resolver, not the network: ask rarely.
_SLOW_LINK_CODES: Final = frozenset(
    {"resolver_missing", "site_not_allowed", "unsupported_link", "no_live_format", "feed_login_required"}
)
_EOF: Final = _Eof()
_TIMEOUT: Final = _Timeout()


class RefusalLog(Protocol):
    """What the egress proxy refuses (adapters/sources/egress.py `EgressProxy`)."""

    def mark(self) -> int: ...

    def since(self, mark: int) -> str | None: ...


class NetworkSource:
    """FrameSource for a camera URL; reconnects by itself until close()."""

    supervises_stalls: Final = True  # the stream runtime skips its own watchdog

    def __init__(
        self,
        url: str,
        *,
        options: NetworkOptions | None = None,
        policy: UrlPolicy | None = None,
        clock: Clock | None = None,
        timebase: Timebase | None = None,
        start_ms: int = 0,
        rng: random.Random | None = None,
        on_status: StatusListener | None = None,
        link: LinkSessionLike | None = None,
        egress: Callable[[bool], str | None] | None = None,
        refusals: Callable[[bool], RefusalLog | None] | None = None,
    ) -> None:
        """`egress(resolved)` gives the egress proxy address for the next ffmpeg start (True:
        the address came from a page lookup and gets the stricter public-only policy).
        `refusals(resolved)` gives that proxy's refusal log: ffmpeg only reports a generic
        server error when the proxy refuses a destination, so a failed attempt asks the log
        what the URL policy refused while it ran."""
        self._egress = egress
        self._refusal_log = refusals
        self._refusal_mark: tuple[RefusalLog, int] | None = None  # the log and its mark at spawn
        self._policy = policy or UrlPolicy.for_streams()
        self._policy.parse(url)  # raises UrlRejected before anything runs
        if urlsplit(url).scheme.lower() not in STREAM_SCHEMES:  # pragma: no cover  # parse checked it
            raise UrlRejected("not a stream URL", reason="scheme")
        self._origin = url  # what the user pasted: the stream's identity, safe to name
        self._url = url  # what ffmpeg opens: with a link session, the resolved address
        self._link = link
        self._hls: bool | None = None  # None: by the path
        self._resolved = False
        self._offline_failures = 0
        self.display_url = display_url(url)
        self._options = options or NetworkOptions()
        self._clock = clock or SystemClock()
        self._timebase = timebase or Timebase(self._clock, start_ms)
        self._start_ms = start_ms
        self._rng = rng or random.Random()  # noqa: S311  # jitter, not cryptography
        self._listener = on_status
        self._status = SourceStatus("connecting", "connecting", f"connecting to {self.display_url}", 1)
        self._stderr: deque[str] = deque(maxlen=self._options.stderr_tail)
        self._proc: asyncio.subprocess.Process | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._slot: JpegFrame | None = None
        self._wake = asyncio.Event()
        self._closed_event = asyncio.Event()
        self._started = False
        self._closed = False
        self._last_outcome: tuple[str, str] | None = None
        self._failures = 0  # failed attempts since the last frame
        self._auth_failures = 0
        self.dropped = 0  # decoded frames replaced before the consumer took them, or too close
        self.attempts = 0  # ffmpeg processes started
        self.reconnects = 0  # attempts after the first

    # --- FrameSource -----------------------------------------------------------------------

    @property
    def live(self) -> bool:
        return True

    @property
    def status(self) -> SourceStatus:
        return self._status

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc else None

    def set_status_listener(self, listener: StatusListener | None) -> None:
        self._listener = listener

    async def close(self) -> None:
        self._closed = True
        self._closed_event.set()
        self._wake.set()
        await self._stop()
        self._set_status(SourceStatus("closed", None, None))

    async def frames(self) -> AsyncIterator[Frame]:
        if self._started:
            raise RuntimeError("frames() may be iterated once")
        self._started = True
        seq = 0
        last_t = self._start_ms - 1
        try:
            while not self._closed:
                if not await self._prepare():
                    continue
                await self._spawn()
                async for item in self._attempt():
                    t_ms = self._timebase.now_ms(last_t + 1 if seq else self._start_ms)
                    last_t = t_ms
                    yield Frame(seq, t_ms, self._clock.now(), item.width, item.height, item.jpeg)
                    seq += 1
                await self._stop()
                outcome = self._last_outcome
                if self._closed or outcome is None:
                    return
                if outcome[0] == "ended" and self._options.on_end == "finish" and not self._resolved:
                    return
                if self._link is not None:
                    self._link.invalidate()  # 403, 404, 410, a stall, the end: look the address up again
                    if self._resolved and outcome[0] == "auth_failed":
                        outcome = ("link_expired", "the video address was refused or expired")
                await self._back_off(*outcome)
        finally:
            await self._stop()

    async def _attempt(self) -> AsyncIterator[JpegFrame]:
        """Frames of one ffmpeg run, spaced at least half a period apart; sets _last_outcome."""
        self._last_outcome = None
        got_any = False
        last_emit: float | None = None
        min_gap_s = 0.5 / self._options.fps
        while not self._closed:
            timeout = self._options.stall_s if got_any else self._options.connect_timeout_s
            item = await self._next(timeout)
            if isinstance(item, _Timeout):
                what = "no frame" if got_any else "no first frame"
                reason = "stalled" if got_any else self._reason_now(got_any) or "unreachable"
                detail = f"{what} for {timeout:g} s"
                if reason == "blocked":
                    detail = f"refused by the URL policy: {self._refused()}"
                self._last_outcome = (reason, detail)
                return
            if isinstance(item, _Eof):
                self._last_outcome = await self._outcome(got_any)
                return
            if last_emit is not None:
                early = min_gap_s - (self._clock.monotonic() - last_emit)
                if early > 0:  # a burst: space it out, and the newest frame by then wins
                    await asyncio.sleep(early)
                    if self._slot is not None:
                        item, self._slot = self._slot, None
                        self.dropped += 1
            last_emit = self._clock.monotonic()
            if not got_any:
                got_any = True
                self._failures = self._auth_failures = self._offline_failures = 0
                self._set_status(SourceStatus("running"))
            yield item

    async def _back_off(self, reason: str, detail: str) -> None:
        o = self._options
        if reason in OFFLINE_CODES or reason in _SLOW_LINK_CODES:  # not live: ask rarely
            self._offline_failures += 1
            delay = backoff_s(o.offline_backoff_s, o.offline_backoff_max_s, self._offline_failures - 1)
        elif reason == "auth_failed":  # a wrong password: wait long, do not hammer the camera
            self._auth_failures += 1
            delay = backoff_s(o.auth_backoff_s, o.auth_backoff_max_s, self._auth_failures - 1)
        else:
            self._failures += 1
            delay = backoff_s(o.backoff_base_s, o.backoff_max_s, self._failures - 1)
        delay *= 0.5 + self._rng.random() / 2
        attempt = self._failures + self._auth_failures + self._offline_failures + 1
        self._set_status(SourceStatus("degraded", reason, detail, attempt, round(delay, 2)))
        log.warning("camera %s: %s (%s); reconnecting in %.1f s", self.display_url, reason, detail, delay)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._closed_event.wait(), delay)
        self.reconnects += 1

    # --- one attempt -------------------------------------------------------------------------

    async def _prepare(self) -> bool:
        """Get the address to open (looking it up if needed) and check it. False: the feed
        is not available now, the wait is done, try again."""
        if self._link is not None:
            try:
                found = await self._link.acquire()
            except LinkProblem as exc:
                await self._link_problem(exc)
                return False
            self._url, self._hls, self._resolved = found.url, found.hls, found.kind == "resolved"
        return await self._check_policy()

    async def _link_problem(self, exc: LinkProblem) -> None:
        detail = scrub_resolved(exc.raw or exc.detail, self._origin)
        if exc.code == "blocked":  # the policy refuses it: no retry can help
            self._set_status(SourceStatus("failed", "blocked", detail))
            raise SourceError(f"{self.display_url}: {exc.detail}", reason="blocked") from None
        if exc.retry_after_s is not None:  # too soon, not a failure: wait the stated time
            delay = max(0.05, exc.retry_after_s)
            self._set_status(SourceStatus("degraded", exc.code, detail, self._failures + 1, round(delay, 2)))
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._closed_event.wait(), delay)
            return
        self._resolved = False
        await self._back_off(exc.code, detail)

    async def _check_policy(self) -> bool:
        """False: the lookup timed out, the wait before the next attempt is done."""
        try:
            await self._policy.check(self._url)
        except UrlRejected as exc:
            if exc.reason == "dns_timeout":  # not checked, so not allowed: back off, then ask again
                await self._back_off("dns_timeout", scrub(str(exc), self._url))
                return False
            if exc.reason == "dns":  # a name that does not resolve now may resolve later
                self._stderr.append(str(exc))
                return True
            self._set_status(SourceStatus("failed", "blocked", str(exc)))
            raise SourceError(f"{self.display_url}: {exc}", reason="blocked") from None
        return True

    async def _spawn(self) -> None:
        options = self._options
        self._refusal_mark = None
        if self._egress is not None and urlsplit(self._url).scheme.lower() in ("http", "https"):
            options = replace(options, http_proxy=self._egress(self._resolved))
            log_ = self._refusal_log(self._resolved) if self._refusal_log is not None else None
            if log_ is not None:
                self._refusal_mark = (log_, log_.mark())
        command = build_network_command(self._url, options, self._hls)
        self._stderr.clear()
        self._slot = None
        self._wake.clear()
        self.attempts += 1
        read_fd: int | None = None
        argv = command.argv
        try:
            if command.graph is not None:
                read_fd, write_fd = os.pipe()
                data = command.graph.encode()
                try:
                    os.write(write_fd, data)  # a few hundred bytes: fits the pipe buffer
                finally:
                    os.close(write_fd)
                argv = [a.replace(GRAPH_FD_PLACEHOLDER, str(read_fd)) for a in argv]
            log.debug(
                "starting ffmpeg for %s",
                self.display_url,
                extra={
                    "command": printable(argv, self._url, host_label(self._url) if self._resolved else None)
                },
            )
            self._proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                pass_fds=(read_fd,) if read_fd is not None else (),
            )
        except (FileNotFoundError, PermissionError) as exc:
            self._set_status(SourceStatus("failed", "ffmpeg_missing", str(exc.strerror)))
            raise SourceError(f"cannot run ffmpeg: {exc.strerror}", reason="ffmpeg_missing") from None
        finally:
            if read_fd is not None:
                os.close(read_fd)
        self._tasks = [
            asyncio.create_task(self._read(self._proc), name="openspan03-camera-read"),
            asyncio.create_task(self._pump_stderr(self._proc), name="openspan03-camera-stderr"),
        ]

    async def _read(self, proc: asyncio.subprocess.Process) -> None:
        """Drain stdout all the time: the newest frame wins, older ones are dropped."""
        assert proc.stdout is not None  # noqa: S101
        parser = MjpegParser()
        try:
            while True:
                chunk = await proc.stdout.read(self._options.read_size)
                if not chunk:
                    return
                for frame in parser.feed(chunk):
                    if self._slot is not None:
                        self.dropped += 1
                    self._slot = frame
                    self._wake.set()
        except MjpegError as exc:
            self._stderr.append(f"invalid data found in the MJPEG pipe: {exc}")
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
        finally:
            self._wake.set()

    async def _pump_stderr(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stderr is not None  # noqa: S101
        async for raw in proc.stderr:
            line = self._scrub(raw.decode("utf-8", "replace").rstrip())
            if line:
                self._stderr.append(line)
                log.debug("ffmpeg (%s): %s", self.display_url, line)

    async def _next(self, timeout: float) -> JpegFrame | _Eof | _Timeout:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        reader = self._tasks[0] if self._tasks else None
        while True:
            if self._slot is not None:
                frame, self._slot = self._slot, None
                return frame
            if self._closed or reader is None or reader.done():
                return _EOF
            self._wake.clear()
            remaining = deadline - loop.time()
            if remaining <= 0:
                return _TIMEOUT
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), remaining)

    def _scrub(self, text: str) -> str:
        if self._resolved:  # a resolved address holds tokens in its path as well as its query
            return scrub_resolved(text, self._url, self._origin)
        return scrub(text, self._url)

    def _tail(self) -> str:
        return " | ".join(self._stderr)

    def _refused(self) -> str | None:
        """What the egress proxy refused while this attempt ran, cleaned (host and reason)."""
        if self._refusal_mark is None:
            return None
        found = self._refusal_mark[0].since(self._refusal_mark[1])
        return None if found is None else self._scrub(found)[:300]

    def _reason_now(self, had_frames: bool) -> str | None:
        tail = self._tail()
        return (
            classify(tail, code=None, had_frames=had_frames, refused=self._refused() is not None)
            if tail
            else None
        )

    async def _outcome(self, had_frames: bool) -> tuple[str, str]:
        proc = self._proc
        code: int | None = None
        if proc is not None:
            try:
                code = await asyncio.wait_for(proc.wait(), self._options.stop_timeout_s)
            except TimeoutError:
                code = None
        for task in self._tasks[1:]:  # let stderr finish so the reason sees all of it
            with contextlib.suppress(TimeoutError, asyncio.CancelledError):
                await asyncio.wait_for(asyncio.shield(task), 1.0)
        tail = self._tail()
        refused = self._refused()
        reason = classify(tail, code=code, had_frames=had_frames, refused=refused is not None)
        if reason == "blocked":  # not "unreachable": the egress proxy said no
            return reason, f"refused by the URL policy: {refused}"
        if reason == "ended":
            rtsp = urlsplit(self._url).scheme.lower() in ("rtsp", "rtsps")
            if rtsp and self._options.on_end == "reconnect":
                # A camera does not end: the server closed the connection.
                return "unreachable", "the server closed the connection"
            return reason, "the stream ended"
        detail = tail or f"ffmpeg ended with status {code}"
        return reason, self._scrub(detail)[:500]

    async def _stop(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), self._options.stop_timeout_s)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()
        tasks, self._tasks = self._tasks, []
        for task in tasks:
            if not task.done():
                try:
                    await asyncio.wait_for(task, self._options.stop_timeout_s)
                except TimeoutError:
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await task

    def _set_status(self, status: SourceStatus) -> None:
        if status == self._status:
            return
        self._status = status
        if self._listener is not None:
            try:
                self._listener(status)
            except Exception:  # a listener bug must not break the source
                log.exception("source status listener failed")
