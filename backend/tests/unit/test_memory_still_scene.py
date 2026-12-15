"""Notes on a camera that does not move (seen on a real install: 'Calgary Skyline', a still night
skyline). The real sequence of a fresh run, read from the stored rows of run 01a263d9...:

  4.3 s   the 'snow' ask goes unknown -> on: an event, and the event note is written;
  10 s    the second ask ('daytime') settles from unknown to off: its first real answer;
  65.7 s  a 'periodic' note: 'remains largely unchanged'.

The note trigger counted the second ask's first answer as 'something changed since the last
note', so the periodic rule fired 60 s after the event note on a scene that never moved.
"""

from __future__ import annotations

import asyncio
import math

from openspan03.domain.memory import NoteLevel, TriggerConfig
from openspan03.domain.models import AskBeat, Beat, Event, EventKind, new_id
from openspan03.services.memory import MemoryConfig
from openspan03.services.stream_runtime import RunEvent, beat_topic, events_topic
from tests.unit.test_memory_service import Env, settle
from tests.unit.test_memory_writer_start import first_beat_event


def beat(t_ms: int, **states: str) -> Beat:
    return Beat(
        t_ms=t_ms,
        effective_hz=1.0,
        asks=[AskBeat(ask_id=k, answer=None, confidence=0.9, state=v) for k, v in states.items()],
    )


async def run_still_scene(env: Env, writer_args: dict[str, str]) -> list[str]:
    writer, stream_id, run_id = await env.writer(writer_args)
    await first_beat_event(env, stream_id, run_id)  # the event note at the start of the run
    env.bus.publish(beat_topic(run_id), beat(0, a1="on", a2="unknown"))
    await env.sample(run_id, 200, math.inf, changed=True)  # the first frame of the run
    await settle(writer)
    for t in range(1000, 130_000, 1000):
        if t == 10_000:  # the second ask's first real answer
            env.bus.publish(beat_topic(run_id), beat(t, a1="on", a2="off"))
        await env.sample(run_id, t, 0.2, changed=False)  # a still scene
        await settle(writer)
    notes = await env.repo.recent(stream_id, level=NoteLevel.SCENE, limit=10)
    await writer.stop()
    return sorted(n.trigger or "" for n in notes)


async def test_a_still_scene_gets_one_note_when_an_ask_gives_its_first_answer() -> None:
    env = Env(config=MemoryConfig(trigger=TriggerConfig(min_gap_s=0, periodic_s=60, heartbeat_s=900)))
    assert await run_still_scene(env, {"a1": "Is there snow?", "a2": "Is it daytime?"}) == ["event"]


async def test_an_ask_that_really_flips_still_counts_as_a_change() -> None:
    env = Env(config=MemoryConfig(trigger=TriggerConfig(min_gap_s=0, periodic_s=60, heartbeat_s=900)))
    texts = iter(["The skyline at night.", "The skyline at dawn."])
    env.chat.answer = lambda m: {"text": next(texts), "entities": []}
    writer, stream_id, run_id = await env.writer({"a1": "Is there snow?", "a2": "Is it daytime?"})
    await first_beat_event(env, stream_id, run_id)
    env.bus.publish(beat_topic(run_id), beat(0, a1="on", a2="off"))
    await asyncio.sleep(0)
    await settle(writer)
    env.bus.publish(beat_topic(run_id), beat(5000, a1="on", a2="on"))  # off -> on: a real change
    for t in range(1000, 70_000, 1000):
        await env.sample(run_id, t, 0.2, changed=False)
        await settle(writer)
    notes = await env.repo.recent(stream_id, level=NoteLevel.SCENE, limit=10)
    assert sorted(n.trigger or "" for n in notes) == ["event", "periodic"]
    await writer.stop()


# --- the same text twice in a run ----------------------------------------------------------------


async def test_a_note_with_the_text_of_the_previous_one_extends_it_instead_of_adding_a_row() -> None:
    """Seen on a real install ('Shibuya Crossing'): notes 1 to 27 s apart on event triggers, many with
    the same text. One row for what was seen, its span extended."""
    env = Env(config=MemoryConfig(trigger=TriggerConfig(min_gap_s=0, periodic_s=1000, heartbeat_s=0)))
    writer, stream_id, run_id = await env.writer({"a1": "Is there a bus?"})
    for t_ms in (1000, 9000, 30_000):
        await env.frame(run_id, t_ms)
        ev = Event(
            id=new_id(), run_id=run_id, ask_id="a1", kind=EventKind.STATE_CHANGE,
            from_state="off", to_state="on", start_ms=t_ms,
        )  # fmt: skip
        env.bus.publish(events_topic(run_id), RunEvent(stream_id=stream_id, event=ev))
        await env.sample(run_id, t_ms, 0.1, changed=False)
        await settle(writer)
    notes = await env.repo.recent(stream_id, level=NoteLevel.SCENE, limit=10)
    assert len(notes) == 1  # ScriptedChat answers the same text every time
    assert (notes[0].start_ms, notes[0].end_ms) == (1000, 30_000)
    assert writer.stats.merged == 2
    await writer.stop()


async def test_a_different_text_is_a_new_note() -> None:
    env = Env(config=MemoryConfig(trigger=TriggerConfig(min_gap_s=0, periodic_s=1000, heartbeat_s=0)))
    texts = iter(
        [
            "A white bus is in the junction.",
            "A white bus is in the junction.",
            "A purple truck is in the junction.",
        ]
    )
    env.chat.answer = lambda m: {"text": next(texts), "entities": ["bus"]}
    writer, stream_id, run_id = await env.writer({"a1": "Is there a bus?"})
    for t_ms in (1000, 9000, 30_000):
        await env.frame(run_id, t_ms)
        ev = Event(
            id=new_id(), run_id=run_id, ask_id="a1", kind=EventKind.STATE_CHANGE,
            from_state="off", to_state="on", start_ms=t_ms,
        )  # fmt: skip
        env.bus.publish(events_topic(run_id), RunEvent(stream_id=stream_id, event=ev))
        await env.sample(run_id, t_ms, 0.1, changed=False)
        await settle(writer)
    notes = await env.repo.recent(stream_id, level=NoteLevel.SCENE, limit=10)
    assert sorted((n.start_ms, n.end_ms) for n in notes) == [(1000, 9000), (30_000, 30_000)]
    await writer.stop()
