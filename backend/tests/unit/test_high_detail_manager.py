# ruff: noqa: PT018  # one fact per tuple in the asserts
"""High detail through the real clients: a manager built from a registry with a second fast
endpoint sends a high-detail stream's decision requests to it (under its own model name, with
the same model profile), keeps the other streams on the standard one, and falls back to the
standard one when the high-detail server fails."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest

from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.adapters.inference.endpoints import EndpointRegistry
from openspan03.adapters.inference.prompts import DECISION_PROFILE
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.storage.fake import InMemoryFrameStore
from openspan03.clock import FakeClock, SystemClock
from openspan03.config import Settings
from openspan03.domain.models import RunMode
from openspan03.services.executors import Executors
from openspan03.services.inference_scheduler import InferenceScheduler
from openspan03.services.stream_manager import RegistryDecisionBackend, StreamManager
from openspan03.services.stream_runtime import HIGH_DETAIL
from tests.runtime_support import FAST_CONFIG, RED, ListSource, scene_frames, seed, stream_and_asks

PROMPT_N = {"decision-4b": 268, "decision-4b-hd": 540}  # the first ask's evaluated tokens per server


@pytest.fixture
def executors() -> Iterator[Executors]:
    pools = Executors.create(image_threads=2, io_threads=2)
    yield pools
    pools.shutdown()


@dataclass
class FakeLlama:
    """A llama-server answering decisions: yes at 0.9 whatever the frame; records what it was sent."""

    alias: str
    up: bool = True
    chat: list[dict[str, Any]] = field(default_factory=list)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if not self.up:
            raise httpx.ConnectError("refused", request=request)
        path = request.url.path
        if path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if path == "/props":
            return httpx.Response(
                200,
                json={"total_slots": 1, "is_sleeping": False, "default_generation_settings": {"n_ctx": 8192}},
            )
        if path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": self.alias}]})
        if path == "/tokenize":
            return httpx.Response(200, json={"tokens": [ord(json.loads(request.content)["content"])]})
        if path == "/v1/chat/completions":
            body = json.loads(request.content)
            self.chat.append(body)
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "logprobs": {
                                "content": [
                                    {"top_probs": [{"token": "A", "prob": 0.9}, {"token": "B", "prob": 0.1}]}
                                ]
                            }
                        }
                    ],
                    "timings": {"prompt_n": PROMPT_N[self.alias], "prompt_ms": 5.0, "cache_n": 0},
                },
            )
        return httpx.Response(404)


def build(
    executors: Executors, std: FakeLlama, hd: FakeLlama | None
) -> tuple[StreamManager, EndpointRegistry]:
    settings = Settings(
        fast_url="http://fast.test",
        fast_hd_url="http://hd.test" if hd is not None else None,
        data_dir=Path("/tmp"),  # noqa: S108
    )
    transports = {"fast": httpx.MockTransport(std)}
    if hd is not None:
        transports["fast_hd"] = httpx.MockTransport(hd)
    reg = EndpointRegistry.from_settings(settings, clock=FakeClock(), transports=transports)
    manager = StreamManager.from_registry(
        reg,
        scheduler=InferenceScheduler(SystemClock()),
        bus=InMemoryEventBus(),
        frame_store=InMemoryFrameStore(),
        executors=executors,
        clock=SystemClock(),
        store=InMemoryStore(),
        config=FAST_CONFIG,
    )
    return manager, reg


async def run_stream(manager: StreamManager, detail: str) -> Any:
    stream, asks = stream_and_asks((RED,))
    stream = stream.model_copy(update={"detail": detail})
    await seed(manager._store, stream, asks)  # type: ignore[arg-type]
    await manager.start(
        stream,
        asks,
        mode=RunMode.BATCH,
        source_factory=lambda start: ListSource(scene_frames(), start_ms=start),
    )
    return stream, await asyncio.wait_for(manager.runtime(stream.id).wait(), 30)  # type: ignore[union-attr]


async def test_requests_of_each_stream_reach_their_own_server(executors: Executors) -> None:
    std, hd = FakeLlama("decision-4b"), FakeLlama("decision-4b-hd")
    manager, reg = build(executors, std, hd)
    await reg.probe_all()
    assert manager.high_detail_configured()
    _, status_std = await run_stream(manager, "standard")
    assert len(std.chat) > 0 and hd.chat == []
    before = len(std.chat)
    stream_hd, status_hd = await run_stream(manager, "high")
    assert len(hd.chat) > 0
    assert len(std.chat) == before  # nothing of the high stream went to the standard server
    assert {c["model"] for c in std.chat} == {"decision-4b"}
    assert {c["model"] for c in hd.chat} == {"decision-4b-hd"}  # its own name in the requests
    assert (status_hd.detail, status_hd.detail_in_effect) == ("high", "high")
    assert status_std.stats["high_detail_requests"] == 0
    assert status_hd.stats["high_detail_requests"] == len(hd.chat)
    # the second server's prompt tokens are counted from its own answers (about 540 against 268)
    assert status_hd.stats["prompt_tokens_first"] // status_hd.stats["requests"] == PROMPT_N["decision-4b-hd"]
    assert status_std.stats["prompt_tokens_first"] // status_std.stats["requests"] == PROMPT_N["decision-4b"]
    assert manager._models() == {"fast": "decision-4b", "fast_hd": "decision-4b-hd"}  # the run records both
    assert manager.demand_by_server() == {"fast": 0.0, "fast_hd": 0.0}  # nothing running now
    assert stream_hd.id
    await reg.aclose()


async def test_the_high_detail_requests_use_the_decision_profile_of_the_fast_model(
    executors: Executors,
) -> None:
    std, hd = FakeLlama("decision-4b"), FakeLlama("decision-4b-hd")
    manager, reg = build(executors, std, hd)
    await reg.probe_all()
    await run_stream(manager, "high")
    body = hd.chat[0]
    assert body["chat_template_kwargs"] == {"enable_thinking": False}  # the same no-thinking switch
    assert body["max_tokens"] == 1 and body["post_sampling_probs"] is True  # the same logit-bias readout
    assert body["messages"][0]["role"] == "system"
    assert [m["role"] for m in body["messages"]] == ["system", "user", "user"]  # the split layout
    backend = manager._high_detail.backend  # type: ignore[union-attr]
    assert isinstance(backend, RegistryDecisionBackend)
    assert backend._current()._profile is DECISION_PROFILE
    await reg.aclose()


async def test_the_unprobed_high_detail_server_takes_the_standard_servers_profile(
    executors: Executors,
) -> None:
    std, hd = FakeLlama("decision-4b"), FakeLlama("decision-4b-hd")
    manager, reg = build(executors, std, hd)
    await reg.probe("fast")  # only the standard one has answered so far
    backend = manager._high_detail.backend  # type: ignore[union-attr]
    assert isinstance(backend, RegistryDecisionBackend)
    assert backend._current()._profile is DECISION_PROFILE  # not the generic one of the name "fast_hd"
    await reg.aclose()


async def test_the_scheduler_gets_a_limit_for_each_server(executors: Executors) -> None:
    std, hd = FakeLlama("decision-4b"), FakeLlama("decision-4b-hd")
    manager, reg = build(executors, std, hd)
    await reg.probe_all()
    await run_stream(manager, "high")
    limits = manager._scheduler._limits
    assert limits["fast"] == 1 and limits[HIGH_DETAIL] == 1
    await reg.aclose()


async def test_a_down_high_detail_server_falls_back_to_the_standard_one(executors: Executors) -> None:
    std, hd = FakeLlama("decision-4b"), FakeLlama("decision-4b-hd", up=False)
    manager, reg = build(executors, std, hd)
    await reg.probe_all()  # fast ready, fast_hd down: the monitor already knows
    _, status = await run_stream(manager, "high")
    assert hd.chat == []
    assert len(std.chat) > 0  # the standard server answered the stream
    assert status.stats["beats"] == 40 and status.stats["failed_beats"] == 0
    assert status.detail_in_effect == "standard" and status.stats["high_detail_fallbacks"] > 0
    await reg.aclose()


async def test_without_a_server_a_high_stream_uses_the_standard_one(executors: Executors) -> None:
    std = FakeLlama("decision-4b")
    manager, reg = build(executors, std, None)
    await reg.probe_all()
    assert not manager.high_detail_configured()
    assert manager.detail_in_effect("high") == "standard"
    _, status = await run_stream(manager, "high")
    assert len(std.chat) > 0 and (status.detail, status.detail_in_effect) == ("high", "standard")
    await reg.aclose()


async def test_set_detail_reaches_a_running_stream(executors: Executors) -> None:
    std, hd = FakeLlama("decision-4b"), FakeLlama("decision-4b-hd")
    manager, reg = build(executors, std, hd)
    await reg.probe_all()
    stream, asks = stream_and_asks((RED,))
    await seed(manager._store, stream, asks)  # type: ignore[arg-type]
    await manager.start(
        stream,
        asks,
        mode=RunMode.BATCH,
        source_factory=lambda start: ListSource(scene_frames(), interval_s=0.03, start_ms=start),
    )
    await asyncio.sleep(0.2)
    assert hd.chat == [] and manager.demand_by_server()["fast"] > 0
    assert manager.set_detail(stream.id, "high") is True
    assert manager.demand_by_server()["fast_hd"] > 0 and manager.demand_by_server()["fast"] == 0
    await asyncio.sleep(0.3)
    assert len(hd.chat) > 0
    await manager.stop(stream.id)
    assert manager.set_detail(stream.id, "standard") is False  # no longer running
    assert manager.set_detail("nope", "high") is False
    await reg.aclose()
