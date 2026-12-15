"""AskCompiler: deep refinement with fallback, cache and concurrency (task 2.11)."""

import asyncio
import json
import time
from collections.abc import Mapping
from typing import Any

import pytest

from openspan03.clock import FakeClock
from openspan03.domain.ask_rules import heuristic_spec
from openspan03.domain.asks import LatchRule
from openspan03.errors import InferenceProtocolError, InferenceTimeout, InferenceUnavailable
from openspan03.services.ask_compiler import (
    COMPILE_SYSTEM_PROMPT,
    AskCompiler,
    CompileResult,
    JsonChat,
    compile_schema,
    preview_line,
)


class FakeChat:
    """In-memory JsonChat: answers from a script, records every call."""

    def __init__(
        self,
        answer: Mapping[str, Any] | BaseException | None = None,
        *,
        model_id: str = "deep-test",
        delay_s: float = 0.0,
    ) -> None:
        self.answer = answer if answer is not None else {}
        self._model_id = model_id
        self.delay_s = delay_s
        self.calls: list[dict[str, Any]] = []

    @property
    def model_id(self) -> str:
        return self._model_id

    async def complete_json(
        self,
        system: str,
        user_text: str,
        schema: Mapping[str, Any],
        *,
        image_jpeg: bytes | None = None,
        timeout_s: float = 20.0,
    ) -> dict[str, Any]:
        self.calls.append(
            {
                "system": system,
                "user_text": user_text,
                "schema": schema,
                "image": image_jpeg,
                "timeout_s": timeout_s,
            }
        )
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        if isinstance(self.answer, BaseException):
            raise self.answer
        return dict(self.answer)


def compiler(chat: JsonChat | None, clock: FakeClock | None = None, **kwargs: Any) -> AskCompiler:
    return AskCompiler(chat, clock=clock or FakeClock(), **kwargs)


def test_fake_chat_satisfies_the_protocol() -> None:
    assert isinstance(FakeChat(), JsonChat)


async def test_deep_result_is_refined_and_marked_deep() -> None:
    chat = FakeChat({"probe": "Is a bus stopped at the bus stop?", "target": "bus", "cadence_hz": 1.0})
    result = await compiler(chat).compile("Is the bus at the stop?")
    assert result == CompileResult(spec=result.spec, source="deep", warnings=result.warnings)
    assert result.spec.probe == "Is a bus stopped at the bus stop?"
    call = chat.calls[0]
    assert call["system"] == COMPILE_SYSTEM_PROMPT
    assert "Is the bus at the stop?" in call["user_text"]
    assert "bool" in call["user_text"]
    assert call["image"] is None


async def test_rules_override_the_model_on_latch_polarity() -> None:
    chat = FakeChat({"probe": "Is the motorcycle still present?", "target": "motorcycle"})
    result = await compiler(chat).compile("Has the motorcycle left?")
    assert result.source == "deep"
    assert result.spec.latch == LatchRule(on="no", after="yes")
    assert result.spec.probe == "Is the motorcycle in view?"


@pytest.mark.parametrize(
    "failure",
    [
        InferenceUnavailable("down"),
        InferenceTimeout("slow"),
        InferenceProtocolError("not json"),
        json.JSONDecodeError("bad", "{", 0),
        ValueError("schema"),
        RuntimeError("anything else"),
    ],
)
async def test_falls_back_to_the_heuristic_spec_on_any_failure(failure: BaseException) -> None:
    result = await compiler(FakeChat(failure)).compile("Is the bus at the stop?")
    assert result.source == "heuristic"
    assert result.spec == heuristic_spec("Is the bus at the stop?")
    assert any("deep model" in w for w in result.warnings)


@pytest.mark.parametrize("answer", [{"options": "nope"}, {"kind": "choice", "options": [{"key": "x"}]}])
async def test_unusable_proposals_still_give_a_valid_spec(answer: dict[str, Any]) -> None:
    result = await compiler(FakeChat(answer)).compile("What colour is the bus?")
    assert result.spec.kind == "choice"
    assert len(result.spec.options) >= 3


