"""The size of the frames the sources hand to the models: `OPENSPAN03_FRAME_MAX_SIDE`.

The sources scale every frame to at most 448 px on the long side (the default). A small
target (an animal at the edge of a camera-trap frame) is a few pixels at that size, and the
benchmark (docs/benchmarks/wildlife-loop.md) found the size, not the image-token count, to be
the larger lever: one setting for the file, camera and push sources. Exact logic: settings,
wiring and the option each source is built with; no model.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.sources.ffmpeg import FfmpegFileSource, FfmpegOptions
from openspan03.api.app import EngineOverrides, create_app
from openspan03.config import Settings, load_settings
from openspan03.domain.models import RunMode, Stream, StreamKind
from openspan03.errors import ConfigError
from openspan03.services import source_factory as sf
from openspan03.services.stream_manager import default_source_factory
from tests.runtime_support import FAST_CONFIG, T0, TruthBackend

FAST = "http://inference-host:8101"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("OPENSPAN03_"):
            monkeypatch.delenv(key)


def test_the_default_stays_448() -> None:
    assert Settings(fast_url=FAST).frame_max_side == 448


def test_the_setting_is_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENSPAN03_FAST_URL", FAST)
    monkeypatch.setenv("OPENSPAN03_FRAME_MAX_SIDE", "896")
    assert load_settings().frame_max_side == 896


@pytest.mark.parametrize("value", ["100", "223", "1921", "0", "-448", "big"])
def test_a_size_outside_224_to_1920_is_refused_with_the_setting_named(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("OPENSPAN03_FAST_URL", FAST)
    monkeypatch.setenv("OPENSPAN03_FRAME_MAX_SIDE", value)
    with pytest.raises(ConfigError) as info:
        load_settings()
    assert info.value.setting == "OPENSPAN03_FRAME_MAX_SIDE"


@pytest.mark.parametrize("value", [224, 448, 896, 1920])
def test_the_limits_are_accepted(value: int) -> None:
    assert Settings(fast_url=FAST, frame_max_side=value).frame_max_side == value


async def test_the_lifespan_gives_every_source_kind_the_size(tmp_path: Path) -> None:
    previous = sf.default_source_factories()
    app = create_app(
        Settings(fast_url="http://127.0.0.1:9", data_dir=tmp_path, frame_max_side=896),
        store=InMemoryStore(),
        engine=EngineOverrides(decision_backend=TruthBackend(), runtime_config=FAST_CONFIG),
    )
    async with app.router.lifespan_context(app):
        factories = sf.default_source_factories()
        assert factories.file.max_side == 896
        assert factories.network.max_side == 896
        assert app.state.push_hub.limits.max_side == 896
    assert sf.default_source_factories() is previous


async def test_the_lifespan_default_is_unchanged(tmp_path: Path) -> None:
    app = create_app(
        Settings(fast_url="http://127.0.0.1:9", data_dir=tmp_path),
        store=InMemoryStore(),
        engine=EngineOverrides(decision_backend=TruthBackend(), runtime_config=FAST_CONFIG),
    )
    async with app.router.lifespan_context(app):
        factories = sf.default_source_factories()
        assert (factories.file.max_side, factories.network.max_side) == (448, 448)
        assert app.state.push_hub.limits.max_side == 448


def file_stream() -> Stream:
    return Stream(id="s1", name="clip", kind=StreamKind.FILE, uri="/data/clip.mp4", created_at=T0)


def test_a_file_stream_uses_the_factories_size_and_keeps_its_own_timing() -> None:
    previous = sf.default_source_factories()
    sf.set_default_source_factories(sf.SourceFactories(file=FfmpegOptions(max_side=896, fps=5, quality=3)))
    try:
        live = default_source_factory(file_stream(), RunMode.LIVE)(1500)
        batch = default_source_factory(file_stream(), RunMode.BATCH)(0)
    finally:
        sf.set_default_source_factories(previous)
    assert isinstance(live, FfmpegFileSource)
    assert isinstance(batch, FfmpegFileSource)
    assert (live.options.max_side, live.options.quality) == (896, 3)
    assert live.options.realtime
    assert live.options.start_ms == 1500
    assert not batch.options.realtime
    assert batch.options.start_ms == 0


def test_a_file_stream_without_a_configured_factory_is_448() -> None:
    source = default_source_factory(file_stream(), RunMode.BATCH)(0)
    assert isinstance(source, FfmpegFileSource)
    assert source.options.max_side == 448


# --- the operator's cap on what a stream may ask for (OPENSPAN03_FRAME_MAX_SIDE_LIMIT) -----------------


def test_the_cap_defaults_to_the_largest_size() -> None:
    assert Settings(fast_url=FAST).frame_max_side_limit == 1920


def test_the_cap_is_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENSPAN03_FAST_URL", FAST)
    monkeypatch.setenv("OPENSPAN03_FRAME_MAX_SIDE_LIMIT", "896")
    assert load_settings().frame_max_side_limit == 896


@pytest.mark.parametrize("value", ["100", "223", "1921", "0", "big"])
def test_a_cap_outside_224_to_1920_is_refused_with_the_setting_named(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("OPENSPAN03_FAST_URL", FAST)
    monkeypatch.setenv("OPENSPAN03_FRAME_MAX_SIDE_LIMIT", value)
    with pytest.raises(ConfigError) as info:
        load_settings()
    assert info.value.setting == "OPENSPAN03_FRAME_MAX_SIDE_LIMIT"


async def test_the_lifespan_gives_the_factories_the_cap(tmp_path: Path) -> None:
    previous = sf.default_source_factories()
    app = create_app(
        Settings(fast_url="http://127.0.0.1:9", data_dir=tmp_path, frame_max_side_limit=1280),
        store=InMemoryStore(),
        engine=EngineOverrides(decision_backend=TruthBackend(), runtime_config=FAST_CONFIG),
    )
    async with app.router.lifespan_context(app):
        assert sf.default_source_factories().frame_side_limit == 1280
    assert sf.default_source_factories() is previous
