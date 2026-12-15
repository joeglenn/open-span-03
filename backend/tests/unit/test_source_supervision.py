"""Self-supervised sources (cameras, push) in the stream runtime and the kind -> source factory."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from openspan03.adapters.sources.ffmpeg import FfmpegFileSource
from openspan03.adapters.sources.network import NetworkSource
from openspan03.adapters.sources.push import PushHub, PushSource
from openspan03.adapters.sources.url_policy import UrlPolicy, UrlRejected
from openspan03.domain.models import RunMode, Stream, StreamKind
from openspan03.errors import ValidationFailed
from openspan03.ports.sources import Frame, SourceStatus, StatusListener
from openspan03.services import source_factory as sf
from openspan03.services.executors import Executors
from openspan03.services.stream_manager import default_source_factory
from openspan03.services.stream_runtime import Lifecycle, StreamRuntime, StreamStatus, status_topic
from tests.runtime_support import (
    FAST_CONFIG,
    RED,
    T0,
    TruthBackend,
    make_deps,
    new_run,
    runtime_asks,
    scene_frames,
    stream_and_asks,
)


@pytest.fixture
def executors() -> Iterator[Executors]:
    pools = Executors.create(image_threads=2, io_threads=1)
    yield pools
    pools.shutdown()


class Outage:
    """A supervised live source: frames, then a gap it reports as degraded, then frames."""

    supervises_stalls = True

    def __init__(self) -> None:
        self._frames = scene_frames(4)
        self._listener: StatusListener | None = None
        self._status = SourceStatus("connecting", "connecting")
        self.closed = False
        self.resume = asyncio.Event()

    @property
    def live(self) -> bool:
        return True

    @property
    def status(self) -> SourceStatus:
        return self._status

    def set_status_listener(self, listener: StatusListener | None) -> None:
        self._listener = listener

    def _set(self, status: SourceStatus) -> None:
        self._status = status
        if self._listener is not None:
            self._listener(status)

    async def frames(self) -> AsyncIterator[Frame]:
        self._set(SourceStatus("running"))
        for i, frame in enumerate(self._frames):
            if self.closed:
                return
            if i == 5:
                self._set(SourceStatus("degraded", "unreachable", "Connection refused", 2, 1.0))
                await self.resume.wait()  # far longer than the runtime's stall_s
                self._set(SourceStatus("running"))
            await asyncio.sleep(0.01)
            yield frame

    async def close(self) -> None:
        self.closed = True


async def test_supervised_source_shows_degraded_then_running(executors: Executors) -> None:
    source = Outage()
    starts: list[int] = []

    def factory(start: int) -> Outage:
        starts.append(start)
        return source

    stream, asks = stream_and_asks((RED,))
    deps = make_deps(TruthBackend(), executors=executors)
    statuses = deps.bus.subscribe(status_topic(stream.id))
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=new_run(stream, RunMode.LIVE),
        asks=runtime_asks(asks),
        source_factory=factory,
        deps=deps,
        config=replace(FAST_CONFIG, stall_s=0.1),
    )
    await runtime.start()
    seen: list[StreamStatus] = []
    while True:
        status: StreamStatus = await asyncio.wait_for(statuses.get(), 5)
        seen.append(status)
        if status.state is Lifecycle.DEGRADED:
            break
    assert status.reason == "source unreachable: Connection refused"
    await asyncio.sleep(0.4)  # longer than stall_s: the runtime's own watchdog stays out
    assert runtime.state is Lifecycle.DEGRADED
    source.resume.set()
    while True:
        status = await asyncio.wait_for(statuses.get(), 5)
        if status.state is Lifecycle.RUNNING:
            break
    final = await asyncio.wait_for(runtime.wait(), 10)
    assert starts == [0]  # no restart by the runtime
    assert final.stats["reconnects"] == 0
    assert final.state is Lifecycle.STOPPED


# ---- factory --------------------------------------------------------------------------------


def stream(kind: StreamKind, uri: str | None) -> Stream:
    return Stream(id="s1", name="cam", kind=kind, uri=uri, created_at=T0)


def test_kinds_map_to_sources(tmp_path: Path) -> None:
    hub = PushHub()
    factories = sf.SourceFactories(push_hub=hub)
    rtsp = factories.for_stream(stream(StreamKind.RTSP, "rtsp://u:p@cam/x"), RunMode.LIVE)
    a, b = rtsp(0), rtsp(5000)
    assert isinstance(a, NetworkSource)
    assert isinstance(b, NetworkSource)
    assert a._timebase is b._timebase  # one wall-clock timebase per run
    assert isinstance(factories.for_stream(stream(StreamKind.HTTP, "https://cam/x.m3u8"), RunMode.LIVE)(0),
                      NetworkSource)  # fmt: skip
    push = factories.for_stream(stream(StreamKind.PUSH, None), RunMode.LIVE)
    p1, p2 = push(0), push(1000)
    assert isinstance(p1, PushSource)
    assert hub.source("s1") is p2
    file = factories.for_stream(stream(StreamKind.FILE, str(tmp_path / "a.mp4")), RunMode.LIVE)(1000)
    assert isinstance(file, FfmpegFileSource)
    assert file.live


@pytest.mark.parametrize(
    ("kind", "uri"),
    [
        (StreamKind.RTSP, "http://cam/x"),
        (StreamKind.HTTP, "rtsp://cam/x"),
        (StreamKind.RTSP, "file:///etc/passwd"),
        (StreamKind.HTTP, "concat:http://a|http://b"),
        (StreamKind.RTSP, None),
        (StreamKind.PUSH, "rtsp://cam/x"),
        (StreamKind.FILE, None),
    ],
)
def test_bad_uris_are_refused(kind: StreamKind, uri: str | None) -> None:
    with pytest.raises(ValidationFailed):
        sf.SourceFactories(push_hub=PushHub()).check_uri(kind, uri)


def test_push_needs_a_hub() -> None:
    with pytest.raises(ValidationFailed):
        sf.SourceFactories().for_stream(stream(StreamKind.PUSH, None), RunMode.LIVE)


def test_stream_manager_delegates_camera_kinds() -> None:
    old = sf.default_source_factories()
    try:
        sf.set_default_source_factories(sf.SourceFactories(policy=UrlPolicy.for_streams(block_internal=True)))
        make = default_source_factory(stream(StreamKind.RTSP, "rtsp://cam/x"), RunMode.LIVE)
        assert isinstance(make(0), NetworkSource)
        with pytest.raises(UrlRejected):
            default_source_factory(stream(StreamKind.HTTP, "rtsp://cam/x"), RunMode.LIVE)
    finally:
        sf.set_default_source_factories(old)