async def test_proposal_that_is_not_an_object_falls_back() -> None:
    class ListChat(FakeChat):
        async def complete_json(self, *args: Any, **kwargs: Any) -> Any:
            await super().complete_json(*args, **kwargs)
            return ["not", "an", "object"]

    result = await compiler(ListChat()).compile("Is the bus at the stop?")
    assert result.source == "heuristic"


async def test_timeout_is_enforced_even_if_the_client_ignores_it() -> None:
    chat = FakeChat({"probe": "late"}, delay_s=5.0)
    started = time.monotonic()
    result = await compiler(chat, timeout_s=0.05).compile("Is the bus at the stop?")
    assert time.monotonic() - started < 2.0
    assert result.source == "heuristic"
    assert chat.calls[0]["timeout_s"] == 0.05


async def test_without_a_deep_model_the_heuristic_is_used() -> None:
    result = await compiler(None).compile("How many dogs are there?")
    assert result.source == "heuristic"
    assert result.spec.kind == "count"
    assert any("no deep model" in w for w in result.warnings)


async def test_frame_is_sent_only_for_choice_asks() -> None:
    chat = FakeChat({})
    await compiler(chat).compile("What is the woman holding?", sample_frame=b"\xff\xd8jpeg")
    await compiler(chat).compile("Is the bus at the stop?", sample_frame=b"\xff\xd8jpeg")
    assert chat.calls[0]["image"] == b"\xff\xd8jpeg"
    assert "options" in chat.calls[0]["user_text"]
    assert chat.calls[1]["image"] is None


def test_compile_schema_asks_options_only_for_choice() -> None:
    assert "options" in compile_schema("choice")["properties"]
    assert "options" in compile_schema("choice")["required"]
    for kind in ("bool", "count", "window"):
        schema = compile_schema(kind)
        assert "options" not in schema["properties"]
        assert schema["additionalProperties"] is False
        assert "label" not in json.dumps(schema)  # letters are the system's job


# --- Cache ---------------------------------------------------------------------------------


async def test_cache_hits_on_the_normalised_question() -> None:
    chat = FakeChat({"target": "bus"})
    c = compiler(chat)
    first = await c.compile("Is the bus at the stop?")
    second = await c.compile("  is the BUS at the stop? ")
    assert len(chat.calls) == 1
    assert second.spec == first.spec
    assert second.source == "deep"


async def test_cache_key_includes_model_and_frame() -> None:
    chat = FakeChat({"options": [{"key": "cup", "description": "A cup."}]})
    c = compiler(chat)
    await c.compile("What is the woman holding?")
    await c.compile("What is the woman holding?", sample_frame=b"frame-1")
    await c.compile("What is the woman holding?", sample_frame=b"frame-1")
    await c.compile("What is the woman holding?", sample_frame=b"frame-2")
    assert len(chat.calls) == 3
    chat._model_id = "deep-other"
    await c.compile("What is the woman holding?")
    assert len(chat.calls) == 4


async def test_cache_entries_expire_after_the_ttl() -> None:
    clock = FakeClock()
    chat = FakeChat({})
    c = compiler(chat, clock, cache_ttl_s=60.0)
    await c.compile("Is the bus at the stop?")
    clock.advance(59.0)
    await c.compile("Is the bus at the stop?")
    assert len(chat.calls) == 1
    clock.advance(2.0)
    await c.compile("Is the bus at the stop?")
    assert len(chat.calls) == 2


async def test_cache_is_lru_bounded() -> None:
    chat = FakeChat({})
    c = compiler(chat, cache_size=2)
    for q in ("Is a cat here?", "Is a dog here?", "Is a cat here?", "Is a cow here?", "Is a dog here?"):
        await c.compile(q)
    # cat, dog miss; cat hit (now most recent); cow evicts dog; dog misses again
    assert [call["user_text"].count("dog") > 0 for call in chat.calls] == [False, True, False, True]


