"""Contract suite for openspan03.ports.repositories.

Subclass RepositoryContract and provide a `store` fixture (an openspan03.ports.repositories.Store
on an empty database); every test then runs against that implementation. The in-memory
fake runs it in tests/contract, PostgreSQL in tests/integration.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from openspan03.domain.asks import AskOption, AskSpec
from openspan03.domain.camera_templates import CameraTemplate, TemplateAsk
from openspan03.domain.models import (
    NOTE_EMBEDDING_DIM,
    ApiToken,
    Ask,
    AuditEntry,
    Decision,
    Event,
    EventKind,
    FrameRecord,
    Localization,
    MemoryNote,
    OutboxItem,
    OutboxStatus,
    Run,
    RunMode,
    Session,
    Stream,
    StreamKind,
    TrackBox,
    Upload,
    User,
    Webhook,
    new_id,
)
from openspan03.errors import Conflict, NotFound
from openspan03.ports.repositories import Store, UnitOfWork

T0 = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
SPEC = AskSpec(
    kind="bool",
    probe="Is the door open?",
    options=[AskOption(label="A", key="yes"), AskOption(label="B", key="no")],
)


def stream(**kw: Any) -> Stream:
    base: dict[str, Any] = {
        "id": new_id(),
        "name": f"cam-{new_id()}",
        "kind": StreamKind.RTSP,
        "uri": "rtsp://user:secret@camera.example/1",
        "created_at": T0,
    }
    return Stream(**(base | kw))


def ask(stream_id: str, **kw: Any) -> Ask:
    base: dict[str, Any] = {
        "id": new_id(),
        "stream_id": stream_id,
        "question": "Is the door open?",
        "created_at": T0,
    }
    return Ask(**(base | kw))


def run(stream_id: str, **kw: Any) -> Run:
    base: dict[str, Any] = {"id": new_id(), "stream_id": stream_id, "mode": RunMode.LIVE, "started_at": T0}
    return Run(**(base | kw))


def decision(run_id: str, ask_id: str, t_ms: int, **kw: Any) -> Decision:
    base: dict[str, Any] = {
        "run_id": run_id,
        "ask_id": ask_id,
        "t_media_ms": t_ms,
        "wall_time": T0 + timedelta(milliseconds=t_ms),
        "answer": "yes",
        "confidence": 0.9,
        "probs": {"yes": 0.9, "no": 0.1},
        "state": "on",
        "latency_ms": 31.5,
    }
    return Decision(**(base | kw))


def unit(seed: float, dim: int = NOTE_EMBEDDING_DIM) -> list[float]:
    """A deterministic unit vector pointing roughly in direction `seed`."""
    raw = [math.cos(seed * (i + 1)) for i in range(dim)]
    norm = math.sqrt(sum(v * v for v in raw))
    return [v / norm for v in raw]


def note(stream_id: str, text: str, **kw: Any) -> MemoryNote:
    base: dict[str, Any] = {
        "id": new_id(),
        "stream_id": stream_id,
        "start_ms": 0,
        "end_ms": 1000,
        "text": text,
        "created_at": T0,
    }
    return MemoryNote(**(base | kw))


def user(**kw: Any) -> User:
    base: dict[str, Any] = {
        "id": new_id(),
        "username": "admin",
        "password_hash": "$argon2id$x",
        "created_at": T0,
    }
    return User(**(base | kw))


class RepositoryContract:
    """Behaviour every Store implementation must have."""

    @pytest.fixture
    def store(self) -> Store:
        raise NotImplementedError  # pragma: no cover  # subclasses provide it

    @pytest.fixture
    def uow(self, store: Store) -> Callable[[], UnitOfWork]:
        return store.unit_of_work

    # -- unit of work ------------------------------------------------------------------

    async def test_ping(self, store: Store) -> None:
        await store.ping()

    async def test_commit_makes_writes_visible(self, uow: Callable[[], UnitOfWork]) -> None:
        s = stream()
        async with uow() as u:
            await u.streams.add(s)
            assert await u.streams.get(s.id) == s  # own writes are visible
            await u.commit()
        async with uow() as u:
            assert await u.streams.get(s.id) == s

    async def test_no_commit_rolls_back(self, uow: Callable[[], UnitOfWork]) -> None:
        s = stream()
        async with uow() as u:
            await u.streams.add(s)
        async with uow() as u:
            assert await u.streams.get(s.id) is None

    async def test_explicit_rollback(self, uow: Callable[[], UnitOfWork]) -> None:
        s = stream()
        async with uow() as u:
            await u.streams.add(s)
            await u.rollback()
            assert await u.streams.get(s.id) is None

    async def test_exception_rolls_back(self, uow: Callable[[], UnitOfWork]) -> None:
        s = stream()

        async def fail() -> None:
            async with uow() as u:
                await u.streams.add(s)
                raise RuntimeError("boom")

        with pytest.raises(RuntimeError):
            await fail()
        async with uow() as u:
            assert await u.streams.get(s.id) is None

    async def test_failed_write_leaves_unit_usable(self, uow: Callable[[], UnitOfWork]) -> None:
        s = stream()
        async with uow() as u:
            await u.streams.add(s)
            with pytest.raises(Conflict):
                await u.streams.add(s)
            other = stream(name="Back door")
            await u.streams.add(other)
            await u.commit()
        async with uow() as u:
            assert {x.id for x in await u.streams.list_all()} == {s.id, other.id}

    async def test_uncommitted_writes_are_invisible_to_others(self, uow: Callable[[], UnitOfWork]) -> None:
        s = stream()
        async with uow() as writer:
            await writer.streams.add(s)
            async with uow() as reader:
                assert await reader.streams.get(s.id) is None
            await writer.commit()

    # -- streams -----------------------------------------------------------------------

    async def test_stream_crud(self, uow: Callable[[], UnitOfWork]) -> None:
        a = stream(name="b-cam")
        b = stream(name="a-cam", kind=StreamKind.PUSH, uri=None, schedule={"days": ["mon"]}, retention_days=7)
        async with uow() as u:
            await u.streams.add(a)
            await u.streams.add(b)
            await u.commit()
        async with uow() as u:
            assert await u.streams.list_all() == [b, a]
            changed = a.model_copy(update={"name": "c-cam", "uri": "rtsp://cam.example/2"})
            await u.streams.update(changed)
            await u.commit()
        async with uow() as u:
            assert await u.streams.get(a.id) == changed
            await u.streams.delete(b.id)
            await u.commit()
        async with uow() as u:
            assert await u.streams.get(b.id) is None
            assert await u.streams.get("missing") is None

    async def test_stream_detail_roundtrips_and_defaults_to_standard(
        self, uow: Callable[[], UnitOfWork]
    ) -> None:
        plain, high = stream(name="plain"), stream(name="hd", detail="high")
        assert plain.detail == "standard"
        async with uow() as u:
            await u.streams.add(plain)
            await u.streams.add(high)
            await u.commit()
        async with uow() as u:
            assert (await u.streams.get(plain.id)) == plain
            got = await u.streams.get(high.id)
            assert got is not None
            assert got.detail == "high"
            await u.streams.update(plain.model_copy(update={"detail": "high"}))
            await u.commit()
        async with uow() as u:
            again = await u.streams.get(plain.id)
            assert again is not None
            assert again.detail == "high"

    async def test_stream_missing_update_delete(self, uow: Callable[[], UnitOfWork]) -> None:
        async with uow() as u:
            with pytest.raises(NotFound):
                await u.streams.update(stream())
            with pytest.raises(NotFound):
                await u.streams.delete("missing")

    async def test_stream_names_unique(self, uow: Callable[[], UnitOfWork]) -> None:
        async with uow() as u:
            await u.streams.add(stream(name="same"))
            with pytest.raises(Conflict):
                await u.streams.add(stream(name="same"))

    # -- asks --------------------------------------------------------------------------

    async def test_asks(self, uow: Callable[[], UnitOfWork]) -> None:
        s = stream()
        a2 = ask(s.id, position=2)
        a1 = ask(s.id, position=1, spec=SPEC, enabled=False)
        async with uow() as u:
            await u.streams.add(s)
            await u.asks.add(a2)
            await u.asks.add(a1)
            await u.commit()
        async with uow() as u:
            assert await u.asks.list_for_stream(s.id) == [a1, a2]
            assert await u.asks.get(a1.id) == a1
            moved = a2.model_copy(update={"position": 0, "spec": SPEC})
            await u.asks.update(moved)
            await u.asks.delete(a1.id)
            await u.commit()
        async with uow() as u:
            assert await u.asks.list_for_stream(s.id) == [moved]
            with pytest.raises(NotFound):
                await u.asks.delete(a1.id)
            with pytest.raises(NotFound):
                await u.asks.update(a1)

    async def test_ask_needs_stream(self, uow: Callable[[], UnitOfWork]) -> None:
        async with uow() as u:
            with pytest.raises(NotFound):
                await u.asks.add(ask("missing"))

    # -- runs, decisions, events, frames, localizations ---------------------------------

    async def _seed_run(self, u: UnitOfWork) -> tuple[Stream, Ask, Run]:
        s = stream()
        a = ask(s.id)
        r = run(s.id)
        await u.streams.add(s)
        await u.asks.add(a)
        await u.runs.add(r)
        return s, a, r

    async def test_runs(self, uow: Callable[[], UnitOfWork]) -> None:
        async with uow() as u:
            s, _, r1 = await self._seed_run(u)
            r2 = run(s.id, started_at=T0 + timedelta(hours=1), mode=RunMode.BATCH, models={"fast": "m"})
            await u.runs.add(r2)
            await u.commit()
        async with uow() as u:
            assert await u.runs.list_for_stream(s.id) == [r2, r1]
            done = r1.model_copy(update={"ended_at": T0 + timedelta(minutes=5), "stats": {"beats": 300}})
            await u.runs.update(done)
            await u.commit()
        async with uow() as u:
            assert await u.runs.get(r1.id) == done
            with pytest.raises(NotFound):
                await u.runs.add(run("missing"))

    async def test_run_missing_update_delete(self, uow: Callable[[], UnitOfWork]) -> None:
        async with uow() as u:
            with pytest.raises(NotFound):
                await u.runs.update(run("x"))
            with pytest.raises(NotFound):
                await u.runs.delete("missing")

    async def test_decisions_range(self, uow: Callable[[], UnitOfWork]) -> None:
        async with uow() as u:
            s, a, r = await self._seed_run(u)
            b = ask(s.id, position=1)
            await u.asks.add(b)
            rows = [decision(r.id, a.id, t) for t in (0, 200, 400, 600)]
            rows.append(decision(r.id, b.id, 200, answer=None, state=None, carried=True, probs={}))
            await u.decisions.add_many(rows)
            await u.decisions.add_many([])
            await u.commit()
        async with uow() as u:
            got = await u.decisions.in_range(r.id)
            assert got == sorted(rows, key=lambda d: (d.t_media_ms, d.ask_id))
            mid = await u.decisions.in_range(r.id, ask_id=a.id, start_ms=200, end_ms=600)
            assert [d.t_media_ms for d in mid] == [200, 400]
            assert len(await u.decisions.in_range(r.id, limit=2)) == 2
            assert await u.decisions.in_range("other") == []

    async def test_decisions_keep_covered_mass_and_route(self, uow: Callable[[], UnitOfWork]) -> None:
        """Phase 2 review: an all-abstain ask must be told apart from a protocol problem."""
        async with uow() as u:
            _, a, r = await self._seed_run(u)
            rows = [
                decision(r.id, a.id, 0).model_copy(
                    update={"covered_mass": 0.97, "readout_route": "logit-bias"}
                ),
                decision(r.id, a.id, 200, answer=None, probs={}).model_copy(
                    update={"covered_mass": 0.12, "readout_route": "openai-logprobs"}
                ),
                decision(r.id, a.id, 400, carried=True),  # carried: nothing was read
            ]
            await u.decisions.add_many(rows)
            await u.commit()
        async with uow() as u:
            got = await u.decisions.in_range(r.id)
            assert [(d.covered_mass, d.readout_route) for d in got] == [
                (0.97, "logit-bias"),
                (0.12, "openai-logprobs"),
                (None, None),
            ]

    async def test_decisions_across_months(self, uow: Callable[[], UnitOfWork]) -> None:
        """Rows far apart in wall time (different partitions) read back together."""
        async with uow() as u:
            _, a, r = await self._seed_run(u)
            rows = [
                decision(r.id, a.id, 0, wall_time=datetime(2026, 11, 30, 23, 59, tzinfo=UTC)),
                decision(r.id, a.id, 1, wall_time=datetime(2027, 3, 1, tzinfo=UTC)),
            ]
            await u.decisions.add_many(rows)
            await u.commit()
        async with uow() as u:
            assert await u.decisions.in_range(r.id) == rows

    async def test_decisions_are_idempotent_per_run_ask_and_time(self, uow: Callable[[], UnitOfWork]) -> None:
        """A replayed decision (same run, ask and media time; any wall time) is skipped."""
        async with uow() as u:
            _, a, r = await self._seed_run(u)
            first = [decision(r.id, a.id, t) for t in (0, 200)]
            assert await u.decisions.add_many(first) == 2
            await u.commit()
        async with uow() as u:
            replay = [
                decision(r.id, a.id, 200, wall_time=T0 + timedelta(days=1), answer="no"),
                decision(r.id, a.id, 400),
                decision(r.id, a.id, 400, answer="no"),  # twice in one batch: the first wins
            ]
            assert await u.decisions.add_many(replay) == 1
            await u.commit()
        async with uow() as u:
            got = await u.decisions.in_range(r.id)
            assert [(d.t_media_ms, d.answer) for d in got] == [(0, "yes"), (200, "yes"), (400, "yes")]

    async def test_last_decision_per_ask(self, uow: Callable[[], UnitOfWork]) -> None:
        async with uow() as u:
            s, a, r = await self._seed_run(u)
            b = ask(s.id, position=1)
            await u.asks.add(b)
            await u.decisions.add_many(
                [decision(r.id, a.id, t) for t in (0, 200, 400)] + [decision(r.id, b.id, 200, state="off")]
            )
            await u.commit()
        async with uow() as u:
            last = {d.ask_id: d for d in await u.decisions.last_for_run(r.id)}
            assert {k: v.t_media_ms for k, v in last.items()} == {a.id: 400, b.id: 200}
            assert last[b.id].state == "off"
            assert await u.decisions.last_for_run("other") == []

    async def test_event_put_inserts_or_replaces(self, uow: Callable[[], UnitOfWork]) -> None:
        async with uow() as u:
            _, a, r = await self._seed_run(u)
            e = Event(
                id="ev1", run_id=r.id, ask_id=a.id, kind=EventKind.STATE_CHANGE, to_state="on", start_ms=0
            )
            await u.events.put(e)
            await u.events.put(e)  # replay: no conflict, no copy
            closed = e.model_copy(update={"end_ms": 800, "confirmed": False})
            await u.events.put(closed)
            await u.commit()
        async with uow() as u:
            assert await u.events.list_for_run(r.id) == [closed]
            with pytest.raises(NotFound):
                await u.events.put(e.model_copy(update={"id": "ev2", "run_id": "missing"}))

    async def test_acknowledged_survives_every_later_write_of_the_event(
        self, uow: Callable[[], UnitOfWork]
    ) -> None:
        """Acknowledging an event is not undone when the run rewrites it later: the end time
        of a state change, its pending -> confirmed transition, a replayed batch."""
        async with uow() as u:
            _, a, r = await self._seed_run(u)
            pending = Event(
                id="ev-ack", run_id=r.id, ask_id=a.id, kind=EventKind.STATE_CHANGE, to_state="on", start_ms=0
            )
            await u.events.put(pending)  # the run's first write: not acknowledged yet
            await u.commit()
        async with uow() as u:
            acknowledged = await u.events.acknowledge("ev-ack")  # the ack route
            assert acknowledged == pending.model_copy(update={"acknowledged": True})
            await u.commit()
        later = [
            pending.model_copy(update={"confirmed": True}),  # pending -> confirmed
            pending.model_copy(update={"confirmed": True, "end_ms": 800}),  # the end time is set
            pending.model_copy(update={"confirmed": False, "end_ms": 900}),
            pending,  # a replay of the very first write
        ]
        for write in later:
            async with uow() as u:
                await u.events.put(write)
                await u.commit()
            async with uow() as u:
                stored = await u.events.get("ev-ack")
                assert stored is not None
                assert stored.acknowledged is True, write
                assert (stored.confirmed, stored.end_ms) == (write.confirmed, write.end_ms)

    async def test_feed_keyset_is_stable_with_ties(self, uow: Callable[[], UnitOfWork]) -> None:
        """Events tied on `at` (same run start, same media time, in several runs and streams)
        come in (at, id) order, newest first, and a keyset walk of any page size sees each
        event exactly once."""
        async with uow() as u:
            s1, s2 = stream(), stream()
            await u.streams.add(s1)
            await u.streams.add(s2)
            runs = [run(s1.id), run(s1.id), run(s2.id), run(s2.id, started_at=T0 + timedelta(seconds=1))]
            for r in runs:
                await u.runs.add(r)
            ids: list[str] = []
            for r in runs:
                for n in range(6):  # three media times, two events each
                    e = Event(
                        id=f"fe-{r.id}-{n}",
                        run_id=r.id,
                        ask_id=None,
                        kind=EventKind.ALERT,
                        start_ms=(n // 2) * 500,
                    )
                    await u.events.add(e)
                    ids.append(e.id)
            await u.commit()
        async with uow() as u:
            everything = await u.events.feed(limit=1000)
        at = {run_.id: run_.started_at for run_ in runs}
        keys = [(row_at, e.id) for e, _, row_at in everything]
        assert keys == sorted(keys, reverse=True)
        assert sorted(e.id for e, _, _ in everything) == sorted(ids)
        assert len({row_at for _, _, row_at in everything}) < len(everything)  # ties exist
        assert everything[0][2] == at[runs[3].id] + timedelta(milliseconds=1000)
        for size in (1, 2, 5, 7):
            seen: list[str] = []
            before: tuple[datetime, str] | None = None
            while True:
                async with uow() as u:
                    page = await u.events.feed(before=before, limit=size)
                assert len(page) <= size
                seen += [e.id for e, _, _ in page]
                if len(page) < size:
                    break
                before = (page[-1][2], page[-1][0].id)
            assert seen == [e.id for e, _, _ in everything], size
        async with uow() as u:
            only = await u.events.feed(stream_ids=[s1.id], limit=1000)
        assert {sid for _, sid, _ in only} == {s1.id}
        assert len(only) == 12

    async def test_frame_put_inserts_or_replaces(self, uow: Callable[[], UnitOfWork]) -> None:
        async with uow() as u:
            _, _, r = await self._seed_run(u)
            f = FrameRecord(id="fr1", run_id=r.id, t_media_ms=0, wall_time=T0, path="r/0.jpg")
            await u.frames.put(f)
            await u.frames.put(f)
            await u.commit()
        async with uow() as u:
            assert await u.frames.list_for_run(r.id) == [f]

    async def test_decision_needs_run(self, uow: Callable[[], UnitOfWork]) -> None:
        async with uow() as u:
            _, a, _ = await self._seed_run(u)
            with pytest.raises(NotFound):
                await u.decisions.add_many([decision("missing", a.id, 0)])

    async def test_events(self, uow: Callable[[], UnitOfWork]) -> None:
        async with uow() as u:
            _, a, r = await self._seed_run(u)
            e1 = Event(
                id=new_id(),
                run_id=r.id,
                ask_id=a.id,
                kind=EventKind.STATE_CHANGE,
                to_state="on",
                start_ms=500,
            )
            e2 = Event(id=new_id(), run_id=r.id, ask_id=None, kind=EventKind.ALERT, start_ms=100, end_ms=150)
            await u.events.add(e1)
            await u.events.add(e2)
            await u.commit()
        async with uow() as u:
            assert await u.events.list_for_run(r.id) == [e2, e1]
            assert await u.events.list_for_run(r.id, ask_id=a.id) == [e1]
            assert await u.events.list_for_run(r.id, start_ms=200, end_ms=1000) == [e1]
            acked = e1.model_copy(update={"acknowledged": True, "confirmed": True, "end_ms": 900})
            await u.events.put(acked)
            await u.commit()
        async with uow() as u:
            assert await u.events.get(e1.id) == acked
            assert await u.events.get("missing") is None
            with pytest.raises(NotFound):
                await u.events.acknowledge("missing")
            with pytest.raises(Conflict):
                await u.events.add(e2)

    async def test_frames(self, uow: Callable[[], UnitOfWork]) -> None:
        async with uow() as u:
            _, _, r = await self._seed_run(u)
            f2 = FrameRecord(id=new_id(), run_id=r.id, t_media_ms=2000, wall_time=T0, path="r/2000.jpg")
            f1 = FrameRecord(
                id=new_id(),
                run_id=r.id,
                t_media_ms=1000,
                wall_time=T0,
                path="r/1000.jpg",
                phash="ffffffffffffffff",
                embedding=[0.5, -0.25, 0.125],
            )
            await u.frames.add(f2)
            await u.frames.add(f1)
            await u.commit()
        async with uow() as u:
            assert await u.frames.list_for_run(r.id) == [f1, f2]
            assert await u.frames.get(f1.id) == f1
            await u.frames.delete(f2.id)
            await u.commit()
        async with uow() as u:
            assert await u.frames.list_for_run(r.id) == [f1]
            with pytest.raises(NotFound):
                await u.frames.delete(f2.id)

    async def test_localizations(self, uow: Callable[[], UnitOfWork]) -> None:
        async with uow() as u:
            _, a, r = await self._seed_run(u)
            rows = [
                Localization(
                    id=new_id(),
                    run_id=r.id,
                    ask_id=a.id,
                    t_media_ms=t,
                    w=2,
                    h=2,
                    grid=bytes([0, 255, t % 256, 7]),
                    boxes=[(0.1, 0.2, 0.3, 0.4)],
                )
                for t in (300, 100, 200)
            ]
            for row in rows:
                await u.localizations.add(row)
            await u.commit()
        async with uow() as u:
            got = await u.localizations.list_for_run(r.id)
            assert [x.t_media_ms for x in got] == [100, 200, 300]
            assert {x.id for x in got} == {x.id for x in rows}
            assert got[0] == rows[1]
            assert len(await u.localizations.list_for_run(r.id, ask_id=a.id, start_ms=150, end_ms=300)) == 1
            after = (got[0].t_media_ms, got[0].ask_id, got[0].id)
            assert await u.localizations.list_for_run(r.id, after=after, limit=1) == [got[1]]

    async def test_localization_tracks_and_count_round_trip(self, uow: Callable[[], UnitOfWork]) -> None:
        async with uow() as u:
            _, a, r = await self._seed_run(u)
            row = Localization(
                id=new_id(),
                run_id=r.id,
                ask_id=a.id,
                t_media_ms=400,
                w=1,
                h=1,
                grid=b"\x00",
                boxes=[(0.1, 0.2, 0.3, 0.4), (0.5, 0.5, 0.6, 0.7)],
                tracks=[
                    TrackBox(id=3, box=(0.1, 0.2, 0.3, 0.4), score=0.81),
                    TrackBox(id=7, box=(0.5, 0.5, 0.6, 0.7), score=0.4),
                ],
                count=2,
            )
            plain = row.model_copy(update={"id": new_id(), "t_media_ms": 500, "tracks": [], "count": None})
            await u.localizations.add(row)
            await u.localizations.add(plain)
            await u.commit()
        async with uow() as u:
            got = await u.localizations.list_for_run(r.id)
        assert got == [row, plain]

    async def test_delete_run_cascades(self, uow: Callable[[], UnitOfWork]) -> None:
        async with uow() as u:
            _, a, r = await self._seed_run(u)
            await u.decisions.add_many([decision(r.id, a.id, 0)])
            await u.events.add(
                Event(id="ev-" + r.id, run_id=r.id, ask_id=a.id, kind=EventKind.ALERT, start_ms=0)
            )
            await u.frames.add(
                FrameRecord(id="fr-" + r.id, run_id=r.id, t_media_ms=0, wall_time=T0, path="p")
            )
            await u.commit()
        async with uow() as u:
            await u.runs.delete(r.id)
            await u.commit()
        async with uow() as u:
            assert await u.runs.get(r.id) is None
            assert await u.decisions.in_range(r.id) == []
            assert await u.events.get("ev-" + r.id) is None
            assert await u.frames.get("fr-" + r.id) is None

    async def test_delete_stream_cascades(self, uow: Callable[[], UnitOfWork]) -> None:
        async with uow() as u:
            s, a, r = await self._seed_run(u)
            n = note(s.id, "a cat")
            await u.notes.add(n)
            await u.decisions.add_many([decision(r.id, a.id, 0)])
            await u.commit()
        async with uow() as u:
            await u.streams.delete(s.id)
            await u.commit()
        async with uow() as u:
            assert await u.asks.get(a.id) is None
            assert await u.runs.get(r.id) is None
            assert await u.notes.get(n.id) is None
            assert await u.decisions.in_range(r.id) == []

    # -- timeline reads for the API (paging, downsampling, nearest frame) ---------------

    async def test_decision_pages_follow_the_keyset(self, uow: Callable[[], UnitOfWork]) -> None:
        async with uow() as u:
            s, a, r = await self._seed_run(u)
            b = ask(s.id, position=1)
            await u.asks.add(b)
            rows = [decision(r.id, x.id, t) for t in range(0, 2000, 200) for x in (a, b)]
            await u.decisions.add_many(rows)
            await u.commit()
        expected = sorted(rows, key=lambda d: (d.t_media_ms, d.ask_id))
        async with uow() as u:
            got: list[Decision] = []
            after: tuple[int, str] | None = None
            while True:
                page = await u.decisions.page(r.id, after=after, limit=3)
                got += page
                if len(page) < 3:
                    break
                after = (page[-1].t_media_ms, page[-1].ask_id)
            assert got == expected
            one = await u.decisions.page(r.id, ask_id=b.id, start_ms=400, end_ms=1000, limit=10)
            assert [(d.t_media_ms, d.ask_id) for d in one] == [(t, b.id) for t in (400, 600, 800)]
            assert await u.decisions.page(r.id, after=(1800, max(a.id, b.id)), limit=5) == []

    async def test_decision_span(self, uow: Callable[[], UnitOfWork]) -> None:
        async with uow() as u:
            _, a, r = await self._seed_run(u)
            assert await u.decisions.span(r.id) is None
            await u.decisions.add_many([decision(r.id, a.id, t) for t in (400, 200, 1800)])
            await u.commit()
        async with uow() as u:
            assert await u.decisions.span(r.id) == (200, 1800)

    async def test_decision_buckets_summarise_each_ask(self, uow: Callable[[], UnitOfWork]) -> None:
        async with uow() as u:
            s, a, r = await self._seed_run(u)
            b = ask(s.id, position=1)
            await u.asks.add(b)
            rows = [
                # bucket 0 of ask a: yes, yes, no -> yes; one carried
                decision(r.id, a.id, 0, answer="yes", confidence=0.9, state="on"),
                decision(r.id, a.id, 200, answer="yes", confidence=0.7, state="on", carried=True),
                decision(
                    r.id, a.id, 400, answer="no", confidence=0.8, probs={"yes": 0.2, "no": 0.8}, state="on"
                ),
                # bucket 1 of ask a: one abstention and a tie no/yes -> "yes" (not all clear);
                # one beat on -> the bucket is on
                decision(r.id, a.id, 1000, answer=None, confidence=0.3, probs={}, state="on"),
                decision(r.id, a.id, 1200, answer="yes", confidence=0.6, state="off"),
                decision(
                    r.id, a.id, 1400, answer="no", confidence=0.9, probs={"yes": 0.1, "no": 0.9}, state="off"
                ),
                # bucket 0 of ask b: only abstentions
                decision(r.id, b.id, 600, answer=None, confidence=0.1, probs={}, state=None),
                # outside the range
                decision(r.id, a.id, 2000, answer="yes"),
            ]
            await u.decisions.add_many(rows)
            await u.commit()
        async with uow() as u:
            got = await u.decisions.buckets(r.id, bucket_ms=1000, start_ms=0, end_ms=2000)
            assert [(x.start_ms, x.ask_id) for x in got] == sorted([(0, a.id), (0, b.id), (1000, a.id)])
            by = {(x.start_ms, x.ask_id): x for x in got}
            first = by[(0, a.id)]
            assert (first.answer, first.state, first.count, first.carried, first.abstained) == (
                "yes",
                "on",
                3,
                True,
                False,
            )
            assert (first.first_ms, first.last_ms) == (0, 400)
            assert first.confidence == pytest.approx(0.8)
            second = by[(1000, a.id)]
            assert (second.answer, second.state, second.count, second.abstained) == ("yes", "on", 3, True)
            assert second.confidence == pytest.approx(0.6)
            only_abstained = by[(0, b.id)]
            assert (only_abstained.answer, only_abstained.state, only_abstained.abstained) == (
                None,
                None,
                True,
            )
            just_b = await u.decisions.buckets(r.id, bucket_ms=500, ask_id=b.id, start_ms=100)
            assert [(x.start_ms, x.first_ms) for x in just_b] == [(600, 600)]

    async def test_zoomed_out_buckets_lean_to_on_and_show_abstentions(
        self, uow: Callable[[], UnitOfWork]
    ) -> None:
        """Phase 2 review L14: a zoomed-out ribbon must not hide short ON periods or a
        bucket that is mostly abstentions (both used to read as "all clear")."""
        async with uow() as u:
            _, a, r = await self._seed_run(u)
            no = {"probs": {"yes": 0.1, "no": 0.9}}
            rows = [
                # bucket 0: a one-beat event in a two-beat bucket: tie on/off, yes/no
                decision(r.id, a.id, 0, answer="no", state="off", **no),
                decision(r.id, a.id, 200, answer="yes", state="on"),
                # bucket 1: nine abstentions and one yes
                *(decision(r.id, a.id, 1000 + 50 * i, answer=None, probs={}, state="off") for i in range(9)),
                decision(r.id, a.id, 1450, answer="yes", state="off"),
                # bucket 2: three off, one on
                *(decision(r.id, a.id, 2000 + 100 * i, answer="no", state="off", **no) for i in range(3)),
                decision(r.id, a.id, 2300, answer="yes", state="on"),
            ]
            await u.decisions.add_many(rows)
            await u.commit()
        async with uow() as u:
            got = {x.start_ms: x for x in await u.decisions.buckets(r.id, bucket_ms=1000)}
            assert (got[0].answer, got[0].state) == ("yes", "on")
            assert (got[1000].answer, got[1000].abstained) == (None, True)  # mostly "cannot tell"
            assert (got[2000].answer, got[2000].state) == ("no", "on")  # any beat on: drawn on

    async def test_event_pages_follow_the_keyset(self, uow: Callable[[], UnitOfWork]) -> None:
        async with uow() as u:
            _, a, r = await self._seed_run(u)
            events = [
                Event(id=f"e{i:02d}", run_id=r.id, ask_id=a.id, kind=EventKind.STATE_CHANGE, start_ms=t)
                for i, t in enumerate((0, 0, 500, 900, 900, 1500))
            ]
            for e in reversed(events):
                await u.events.add(e)
            await u.commit()
        async with uow() as u:
            first = await u.events.page(r.id, limit=4)
            assert [e.id for e in first] == ["e00", "e01", "e02", "e03"]
            rest = await u.events.page(r.id, after=(first[-1].start_ms, first[-1].id), limit=4)
            assert [e.id for e in rest] == ["e04", "e05"]
            window = await u.events.page(r.id, ask_id=a.id, start_ms=500, end_ms=1500, limit=10)
            assert [e.id for e in window] == ["e02", "e03", "e04"]

    async def test_newest_changes_and_alert_of_an_ask(self, uow: Callable[[], UnitOfWork]) -> None:
        async with uow() as u:
            s, a, r = await self._seed_run(u)
            other = run(s.id)
            await u.runs.add(other)

            async def put(id_: str, start_ms: int, state: str | None = "on", **kw: Any) -> None:
                values = {"run_id": r.id, "ask_id": a.id, "kind": EventKind.STATE_CHANGE} | kw
                await u.events.put(Event(id=id_, to_state=state, start_ms=start_ms, **values))

            await put("c1", 100)
            await put("c2", 200, "off", confirmed=True)
            await put("c3a", 300, "unknown")
            await put("c3b", 300)  # a tie: by id
            await put("rejected", 400, confirmed=False)
            await put("nameless", 500, None)
            await put("elsewhere", 600, run_id=other.id)
            await put("nobody", 600, ask_id=None)
            await put("al1", 100, kind=EventKind.ALERT)
            await put("al2", 300, "yes", kind=EventKind.ALERT)
            await u.commit()
        async with uow() as u:
            e = u.events
            assert [x.id for x in await e.newest_changes(r.id, a.id, limit=9)] == ["c3b", "c3a", "c2", "c1"]
            assert [x.id for x in await e.newest_changes(r.id, a.id, limit=2)] == ["c3b", "c3a"]
            assert await e.newest_changes("none", a.id, limit=9) == []
            assert await e.newest_alert(r.id, a.id) == await e.get("al2")
            assert await e.newest_alert(r.id, a.id, start_ms=300) == await e.get("al2")
            assert await e.newest_alert(r.id, a.id, start_ms=301) is None
            assert await e.newest_alert(other.id, a.id) is None

    async def test_nearest_frame(self, uow: Callable[[], UnitOfWork]) -> None:
        async with uow() as u:
            _, _, r = await self._seed_run(u)
            assert await u.frames.nearest(r.id, 1000) is None
            frames = {
                t: FrameRecord(id=new_id(), run_id=r.id, t_media_ms=t, wall_time=T0, path=f"r/{t}.jpg")
                for t in (1000, 2000, 5000)
            }
            for f in frames.values():
                await u.frames.add(f)
            await u.commit()
        async with uow() as u:
            assert await u.frames.nearest(r.id, 0) == frames[1000]
            assert await u.frames.nearest(r.id, 1400) == frames[1000]
            assert await u.frames.nearest(r.id, 1500) == frames[1000]  # a tie goes to the earlier frame
            assert await u.frames.nearest(r.id, 1600) == frames[2000]
            assert await u.frames.nearest(r.id, 99_000) == frames[5000]
            assert await u.frames.nearest("other", 1000) is None

    async def test_uploads(self, uow: Callable[[], UnitOfWork]) -> None:
        up = Upload(
            id=new_id(),
            original_name="clip.mp4",
            stored_name="0" * 32 + ".video",
            size_bytes=1234,
            format_name="mov,mp4,m4a,3gp,3g2,mj2",
            video_codec="mpeg4",
            width=320,
            height=240,
            duration_ms=8000,
            created_at=T0,
        )
        async with uow() as u:
            await u.uploads.add(up)  # not attached to a stream yet
            s = stream(kind=StreamKind.FILE, uri="/data/uploads/x.video")
            await u.streams.add(s)
            await u.commit()
        async with uow() as u:
            assert await u.uploads.get(up.id) == up
            assert await u.uploads.get_for_stream(s.id) is None
            with pytest.raises(Conflict):
                await u.uploads.add(up)
        async with uow() as u:
            with pytest.raises(NotFound):
                await u.uploads.attach("missing", s.id)
        async with uow() as u:
            with pytest.raises(NotFound):
                await u.uploads.attach(up.id, "missing")
        async with uow() as u:
            await u.uploads.attach(up.id, s.id)
            await u.commit()
        async with uow() as u:
            attached = up.model_copy(update={"stream_id": s.id})
            assert await u.uploads.get_for_stream(s.id) == attached
            assert await u.uploads.get(up.id) == attached
            with pytest.raises(Conflict):
                await u.uploads.attach(up.id, s.id)
        orphan = {"id": new_id(), "stream_id": "missing", "stored_name": "1" * 32 + ".video"}
        async with uow() as u:
            with pytest.raises(NotFound):
                await u.uploads.add(up.model_copy(update=orphan))
        async with uow() as u:
            await u.streams.delete(s.id)
            await u.commit()
        async with uow() as u:
            assert await u.uploads.get(up.id) is None  # deleted with its stream

    # -- memory notes ------------------------------------------------------------------

    async def test_notes_crud_and_levels(self, uow: Callable[[], UnitOfWork]) -> None:
        s = stream()
        n0 = note(
            s.id, "a delivery van stops", start_ms=5000, end_ms=6000, entities=["van"], embedding=unit(0.1)
        )
        n1 = note(s.id, "quiet morning summary", level=1, start_ms=0, end_ms=60000)
        async with uow() as u:
            await u.streams.add(s)
            await u.notes.add(n0)
            await u.notes.add(n1)
            await u.commit()
        async with uow() as u:
            assert await u.notes.get(n0.id) == n0
            assert await u.notes.list_for_stream(s.id) == [n1, n0]
            assert await u.notes.list_for_stream(s.id, level=1) == [n1]
            await u.notes.delete(n1.id)
            await u.commit()
        async with uow() as u:
            assert await u.notes.list_for_stream(s.id) == [n0]
            with pytest.raises(NotFound):
                await u.notes.delete(n1.id)
            with pytest.raises(NotFound):
                await u.notes.add(note("missing", "x"))

    async def test_notes_text_search(self, uow: Callable[[], UnitOfWork]) -> None:
        s1, s2 = stream(), stream(name="Yard")
        van = note(s1.id, "A delivery van stops at the gate")
        cat = note(s1.id, "A cat walks across the yard")
        van2 = note(s2.id, "Another delivery van leaves")
        async with uow() as u:
            for x in (s1, s2):
                await u.streams.add(x)
            for n in (van, cat, van2):
                await u.notes.add(n)
            await u.commit()
        async with uow() as u:
            assert {n.id for n in await u.notes.search_text("delivery van")} == {van.id, van2.id}
            assert await u.notes.search_text("delivery van", stream_id=s1.id) == [van]
            assert await u.notes.search_text("cat") == [cat]
            assert await u.notes.search_text("Cat YARD") == [cat]
            assert await u.notes.search_text("giraffe") == []
            assert len(await u.notes.search_text("delivery", limit=1)) == 1

    async def test_notes_vector_search(self, uow: Callable[[], UnitOfWork]) -> None:
        s = stream()
        near = note(s.id, "near", embedding=unit(0.1))
        far = note(s.id, "far", embedding=unit(2.9))
        bare = note(s.id, "no embedding")
        async with uow() as u:
            await u.streams.add(s)
            for n in (far, near, bare):
                await u.notes.add(n)
            await u.commit()
        async with uow() as u:
            got = await u.notes.search_vector(unit(0.1))
            assert [n.id for n, _ in got] == [near.id, far.id]
            assert got[0][1] == pytest.approx(0.0, abs=1e-5)
            assert got[0][1] < got[1][1]
            assert len(await u.notes.search_vector(unit(0.1), limit=1)) == 1
            assert await u.notes.search_vector(unit(0.1), stream_id="other") == []

    # -- uploads -----------------------------------------------------------------------

    async def test_deleting_an_upload_row(self, uow: Callable[[], UnitOfWork]) -> None:
        up = Upload(
            id=new_id(), original_name="r.mp4", stored_name=f"{new_id()}.video", size_bytes=1,
            format_name="mov", created_at=T0,
        )  # fmt: skip
        async with uow() as u:
            await u.uploads.add(up)
            await u.commit()
        async with uow() as u:
            await u.uploads.delete(up.id)
            with pytest.raises(NotFound):
                await u.uploads.delete(up.id)
            await u.commit()
        async with uow() as u:
            assert await u.uploads.get(up.id) is None

    # -- users, sessions, tokens -------------------------------------------------------

    async def test_users(self, uow: Callable[[], UnitOfWork]) -> None:
        u1 = user()
        async with uow() as u:
            assert await u.users.count() == 0
            await u.users.add(u1)
            with pytest.raises(Conflict):
                await u.users.add(user())  # same username
            with pytest.raises(Conflict):
                await u.users.add(user(username="second"))  # a second admin
            await u.commit()
        async with uow() as u:
            assert await u.users.count() == 1
            assert await u.users.get(u1.id) == u1
            assert await u.users.get_by_username("admin") == u1
            assert await u.users.get_by_username("nobody") is None
            changed = u1.model_copy(update={"password_hash": "$argon2id$y"})
            await u.users.update(changed)
            await u.commit()
        async with uow() as u:
            assert await u.users.get(u1.id) == changed
            with pytest.raises(NotFound):
                await u.users.update(user(username="ghost"))

    async def test_sessions(self, uow: Callable[[], UnitOfWork]) -> None:
        u1 = user()
        live = Session(
            id="a" * 64,
            user_id=u1.id,
            created_at=T0,
            expires_at=T0 + timedelta(days=1),
            last_seen_at=T0,
            ip="203.0.113.1",
        )
        old = Session(
            id="b" * 64, user_id=u1.id, created_at=T0, expires_at=T0 - timedelta(seconds=1), last_seen_at=T0
        )
        async with uow() as u:
            await u.users.add(u1)
            await u.sessions.add(live)
            await u.sessions.add(old)
            with pytest.raises(NotFound):
                await u.sessions.add(old.model_copy(update={"id": "c" * 64, "user_id": "missing"}))
            await u.commit()
        async with uow() as u:
            assert await u.sessions.get(live.id) == live
            seen = live.model_copy(update={"last_seen_at": T0 + timedelta(minutes=1)})
            await u.sessions.update(seen)
            assert await u.sessions.delete_expired(T0) == 1
            await u.commit()
        async with uow() as u:
            assert await u.sessions.get(old.id) is None
            assert await u.sessions.get(live.id) == seen
            await u.sessions.delete("unknown")  # idempotent
            assert await u.sessions.delete_for_user(u1.id) == 1
            await u.commit()
        async with uow() as u:
            assert await u.sessions.get(live.id) is None
            with pytest.raises(NotFound):
                await u.sessions.update(seen)

    async def test_tokens(self, uow: Callable[[], UnitOfWork]) -> None:
        u1 = user()
        t1 = ApiToken(
            id=new_id(), user_id=u1.id, name="ci", token_hash="h1", prefix="osp_aaaa", created_at=T0
        )
        t2 = ApiToken(
            id=new_id(),
            user_id=u1.id,
            name="grafana",
            token_hash="h2",
            prefix="osp_bbbb",
            created_at=T0 + timedelta(seconds=1),
            expires_at=T0 + timedelta(days=30),
        )
        async with uow() as u:
            await u.users.add(u1)
            await u.tokens.add(t1)
            await u.tokens.add(t2)
            with pytest.raises(Conflict):
                await u.tokens.add(t1.model_copy(update={"id": new_id()}))  # same hash
            await u.commit()
        async with uow() as u:
            assert await u.tokens.list_for_user(u1.id) == [t1, t2]
            assert await u.tokens.get_by_hash("h2") == t2
            assert await u.tokens.get_by_hash("nope") is None
            used = t1.model_copy(update={"last_used_at": T0, "name": "ci-2"})
            await u.tokens.update(used)
            await u.tokens.delete(t2.id)
            await u.commit()
        async with uow() as u:
            assert await u.tokens.get(t1.id) == used
            assert await u.tokens.list_for_user(u1.id) == [used]
            with pytest.raises(NotFound):
                await u.tokens.delete(t2.id)
            with pytest.raises(NotFound):
                await u.tokens.update(t2)

    # -- camera templates ----------------------------------------------------------------

    async def test_camera_templates(self, uow: Callable[[], UnitOfWork]) -> None:
        def template(name: str) -> CameraTemplate:
            return CameraTemplate(
                id=new_id(),
                name=name,
                description="d",
                asks=[TemplateAsk(question="Is the door open?", spec=SPEC)],
                created_at=T0,
                updated_at=T0,
            )

        b, a = template("Back door"), template("Alley")
        async with uow() as u:
            await u.camera_templates.add(b)
            await u.camera_templates.add(a)
            with pytest.raises(Conflict):  # same name once case and spacing are ignored
                await u.camera_templates.add(template("  back   DOOR"))
            await u.commit()
        async with uow() as u:
            assert await u.camera_templates.list_all() == [a, b]
            assert await u.camera_templates.get(b.id) == b
            assert await u.camera_templates.get("missing") is None
            assert await u.camera_templates.count() == 2
            renamed = b.model_copy(update={"name": "Back gate", "updated_at": T0 + timedelta(hours=1)})
            await u.camera_templates.update(renamed)
            with pytest.raises(Conflict):
                await u.camera_templates.update(renamed.model_copy(update={"name": "ALLEY"}))
            with pytest.raises(NotFound):
                await u.camera_templates.update(template("Nope"))
            await u.commit()
        async with uow() as u:
            assert [t.name for t in await u.camera_templates.list_all()] == ["Alley", "Back gate"]
            assert (await u.camera_templates.get(b.id) or a).asks[0].spec == SPEC
            await u.camera_templates.delete(a.id)
            with pytest.raises(NotFound):
                await u.camera_templates.delete(a.id)
            await u.commit()
        async with uow() as u:
            assert await u.camera_templates.count() == 1
            await u.camera_templates.add(template("Rolled back"))
        async with uow() as u:  # not committed: gone
            assert await u.camera_templates.count() == 1

    # -- webhooks and outbox -----------------------------------------------------------

    async def test_webhooks_and_outbox(self, uow: Callable[[], UnitOfWork]) -> None:
        w = Webhook(
            id=new_id(),
            name="ops",
            url="https://hooks.example/x",
            secret="k3y",
            events=["alert"],
            created_at=T0,
        )
        due_late = OutboxItem(
            id=new_id(),
            webhook_id=w.id,
            payload={"n": 2},
            next_attempt_at=T0 + timedelta(seconds=5),
            created_at=T0,
        )
        due_early = OutboxItem(
            id=new_id(), webhook_id=w.id, payload={"n": 1}, next_attempt_at=T0, created_at=T0
        )
        future = OutboxItem(
            id=new_id(),
            webhook_id=w.id,
            payload={"n": 3},
            next_attempt_at=T0 + timedelta(hours=1),
            created_at=T0,
        )
        async with uow() as u:
            await u.webhooks.add(w)
            for item in (due_late, due_early, future):
                await u.outbox.enqueue(item)
            with pytest.raises(NotFound):
                await u.outbox.enqueue(future.model_copy(update={"id": new_id(), "webhook_id": "missing"}))
            await u.commit()
        async with uow() as u:
            assert await u.webhooks.list_all() == [w]
            assert await u.webhooks.get(w.id) == w
            now = T0 + timedelta(seconds=10)
            assert await u.outbox.due(now) == [due_early, due_late]
            assert await u.outbox.due(now, limit=1) == [due_early]
            sent = due_early.model_copy(
                update={"status": OutboxStatus.DELIVERED, "attempts": 1, "delivered_at": now}
            )
            await u.outbox.update(sent)
            await u.commit()
        async with uow() as u:
            assert await u.outbox.get(due_early.id) == sent
            assert await u.outbox.due(T0 + timedelta(seconds=10)) == [due_late]
            off = w.model_copy(update={"enabled": False, "secret": "n3w"})
            await u.webhooks.update(off)
            await u.commit()
        async with uow() as u:
            assert await u.webhooks.get(w.id) == off
            await u.webhooks.delete(w.id)
            await u.commit()
        async with uow() as u:
            assert await u.outbox.get(due_late.id) is None  # cascades
            with pytest.raises(NotFound):
                await u.webhooks.delete(w.id)
            with pytest.raises(NotFound):
                await u.webhooks.update(w)
            with pytest.raises(NotFound):
                await u.outbox.update(sent)

    # -- settings and audit ------------------------------------------------------------

    async def test_settings(self, uow: Callable[[], UnitOfWork]) -> None:
        async with uow() as u:
            assert await u.settings.get("theme") is None
            await u.settings.set("theme", "dark")
            await u.settings.set("limits", {"max_streams": 4, "nested": [1, 2.5, None, True]})
            await u.settings.set("theme", "light")
            await u.commit()
        async with uow() as u:
            assert await u.settings.get("theme") == "light"
            assert await u.settings.all() == {
                "theme": "light",
                "limits": {"max_streams": 4, "nested": [1, 2.5, None, True]},
            }
            await u.settings.delete("theme")
            await u.settings.delete("unknown")
            await u.commit()
        async with uow() as u:
            assert await u.settings.all() == {"limits": {"max_streams": 4, "nested": [1, 2.5, None, True]}}

    async def test_audit_log(self, uow: Callable[[], UnitOfWork]) -> None:
        entries = [
            AuditEntry(
                id=new_id(), at=T0 + timedelta(seconds=i), action=action, ip="203.0.113.2", detail={"i": i}
            )
            for i, action in enumerate(["auth.login_failed", "auth.login", "token.create"])
        ]
        async with uow() as u:
            for e in entries:
                await u.audit.add(e)
            await u.commit()
        async with uow() as u:
            assert await u.audit.list_recent() == entries[::-1]
            assert await u.audit.list_recent(action="auth.login") == [entries[1]]
            assert await u.audit.list_recent(limit=1) == [entries[2]]
            assert await u.audit.delete_before(T0 + timedelta(seconds=2)) == 2  # retention
            await u.commit()
        async with uow() as u:
            assert await u.audit.list_recent() == [entries[2]]
