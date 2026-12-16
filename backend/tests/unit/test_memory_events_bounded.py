"""The note writer keeps an event only while a note may still carry it.

A long run (a camera that never stops) sends thousands of events. One whose onset is inside the last
event note's frame never gets a note of its own, so it must not stay in the writer for the rest of
the run (it was kept for the whole run, about 1.5 KB each)."""

from __future__ import annotations

from datetime import timedelta

from openspan03.domain.memory import NoteTrigger, SceneSample, TriggerConfig
from openspan03.domain.models import Event, EventKind
from openspan03.services.memory import MemoryConfig, NoteWriter
from openspan03.services.stream_runtime import RunEvent
from tests.contract.suites.memory import seed_stream
from tests.unit.test_memory_service import T0, Env

PAIRS = 3000  # 6000 events; the soak's load was 830 events an hour


def event(run_id: str, t_ms: int, id_: str, ask: str = "a1") -> Event:
    return Event(
        id=id_, run_id=run_id, ask_id=ask, kind=EventKind.STATE_CHANGE,
        from_state="off", to_state="on", start_ms=t_ms,
    )  # fmt: skip


def sample(t_ms: int) -> SceneSample:
    return SceneSample(t_ms, T0 + timedelta(milliseconds=t_ms), 0.0, False)


async def idle_writer(env: Env, questions: dict[str, str] | None = None) -> NoteWriter:
    """The real writer with its real trigger, fed by hand (no worker, no model): `_enqueue` is
    where a fired trigger takes its events out."""
    s, run_id = await seed_stream(env.store)
    return NoteWriter(
        stream_id=s.id, run_id=run_id, questions=questions or {}, deps=env.deps, config=env.config
    )


def free_config() -> MemoryConfig:
    return MemoryConfig(trigger=TriggerConfig(min_gap_s=0, max_per_window=10**9, heartbeat_s=0))


def publish(writer: NoteWriter, t_ms: int, id_: str) -> None:
    writer._on_event(RunEvent(stream_id=writer.stream_id, event=event(writer.run_id, t_ms, id_)))


def feed(writer: NoteWriter, t_ms: int, ids: tuple[str, ...], *, late: tuple[str, ...] = ()) -> None:
    """Events of one beat (they share an onset), then the scene sample that lets a note fire, then
    `late` ones with the same onset: a second ask's change confirmed after the first one's note."""
    for id_ in ids:
        publish(writer, t_ms, id_)
    writer._on_scene(sample(t_ms + 200))
    for id_ in late:
        publish(writer, t_ms, id_)


async def test_events_the_trigger_coalesces_do_not_pile_up_in_the_writer() -> None:
    env = Env(config=free_config())
    writer = await idle_writer(env, {"a1": "Is there snow?"})
    biggest = 0
    for i in range(PAIRS):
        t = 10_000 + i * 2_000
        feed(writer, t, (f"a{i}",), late=(f"b{i}",))  # two asks changed in one beat: one note
        biggest = max(biggest, len(writer._events))
    assert writer._trigger.coalesced >= PAIRS  # the second event of every pair
    assert writer.stats.triggers == PAIRS  # one note per pair, as before
    assert len(writer._events) == 0
    assert biggest <= 2  # never more than the beat's own events


async def test_every_event_a_note_carries_is_still_handed_to_it() -> None:
    env = Env(config=free_config())
    writer = await idle_writer(env, {"a1": "Is there snow?"})
    feed(writer, 10_000, ("e1",), late=("e2",))  # e2 is inside e1's window: e1's note only
    feed(writer, 20_000, ("e3",))
    assert [len(job.events) for job in writer._queue] == [1, 1]
    assert writer._events == {}


async def test_events_waiting_together_for_a_note_are_all_kept_until_it_fires() -> None:
    env = Env(config=MemoryConfig(trigger=TriggerConfig(min_gap_s=5, max_per_window=10**9, heartbeat_s=0)))
    writer = await idle_writer(env, {"a1": "Is there snow?"})
    feed(writer, 10_000, ("e1",))  # fires: the first note of the run
    assert len(writer._queue) == 1
    assert writer._events == {}
    for i, t in enumerate((11_000, 12_000, 13_000)):  # inside the 5 s gap: they wait together
        feed(writer, t, (f"w{i}",))
    assert set(writer._events) == {"w0", "w1", "w2"}  # awaiting their note: not dropped
    writer._on_scene(sample(16_500))
    assert len(writer._queue) == 2
    assert [e["to"] for e in writer._queue[1].events] == ["on", "on", "on"]
    assert writer._events == {}


async def test_stopping_the_writer_forgets_the_events_still_waiting() -> None:
    env = Env(config=MemoryConfig(trigger=TriggerConfig(min_gap_s=5, max_per_window=10**9, heartbeat_s=0)))
    writer = await idle_writer(env)
    feed(writer, 10_000, ("e1",))
    feed(writer, 11_000, ("e2",))
    assert set(writer._events) == {"e2"}
    await writer.stop()
    assert writer._events == {}


def test_the_trigger_says_whether_it_took_the_event() -> None:
    trigger = NoteTrigger(TriggerConfig(min_gap_s=0, event_window_s=0.5))
    assert trigger.on_event(1000, "e1") is True
    assert trigger.poll(1200, 0.0) is not None  # fires: e1's frame is now the last event note's
    assert trigger.on_event(1400, "e2") is False  # inside 0.5 s of it: no note will carry e2
    assert trigger.on_event(1600, "e3") is True
