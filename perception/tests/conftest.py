from __future__ import annotations

import base64
import io
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
from aiohttp.test_utils import TestClient
from PIL import Image

from openspan03_perception import encoder
from openspan03_perception.app import Limits, build_app
from openspan03_perception.service import ModelInfo, PerceptionService
from tests.tiny_tips import CountingEncoder


@pytest.fixture(autouse=True)
def _own_pins(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test gets its own copy of the pin table: fake snapshots are pinned into the copy."""
    monkeypatch.setattr(encoder, "PINS", list(encoder.PINS))


KEY = "test-key-123"
AUTH = {"Authorization": f"Bearer {KEY}"}

INFO = ModelInfo(
    model_id="test/tiny-tips",
    revision="0" * 40,
    device="cpu",
    dtype="float32",
    embed_dim=16,
    image_size=448,
    grid=32,
)


def make_jpeg(seed: int = 0, size: tuple[int, int] = (96, 64)) -> bytes:
    img = Image.new("RGB", size, ((seed * 37) % 256, (seed * 91) % 256, (seed * 53) % 256))
    for x in range(0, size[0], 8):
        for y in range(size[1] // 2):
            img.putpixel((x, y), (255 - seed % 256, 10, 200))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return buf.getvalue()


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


class Factory:
    """Encoder factory that records every encoder it built."""

    def __init__(self, fail: bool = False) -> None:
        self.built: list[CountingEncoder] = []
        self.fail = fail

    def __call__(self) -> CountingEncoder:
        if self.fail:
            raise RuntimeError("weights missing")
        enc = CountingEncoder()
        self.built.append(enc)
        return enc

    @property
    def last(self) -> CountingEncoder:
        return self.built[-1]


@pytest.fixture
def factory() -> Factory:
    return Factory()


ServiceMaker = Callable[..., PerceptionService]


@pytest.fixture
def make_service(factory: Factory) -> ServiceMaker:
    def make(**kwargs: Any) -> PerceptionService:
        kwargs.setdefault("dark_threshold", 0.0)
        kwargs.setdefault("idle_unload_seconds", 0)
        fac = kwargs.pop("encoder_factory", factory)
        return PerceptionService(fac, info=INFO, **kwargs)

    return make


ClientMaker = Callable[..., Any]


@pytest.fixture
async def make_client(
    aiohttp_client: Callable[..., Any], make_service: ServiceMaker
) -> AsyncIterator[ClientMaker]:
    services: list[PerceptionService] = []

    async def make(
        limits: Limits | None = None, load_now: bool = True, **kwargs: Any
    ) -> TestClient[Any, Any]:
        service = make_service(**kwargs)
        await service.start(load_now=load_now)
        services.append(service)
        client: TestClient[Any, Any] = await aiohttp_client(build_app(service, KEY, limits))
        return client

    yield make
    for s in services:
        await s.close()
