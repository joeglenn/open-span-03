"""A note that says nothing is not stored (seen on a real install, 'Calgary Skyline': a still skyline with a
clock overlay got 'unchanged, the timestamp advanced' notes). The deep model says so in the note schema
(`nothing_new`); the writer drops such a note and counts it, except for the first note of a run, a note tied
to an event, and a heartbeat that is due."""

from __future__ import annotations

import json

from openspan03.adapters.inference.prompts_memory import NOTE_INSTRUCTION, NOTE_SCHEMA
from openspan03.domain.memory import NoteLevel, TriggerConfig
from openspan03.domain.models import Event, EventKind
from openspan03.services.memory import MemoryConfig
from openspan03.services.stream_runtime import RunEvent, beat_topic, events_topic
from tests.unit.test_memory_service import Env, settle
from tests.unit.test_memory_still_scene import beat
from tests.unit.test_memory_writer_start import first_beat_event


def event(run_id: str, t_ms: int, id_: str, ask: str = "a1") -> Event:
    return Event(
        id=id_, run_id=run_id, ask_id=ask, kind=EventKind.STATE_CHANGE,
        from_state="off", to_state="on", start_ms=t_ms,
    )  # fmt: skip


FIRST = {"text": "A wide shot of a city skyline.", "entities": ["skyline"], "nothing_new": False}
QUIET = {"text": "The skyline is unchanged; the clock advanced.", "entities": [], "nothing_new": True}


def cfg(**kw: float) -> MemoryConfig:
    return MemoryConfig(
        trigger=TriggerConfig(min_gap_s=0, periodic_s=60, heartbeat_s=kw.get("heartbeat_s", 900))
    )


async def run_noisy_still_scene(env: Env, until_ms: int) -> list[tuple[str, str]]:
    """The real sequence: an event note at the start, then a burst of scene noise that makes the periodic
    note due; the model answers nothing_new."""
    writer, stream_id, run_id = await env.writer({"a1": "Is there snow?"})
    await first_beat_event(env, stream_id, run_id)
    env.bus.publish(beat_topic(run_id), beat(0, a1="on"))
    await settle(writer)
    for t in range(1000, until_ms, 1000):
        noisy = 35_000 <= t <= 36_000
        await env.sample(run_id, t, 1.4 if noisy else 0.2, changed=noisy)
        await settle(writer)
    notes = await env.repo.recent(stream_id, level=NoteLevel.SCENE, limit=10)
    env.writer_stats = writer.stats  # type: ignore[attr-defined]
    await writer.stop()
    return sorted((n.trigger or "", n.text) for n in notes)


async def test_a_periodic_note_that_says_nothing_new_is_not_stored_and_is_counted() -> None:
    env = Env(config=cfg())
    answers = iter([FIRST, QUIET, QUIET])
    env.chat.answer = lambda m: next(answers)
    notes = await run_noisy_still_scene(env, 130_000)
    assert notes == [("event", FIRST["text"])]
    assert env.writer_stats.skipped_nothing_new >= 1  # type: ignore[attr-defined]
    assert len(env.chat.calls) >= 2  # the model was asked, and said so


async def test_a_periodic_note_with_something_new_is_stored() -> None:
    env = Env(config=cfg())
    new = {"text": "A truck now crosses the bridge.", "entities": ["truck"], "nothing_new": False}
    answers = iter([FIRST, new])
    env.chat.answer = lambda m: next(answers)
    notes = await run_noisy_still_scene(env, 130_000)
    assert [t for t, _ in notes] == ["event", "periodic"]
    assert env.writer_stats.skipped_nothing_new == 0  # type: ignore[attr-defined]


async def test_the_first_note_of_a_run_is_kept_even_when_the_model_says_nothing_new() -> None:
    env = Env(config=cfg())
    env.chat.answer = lambda m: QUIET
    writer, stream_id, run_id = await env.writer({"a1": "Is there snow?"})
    await first_beat_event(env, stream_id, run_id)
    await settle(writer)
    notes = await env.repo.recent(stream_id, level=NoteLevel.SCENE, limit=10)
    assert [n.trigger for n in notes] == ["event"]
    await writer.stop()


async def test_a_note_tied_to_an_event_is_kept_even_when_the_model_says_nothing_new() -> None:
    env = Env(config=cfg())
    answers = iter([FIRST, QUIET])
    env.chat.answer = lambda m: next(answers)
    writer, stream_id, run_id = await env.writer({"a1": "Is there snow?"})
    await first_beat_event(env, stream_id, run_id)
    await settle(writer)
    await env.frame(run_id, 20_000)
    env.bus.publish(events_topic(run_id), RunEvent(stream_id=stream_id, event=event(run_id, 20_000, "e9")))
    await env.sample(run_id, 20_200, 0.0)
    await settle(writer)
    notes = await env.repo.recent(stream_id, level=NoteLevel.SCENE, limit=10)
    assert sorted(n.trigger or "" for n in notes) == ["event", "event"]
    assert writer.stats.skipped_nothing_new == 0
    await writer.stop()


async def test_a_due_heartbeat_is_kept_even_when_the_model_says_nothing_new() -> None:
    env = Env(config=cfg(heartbeat_s=300))
    answers = iter([FIRST, QUIET])
    env.chat.answer = lambda m: next(answers)
    writer, stream_id, run_id = await env.writer({"a1": "Is there snow?"})
    await first_beat_event(env, stream_id, run_id)
    await settle(writer)
    for t in range(1000, 320_000, 1000):
        await env.sample(run_id, t, 0.1, changed=False)
        await settle(writer)
    notes = await env.repo.recent(stream_id, level=NoteLevel.SCENE, limit=10)
    assert [n.trigger for n in notes] == ["periodic", "event"]  # the sign of life, newest first
    await writer.stop()


async def test_a_dropped_note_leaves_its_frame_unpinned() -> None:
    env = Env(config=cfg())
    answers = iter([FIRST, QUIET, QUIET])
    env.chat.answer = lambda m: next(answers)
    await run_noisy_still_scene(env, 130_000)
    assert len(env.frames.pinned) == 1  # the event note's frame; the two dropped notes pinned nothing


def test_the_note_schema_and_instruction_carry_the_flag() -> None:
    assert NOTE_SCHEMA["properties"]["nothing_new"] == {"type": "boolean"}
    assert "nothing_new" in NOTE_SCHEMA["required"]
    for word in ("nothing_new", "clock", "timestamp", "overlay"):
        assert word in NOTE_INSTRUCTION
    assert json.dumps(NOTE_SCHEMA)  # serialisable


async def test_an_event_of_the_same_beat_confirmed_later_makes_one_note() -> None:
    env = Env(config=cfg())
    writer, stream_id, run_id = await env.writer({"a1": "Is there snow?", "a2": "Is it day?"})
    await env.frame(run_id, 4467)
    env.bus.publish(events_topic(run_id), RunEvent(stream_id=stream_id, event=event(run_id, 4467, "e1")))
    await env.sample(run_id, 4667, 0.0)
    await settle(writer)
    env.bus.publish(
        events_topic(run_id), RunEvent(stream_id=stream_id, event=event(run_id, 4467, "e2", "a2"))
    )
    for t in range(5000, 12_000, 200):
        await env.sample(run_id, t, 0.0)
        await settle(writer)
    notes = await env.repo.recent(stream_id, level=NoteLevel.SCENE, limit=10)
    assert len(env.chat.calls) == 1
    assert len(notes) == 1
    await writer.stop()