async def test_fallbacks_are_not_cached() -> None:
    chat = FakeChat(InferenceUnavailable("down"))
    c = compiler(chat)
    await c.compile("Is the bus at the stop?")
    chat.answer = {"target": "bus"}
    result = await c.compile("Is the bus at the stop?")
    assert result.source == "deep"
    assert len(chat.calls) == 2


async def test_concurrent_compiles_of_one_question_share_one_model_call() -> None:
    chat = FakeChat({"target": "bus"}, delay_s=0.05)
    c = compiler(chat)
    results = await asyncio.gather(*(c.compile("Is the bus at the stop?") for _ in range(10)))
    assert len(chat.calls) == 1
    assert {r.source for r in results} == {"deep"}


async def test_concurrent_compiles_of_different_questions_run_in_parallel() -> None:
    chat = FakeChat({}, delay_s=0.2)
    c = compiler(chat, max_concurrent=5)  # the default cap is 2 (review M3)
    started = time.monotonic()
    await asyncio.gather(*(c.compile(f"Is a cat number {i} here?") for i in range(5)))
    assert time.monotonic() - started < 0.8
    assert len(chat.calls) == 5


async def test_a_failing_shared_call_falls_back_for_every_waiter() -> None:
    chat = FakeChat(InferenceTimeout("slow"), delay_s=0.02)
    c = compiler(chat)
    results = await asyncio.gather(*(c.compile("Is the bus at the stop?") for _ in range(3)))
    assert {r.source for r in results} == {"heuristic"}


async def test_cancelled_caller_does_not_poison_the_cache() -> None:
    chat = FakeChat({"target": "bus"}, delay_s=0.1)
    c = compiler(chat)
    task = asyncio.create_task(c.compile("Is the bus at the stop?"))
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    result = await c.compile("Is the bus at the stop?")
    assert result.source == "deep"


async def test_event_loop_stays_responsive_while_hashing_a_big_frame() -> None:
    chat = FakeChat({})
    c = compiler(chat)
    frame = b"\xff" * 20_000_000
    ticks = 0

    async def ticker() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.005)
            ticks += 1

    t = asyncio.create_task(ticker())
    await c.compile("What is the woman holding?", sample_frame=frame)
    t.cancel()
    assert ticks >= 1


def test_preview_line_is_exported_for_the_ui() -> None:
    assert preview_line(heuristic_spec("How many people?")) == "Count 0-10 · checks 1x/s · locates 'people'"


# --- the kind when the rules are unsure (Phase 2 review H4) ----------------------------------


def test_compile_schema_lets_the_model_pick_the_kind_only_when_asked() -> None:
    assert "kind" not in compile_schema("choice")["properties"]
    schema = compile_schema("choice", kind_open=True)
    assert schema["properties"]["kind"]["enum"] == ["bool", "choice", "count"]
    assert "kind" in schema["required"]
    assert schema["properties"]["options"]["minItems"] == 0
    assert "options" not in schema["required"]


async def test_unsure_rules_send_the_open_schema_and_the_model_kind_is_used() -> None:
    chat = FakeChat({"kind": "bool", "probe": "Is there smoke or fire in view?", "target": "smoke"})
    result = await compiler(chat).compile("Is there smoke or fire?")
    assert result.source == "deep"
    assert result.spec.kind == "bool"
    call = chat.calls[0]
    assert "kind" in call["schema"]["properties"]
    assert "you may change it" in call["user_text"]


async def test_sure_rules_keep_the_closed_schema() -> None:
    chat = FakeChat({"kind": "count"})
    result = await compiler(chat).compile("Is there a car or other vehicle in the frame?")
    assert result.spec.kind == "bool"
    assert "kind" not in chat.calls[0]["schema"]["properties"]
    assert "Kind (fixed)" in chat.calls[0]["user_text"]
