"""Perception HTTP client: wire format, downscaling off the event loop, error mapping."""

import asyncio
import base64
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from openspan03.adapters.inference.endpoints import EndpointClient, RetryPolicy
from openspan03.adapters.perception.client import DETECT_TIMEOUTS_S, PerceptionHttpClient, downscale_jpeg
from openspan03.adapters.perception.fake import FakePerceptionClient
from openspan03.clock import FakeClock
from openspan03.errors import InferenceProtocolError, InferenceUnavailable
from openspan03.ports.perception import DetectTarget, HeatmapTarget, PerceptionClient
from tests.contract.fake_perception import KEY, FakePerception, jpeg_size, make_jpeg
from tests.contract.suites.ports import TINY_JPEG


@pytest.fixture
def server() -> FakePerception:
    return FakePerception()


def make(server: FakePerception, executor: ThreadPoolExecutor | None = None) -> PerceptionHttpClient:
    endpoint = EndpointClient(
        "perception",
        "http://perception.test",
        key=KEY,
        clock=FakeClock(),
        transport=server.transport(),
        retry=RetryPolicy(attempts=2),
    )
    return PerceptionHttpClient(endpoint, executor=executor)


def test_both_implementations_satisfy_the_port(server: FakePerception) -> None:
    assert isinstance(make(server), PerceptionClient)
    assert isinstance(FakePerceptionClient(), PerceptionClient)


def test_downscale_keeps_aspect_and_limits_the_long_side() -> None:
    big = make_jpeg(1280, 720)
    small = downscale_jpeg(big, max_side=448)
    assert jpeg_size(small) == (448, 252)
    assert len(small) < len(big)
    assert jpeg_size(downscale_jpeg(make_jpeg(300, 900), max_side=448)) == (149, 448)


def test_small_frames_are_sent_unchanged() -> None:
    frame = make_jpeg(400, 300)
    assert downscale_jpeg(frame, max_side=448) is frame
    with pytest.raises(ValueError, match="JPEG"):
        downscale_jpeg(b"not a jpeg", max_side=448)
    with pytest.raises(ValueError, match="max_side"):
        downscale_jpeg(frame, max_side=0)


async def test_frames_are_downscaled_before_sending(server: FakePerception) -> None:
    client = make(server)
    await client.heatmaps(make_jpeg(1920, 1080), [HeatmapTarget(id="a", target="car")])
    await client.embed_image(make_jpeg(1000, 2000))
    assert server.image_sizes == [(448, 252), (224, 448)]


async def test_wire_body_for_negatives_threshold_and_embedding(server: FakePerception) -> None:
    client = make(server)
    targets = [
        HeatmapTarget(id="a", target="person"),
        HeatmapTarget(id="b", target="forklift", negatives=["truck"]),
        HeatmapTarget(id="c", target="dog", negatives=()),
    ]
    batch = await client.heatmaps(TINY_JPEG, targets, dark_threshold=0.5, embedding=False)
    _, body = server.requests[0]
    assert body["targets"] == [
        {"id": "a", "target": "person"},
        {"id": "b", "target": "forklift", "negatives": ["truck"]},
        {"id": "c", "target": "dog", "negatives": []},
    ]
    assert body["dark_threshold"] == 0.5
    assert body["embedding"] is False
    assert base64.b64decode(body["image"]) == TINY_JPEG
    assert batch.embedding is None
    assert batch.results[0].dark_threshold == 0.5


async def test_grids_are_decoded_row_major(server: FakePerception) -> None:
    server.dark_threshold = 0.0  # never dark
    batch = await make(server).heatmaps(TINY_JPEG, [HeatmapTarget(id="a", target="person")])
    r = batch.results[0]
    assert (r.grid.w, r.grid.h) == (32, 32)
    assert max(r.grid.values) == pytest.approx(r.max, abs=1 / 255)
    assert all(abs(v * 255 - round(v * 255)) < 1e-3 for v in r.grid.values)


async def test_dark_frames_come_back_dark(server: FakePerception) -> None:
    server.dark_threshold = 1.01
    r = (await make(server).heatmaps(TINY_JPEG, [HeatmapTarget(id="a", target="person")])).results[0]
    assert r.dark
    assert not any(r.grid.values)


