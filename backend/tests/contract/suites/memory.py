"""Contract suite for openspan03.ports.memory.MemoryRepository.

Subclass MemoryRepositoryContract and provide an `env` fixture (a MemoryEnv on an empty
database). The in-memory fake runs it in tests/contract, PostgreSQL in
tests/integration. The seeded-corpus retrieval checks (task 4.5) are part of it, so
both implementations must find the expected note in the top 3.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from openspan03.adapters.inference.memory_embedders import CaptionImageEmbedder, WordTextEmbedder
from openspan03.domain.memory import EmbeddedVector, EmbedderId, Note, NoteLevel, window_floor
from openspan03.domain.models import Event, EventKind, FrameRecord, Stream, new_id
from openspan03.errors import NotFound
from openspan03.ports.memory import MemoryFilters, MemoryRepository
from openspan03.ports.repositories import Store
from openspan03.ports.storage import frame_key
from openspan03.services.memory_retrieval import MemoryRetriever, RetrievalConfig
from tests.contract.suites.repositories import ask, decision, run, stream
from tests.memory_corpus import NOTES, QUERIES, UNANSWERABLE, note_time

T0 = datetime(2026, 6, 1, 8, 0, tzinfo=UTC)
E1 = EmbedderId("text-a", 4)


@dataclass
class MemoryEnv:
    store: Store
    repo: MemoryRepository
    ensure_partitions: Callable[[datetime, int], Awaitable[None]]


def vec(*values: float, embedder: EmbedderId = E1) -> EmbeddedVector:
    norm = sum(v * v for v in values) ** 0.5
    return EmbeddedVector(embedder, tuple(v / norm for v in values))


def scene(stream_id: str, text: str, at: datetime, **kw: Any) -> Note:
    base: dict[str, Any] = {
        "id": new_id(),
        "stream_id": stream_id,
        "level": NoteLevel.SCENE,
        "text": text,
        "wall_start": at,
        "wall_end": at,
        "created_at": at,
    }
    return Note(**(base | kw))


def rollup(stream_id: str, level: NoteLevel, start: datetime, text: str = "summary", **kw: Any) -> Note:
    end = start + timedelta(seconds={1: 600, 2: 3600, 3: 86400}[int(level)])
    return scene(stream_id, text, start, level=level, wall_end=end, created_at=end, **kw)


async def seed_stream(store: Store, **kw: Any) -> tuple[Stream, str]:
    s = stream(**kw)
    r = run(s.id)
    async with store.unit_of_work() as u:
        await u.streams.add(s)
        await u.runs.add(r)
        await u.commit()
    return s, r.id


def keyframe(run_id: str, t_ms: int, at: datetime) -> FrameRecord:
    return FrameRecord(
        id=new_id(), run_id=run_id, t_media_ms=t_ms, wall_time=at, path=frame_key(run_id, t_ms)
    )


async def seed_corpus(env: MemoryEnv, text: WordTextEmbedder, image: CaptionImageEmbedder) -> list[Note]:
    s, run_id = await seed_stream(env.store)
    other, other_run = await seed_stream(env.store)
    notes: list[Note] = []
    for i, (body, caption) in enumerate(NOTES):
        at = note_time(i)
        frame = keyframe(run_id, i * 1000, at)
        await env.repo.put_keyframe(frame, await image.embed_image(caption.encode()))
        n = scene(s.id, body, at, run_id=run_id, keyframe_id=frame.id, start_ms=i * 1000, end_ms=i * 1000)
        assert await env.repo.add_note(n, (await text.embed_documents([body]))[0])
        notes.append(n)
    # A distractor stream repeating every text: stream filters must keep it out.
    for body, _caption in NOTES[:5]:
        await env.repo.add_note(scene(other.id, body, T0), (await text.embed_documents([body]))[0])
    assert other_run
    return notes


class MemoryRepositoryContract:
    @pytest.fixture
    def env(self) -> MemoryEnv:
        raise NotImplementedError  # pragma: no cover  # subclasses provide it

    # -- notes ------------------------------------------------------------------------------

    async def test_add_get_and_recent(self, env: MemoryEnv) -> None:
        s, run_id = await seed_stream(env.store)
        a = scene(s.id, "first", T0, run_id=run_id, entities=["van"])
        b = scene(s.id, "second", T0 + timedelta(seconds=5))
        assert await env.repo.add_note(a, vec(1, 0, 0, 0))
        assert await env.repo.add_note(b)
        assert not await env.repo.add_note(a)  # same id: nothing written
        assert await env.repo.get_notes([b.id, "missing", a.id]) == [b, a]
        assert await env.repo.recent(s.id, level=NoteLevel.SCENE, limit=1) == [b]
        assert await env.repo.recent(s.id, level=NoteLevel.TEN_MINUTES, limit=5) == []

    async def test_extend_note_moves_only_the_end(self, env: MemoryEnv) -> None:
        s, run_id = await seed_stream(env.store)
        a = scene(s.id, "same view", T0, run_id=run_id, start_ms=1000, end_ms=1000)
        assert await env.repo.add_note(a)
        later = T0 + timedelta(seconds=9)
        assert await env.repo.extend_note(a.id, end_ms=10_000, wall_end=later)
        [got] = await env.repo.get_notes([a.id])
        assert (got.start_ms, got.end_ms, got.wall_start, got.wall_end) == (1000, 10_000, T0, later)
        assert got.text == "same view"
        assert not await env.repo.extend_note("missing", end_ms=1, wall_end=later)
        earlier = T0 + timedelta(seconds=3)  # never shortens a span
        assert await env.repo.extend_note(a.id, end_ms=500, wall_end=earlier)
        [again] = await env.repo.get_notes([a.id])
        assert (again.end_ms, again.wall_end) == (10_000, later)

    async def test_note_needs_its_stream(self, env: MemoryEnv) -> None:
        with pytest.raises(NotFound):
            await env.repo.add_note(scene("nope", "x", T0))

    async def test_rollup_windows_are_unique(self, env: MemoryEnv) -> None:
        s, _ = await seed_stream(env.store)
        start = window_floor(T0, NoteLevel.TEN_MINUTES)
        assert await env.repo.add_note(rollup(s.id, NoteLevel.TEN_MINUTES, start))
        assert not await env.repo.add_note(rollup(s.id, NoteLevel.TEN_MINUTES, start, "again"))
        assert len(await env.repo.recent(s.id, level=NoteLevel.TEN_MINUTES, limit=5)) == 1

    async def test_in_window_and_rollup_candidates(self, env: MemoryEnv) -> None:
        s, _ = await seed_stream(env.store)
        for minute in (1, 3, 12, 25):
            await env.repo.add_note(scene(s.id, f"m{minute}", T0 + timedelta(minutes=minute)))
        window = await env.repo.in_window(
            s.id, level=NoteLevel.SCENE, start=T0, end=T0 + timedelta(minutes=10)
        )
        assert [n.text for n in window] == ["m1", "m3"]
        before = T0 + timedelta(minutes=20)
        candidates = await env.repo.rollup_candidates(NoteLevel.TEN_MINUTES, before=before, limit=10)
        assert candidates == [(s.id, T0), (s.id, T0 + timedelta(minutes=10))]
        await env.repo.add_note(rollup(s.id, NoteLevel.TEN_MINUTES, T0))
        assert await env.repo.rollup_candidates(NoteLevel.TEN_MINUTES, before=before, limit=10) == [
            (s.id, T0 + timedelta(minutes=10))
        ]
        assert await env.repo.rollup_candidates(NoteLevel.TEN_MINUTES, before=before, limit=0) == []
        hours = await env.repo.rollup_candidates(NoteLevel.HOUR, before=T0 + timedelta(hours=1), limit=5)
        assert hours == [(s.id, T0)]  # built from the 10-minute rollup

    # -- keyframes and vectors ----------------------------------------------------------------

    async def test_keyframe_needs_its_run_and_is_idempotent(self, env: MemoryEnv) -> None:
        s, run_id = await seed_stream(env.store)
        frame = keyframe(run_id, 1000, T0)
        img = vec(0, 1, 0, 0, embedder=EmbedderId("img", 4))
        await env.repo.put_keyframe(frame, img)
        await env.repo.put_keyframe(frame, img)
        assert await env.repo.keyframe_paths([frame.id, "x"]) == {frame.id: frame.path}
        with pytest.raises(NotFound):
            await env.repo.put_keyframe(keyframe("no-run", 0, T0))
        counts = await env.repo.counts()
        assert (counts.frames, counts.frame_vectors) == (1, 1)
        assert s

    async def test_vectors_only_meet_their_own_embedder(self, env: MemoryEnv) -> None:
        s, _ = await seed_stream(env.store)
        near = scene(s.id, "near", T0)
        far = scene(s.id, "far", T0)
        alien = scene(s.id, "other model", T0)
        bigger = scene(s.id, "same name other size", T0)
        await env.repo.add_note(near, vec(1, 0.1, 0, 0))
        await env.repo.add_note(far, vec(0, 0, 1, 0))
        await env.repo.add_note(alien, vec(1, 0, 0, 0, embedder=EmbedderId("text-b", 4)))
        await env.repo.add_note(bigger, vec(1, 0, 0, 0, 0, embedder=EmbedderId("text-a", 5)))
        hits = await env.repo.search_vector(vec(1, 0, 0, 0), MemoryFilters(), limit=10)
        assert [h.note.id for h in hits] == [near.id, far.id]
        assert hits[0].score < hits[1].score
        other = await env.repo.search_vector(
            vec(1, 0, 0, 0, embedder=EmbedderId("text-b", 4)), MemoryFilters(), limit=10
        )
        assert [h.note.id for h in other] == [alien.id]

    async def test_text_search_any_word_with_filters(self, env: MemoryEnv) -> None:
        s, _ = await seed_stream(env.store)
        t, _ = await seed_stream(env.store)
        van = scene(s.id, "A red van parks by the gate.", T0)
        dog = scene(s.id, "A dog runs.", T0 + timedelta(hours=2))
        elsewhere = scene(t.id, "A red van again.", T0)
        for n in (van, dog, elsewhere):
            await env.repo.add_note(n)
        both = await env.repo.search_text("red dog", MemoryFilters(stream_ids=(s.id,)), limit=10)
        assert {h.note.id for h in both} == {van.id, dog.id}
        assert all(h.score > 0 for h in both)
        early = await env.repo.search_text(
            "red dog", MemoryFilters(stream_ids=(s.id,), until=T0 + timedelta(hours=1)), limit=10
        )
        assert [h.note.id for h in early] == [van.id]
        assert await env.repo.search_text("the of", MemoryFilters(), limit=10) == []
        assert await env.repo.search_text("red", MemoryFilters(levels=(1,)), limit=10) == []

    async def test_keyframe_search_returns_the_note(self, env: MemoryEnv) -> None:
        s, run_id = await seed_stream(env.store)
        img = EmbedderId("img", 4)
        frame = keyframe(run_id, 0, T0)
        await env.repo.put_keyframe(frame, vec(1, 0, 0, 0, embedder=img))
        n = scene(s.id, "with keyframe", T0, keyframe_id=frame.id)
        await env.repo.add_note(n)
        hits = await env.repo.search_keyframes(vec(1, 0.2, 0, 0, embedder=img), MemoryFilters(), limit=5)
        assert [(h.note.id, h.frame_id) for h in hits] == [(n.id, frame.id)]
        assert await env.repo.search_keyframes(vec(1, 0, 0, 0), MemoryFilters(), limit=5) == []

    # -- vector backfill (finding F5) ------------------------------------------------------------

    async def test_notes_without_a_vector_are_listed_newest_first_and_filled_in(self, env: MemoryEnv) -> None:
        s, _ = await seed_stream(env.store)
        notes = [scene(s.id, f"note {i}", T0 + timedelta(minutes=i)) for i in range(5)]
        for i, n in enumerate(notes):
            await env.repo.add_note(n, vec(1, 0, 0, 0) if i == 2 else None)  # one has its vector
        await env.repo.add_note(
            rollup(s.id, NoteLevel.TEN_MINUTES, T0 - timedelta(hours=1), "a rollup without a vector")
        )
        waiting = await env.repo.notes_without_vector(E1, limit=10)
        assert [n.text for n in waiting] == [
            "note 4",
            "note 3",
            "note 1",
            "note 0",
            "a rollup without a vector",
        ]
        assert [n.text for n in await env.repo.notes_without_vector(E1, limit=2)] == ["note 4", "note 3"]
        assert (await env.repo.vector_backlog(E1)).waiting == 5
        stored = await env.repo.add_note_vectors(
            [(n.id, vec(0, 1, 0, 0)) for n in waiting[:3]] + [("gone", vec(0, 1, 0, 0))]
        )
        assert stored == 3  # the pair of a note that is not there is skipped
        assert (await env.repo.vector_backlog(E1)).waiting == 2
        hits = await env.repo.search_vector(vec(0, 1, 0, 0), MemoryFilters(), limit=10)
        assert {h.note.text for h in hits} == {"note 4", "note 3", "note 1", "note 2"}  # note 2 had its own
        again = await env.repo.add_note_vectors([(waiting[0].id, vec(0, 0, 1, 0))])
        assert again == 0  # a vector of that embedder is there already: left as it was

    async def test_a_changed_embedder_makes_the_notes_wait_again_and_keeps_the_old_vectors(
        self, env: MemoryEnv
    ) -> None:
        s, _ = await seed_stream(env.store)
        old = EmbedderId("text-old", 4)
        new = EmbedderId("text-new", 6)
        a, b = scene(s.id, "a", T0), scene(s.id, "b", T0 + timedelta(minutes=1))
        await env.repo.add_note(a, vec(1, 0, 0, 0, embedder=old))
        await env.repo.add_note(b)
        assert (await env.repo.vector_backlog(old)).waiting == 1
        backlog = await env.repo.vector_backlog(new)
        assert (backlog.waiting, backlog.other_model) == (2, 1)  # note a has a vector of the other model
        await env.repo.add_note_vectors([(a.id, vec(1, 0, 0, 0, 0, 0, embedder=new))])
        assert (await env.repo.vector_backlog(new)).waiting == 1
        hits = await env.repo.search_vector(vec(1, 0, 0, 0, embedder=old), MemoryFilters(), limit=5)
        assert [h.note.id for h in hits] == [a.id]  # the old vector still answers for the old model

    # -- frame retention (finding F11) ------------------------------------------------------------

    async def test_frames_that_events_and_notes_use_are_told_apart(self, env: MemoryEnv) -> None:
        s, run_id = await seed_stream(env.store)
        by_event, by_note, plain = (keyframe(run_id, t, T0) for t in (1000, 2000, 3000))
        for f in (by_event, by_note, plain):
            await env.repo.put_keyframe(f)
        await env.repo.add_note(scene(s.id, "n", T0, keyframe_id=by_note.id))
        async with env.store.unit_of_work() as u:
            await u.events.put(
                Event(
                    id="ev",
                    run_id=run_id,
                    ask_id=None,
                    kind=EventKind.ALERT,
                    start_ms=1000,
                    frame_id=by_event.id,
                )
            )
            await u.commit()
        paths = [by_event.path, by_note.path, plain.path, "no/such.jpg"]
        assert await env.repo.referenced_frame_paths(paths) == {by_event.path, by_note.path}
        assert await env.repo.referenced_frame_paths([]) == set()

    async def test_a_used_frame_with_an_odd_name_is_told_too(self, env: MemoryEnv) -> None:
        """Whatever the path looks like: a frame that is not named here is deleted."""
        _, run_id = await seed_stream(env.store)
        usual = keyframe(run_id, 1000, T0)
        odd = [
            keyframe(run_id, t, T0).model_copy(update={"path": path})
            for t, path in ((2000, f"{run_id}/2000.jpg"), (3000, "old layout/3.jpg"), (4000, "4"))
        ]
        frames = [usual, *odd]
        async with env.store.unit_of_work() as u:
            for f in frames:
                await u.frames.put(f)
                await u.events.put(
                    Event(
                        id=f"ev{f.t_media_ms}",
                        run_id=run_id,
                        ask_id=None,
                        kind=EventKind.ALERT,
                        start_ms=f.t_media_ms,
                        frame_id=f.id,
                    )
                )
            await u.commit()
        paths = {f.path for f in frames}
        assert await env.repo.referenced_frame_paths([*paths, "no/such.jpg"]) == paths
        assert await env.repo.referenced_frame_paths([usual.path]) == {usual.path}
        assert await env.repo.referenced_frame_paths([odd[0].path]) == {odd[0].path}

    async def test_runs_past_their_streams_retention(self, env: MemoryEnv) -> None:
        kept, old_run = await seed_stream(env.store, retention_days=1)
        forever, forever_run = await seed_stream(env.store, retention_days=None)
        async with env.store.unit_of_work() as u:
            young = run(kept.id, started_at=T0 + timedelta(days=2), ended_at=T0 + timedelta(days=2, hours=1))
            open_run = run(kept.id, started_at=T0)  # never ended: left alone
            for r in (young, open_run):
                await u.runs.add(r)
            await u.runs.update(run(kept.id, id=old_run, started_at=T0, ended_at=T0 + timedelta(hours=1)))
            await u.runs.update(
                run(forever.id, id=forever_run, started_at=T0, ended_at=T0 + timedelta(hours=1))
            )
            await u.commit()
        now = T0 + timedelta(days=3)
        assert await env.repo.runs_past_retention(kept.id, before=now - timedelta(days=1), now=now) == [
            old_run
        ]

    # -- retention ------------------------------------------------------------------------------

    async def test_expire_only_covered_scene_notes_and_unpin_keyframes(self, env: MemoryEnv) -> None:
        s, run_id = await seed_stream(env.store)
        shared = keyframe(run_id, 1000, T0)
        alone = keyframe(run_id, 2000, T0)
        evidence = keyframe(run_id, 3000, T0)
        for f in (shared, alone, evidence):
            await env.repo.put_keyframe(f, vec(1, 0, 0, 0, embedder=EmbedderId("img", 4)))
        old_a = scene(s.id, "a", T0 + timedelta(minutes=1), keyframe_id=shared.id)
        old_b = scene(s.id, "b", T0 + timedelta(minutes=2), keyframe_id=alone.id)
        old_c = scene(s.id, "c", T0 + timedelta(minutes=3), keyframe_id=evidence.id)
        uncovered = scene(s.id, "d", T0 + timedelta(minutes=15))
        young = scene(s.id, "e", T0 + timedelta(days=40), keyframe_id=shared.id)
        for n in (old_a, old_b, old_c, uncovered, young):
            await env.repo.add_note(n, vec(1, 0, 0, 0))
        await env.repo.add_note(rollup(s.id, NoteLevel.TEN_MINUTES, T0))
        async with env.store.unit_of_work() as u:
            a = ask(s.id)
            await u.asks.add(a)
            await u.events.put(
                Event(
                    id="ev1",
                    run_id=run_id,
                    ask_id=a.id,
                    kind=EventKind.STATE_CHANGE,
                    start_ms=3000,
                    frame_id=evidence.id,
                )
            )
            await u.commit()
        cutoff = T0 + timedelta(days=30)
        first = await env.repo.expire_scene_notes(cutoff, limit=2)
        second = await env.repo.expire_scene_notes(cutoff, limit=10)
        again = await env.repo.expire_scene_notes(cutoff, limit=10)
        assert first.deleted + second.deleted == 3
        assert again.deleted == 0
        assert sorted(first.frame_paths + second.frame_paths) == [alone.path]
        left = await env.repo.get_notes([old_a.id, old_b.id, old_c.id, uncovered.id, young.id])
        assert [n.text for n in left] == ["d", "e"]
        assert await env.repo.keyframe_paths([shared.id, alone.id, evidence.id]) == {
            shared.id: shared.path,
            evidence.id: evidence.path,
        }
        counts = await env.repo.counts()
        assert counts.notes == {0: 2, 1: 1}
        assert counts.note_vectors == 2

    async def test_scene_notes_by_stream_retention_and_by_their_end(self, env: MemoryEnv) -> None:
        """A stream's own retention expires its scene notes (by when they ended: a note a static
        scene keeps extending stays); the stream that keeps everything loses none, whatever it is
        called with; the statement checks the stream's setting itself."""
        short, short_run = await seed_stream(env.store, retention_days=2)
        forever, _ = await seed_stream(env.store, retention_days=None)
        now = T0 + timedelta(days=10)
        notes = {}
        for s in (short, forever):
            notes[s.id] = [
                scene(s.id, "old", T0 + timedelta(minutes=1)),
                scene(s.id, "extended", T0 + timedelta(minutes=2), wall_end=now - timedelta(hours=1)),
            ]
            for n in notes[s.id]:
                await env.repo.add_note(n, vec(1, 0, 0, 0))
            await env.repo.add_note(rollup(s.id, NoteLevel.TEN_MINUTES, T0))
        cutoff = now - timedelta(days=2)
        called_wrong = await env.repo.expire_scene_notes(
            now, limit=100, stream_id=forever.id, now=now + timedelta(days=1000)
        )
        assert called_wrong.deleted == 0
        too_late = await env.repo.expire_scene_notes(now, limit=100, stream_id=short.id, now=now)
        assert too_late.deleted == 0  # a cutoff later than the stream's setting allows
        done = await env.repo.expire_scene_notes(cutoff, limit=100, stream_id=short.id, now=now)
        assert done.deleted == 1
        left = await env.repo.get_notes([n.id for ns in notes.values() for n in ns])
        assert sorted((n.stream_id == short.id, n.text) for n in left) == [
            (False, "extended"),
            (False, "old"),
            (True, "extended"),
        ]
        assert short_run

    async def test_decisions_by_stream_and_partition(self, env: MemoryEnv) -> None:
        keep, keep_run = await seed_stream(env.store, retention_days=None)
        short, short_run = await seed_stream(env.store, retention_days=10)
        jan = datetime(2025, 1, 15, tzinfo=UTC)
        feb = datetime(2025, 2, 15, tzinfo=UTC)
        await env.ensure_partitions(datetime(2025, 1, 1, tzinfo=UTC), 2)
        async with env.store.unit_of_work() as u:
            for s, r in ((keep, keep_run), (short, short_run)):
                a = ask(s.id)
                await u.asks.add(a)
                await u.decisions.add_many(
                    [
                        decision(r, a.id, i, wall_time=(jan if i < 3 else feb) + timedelta(seconds=i))
                        for i in range(5)
                    ]
                )
            await u.commit()
        retention = dict(await env.repo.stream_retention())
        assert retention[keep.id] is None
        assert retention[short.id] == 10
        late = feb + timedelta(days=400)  # a `now` the stream's own setting allows `feb` at
        assert await env.repo.delete_decisions(short.id, before=feb, limit=2, now=late) == 2
        assert await env.repo.delete_decisions(short.id, before=feb, limit=10, now=late) == 1
        assert await env.repo.delete_decisions(short.id, before=feb, limit=10, now=late) == 0
        assert (await env.repo.counts()).decisions == 7
        names = [p[0] for p in await env.repo.decision_partitions()]
        assert {"decisions_y2025m01", "decisions_y2025m02"} <= set(names)
        lower = {p[0]: (p[1], p[2]) for p in await env.repo.decision_partitions()}
        assert lower["decisions_y2025m01"] == (
            datetime(2025, 1, 1, tzinfo=UTC),
            datetime(2025, 2, 1, tzinfo=UTC),
        )
        await env.repo.drop_decision_partition("decisions_y2025m01")
        assert (await env.repo.counts()).decisions == 4
        assert "decisions_y2025m01" not in [p[0] for p in await env.repo.decision_partitions()]
        with pytest.raises(ValueError, match="partition"):
            await env.repo.drop_decision_partition("streams")

    async def test_deleting_a_stream_deletes_its_memory(self, env: MemoryEnv) -> None:
        s, _ = await seed_stream(env.store)
        n = scene(s.id, "gone soon", T0)
        await env.repo.add_note(n, vec(1, 0, 0, 0))
        async with env.store.unit_of_work() as u:
            await u.streams.delete(s.id)
            await u.commit()
        assert await env.repo.get_notes([n.id]) == []
        assert await env.repo.search_text("gone", MemoryFilters(), limit=5) == []
        assert (await env.repo.counts()).note_vectors == 0

    # -- seeded corpus (task 4.5) ---------------------------------------------------------------

    async def test_seeded_corpus_top3(self, env: MemoryEnv) -> None:
        text, image = WordTextEmbedder(), CaptionImageEmbedder()
        notes = await seed_corpus(env, text, image)
        retriever = MemoryRetriever(env.repo, text, image, RetrievalConfig())
        filters = MemoryFilters(stream_ids=(notes[0].stream_id,))
        found = 0
        for question, expected in QUERIES:
            hits = await retriever.search(question, filters, limit=3)
            if notes[expected].id in [h.note.id for h in hits]:
                found += 1
        print(f"seeded corpus, all sources: expected note in the top 3 for {found}/{len(QUERIES)}")
        assert found >= 20

    async def test_seeded_corpus_text_only(self, env: MemoryEnv) -> None:
        text, image = WordTextEmbedder(), CaptionImageEmbedder()
        notes = await seed_corpus(env, text, image)
        text.available = image.available = False  # embed and perception endpoints down
        retriever = MemoryRetriever(env.repo, text, image, RetrievalConfig())
        filters = MemoryFilters(stream_ids=(notes[0].stream_id,))
        found = 0
        for question, expected in QUERIES:
            hits = await retriever.search(question, filters, limit=3)
            assert all(set(h.ranks) == {"text"} for h in hits)
            found += notes[expected].id in [h.note.id for h in hits]
        print(f"seeded corpus, text only: expected note in the top 3 for {found}/{len(QUERIES)}")
        assert found >= 20
        assert not any(h.evidence for h in await retriever.search(UNANSWERABLE, filters, limit=3))

    async def test_search_is_deterministic_and_time_filtered(self, env: MemoryEnv) -> None:
        text, image = WordTextEmbedder(), CaptionImageEmbedder()
        notes = await seed_corpus(env, text, image)
        retriever = MemoryRetriever(env.repo, text, image, RetrievalConfig())
        filters = MemoryFilters(stream_ids=(notes[0].stream_id,))
        first = [h.note.id for h in await retriever.search("truck", filters, limit=5)]
        assert first == [h.note.id for h in await retriever.search("truck", filters, limit=5)]
        late = MemoryFilters(stream_ids=filters.stream_ids, since=note_time(10))
        hits = await retriever.search("truck", late, limit=5)
        assert hits
        assert all(h.note.wall_end >= note_time(10) for h in hits)
        assert notes[3].id not in [h.note.id for h in hits]  # the pickup truck is earlier
