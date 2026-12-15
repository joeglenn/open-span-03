"""Stream kind -> frame source (tasks 5.1, 5.2): one factory for every kind.

`SourceFactories.for_stream(stream, mode)` returns the runtime's SourceFactory
(media ms -> new FrameSource):

| kind       | source                                                          |
|------------|-----------------------------------------------------------------|
| file, demo | FfmpegFileSource (real time in live mode)                       |
| rtsp       | NetworkSource, rtsp:// or rtsps:// only                         |
| http       | NetworkSource, http:// or https:// only (HLS, MJPEG, MPEG-TS,   |
|            | or a page link looked up by services/links.py)                  |
| push       | PushSource opened through the PushHub (the WebSocket feeds it)  |

Camera and push sources of one run share a wall-clock Timebase, so media time keeps
running across reconnects. The URL policy (one object, from the app's settings) is
checked here (syntax, scheme and the address block on literal hosts, at once) and again
by the camera source before each connection (DNS and the address block).

The app lifespan builds one SourceFactories and calls `set_default_source_factories`;
`stream_manager.default_source_factory` delegates to it for every kind but files.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import urlsplit

from openspan03.adapters.sources.egress import EgressProxy
from openspan03.adapters.sources.ffmpeg import FfmpegFileSource, FfmpegOptions
from openspan03.adapters.sources.network import NetworkOptions, NetworkSource, Timebase
from openspan03.adapters.sources.push import PushHub
from openspan03.adapters.sources.url_policy import UrlPolicy, UrlRejected
from openspan03.clock import Clock, SystemClock
from openspan03.domain.frame_side import MAX_FRAME_SIDE_LIMIT, FrameSide, resolve_side
from openspan03.domain.models import RunMode, Stream, StreamKind
from openspan03.errors import ValidationFailed
from openspan03.ports.sources import FrameSource
from openspan03.services.links import LinkService
from openspan03.services.stream_runtime import SourceFactory

SCHEMES_FOR_KIND: dict[StreamKind, frozenset[str]] = {
    StreamKind.RTSP: frozenset({"rtsp", "rtsps"}),
    StreamKind.HTTP: frozenset({"http", "https"}),
}


@dataclass(slots=True)
class SourceFactories:
    policy: UrlPolicy = field(default_factory=UrlPolicy.for_streams)
    network: NetworkOptions = field(default_factory=NetworkOptions)
    file: FfmpegOptions = field(default_factory=FfmpegOptions)
    push_hub: PushHub | None = None
    clock: Clock = field(default_factory=SystemClock)
    links: LinkService | None = None  # pages, HLS sniffing, re-resolving (None: direct only)
    # Egress proxies (adapters/sources/egress.py): ffmpeg's http(s) connections go through the
    # one that applies `policy`, or, for an address a page lookup returned, `egress_public`.
    egress: EgressProxy | None = None
    egress_public: EgressProxy | None = None
    # The most a stream's own frame size may be (OPENSPAN03_FRAME_MAX_SIDE_LIMIT). The install
    # default is the `max_side` of the options above (OPENSPAN03_FRAME_MAX_SIDE).
    frame_side_limit: int = MAX_FRAME_SIDE_LIMIT

    def side_for(self, requested: int | None) -> FrameSide:
        """The longest side a stream with this choice (None: the install default) is scaled to."""
        return resolve_side(requested, default=self.file.max_side, limit=self.frame_side_limit)

    def check_uri(self, kind: StreamKind, uri: str | None) -> None:
        """Validate a stream URI for its kind (the routers call this before saving)."""
        if kind in (StreamKind.FILE, StreamKind.DEMO):
            if not uri:
                raise ValidationFailed(f"a {kind.value} stream needs a file")
            return
        if kind is StreamKind.PUSH:
            if uri:
                raise ValidationFailed("a push stream has no URL")
            return
        if not uri:
            raise ValidationFailed(f"a {kind.value} stream needs a URL")
        self.policy.check_literal(uri)  # syntax, scheme, address block on literal hosts
        scheme = urlsplit(uri).scheme.lower()
        allowed = SCHEMES_FOR_KIND[kind]
        if scheme not in allowed:
            raise UrlRejected(
                f"a {kind.value} stream needs a {' or '.join(sorted(allowed))} URL", reason="scheme"
            )

    def for_stream(self, stream: Stream, mode: RunMode) -> SourceFactory:
        self.check_uri(stream.kind, stream.uri)
        side = self.side_for(stream.frame_max_side).side
        if stream.kind in (StreamKind.FILE, StreamKind.DEMO):
            return self._file(Path(stream.uri or ""), mode, side)
        if stream.kind is StreamKind.PUSH:
            return self._push(stream.id, side)
        return self._network(stream.uri or "", stream.id, side)

    def _file(self, path: Path, mode: RunMode, side: int | None = None) -> SourceFactory:
        base = self.file

        def make(start_ms: int) -> FrameSource:
            options = FfmpegOptions(
                fps=base.fps,
                max_side=base.max_side if side is None else side,
                realtime=mode is RunMode.LIVE,
                start_ms=start_ms,
                quality=base.quality,
                ffmpeg=base.ffmpeg,
            )
            return FfmpegFileSource(path, options=options)

        return make

    def _network(self, uri: str, stream_id: str, side: int | None = None) -> SourceFactory:
        options = self.network if side is None else replace(self.network, max_side=side)
        timebase: Timebase | None = None
        # One link session per run: the resolved address is held across source restarts.
        web = urlsplit(uri).scheme.lower() in ("http", "https")
        session = self.links.session(uri, stream_id) if self.links is not None and web else None

        def make(start_ms: int) -> FrameSource:
            nonlocal timebase
            if timebase is None:
                timebase = Timebase(self.clock, start_ms)
            return NetworkSource(
                uri,
                options=options,
                policy=self.policy,
                clock=self.clock,
                timebase=timebase,
                start_ms=start_ms,
                link=session,
                egress=self._egress_url,
                refusals=self._refusal_log,
            )

        return make

    def _egress_url(self, resolved: bool) -> str | None:
        proxy = self.egress_public if resolved else self.egress
        return proxy.url if proxy is not None and proxy.running else None

    def _refusal_log(self, resolved: bool) -> EgressProxy | None:
        return self.egress_public if resolved else self.egress

    def _push(self, stream_id: str, side: int | None = None) -> SourceFactory:
        if self.push_hub is None:
            raise ValidationFailed("push streams are not available (no push hub configured)")
        hub = self.push_hub
        timebase: Timebase | None = None

        def make(start_ms: int) -> FrameSource:
            nonlocal timebase
            if timebase is None:
                timebase = Timebase(self.clock, start_ms)
            return hub.open(stream_id, start_ms=start_ms, timebase=timebase, max_side=side)

        return make


_default = SourceFactories()


def set_default_source_factories(factories: SourceFactories) -> None:
    """Install the app's factories (lifespan): policy, push hub, executors, options."""
    global _default  # noqa: PLW0603  # one per process, set once by the lifespan
    _default = factories


def default_source_factories() -> SourceFactories:
    return _default
