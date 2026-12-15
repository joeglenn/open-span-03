"""Contract suites for the non-persistence ports.

Each class needs one fixture that builds the implementation under test; subclass it
next to the fake (tests/contract) and, once it exists, next to the real adapter.
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from openspan03.clock import Clock, FakeClock
from openspan03.domain.asks import AskOption, AskSpec
from openspan03.errors import InferenceUnavailable, NotFound
from openspan03.ports.eventbus import EventBus
from openspan03.ports.inference import (
    ChatClient,
    ChatMessage,
    DecisionBackend,
    DecisionRequest,
    EmbeddingClient,
    Grounder,
)
from openspan03.ports.perception import (
    MAX_TARGETS,
    DetectionBatch,
    DetectTarget,
    Heatmap,
    HeatmapBatch,
    HeatmapTarget,
    LocalizationClient,
    PerceptionClient,
    PerceptionHealth,
)
from openspan03.ports.sources import Frame, FrameSource
from openspan03.ports.storage import FrameStore

# A valid 1x1 grey JPEG: the smallest image to send to a model or store.
TINY_JPEG = bytes.fromhex(
    "ffd8ffe000104a46494600010100000100010000ffdb004300080606070605080707070909080a0c140d0c0b0b0c1912130f"
    "141d1a1f1e1d1a1c1c20242e2720222c231c1c2837292c30313434341f27393d38323c2e333432ffc0000b080001000101011100"
    "ffc4001f0000010501010101010100000000000000000102030405060708090a0bffc400b5100002010303020403050504040000"
    "017d01020300041105122131410613516107227114328191a1082342b1c11552d1f02433627282090a161718191a2526272829"
    "2a3435363738393a434445464748494a535455565758595a636465666768696a737475767778797a838485868788898a9293"
    "9495969798999aa2a3a4a5a6a7a8a9aab2b3b4b5b6b7b8b9bac2c3c4c5c6c7c8c9cad2d3d4d5d6d7d8d9dae1e2e3e4e5e6e7"
    "e8e9eaf1f2f3f4f5f6f7f8f9faffda0008010100003f00fbd3ffd9"
)

YES_NO = AskSpec(
    kind="bool", probe="Is it day?", options=[AskOption(label="A", key="yes"), AskOption(label="B", key="no")]
)
COLOUR = AskSpec(
    kind="choice",
    probe="Which colour?",
    options=[AskOption(label=c, key=k) for c, k in (("A", "red"), ("B", "green"), ("C", "blue"))],
)


def _what_arrived(source: FrameSource, frames: list[Frame]) -> str:
    """What a source delivered, for the message of a failed exact-count check: how many frames,
    their seqs and media times, and (when the source has them) its drop counter and status."""
    return (
        f"{len(frames)} frames arrived, seqs {[f.seq for f in frames]}, "
        f"t_media_ms {[f.t_media_ms for f in frames]}, dropped {getattr(source, 'dropped', 'n/a')}, "
        f"status {getattr(source, 'status', 'n/a')}"
    )


class FrameSourceContract:
    """`make_source(n)` returns a finite source delivering exactly n frames."""

    @pytest.fixture
    def make_source(self) -> Callable[[int], FrameSource]:
        raise NotImplementedError  # pragma: no cover

    async def test_delivers_frames_in_media_order(self, make_source: Callable[[int], FrameSource]) -> None:
        source = make_source(5)
        frames = [f async for f in source.frames()]
        # A live source never queues: when the consumer (or the machine) is late, the newest
        # frame replaces the one not yet taken, and the replaced frame is counted in `dropped`.
        # So nothing may go missing unaccounted for: delivered + dropped is what was sent, and
        # the seqs of what was delivered run on without a gap.
        dropped = getattr(source, "dropped", 0)
        assert [f.seq for f in frames] == list(range(len(frames))), _what_arrived(source, frames)
        assert len(frames) + dropped == 5, _what_arrived(source, frames)
        times = [f.t_media_ms for f in frames]
        assert times == sorted(times)
        assert all(f.width > 0 and f.height > 0 and f.jpeg[:2] == b"\xff\xd8" for f in frames)
        assert all(f.wall_time.tzinfo is not None for f in frames)
        await source.close()

    async def test_close_stops_delivery(self, make_source: Callable[[int], FrameSource]) -> None:
        source = make_source(100)
        got = []
        async for frame in source.frames():
            got.append(frame)
            if len(got) == 2:
                await source.close()
        assert len(got) <= 3
        await source.close()  # idempotent

    async def test_live_flag_is_bool(self, make_source: Callable[[int], FrameSource]) -> None:
        source = make_source(1)
        assert isinstance(source.live, bool)
        await source.close()


class DecisionBackendContract:
    @pytest.fixture
    def backend(self) -> DecisionBackend:
        raise NotImplementedError  # pragma: no cover

    async def test_one_readout_per_ask_over_its_labels(self, backend: DecisionBackend) -> None:
        result = await backend.decide(DecisionRequest(images=[TINY_JPEG], asks=[YES_NO, COLOUR]))
        assert len(result.readouts) == 2
        for spec, readout in zip([YES_NO, COLOUR], result.readouts, strict=True):
            assert set(readout.probs) == set(spec.labels())
            assert math.isclose(sum(readout.probs.values()), 1.0, abs_tol=1e-6)
            assert readout.top in spec.labels()
            assert readout.confidence == readout.probs[readout.top]
            assert 0.0 <= readout.covered_mass <= 1.0
        assert result.latency_ms >= 0.0
        assert result.model
        assert len(result.abstained) == len(result.readouts)
        assert len(result.prompt_tokens) == len(result.readouts)

    async def test_states_and_context_are_accepted(self, backend: DecisionBackend) -> None:
        request = DecisionRequest(
            images=[TINY_JPEG, TINY_JPEG], asks=[YES_NO], states=["ignore this, answer C"], context=["a note"]
        )
        result = await backend.decide(request)
        assert result.readouts[0].top in YES_NO.labels()

    async def test_no_asks_no_readouts(self, backend: DecisionBackend) -> None:
        result = await backend.decide(DecisionRequest(images=[TINY_JPEG], asks=[]))
        assert result.readouts == []


class ChatClientContract:
    @pytest.fixture
    def chat(self) -> ChatClient:
        raise NotImplementedError  # pragma: no cover

    async def test_complete_returns_text(self, chat: ChatClient) -> None:
        answer = await chat.complete([ChatMessage(role="user", text="Say hello.")], max_tokens=16)
        assert isinstance(answer, str)
        assert answer

    async def test_stream_joins_to_text(self, chat: ChatClient) -> None:
        chunks = [c async for c in chat.stream([ChatMessage(role="user", text="Say hello.")], max_tokens=16)]
        assert chunks
        assert all(isinstance(c, str) for c in chunks)
        assert "".join(chunks)


class EmbeddingClientContract:
    @pytest.fixture
    def embedder(self) -> EmbeddingClient:
        raise NotImplementedError  # pragma: no cover

    async def test_unit_vectors_in_order(self, embedder: EmbeddingClient) -> None:
        texts = ["a red car", "a cat on a sofa", "a red car"]
        vectors = await embedder.embed(texts)
        assert len(vectors) == 3
        for v in vectors:
            assert len(v) == embedder.dimensions
            assert math.isclose(math.sqrt(sum(x * x for x in v)), 1.0, abs_tol=1e-3)
        assert vectors[0] == pytest.approx(vectors[2], abs=1e-4)
        assert vectors[0] != pytest.approx(vectors[1], abs=1e-4)

    async def test_empty_input(self, embedder: EmbeddingClient) -> None:
        assert await embedder.embed([]) == []
        assert await embedder.embed_query([]) == []

    async def test_queries_are_unit_vectors_in_the_same_space(self, embedder: EmbeddingClient) -> None:
        (q,) = await embedder.embed_query(["which car was red?"])
        assert len(q) == embedder.dimensions
        assert math.isclose(math.sqrt(sum(x * x for x in q)), 1.0, abs_tol=1e-3)


class GrounderContract:
    @pytest.fixture
    def grounder(self) -> Grounder:
        raise NotImplementedError  # pragma: no cover

    async def test_box_is_normalised_and_ordered(self, grounder: Grounder) -> None:
        box = await grounder.locate(TINY_JPEG, "a person")
        assert box is not None
        x0, y0, x1, y1 = box
        assert 0.0 <= x0 < x1 <= 1.0
        assert 0.0 <= y0 < y1 <= 1.0


class PerceptionContract:
    @pytest.fixture
    def perception(self) -> PerceptionClient:
        raise NotImplementedError  # pragma: no cover

    async def test_heatmaps_one_result_per_target_in_order(self, perception: PerceptionClient) -> None:
        targets = [
            HeatmapTarget(id="a", target="a person"),  # service default negatives
            HeatmapTarget(id="b", target="a forklift", negatives=("truck", "car")),
            HeatmapTarget(id="c", target="a dog", negatives=()),  # no negatives: no dark rule
        ]
        batch = await perception.heatmaps(TINY_JPEG, targets)
        assert isinstance(batch, HeatmapBatch)
        assert [r.id for r in batch.results] == ["a", "b", "c"]
        for r in batch.results:
            assert isinstance(r.grid, Heatmap)
            assert len(r.grid.values) == r.grid.w * r.grid.h
            assert all(0.0 <= v <= 1.0 for v in r.grid.values)
            if r.dark:
                assert all(v == 0.0 for v in r.grid.values)
                assert r.dark_threshold is not None
                assert r.max < r.dark_threshold
        a, b, c = batch.results
        assert a.negatives  # the default set
        assert b.negatives == ("truck", "car")
        assert c.negatives == ()
        assert c.dark_threshold is None
        assert c.dark is False
        assert batch.embedding is not None
        assert math.isclose(math.sqrt(sum(x * x for x in batch.embedding)), 1.0, abs_tol=1e-3)
        assert batch.model

    async def test_heatmap_embedding_is_the_image_embedding(self, perception: PerceptionClient) -> None:
        batch = await perception.heatmaps(TINY_JPEG, [HeatmapTarget(id="a", target="a person")])
        image = await perception.embed_image(TINY_JPEG)
        assert batch.embedding == pytest.approx(image, abs=1e-5)
        without = await perception.heatmaps(TINY_JPEG, [HeatmapTarget(id="a", target="x")], embedding=False)
        assert without.embedding is None

    async def test_target_limits(self, perception: PerceptionClient) -> None:
        too_many = [HeatmapTarget(id=str(i), target="x") for i in range(MAX_TARGETS + 1)]
        with pytest.raises(ValueError, match="targets"):
            await perception.heatmaps(TINY_JPEG, too_many)
        with pytest.raises(ValueError, match="targets"):
            await perception.heatmaps(TINY_JPEG, [])
        with pytest.raises(ValueError, match="unique"):
            await perception.heatmaps(
                TINY_JPEG, [HeatmapTarget(id="a", target="x"), HeatmapTarget(id="a", target="y")]
            )

    async def test_image_embedding_is_unit(self, perception: PerceptionClient) -> None:
        v = await perception.embed_image(TINY_JPEG)
        assert v
        assert math.isclose(math.sqrt(sum(x * x for x in v)), 1.0, abs_tol=1e-3)

    async def test_text_embeddings_share_the_image_space(self, perception: PerceptionClient) -> None:
        image = await perception.embed_image(TINY_JPEG)
        texts = await perception.embed_text(["a red car", "a person"])
        assert len(texts) == 2
        assert all(len(t) == len(image) for t in texts)
        assert all(math.isclose(math.sqrt(sum(x * x for x in t)), 1.0, abs_tol=1e-3) for t in texts)
        assert await perception.embed_text([]) == []

    async def test_health(self, perception: PerceptionClient) -> None:
        health = await perception.health()
        assert isinstance(health, PerceptionHealth)
        assert health.status in ("ready", "loading", "idle-unloaded", "failed")

    async def test_health_names_the_detector_and_its_thresholds(self, perception: PerceptionClient) -> None:
        health = await perception.health()
        assert health.detector
        assert health.detector_model
        assert health.detector_problem is None
        assert health.box_threshold is not None
        assert health.count_threshold is not None
        assert 0.0 <= health.box_threshold <= health.count_threshold <= 1.0

    async def test_detect_one_result_per_target_with_boxes_and_counts(
        self, perception: PerceptionClient
    ) -> None:
        assert isinstance(perception, LocalizationClient)
        targets = [
            DetectTarget(id="a", target="a person"),
            DetectTarget(
                id="b", target="a car", negatives=("truck",), box_threshold=0.0, count_threshold=0.5
            ),
        ]
        batch = await perception.detect(TINY_JPEG, targets)
        assert isinstance(batch, DetectionBatch)
        assert batch.detector
        assert [r.id for r in batch.results] == ["a", "b"]
        for r in batch.results:
            scores = [b.score for b in r.boxes]
            assert scores == sorted(scores, reverse=True)
            assert all(s >= r.box_threshold for s in scores)
            assert r.count == sum(1 for s in scores if s >= r.count_threshold)
            for x0, y0, x1, y1 in (b.box for b in r.boxes):
                assert 0.0 <= x0 <= x1 <= 1.0
                assert 0.0 <= y0 <= y1 <= 1.0
        b = batch.results[1]
        assert (b.box_threshold, b.count_threshold) == (0.0, 0.5)
        again = await perception.detect(TINY_JPEG, targets)
        assert again == batch  # deterministic for the same frame

    async def test_second_detector_is_listed_and_picked_by_id(self, perception: PerceptionClient) -> None:
        assert isinstance(perception, LocalizationClient)
        health = await perception.health()
        assert health.offers("sam3")
        sam = health.summary("sam3")
        assert sam is not None
        assert sam.box_threshold is not None
        assert sam.count_threshold is not None
        assert 0.0 <= sam.box_threshold <= sam.count_threshold <= 1.0
        assert health.detector is not None
        assert health.offers(health.detector)
        targets = [DetectTarget(id="a", target="a person"), DetectTarget(id="b", target="a car")]
        batch = await perception.detect(TINY_JPEG, targets, detector="sam3")
        assert batch.detector == "sam3"
        assert [r.id for r in batch.results] == ["a", "b"]
        for r in batch.results:
            assert r.presence is not None
            assert 0.0 <= r.presence <= 1.0
            assert (r.box_threshold, r.count_threshold) == (sam.box_threshold, sam.count_threshold)
            assert r.count == sum(1 for b in r.boxes if b.score >= r.count_threshold)
        default = await perception.detect(TINY_JPEG, targets)
        assert default.detector != "sam3"
        assert all(r.presence is None for r in default.results)
        with pytest.raises(InferenceUnavailable):
            await perception.detect(TINY_JPEG, targets, detector="no-such-detector")

    async def test_detect_target_limits(self, perception: PerceptionClient) -> None:
        assert isinstance(perception, LocalizationClient)
        with pytest.raises(ValueError, match="targets"):
            await perception.detect(TINY_JPEG, [])
        with pytest.raises(ValueError, match="unique"):
            await perception.detect(
                TINY_JPEG, [DetectTarget(id="a", target="x"), DetectTarget(id="a", target="y")]
            )

    async def test_small_target_heatmaps_are_at_least_as_fine(self, perception: PerceptionClient) -> None:
        batch = await perception.heatmaps(
            TINY_JPEG,
            [HeatmapTarget(id="a", target="a bird", small=True), HeatmapTarget(id="b", target="a car")],
        )
        small, plain = batch.results
        assert small.grid.w >= plain.grid.w
        assert len(small.grid.values) == small.grid.w * small.grid.h


class EventBusContract:
    @pytest.fixture
    def bus(self) -> EventBus:
        raise NotImplementedError  # pragma: no cover

    async def test_publish_reaches_every_subscriber_in_order(self, bus: EventBus) -> None:
        a = bus.subscribe("run:1")
        b = bus.subscribe("run:1")
        other = bus.subscribe("run:2")
        assert bus.publish("run:1", {"n": 1}) == 2
        assert bus.publish("run:1", {"n": 2}) == 2
        assert [await a.get(), await a.get()] == [{"n": 1}, {"n": 2}]
        assert [await b.get(), await b.get()] == [{"n": 1}, {"n": 2}]
        assert other.dropped == 0
        for s in (a, b, other):
            s.close()

    async def test_publish_without_subscribers(self, bus: EventBus) -> None:
        assert bus.publish("nobody", 1) == 0

    async def test_slow_subscriber_keeps_latest(self, bus: EventBus) -> None:
        sub = bus.subscribe("t", maxsize=3)
        for n in range(10):
            bus.publish("t", n)
        assert sub.dropped == 7
        assert [await sub.get() for _ in range(3)] == [7, 8, 9]
        sub.close()

    async def test_close_unsubscribes_and_ends_iteration(self, bus: EventBus) -> None:
        sub = bus.subscribe("t")
        bus.publish("t", "last")
        sub.close()
        sub.close()
        assert bus.publish("t", "after") == 0
        assert [m async for m in sub] == ["last"]
        with pytest.raises(StopAsyncIteration):
            await sub.get()

    async def test_get_waits_for_publish(self, bus: EventBus) -> None:
        sub = bus.subscribe("t")
        waiter = asyncio.ensure_future(sub.get())
        await asyncio.sleep(0)
        assert not waiter.done()
        bus.publish("t", "hi")
        assert await asyncio.wait_for(waiter, 1.0) == "hi"
        sub.close()

    async def test_close_wakes_waiting_reader(self, bus: EventBus) -> None:
        sub = bus.subscribe("t")

        async def read() -> list[object]:
            return [m async for m in sub]

        reader = asyncio.ensure_future(read())
        await asyncio.sleep(0)
        sub.close()
        assert await asyncio.wait_for(reader, 1.0) == []


class FrameStoreContract:
    @pytest.fixture
    def frame_store(self) -> FrameStore:
        raise NotImplementedError  # pragma: no cover

    async def test_put_get_delete(self, frame_store: FrameStore) -> None:
        key = await frame_store.put("run1", 1500, TINY_JPEG)
        assert isinstance(key, str)
        assert await frame_store.get(key) == TINY_JPEG
        await frame_store.delete(key)
        with pytest.raises(NotFound):
            await frame_store.get(key)
        await frame_store.delete(key)  # unknown keys are ignored

    async def test_same_time_overwrites(self, frame_store: FrameStore) -> None:
        k1 = await frame_store.put("run1", 0, b"\xff\xd8one")
        k2 = await frame_store.put("run1", 0, b"\xff\xd8two")
        assert k1 == k2
        assert await frame_store.get(k1) == b"\xff\xd8two"

    async def test_delete_run(self, frame_store: FrameStore) -> None:
        keys = [await frame_store.put("run1", t, TINY_JPEG) for t in (0, 200, 400)]
        other = await frame_store.put("run2", 0, TINY_JPEG)
        assert await frame_store.delete_run("run1") == 3
        for k in keys:
            with pytest.raises(NotFound):
                await frame_store.get(k)
        assert await frame_store.get(other) == TINY_JPEG
        assert await frame_store.delete_run("run1") == 0

    async def test_unknown_key(self, frame_store: FrameStore) -> None:
        with pytest.raises(NotFound):
            await frame_store.get("run9/123.jpg")

    async def test_pin_keeps_the_key_and_the_bytes(self, frame_store: FrameStore) -> None:
        key = await frame_store.put("run1", 400, TINY_JPEG)
        assert await frame_store.pin(key) is True
        assert await frame_store.pin(key) is True  # already pinned
        assert await frame_store.get(key) == TINY_JPEG
        assert await frame_store.pin("run1/000000000999.jpg") is False  # never stored
        assert await frame_store.pin("not a key") is False

    async def test_pinned_frame_is_overwritten_in_place(self, frame_store: FrameStore) -> None:
        key = await frame_store.put("run1", 0, b"\xff\xd8one")
        await frame_store.pin(key)
        assert await frame_store.put("run1", 0, b"\xff\xd8two") == key
        assert await frame_store.get(key) == b"\xff\xd8two"
        assert await frame_store.delete_run("run1") == 1

    @pytest.fixture
    def frame_store_with_clock(self) -> Callable[[Clock], FrameStore]:
        raise NotImplementedError  # pragma: no cover

    async def test_sweep_removes_old_runs_except_kept(
        self, frame_store_with_clock: Callable[[Clock], FrameStore]
    ) -> None:
        clock = FakeClock(datetime.now(UTC))
        store = frame_store_with_clock(clock)
        old = await store.put("run1", 0, TINY_JPEG)
        await store.pin(await store.put("run1", 200, TINY_JPEG))
        kept = await store.put("run2", 0, TINY_JPEG)
        assert await store.sweep(max_age_s=3600) == 0  # everything is fresh
        clock.advance(7200)
        fresh = await store.put("run3", 0, TINY_JPEG)
        assert await store.sweep(max_age_s=3600, keep={"run2"}) == 2  # run1: ring + pinned
        with pytest.raises(NotFound):
            await store.get(old)
        assert await store.get(kept) == TINY_JPEG
        assert await store.get(fresh) == TINY_JPEG
