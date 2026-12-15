"""Hybrid memory search (plan 2.7, task 4.5).

Three sources, run at the same time and fused by reciprocal rank:

- `text`: PostgreSQL full-text search over note text (any query word),
- `vector`: the query embedded by the text embedder against note vectors of that
  embedder,
- `image`: the query embedded by the perception service's text encoder against the
  keyframes' image vectors of that embedder.

A source whose endpoint is missing or failing is skipped, so search still works on
text alone. Every hit says whether it is evidence: enough of the query's words in the
note (text), or a vector within the configured distance. "Ask the past" answers only
from evidence (services.memory.MemoryAnswerer).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Final, Literal

from openspan03.domain.memory import Note, rrf_fuse, term_coverage
from openspan03.errors import InferenceError, InferenceTimeout
from openspan03.ports.memory import ImageEmbedder, MemoryFilters, MemoryRepository, NoteHit, TextEmbedder

_log = logging.getLogger(__name__)

TEXT = "text"
VECTOR: Final = "vector"
IMAGE: Final = "image"
_DEFAULT_WEIGHTS = MappingProxyType({TEXT: 1.0, VECTOR: 1.0, IMAGE: 1.0})


@dataclass(frozen=True, slots=True)
class RetrievalConfig:
    per_source: int = 20  # candidates fetched from each source before fusion
    rrf_k: int = 60
    weights: Mapping[str, float] = field(default_factory=lambda: _DEFAULT_WEIGHTS)
    # Evidence thresholds. Placeholders until calibrated on the real embedders.
    min_text_coverage: float = 0.5  # share of the query's search words found in the note
    max_vector_distance: float = 0.6  # cosine distance, note text vs query
    max_image_distance: float = 0.7  # cosine distance, keyframe vs query text

    def __post_init__(self) -> None:
        if self.per_source < 1:
            raise ValueError("per_source must be >= 1")
        if not 0.0 <= self.min_text_coverage <= 1.0:
            raise ValueError("min_text_coverage must be between 0 and 1")


@dataclass(frozen=True, slots=True)
class MemoryHit:
    note: Note
    score: float  # fused (reciprocal rank)
    ranks: dict[str, int]  # source -> rank
    evidence: bool
    text_coverage: float = 0.0
    vector_distance: float | None = None
    image_distance: float | None = None


METHOD_SEMANTIC, METHOD_TEXT = "semantic", "text"
SkipCode = Literal["not_configured", "unavailable", "timeout", "failed"]
SkippedName = Literal["vector", "image"]
NOT_CONFIGURED: SkipCode = "not_configured"
UNAVAILABLE: SkipCode = "unavailable"
TIMEOUT: SkipCode = "timeout"
FAILED: SkipCode = "failed"
_SOURCE_NAMES = {VECTOR: "the embedding service", IMAGE: "the perception service"}


@dataclass(frozen=True, slots=True)
class SkippedSource:
    """A source that did not take part in one search, and why (`code`: not_configured,
    unavailable, timeout or failed; `detail`: the error text for `failed`)."""

    source: SkippedName
    code: SkipCode
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class SearchReport:
    """What answered a search. `method` is `semantic` when the note text vectors took part (the
    embedding service answered), and `text` when they did not: the fallback, which finds the
    query's words (and, when the perception service answered, keyframe pictures) but not the
    meaning of the notes. `note` says so in a plain sentence."""

    hits: list[MemoryHit]
    method: str
    sources: list[str]  # the sources that answered, in the order text, vector, image
    skipped: list[SkippedSource]
    note: str | None
    # Paging: the sort key (rounded score, best rank, note id) of the last hit when more follow.
    next_key: tuple[float, int, str] | None = None


def fallback_note(skipped: Sequence[SkippedSource], *, image_answered: bool = False) -> str | None:
    """The plain sentence for a search without text vectors, or None when they took part."""
    vector = next((s for s in skipped if s.source == VECTOR), None)
    if vector is None:
        return None
    why = {
        NOT_CONFIGURED: "is not set up",
        UNAVAILABLE: "is not answering",
        TIMEOUT: "did not answer in time",
        FAILED: "failed",
    }[vector.code]
    matched = "words and keyframe pictures only" if image_answered else "words only"
    return f"Matching on {matched}: the embedding service {why}, so notes are not matched by meaning."


@dataclass(slots=True)
class RetrievalStats:
    searches: int = 0
    skipped: dict[str, int] = field(default_factory=dict)  # source -> searches without it


class MemoryRetriever:
    def __init__(
        self,
        repo: MemoryRepository,
        text_embedder: TextEmbedder | None,
        image_embedder: ImageEmbedder | None,
        config: RetrievalConfig | None = None,
    ) -> None:
        self._repo = repo
        self._text = text_embedder
        self._image = image_embedder
        self.config = config or RetrievalConfig()
        self.stats = RetrievalStats()

    def _skip(self, source: SkippedName, code: SkipCode, detail: str | None = None) -> SkippedSource:
        self.stats.skipped[source] = self.stats.skipped.get(source, 0) + 1
        _log.debug("memory search without %s: %s %s", source, code, detail or "")
        return SkippedSource(source, code, detail)

    async def _vector(
        self, query: str, filters: MemoryFilters, per_source: int | None = None
    ) -> tuple[list[NoteHit], SkippedSource | None]:
        if self._text is None:
            return [], self._skip(VECTOR, NOT_CONFIGURED)
        try:
            if await self._text.identity() is None:
                return [], self._skip(VECTOR, UNAVAILABLE)
            vector = (await self._text.embed_queries([query]))[0]
        except InferenceError as exc:
            return [], self._skip(VECTOR, TIMEOUT if isinstance(exc, InferenceTimeout) else FAILED, str(exc))
        return await self._repo.search_vector(
            vector, filters, limit=per_source or self.config.per_source
        ), None

    async def _image_hits(
        self, query: str, filters: MemoryFilters, per_source: int | None = None
    ) -> tuple[list[NoteHit], SkippedSource | None]:
        if self._image is None:
            return [], self._skip(IMAGE, NOT_CONFIGURED)
        try:
            if await self._image.identity() is None:
                return [], self._skip(IMAGE, UNAVAILABLE)
            vector = (await self._image.embed_texts([query]))[0]
        except InferenceError as exc:
            return [], self._skip(IMAGE, TIMEOUT if isinstance(exc, InferenceTimeout) else FAILED, str(exc))
        hits = await self._repo.search_keyframes(vector, filters, limit=per_source or self.config.per_source)
        return [NoteHit(h.note, h.distance) for h in hits], None

    async def search(self, query: str, filters: MemoryFilters, *, limit: int = 10) -> list[MemoryHit]:
        """Fused hits, best first (deterministic: ties by best rank, then note id)."""
        return (await self.search_report(query, filters, limit=limit)).hits

    async def search_report(
        self,
        query: str,
        filters: MemoryFilters,
        *,
        limit: int = 10,
        after: tuple[float, int, str] | None = None,
        per_source: int | None = None,
    ) -> SearchReport:
        """The hits, and the method that answered: `semantic`, or `text` without the text vectors.

        Paging: `after` is a `next_key` of an earlier report; the hits then start right behind it
        (the order is total, so no hit repeats or is skipped while the notes do not change).
        `per_source` sets how many candidates each source contributes before fusion (default: the
        config's); use the same value for every page of one search."""
        self.stats.searches += 1
        cfg = self.config
        pool = per_source or cfg.per_source
        text_job = self._repo.search_text(query, filters, limit=pool)
        text_hits, (vector_hits, vector_skip), (image_hits, image_skip) = await asyncio.gather(
            text_job, self._vector(query, filters, pool), self._image_hits(query, filters, pool)
        )
        results = {TEXT: text_hits, VECTOR: vector_hits, IMAGE: image_hits}
        skipped = [s for s in (vector_skip, image_skip) if s is not None]
        answered = [TEXT] + [
            src for src, skip in ((VECTOR, vector_skip), (IMAGE, image_skip)) if skip is None
        ]
        notes: dict[str, Note] = {}
        distance: dict[str, dict[str, float]] = {VECTOR: {}, IMAGE: {}}
        for source, hits in results.items():
            for hit in hits:
                notes.setdefault(hit.note.id, hit.note)
                if source in distance:
                    distance[source].setdefault(hit.note.id, hit.score)
        fused = rrf_fuse(
            {source: [h.note.id for h in hits] for source, hits in results.items()},
            k=cfg.rrf_k,
            weights=cfg.weights,
        )
        if after is not None:
            fused = [
                f
                for f in fused
                if (-round(f.score, 12), min(f.ranks.values()), f.id) > (-after[0], after[1], after[2])
            ]
        more = len(fused) > limit
        out: list[MemoryHit] = []
        for item in fused[:limit]:
            note = notes[item.id]
            coverage = term_coverage(query, " ".join([note.text, *note.entities]))
            vec_d = distance[VECTOR].get(item.id)
            img_d = distance[IMAGE].get(item.id)
            evidence = (
                coverage >= cfg.min_text_coverage
                or (vec_d is not None and vec_d <= cfg.max_vector_distance)
                or (img_d is not None and img_d <= cfg.max_image_distance)
            )
            out.append(MemoryHit(note, item.score, item.ranks, evidence, coverage, vec_d, img_d))
        semantic = VECTOR in answered  # the notes were matched by meaning
        return SearchReport(
            hits=out,
            method=METHOD_SEMANTIC if semantic else METHOD_TEXT,
            sources=answered,
            skipped=skipped,
            note=fallback_note(skipped, image_answered=IMAGE in answered),
            next_key=(
                round(fused[limit - 1].score, 12),
                min(fused[limit - 1].ranks.values()),
                fused[limit - 1].id,
            )
            if more
            else None,
        )
