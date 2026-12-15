"""Finding F4: a search that ran on the text index alone says so (`method`, `note`, `skipped`)
instead of looking like a full answer. Fakes only; the fault scenario 3 proves it on the stack."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from openspan03.adapters.inference.memory_embedders import CaptionImageEmbedder, WordTextEmbedder
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.persistence.memory_fake import InMemoryMemoryRepository
from openspan03.errors import InferenceTimeout
from openspan03.ports.memory import MemoryFilters, TextEmbedder
from openspan03.services.memory_retrieval import MemoryRetriever
from tests.contract.suites.memory import scene, seed_stream
from tests.runtime_support import T0
from tests.unit.api_support import make_api
from tests.unit.test_api_memory import MemoryApi, search, seed

NOTE = "A red van parks at the loading dock."
QUERY = "red van loading dock"


async def seeded() -> tuple[InMemoryMemoryRepository, WordTextEmbedder, CaptionImageEmbedder]:
    store = InMemoryStore()
    repo = InMemoryMemoryRepository(store)
    text, image = WordTextEmbedder(), CaptionImageEmbedder()
    stream, run_id = await seed_stream(store)
    note = scene(stream.id, NOTE, T0, run_id=run_id)
    await repo.add_note(note, (await text.embed_documents([NOTE]))[0])
    return repo, text, image


async def test_a_full_search_says_semantic_and_has_no_note() -> None:
    repo, text, image = await seeded()
    report = await MemoryRetriever(repo, text, image).search_report(QUERY, MemoryFilters(), limit=5)
    assert report.method == "semantic"
    assert report.sources == ["text", "vector", "image"]
    assert report.skipped == []
    assert report.note is None
    assert [h.note.text for h in report.hits] == [NOTE]


async def test_without_the_embedding_service_the_answer_says_it_ran_on_words() -> None:
    repo, text, image = await seeded()
    text.available = False
    report = await MemoryRetriever(repo, text, image).search_report(QUERY, MemoryFilters(), limit=5)
    assert report.method == "text"  # the keyframe pictures took part, the meaning of the notes did not
    assert report.sources == ["text", "image"]
    assert [(s.source, s.code) for s in report.skipped] == [("vector", "unavailable")]
    assert report.note is not None
    assert "words and keyframe pictures only" in report.note
    assert "embedding service is not answering" in report.note
    image.available = False
    report = await MemoryRetriever(repo, text, image).search_report(QUERY, MemoryFilters(), limit=5)
    assert report.method == "text"
    assert report.sources == ["text"]
    assert report.note == (
        "Matching on words only: the embedding service is not answering, so notes are not matched by meaning."
    )
    assert [h.note.text for h in report.hits] == [NOTE]  # the text index still answers


async def test_a_slow_embedder_is_a_timeout_with_its_own_sentence() -> None:
    repo, _, _ = await seeded()

    class Slow(WordTextEmbedder):
        async def embed_queries(self, texts: Any) -> Any:
            raise InferenceTimeout("embed: no answer from /v1/embeddings within 10 s")

    report = await MemoryRetriever(repo, Slow(), None).search_report(QUERY, MemoryFilters(), limit=5)
    codes = {s.source: s.code for s in report.skipped}
    assert codes == {"vector": "timeout", "image": "not_configured"}
    assert report.method == "text"
    assert report.note is not None
    assert "did not answer in time" in report.note


async def test_only_the_pictures_missing_is_still_semantic_and_says_what_was_skipped() -> None:
    repo, text, image = await seeded()
    image.available = False
    report = await MemoryRetriever(repo, text, image).search_report(QUERY, MemoryFilters(), limit=5)
    assert report.method == "semantic"
    assert report.note is None
    assert [(s.source, s.code) for s in report.skipped] == [("image", "unavailable")]


async def test_no_embedder_configured_is_not_configured() -> None:
    repo, _, _ = await seeded()
    report = await MemoryRetriever(repo, None, None).search_report(QUERY, MemoryFilters(), limit=5)
    assert report.method == "text"
    assert {s.code for s in report.skipped} == {"not_configured"}
    assert report.note is not None
    assert "is not set up" in report.note


async def test_search_keeps_returning_the_hits_alone_for_older_callers() -> None:
    repo, text, image = await seeded()
    hits = await MemoryRetriever(repo, text, image).search(QUERY, MemoryFilters(), limit=5)
    assert [h.note.text for h in hits] == [NOTE]


# --- the route ------------------------------------------------------------------------------


def embedders(api: MemoryApi) -> tuple[TextEmbedder, CaptionImageEmbedder]:
    deps = api.client.app.state.memory._deps  # type: ignore[attr-defined]
    return deps.text_embedder, deps.image_embedder


def test_the_route_says_semantic_when_everything_answered(tmp_path: Path) -> None:
    client, backend = make_api(tmp_path, InMemoryStore())
    with client:
        api = MemoryApi(client, InMemoryStore(), tmp_path, backend)
        api.login()
        body = search(api, q=QUERY)
        assert body["method"] == "semantic"
        assert body["note"] is None
        assert body["skipped"] == []


def test_the_route_says_text_and_why_when_the_embedding_service_is_away(tmp_path: Path) -> None:
    store = InMemoryStore()
    client, backend = make_api(tmp_path, store)
    with client:
        api = MemoryApi(client, store, tmp_path, backend)
        api.login()
        api.stream_id, api.other_id, api.note_ids, api.keyframe_id = seed(api)
        text, image = embedders(api)
        text.available = False  # type: ignore[attr-defined]
        image.available = False
        body = search(api, q="red van loading dock")
        assert body["method"] == "text"
        assert "words only" in body["note"]
        assert {(s["source"], s["code"]) for s in body["skipped"]} == {
            ("vector", "unavailable"),
            ("image", "unavailable"),
        }
        assert body["items"], "the text index still answers"
        text.available = True  # type: ignore[attr-defined]
        image.available = True
        assert search(api, q="red van loading dock")["method"] == "semantic"
