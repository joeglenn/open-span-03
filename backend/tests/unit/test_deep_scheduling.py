"""Every deep-model call goes through the InferenceScheduler (Phase 2 review M3): answers
from memory and ask compiles queue behind live escalations, and each route has a cap."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Any

import pytest

from openspan03.clock import FakeClock, SystemClock
from openspan03.errors import InferenceTimeout
from openspan03.ports.inference import ChatMessage
from openspan03.ports.memory import MemoryFilters
from openspan03.services.ask_compiler import AskCompiler
from openspan03.services.inference_scheduler import InferenceScheduler
from openspan03.services.memory import MemoryBusy, MemoryConfig
from tests.unit.test_memory_service import Env, _memory


class OneSlotDeep:
    """A deep server with one slot: requests are served one at a time, in arrival order."""

    def __init__(self, answer_s: float) -> None:
        self.answer_s = answer_s
        self.slot = asyncio.Lock()
        self.served: list[tuple[str, float]] = []

    async def stream(self, messages: Sequence[ChatMessage], *, max_tokens: int = 512) -> AsyncIterator[str]:
        async with self.slot:
            for word in ("A", "red", "van", "[1]."):
                await asyncio.sleep(self.answer_s / 4)
                yield word + " "
            self.served.append(("answer", time.monotonic()))

    async def complete(self, messages: Sequence[ChatMessage], **kw: Any) -> str:
        async with self.slot:
            await asyncio.sleep(0.05)
            self.served.append(("confirm", time.monotonic()))
            return "A"


async def consume(chunks: AsyncIterator[str]) -> str:
    return "".join([c async for c in chunks])


async def test_an_escalation_is_served_before_queued_memory_answers() -> None:
    env = Env(config=MemoryConfig(max_concurrent_answers=2))
    deep = OneSlotDeep(answer_s=0.6)
    env.chat = deep  # type: ignore[assignment]
    scheduler = InferenceScheduler(SystemClock(), concurrency={"deep": 1})
    env.deps.scheduler = scheduler
    service, stream_id, _ = await _memory(env)
    filters = MemoryFilters(stream_ids=(stream_id,))
    answers = []
    refused: list[MemoryBusy] = []
    for _ in range(4):  # four people ask at once
        try:
            answers.append(await service.answer_from_memory("red van loading dock", filters))
        except MemoryBusy as exc:
            refused.append(exc)
    assert (len(answers), len(refused)) == (2, 2)  # the route's cap
    assert {(e.status, e.code) for e in refused} == {(429, "memory.busy")}
    readers = [asyncio.create_task(consume(a.chunks)) for a in answers]
    await asyncio.sleep(0.05)  # the first answer holds the deep slot
    started = time.monotonic()
    verdict = await scheduler.submit(
        lambda: deep.complete([]), stream="cam", endpoint="deep", live=True, deadline_s=1.0
    )  # a live stream's escalation, with its deadline
    waited = time.monotonic() - started
    texts = await asyncio.gather(*readers)
    assert verdict == "A"
    assert waited < 1.0
    assert [kind for kind, _ in deep.served] == ["answer", "confirm", "answer"]  # ahead of the 2nd answer
    assert all("van" in t for t in texts)
    again = await service.answer_from_memory("red van loading dock", filters)  # the cap is free again
    assert "van" in await consume(again.chunks)


class Chat:
    model_id = "deep-test"

    def __init__(self) -> None:
        self.calls = 0

    async def complete_json(
        self, system: str, user_text: str, schema: Mapping[str, Any], **kw: Any
    ) -> dict[str, Any]:
        self.calls += 1
        await asyncio.sleep(0.05)
        return {"probe": "Is a bus stopped at the bus stop?"}


async def test_ask_compiles_queue_in_the_scheduler_and_have_a_cap() -> None:
    scheduler = InferenceScheduler(SystemClock(), concurrency={"deep": 1})
    chat = Chat()
    compiler = AskCompiler(chat, clock=FakeClock(), scheduler=scheduler, timeout_s=0.3, max_concurrent=1)
    gate = asyncio.Event()

    async def busy() -> None:  # a live escalation holds the deep slot
        await gate.wait()

    holder = asyncio.create_task(scheduler.submit(busy, stream="cam", endpoint="deep", live=True))
    await asyncio.sleep(0)
    first = asyncio.create_task(compiler.compile("Is the bus at the stop?"))
    await asyncio.sleep(0.01)
    capped = await compiler.compile("Is the door open?")  # over the cap: no deep call
    assert capped.source == "heuristic"
    assert any("busy" in w for w in capped.warnings)
    result = await first  # waited in the queue past its timeout: the heuristic spec
    assert result.source == "heuristic"
    assert chat.calls == 0
    gate.set()
    await holder
    ok = await compiler.compile("Is the bus at the stop?")
    assert ok.source == "deep"
    assert chat.calls == 1
    with pytest.raises(InferenceTimeout):
        await scheduler.submit(
            lambda: asyncio.sleep(1), stream="x", endpoint="deep", live=False, deadline_s=0.01
        )
