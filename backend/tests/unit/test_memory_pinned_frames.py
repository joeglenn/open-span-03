"""Frames pinned for notes: a pinned frame is kept until its run is deleted, and on a stream without
`retention_days` that is never, so only a stored note may pin one. Real `DiskFrameStore`."""

from __future__ import annotations

from pathlib import Path

from openspan03.adapters.storage.disk_frames import DiskFrameStore
from openspan03.domain.memory import NoteLevel, TriggerConfig
from openspan03.domain.models import Event, EventKind
from openspan03.services.memory import MemoryConfig
from openspan03.services.stream_runtime import RunEvent, events_topic
from tests.unit.test_memory_service import Env, settle

SAME = {"text": "A white bus is in the junction.", "entities": ["bus"], "nothing_new": False}
QUIET = {"text": "The junction is unchanged.", "entities": [], "nothing_new": True}


def event(run_id: str, t_ms: int) -> Event:
    return Event(
        id=f"e{t_ms}", run_id=run_id, ask_id="a1", kind=EventKind.STATE_CHANGE,
        from_state="off", to_state="on", start_ms=t_ms,
    )  # fmt: skip


def pinned_files(root: Path, run_id: str) -> set[str]:
    return {p.name for p in (root / run_id / "pinned").glob("*.jpg")}


async def write_notes(env: Env, times: list[int]) -> tuple[str, str]:
    writer, stream_id, run_id = await env.writer({"a1": "Is there a bus?"})
    for t_ms in times:
        await env.frame(run_id, t_ms)
        env.bus.publish(events_topic(run_id), RunEvent(stream_id=stream_id, event=event(run_id, t_ms)))
        await env.sample(run_id, t_ms + 200, 0.0)
        await settle(writer)
    await writer.stop()
    return stream_id, run_id


async def referenced(env: Env, stream_id: str) -> set[str]:
    notes = await env.repo.recent(stream_id, level=NoteLevel.SCENE, limit=50)
    paths = await env.repo.keyframe_paths([n.keyframe_id or "" for n in notes])
    return {Path(p).name for p in paths.values()}


def disk_env(tmp_path: Path) -> Env:
    env = Env(config=MemoryConfig(trigger=TriggerConfig(min_gap_s=0, periodic_s=60, heartbeat_s=0)))
    env.deps.frame_store = env.frames = DiskFrameStore(tmp_path)  # type: ignore[assignment]
    return env


async def test_a_merged_note_pins_no_frame(tmp_path: Path) -> None:
    env = disk_env(tmp_path)
    env.chat.answer = lambda m: SAME  # the same words every time: notes 2 and 3 extend note 1
    stream_id, run_id = await write_notes(env, [1000, 9000, 30_000])
    assert env.chat.calls  # the model was asked three times
    assert pinned_files(tmp_path, run_id) == await referenced(env, stream_id) == {"000000001000.jpg"}


async def test_a_dropped_nothing_new_note_pins_no_frame(tmp_path: Path) -> None:
    env = disk_env(tmp_path)
    answers = iter([SAME, QUIET, QUIET])
    env.chat.answer = lambda m: next(answers)
    writer, stream_id, run_id = await env.writer({"a1": "Is there a bus?"})
    await env.frame(run_id, 1000)
    env.bus.publish(events_topic(run_id), RunEvent(stream_id=stream_id, event=event(run_id, 1000)))
    await env.sample(run_id, 1200, 0.0)
    await settle(writer)
    for t in range(2000, 200_000, 1000):  # light noise now and then: a periodic note falls due
        noisy = t % 40_000 == 0
        await env.sample(run_id, t, 1.5 if noisy else 0.1, changed=noisy)
        await settle(writer)
    await writer.stop()
    assert writer.stats.skipped_nothing_new >= 1
    assert pinned_files(tmp_path, run_id) == await referenced(env, stream_id) == {"000000001000.jpg"}


async def test_a_failed_note_pins_no_frame(tmp_path: Path) -> None:
    env = disk_env(tmp_path)
    env.chat.answer = lambda m: SAME

    async def broken(*a: object, **k: object) -> None:
        raise ValueError("database refused the note")

    env.repo.add_note = broken  # type: ignore[method-assign,assignment]
    stream_id, run_id = await write_notes(env, [1000, 9000])
    assert pinned_files(tmp_path, run_id) == set()
    assert await referenced(env, stream_id) == set()
