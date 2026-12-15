"""Requests the app has given up on must not keep the model busy (review 2, finding 10).

aiohttp does not cancel a handler when the client disconnects (since 3.9: `web.run_app`
defaults to `handler_cancellation=False`), so a job the client timed out on stayed queued and
was computed later. aiohttp's own test server turns cancellation ON by default, which hid
this: the tests pass the server options the service starts with.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator
from typing import Any

import aiohttp
from aiohttp import web

from openspan03_perception.app import SERVER_OPTIONS, build_app
from tests.conftest import AUTH, KEY, b64, make_jpeg
from tests.tiny_tips import CountingEncoder

BUILT: list[SlowEncoder] = []


class SlowEncoder(CountingEncoder):
    """The stand-in model made slow (blocks the model thread, like a GPU call)."""

    delay = 0.5

    def __init__(self) -> None:
        super().__init__()
        BUILT.append(self)

    def encode_images(self, pixels: Any) -> Any:
        time.sleep(self.delay)
        return super().encode_images(pixels)


def server_options() -> dict[str, Any]:
    """What the service passes to its server: the same in tests as in `__main__`."""
    return dict(SERVER_OPTIONS)


@contextlib.asynccontextmanager
async def serve(app: web.Application) -> AsyncIterator[aiohttp.ClientSession]:
    """The app on a real port with the server options the service starts with (aiohttp's test
    server forces handler cancellation on, so it cannot show this)."""
    runner = web.AppRunner(app, **server_options())
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    assert site._server is not None
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[attr-defined]
    async with aiohttp.ClientSession(f"http://127.0.0.1:{port}") as session:
        try:
            yield session
        finally:
            await runner.cleanup()


async def test_a_request_the_client_gave_up_on_is_not_sent_to_the_model(make_service):
    BUILT.clear()
    service = make_service(encoder_factory=SlowEncoder)
    await service.start(load_now=True)
    short = aiohttp.ClientTimeout(total=0.1)
    try:
        async with serve(build_app(service, KEY)) as client:

            async def abandoned(seed: int) -> None:
                with contextlib.suppress(TimeoutError, aiohttp.ServerTimeoutError):
                    await client.post(
                        "/v1/embed/image", json={"image": b64(make_jpeg(seed))}, headers=AUTH, timeout=short
                    )

            # one request occupies the model thread for half a second ...
            busy = asyncio.ensure_future(
                client.post("/v1/embed/image", json={"image": b64(make_jpeg(100))}, headers=AUTH)
            )
            await asyncio.sleep(0.15)
            # ... five more queue behind it, and their clients give up after 0.1 s
            await asyncio.gather(*(abandoned(seed) for seed in range(1, 6)))
            assert (await busy).status == 200
            await asyncio.sleep(1.0)  # time enough for the model to get to anything that stayed queued
            encoded = BUILT[-1].image_frames
            assert encoded == 1, f"{encoded} frames reached the model; the five abandoned ones should not"
            health = await (await client.get("/health", headers=AUTH)).json()
            assert health["queue"] == 0
            assert health["abandoned"] == 5  # jobs dropped because their client had gone
    finally:
        await service.close()


async def test_detect_requests_the_client_gave_up_on_are_dropped_too(make_service):
    """The detector's queue has the same rule; its keyed /health reports the drops."""
    from openspan03_perception.detector import DetectorService
    from tests.test_detect_api import payload
    from tests.tiny_owl import INFO, CountingDetector, tiny_preparer

    built: list[CountingDetector] = []

    def factory() -> CountingDetector:
        built.append(CountingDetector(delay=0.5))
        return built[-1]

    service = make_service()
    await service.start()
    det = DetectorService(
        factory=factory,
        info=INFO,
        prepare=tiny_preparer(),
        executor=service.model_executor,
        idle_unload_seconds=0,
    )
    await det.start(load_now=True)
    short = aiohttp.ClientTimeout(total=0.1)
    try:
        async with serve(build_app(service, KEY, detector=det)) as client:

            async def abandoned(seed: int) -> None:
                body = payload(image=b64(make_jpeg(seed, size=(160, 96))))
                with contextlib.suppress(TimeoutError, aiohttp.ServerTimeoutError):
                    await client.post("/v1/detect", json=body, headers=AUTH, timeout=short)

            first = payload(image=b64(make_jpeg(100, size=(160, 96))))
            busy = asyncio.ensure_future(client.post("/v1/detect", json=first, headers=AUTH))
            await asyncio.sleep(0.15)
            await asyncio.gather(*(abandoned(seed) for seed in range(1, 6)))
            assert (await busy).status == 200
            await asyncio.sleep(1.0)
            frames = sum(n for n, _ in built[-1].calls)
            assert frames == 1, f"{frames} frames reached the detector; the five abandoned ones should not"
            health = await (await client.get("/health", headers=AUTH)).json()
            assert health["detector"]["queue"] == 0
            assert health["detector"]["abandoned"] == 5
            assert health["abandoned"] == 0  # the heatmap service had none
    finally:
        await det.close()
        await service.close()