async def test_errors_are_mapped(server: FakePerception) -> None:
    client = make(server)
    server.fail_with = [(503, "busy"), (503, "busy")]
    with pytest.raises(InferenceUnavailable, match="busy"):
        await client.embed_image(TINY_JPEG)
    server.fail_with = [(503, "model_unavailable")]
    assert await client.embed_image(TINY_JPEG)  # one retry
    server.fail_with = [(400, "invalid_image")]
    with pytest.raises(InferenceProtocolError, match="invalid_image"):
        await client.embed_image(TINY_JPEG)
    bad = PerceptionHttpClient(
        EndpointClient("perception", "http://p.test", key="nope", transport=server.transport())
    )
    with pytest.raises(InferenceUnavailable, match="rejected the key"):
        await bad.embed_text(["x"])


async def test_malformed_answers_are_protocol_errors(server: FakePerception) -> None:
    server.dim = 0
    with pytest.raises(InferenceProtocolError):
        await make(server).embed_image(TINY_JPEG)


@pytest.mark.parametrize("status", ["ready", "loading", "idle-unloaded", "failed"])
async def test_health_states(server: FakePerception, status: str) -> None:
    server.status = status
    health = await make(server).health()
    assert health.status == status
    assert health.model == "google/tipsv2-b14"
    assert health.grid == 32
    assert health.embed_dim == 768
    assert health.dark_threshold == 0.99
    assert (health.last_error is not None) == (status == "failed")


async def test_unknown_health_status_is_a_protocol_error(server: FakePerception) -> None:
    server.status = "dancing"
    with pytest.raises(InferenceProtocolError, match="dancing"):
        await make(server).health()


@pytest.mark.loop_timing
async def test_event_loop_stays_responsive_while_large_frames_are_prepared(server: FakePerception) -> None:
    frames = [make_jpeg(3840, 2160, seed=i) for i in range(4)]
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="test-image") as pool:
        client = make(server, executor=pool)
        gaps: list[float] = []
        stop = asyncio.Event()

        async def ticker() -> None:
            last = time.perf_counter()
            while not stop.is_set():
                await asyncio.sleep(0.005)
                now = time.perf_counter()
                gaps.append(now - last)
                last = now

        tick = asyncio.create_task(ticker())
        started = time.perf_counter()
        await asyncio.gather(*(client.embed_image(f) for f in frames))
        busy = time.perf_counter() - started
        stop.set()
        await tick
    assert len(server.image_sizes) == 4
    assert max(gaps) < 0.1, (max(gaps), busy)


async def test_detect_names_the_detector_and_reads_presence(server: FakePerception) -> None:
    client = make(server)
    batch = await client.detect(TINY_JPEG, [DetectTarget(id="a", target="sheep")], detector="sam3")
    _, body = server.requests[-1]
    assert body["detector"] == "sam3"
    assert batch.detector == "sam3"
    assert batch.results[0].presence is not None
    await client.detect(TINY_JPEG, [DetectTarget(id="a", target="sheep")])
    _, body = server.requests[-1]
    assert "detector" not in body  # the default detector: the old wire format


async def test_health_lists_the_detectors_with_thresholds(server: FakePerception) -> None:
    health = await make(server).health()
    assert [d.id for d in health.detectors] == ["owlv2", "sam3"]
    sam = health.summary("sam3")
    assert sam is not None
    assert (sam.model, sam.box_threshold, sam.count_threshold) == ("facebook/sam3", 0.5, 0.6)
    server.sam3 = False
    health = await make(server).health()
    assert not health.offers("sam3")
    assert health.offers("owlv2")


async def test_sam3_requests_get_a_longer_timeout() -> None:
    seen: list[float | None] = []

    class Endpoint:
        async def post_json(
            self, path: str, body: object, *, timeout_s: float | None = None
        ) -> dict[str, object]:
            seen.append(timeout_s)
            raise InferenceUnavailable("stop here")

    client = PerceptionHttpClient(Endpoint())  # type: ignore[arg-type]
    for name in ("sam3", None):
        with pytest.raises(InferenceUnavailable):
            await client.detect(TINY_JPEG, [DetectTarget(id="a", target="x")], detector=name)
    assert seen == [DETECT_TIMEOUTS_S["sam3"], None]
    assert DETECT_TIMEOUTS_S["sam3"] > 5.0
