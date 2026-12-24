# ruff: noqa: PT018
"""Finding F5: notes written while the embedding service was away get their vectors later,
from the database, in bounded batches, with backoff, and say how many still wait."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path

import pytest

from openspan03.adapters.inference.memory_embedders import WordTextEmbedder
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.persistence.memory_fake import InMemoryMemoryRepository
from openspan03.clock import FakeClock
from openspan03.domain.memory import EmbeddedVector, EmbedderId, NoteLevel
from openspan03.errors import InferenceUnavailable
from openspan03.ports.memory import MemoryFilters
from openspan03.services.memory_backfill import BackfillConfig, VectorBackfill
from openspan03.services.memory_retrieval import MemoryRetriever
from tests.contract.suites.memory import rollup, scene, seed_stream
from tests.runtime_support import T0
from tests.unit.api_support import make_api
from tests.unit.test_api_memory import MemoryApi

BODIES = [f"A red van number {i} parks at the loading dock." for i in range(40)]


async def written_without_vectors(n: int = 40) -> tuple[InMemoryMemoryRepository, str]:
    """n notes written while the embedder was away (no vector row at all)."""
    store = InMemoryStore()
    repo = InMemoryMemoryRepository(store)
    stream, run_id = await seed_stream(store)
    for i in range(n):
        await repo.add_note(scene(stream.id, BODIES[i], T0 + timedelta(minutes=i), run_id=run_id))
    return repo, stream.id


def backfill(
    repo: InMemoryMemoryRepository, text: WordTextEmbedder | None, **config: float
) -> VectorBackfill:
    return VectorBackfill(repo, text, FakeClock(T0), BackfillConfig(**config))  # type: ignore[arg-type]


async def test_a_batch_embeds_at_most_batch_notes_newest_first_and_pauses() -> None:
    repo, _ = await written_without_vectors()
    text = WordTextEmbedder()
    job = backfill(repo, text, batch=16, pause_s=1.0)
    delay = await job.step()
    assert delay == 1.0  # work remains: the next batch comes after the pause
    assert text.calls == 1  # one request for the whole batch
    status = job.status()
    assert (status.embedded, status.waiting, status.state) == (16, 24, "working")
    waiting = await repo.notes_without_vector(text.embedder, limit=100)
    assert len(waiting) == 24
    assert max(n.wall_start for n in waiting) < T0 + timedelta(minutes=24)  # the newest 16 went first


async def test_it_runs_dry_and_then_only_checks_now_and_then() -> None:
    repo, _ = await written_without_vectors()
    text = WordTextEmbedder()
    job = backfill(repo, text)
    delays = [await job.step() for _ in range(4)]
    assert delays == [1.0, 1.0, 1.0, 30.0]  # 16 + 16 + 8 notes, then idle_s
    status = job.status()
    assert (status.waiting, status.embedded, status.state) == (0, 40, "idle")
    assert text.calls == 3


async def test_the_notes_are_found_by_meaning_afterwards() -> None:
    repo, _ = await written_without_vectors(8)
    text = WordTextEmbedder()
    retriever = MemoryRetriever(repo, text, None)
    before = await retriever.search_report("number 3 van", MemoryFilters(), limit=10)
    assert before.hits and all("vector" not in h.ranks for h in before.hits)  # words only
    job = backfill(repo, text)
    while await job.step() < 30:
        pass
    after = await retriever.search_report("number 3 van", MemoryFilters(), limit=10)
    assert any("vector" in h.ranks for h in after.hits)


async def test_it_works_from_the_database_so_a_restart_carries_on() -> None:
    repo, _ = await written_without_vectors()
    text = WordTextEmbedder()
    first = backfill(repo, text)
    await first.step()  # 16 done, then "the app restarts": a new object, nothing in memory
    second = backfill(repo, text)
    while await second.step() < 30:
        pass
    assert (await repo.vector_backlog(text.embedder)).waiting == 0
    assert second.status().embedded == 24  # it only did what was left


async def test_rollups_are_embedded_too() -> None:
    repo, stream_id = await written_without_vectors(2)
    await repo.add_note(rollup(stream_id, NoteLevel.TEN_MINUTES, T0, "A red van came and went."))
    text = WordTextEmbedder()
    job = backfill(repo, text)
    await job.step()
    assert (await repo.vector_backlog(text.embedder)).waiting == 0


class FlakyEmbedder(WordTextEmbedder):
    def __init__(self) -> None:
        super().__init__()
        self.fail = True
        self.attempts = 0

    async def embed_documents(self, texts: Sequence[str]) -> list[EmbeddedVector]:
        self.attempts += 1
        if self.fail:
            raise InferenceUnavailable("embed: connection refused")
        return await super().embed_documents(texts)


async def test_a_failing_endpoint_is_retried_with_a_doubling_backoff_up_to_30_s() -> None:
    repo, _ = await written_without_vectors(4)
    flaky = FlakyEmbedder()
    job = VectorBackfill(repo, flaky, FakeClock(T0))
    delays = [await job.step() for _ in range(6)]
    assert delays == [5.0, 10.0, 20.0, 30.0, 30.0, 30.0]
    status = job.status()
    assert status.state == "backing_off"
    assert status.last_error is not None and "connection refused" in status.last_error
    assert status.waiting == 4
    flaky.fail = False  # it comes back: the next try works and the backoff is forgotten
    assert await job.step() == 1.0
    assert job.status().last_error is None
    assert await job.step() == 30.0  # nothing left
    assert (await repo.vector_backlog(flaky.embedder)).waiting == 0


class RefusedIdentity(WordTextEmbedder):
    """The server reports something the app cannot make an identity of."""

    def __init__(self) -> None:
        super().__init__()
        self.asked = 0

    async def identity(self) -> EmbedderId | None:
        self.asked += 1
        raise ValueError("embedder name must be 1-200 letters, digits or ._:/@+-")


async def test_an_identity_the_app_refuses_is_a_blocked_state_with_a_code_not_an_unexpected_error() -> None:
    repo, _ = await written_without_vectors(4)
    job = backfill(repo, RefusedIdentity())
    delay = await job.step()  # a step no longer raises
    assert delay == 30.0  # a setting problem does not hammer: it waits the longest backoff
    status = job.status()
    assert status.state == "blocked"
    assert status.reason == "embedder_identity_refused"
    assert status.last_error is not None
    assert "alias" in status.last_error and "unexpected" not in status.last_error
    assert status.embedder is None and status.waiting is None  # nothing to count them by


async def test_a_repeated_failure_logs_one_traceback_then_short_lines(
    caplog: pytest.LogCaptureFixture,
) -> None:
    repo, _ = await written_without_vectors(2)

    class Broken(WordTextEmbedder):
        async def embed_documents(self, texts: Sequence[str]) -> list[EmbeddedVector]:
            raise RuntimeError("a bug")

    job = backfill(repo, Broken())
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 6:
            raise asyncio.CancelledError

    job._sleep = sleep
    with caplog.at_level("INFO"), pytest.raises(asyncio.CancelledError):
        await job.run()
    errors = [r for r in caplog.records if r.exc_info]
    assert len(errors) == 1  # one traceback for the same failure
    assert len([r for r in caplog.records if "backfill" in r.getMessage()]) >= 6
    status = job.status()
    assert (status.state, status.reason) == ("backing_off", "unexpected_error")
    assert (
        status.last_error is not None and "RuntimeError" in status.last_error
    )  # says what, not 'see the log'
    assert sleeps[-1] == 30.0


async def test_reasons_for_the_states_that_wait() -> None:
    repo, _ = await written_without_vectors(2)
    text = WordTextEmbedder()
    text.available = False
    job = backfill(repo, text)
    await job.step()
    assert (job.status().state, job.status().reason) == ("waiting_for_embedder", "embedder_unavailable")
    flaky = FlakyEmbedder()
    job = backfill(repo, flaky)
    await job.step()
    assert (job.status().state, job.status().reason) == ("backing_off", "embedder_error")
    flaky.fail = False
    await job.step()
    assert job.status().reason is None


async def test_an_unavailable_embedder_costs_no_request_and_is_polled_every_5_s() -> None:
    repo, _ = await written_without_vectors(4)
    text = WordTextEmbedder()
    text.available = False
    job = backfill(repo, text)
    assert await job.step() == 5.0
    assert text.calls == 0
    assert job.status().state == "waiting_for_embedder"
    text.available = True
    assert await job.step() == 1.0


async def test_notes_written_during_an_outage_show_in_the_status_while_it_lasts() -> None:
    repo, stream_id = await written_without_vectors(4)
    text = WordTextEmbedder()
    job = backfill(repo, text)
    while await job.step() < 30:
        pass
    assert job.status().waiting == 0
    text.available = False
    for i in range(3):  # the embedding service is away; three notes are written without vectors
        await repo.add_note(scene(stream_id, f"A cat {i} sleeps.", T0 + timedelta(hours=1, minutes=i)))
    assert await job.step() == 5.0
    assert (job.status().state, job.status().waiting) == ("waiting_for_embedder", 3)


async def test_no_embedder_at_all_is_waiting_not_an_error() -> None:
    repo, _ = await written_without_vectors(1)
    job = backfill(repo, None)
    assert await job.step() == 30.0
    assert job.status().state == "waiting_for_embedder"


async def test_a_changed_model_makes_every_note_wait_again_and_says_so() -> None:
    repo, _ = await written_without_vectors(10)
    old = WordTextEmbedder("model-a", 64)
    job = backfill(repo, old)
    while await job.step() < 30:
        pass
    assert job.status().waiting == 0
    new = WordTextEmbedder("model-b", 128)  # another model and another size
    job2 = backfill(repo, new)
    await job2.step()
    status = job2.status()
    assert status.embedder == "model-b#128"
    assert status.waiting_after_model_change == 0
    assert status.embedded == 10  # all ten were embedded again, with the new model only
    stored = {key for (_, key) in repo._note_vectors}
    assert stored == {"model-a#64", "model-b#128"}  # the old vectors stay; they are never mixed


async def test_setting_an_alias_on_the_node_is_a_model_change_of_the_same_size() -> None:
    """The node that reported its file path (name derived: embed.gguf) gets --alias: the same
    model under a new name. Its vectors are made again under the name; the old ones stay."""
    from openspan03.adapters.inference.memory_embedders import RegistryTextEmbedder  # noqa: PLC0415
    from tests.contract.fake_llama import FakeLlama  # noqa: PLC0415
    from tests.unit.test_memory_embedders import embed_registry  # noqa: PLC0415

    repo, _ = await written_without_vectors(10)
    server = FakeLlama(model="/models/embed.gguf", embed_dim=16)
    registry, _ = embed_registry(server, model=None)
    await registry.probe("embed")
    embedder = RegistryTextEmbedder(registry)
    job = VectorBackfill(repo, embedder, FakeClock(T0))
    while await job.step() < 30:
        pass
    assert (job.status().embedder, job.status().waiting) == ("embed.gguf#16", 0)

    server.model = "qwen3-embedding-0.6b"  # the node restarts with --alias
    await registry.probe("embed")
    await job.step()
    status = job.status()
    assert status.embedder == "qwen3-embedding-0.6b#16"
    assert (status.state, status.reason) == ("working", None)
    assert status.embedded == 20  # all ten again under the new name
    assert status.waiting == 0
    assert {key for (_, key) in repo._note_vectors} == {"embed.gguf#16", "qwen3-embedding-0.6b#16"}


async def test_the_status_counts_notes_waiting_after_a_model_change() -> None:
    repo, _ = await written_without_vectors(40)
    old = WordTextEmbedder("model-a", 64)
    first = backfill(repo, old, batch=40)
    await first.step()
    new = WordTextEmbedder("model-b", 128)
    second = backfill(repo, new, batch=16)
    await second.step()
    status = second.status()
    assert status.waiting == 24
    assert status.waiting_after_model_change == 24  # all of them had vectors of the other model


async def test_a_note_deleted_meanwhile_does_not_break_the_batch() -> None:
    repo, _ = await written_without_vectors(3)
    text = WordTextEmbedder()
    notes = await repo.notes_without_vector(text.embedder, limit=3)
    vectors = await text.embed_documents([n.text for n in notes])
    pairs = [(n.id, v) for n, v in zip(notes, vectors, strict=True)] + [("gone", vectors[0])]
    assert await repo.add_note_vectors(pairs) == 3
    assert await repo.add_note_vectors(pairs) == 0  # already there: nothing stored twice


async def test_a_bug_in_a_step_does_not_end_the_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    repo, _ = await written_without_vectors(2)
    text = WordTextEmbedder()
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) >= 3:
            raise asyncio.CancelledError

    job = VectorBackfill(repo, text, FakeClock(T0), sleep=sleep)
    boom = {"n": 0}
    real = repo.notes_without_vector

    async def sometimes(embedder, *, limit):
        boom["n"] += 1
        if boom["n"] == 1:
            raise RuntimeError("bug")
        return await real(embedder, limit=limit)

    monkeypatch.setattr(repo, "notes_without_vector", sometimes)
    with pytest.raises(asyncio.CancelledError):
        await job.run()
    assert sleeps[0] == 5.0  # the bug cost a backoff, then it went on
    assert job.status().embedded == 2


async def test_switched_off_it_does_nothing() -> None:
    repo, _ = await written_without_vectors(2)
    text = WordTextEmbedder()
    job = backfill(repo, text, enabled=False)
    await job.run()
    assert text.calls == 0
    assert job.status().state == "off"


def test_the_limits_are_checked() -> None:
    with pytest.raises(ValueError, match="batch"):
        BackfillConfig(batch=0)
    with pytest.raises(ValueError, match="retry_max_s"):
        BackfillConfig(retry_first_s=10, retry_max_s=5)


def test_the_system_status_shows_the_notes_that_still_wait(tmp_path: Path) -> None:
    store = InMemoryStore()
    client, backend = make_api(tmp_path, store)
    with client:
        api = MemoryApi(client, store, tmp_path, backend)
        api.login()
        body = client.get("/api/v1/system/status").json()
        vectors = body["memory_vectors"]
        assert vectors["state"] in {"idle", "working", "waiting_for_embedder"}
        assert {"embedder", "waiting", "waiting_after_model_change", "embedded"} <= set(vectors)


def test_the_backoff_stays_at_its_maximum_after_a_thousand_failures() -> None:
    job = VectorBackfill(InMemoryMemoryRepository(InMemoryStore()), None, FakeClock(T0))
    job._failures = 1100
    assert job._failed("down", "database_unavailable") == 30.0
