"""The vector channel: a second way to reach the same corpus.

The inverted index answers "which documents contain these words".  The
vector channel answers "which documents are about the same thing", which
is a different question, and the two disagree exactly where it matters:
a decision that a later meeting restated in other words, a topic that a
meeting named in its title and never in the item itself.

How the channel works:

1. the lexical channel retrieves the top chunks of the query;
2. their terms expand the query (pseudo-relevance feedback): a term that
   the best chunks have in common is a term the question was probably
   about, even if the question did not use it;
3. the candidate set of the vector channel is every chunk that contains
   at least one term of the question *or* of the expansion -- a wider
   set than the lexical channel keeps, which is where the additional
   recall comes from;
4. the expanded query is embedded and compared with the stored vectors
   of that candidate set;
5. the two rankings are fused (see :mod:`app.infrastructure.search.hybrid`).

Two rules keep the channel honest:

* a candidate has to share a term with the question.  A document that
  shares nothing is not a fuzzy match, it is an unrelated text that
  happens to have a few characters in common -- and returning it would
  turn a refusal into a guess;
* the scan is bounded by the candidate set, not by the whole corpus.
  That keeps the cost proportional to the size of the question rather
  than to the size of the installation, and it keeps the product free
  of a numerical dependency it does not need.
"""
from __future__ import annotations

import array
import math
from typing import Any, Mapping, Sequence

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from ...models import SearchPosting, SearchVector, User
from ...settings import settings
from ...workspaces import workspace_of
from ..embedding import EmbeddingError, EmbeddingProvider
from ..embedding.local import LocalHashEmbedding

__all__ = [
    "candidate_chunks",
    "chunk_terms",
    "expand_query",
    "pack_vector",
    "query_vector",
    "store_vectors",
    "unpack_vector",
    "vector_candidates",
]


def pack_vector(vector: Sequence[float]) -> bytes:
    """A vector as packed float32 bytes.

    The candidate set is scanned on every query, so the stored form is
    decoded with ``array.frombytes`` instead of parsed as JSON.
    """
    return array.array("f", [float(value) for value in vector]).tobytes()


def unpack_vector(payload: bytes, dimension: int) -> list[float]:
    """A vector back from its packed form."""
    values = array.array("f")
    values.frombytes(payload)
    if len(values) != dimension:
        return []
    return list(values)


def _vector_scope(user: User):
    """The tenant and ownership filter of the vector table."""
    tenant = SearchVector.workspace_id == workspace_of(user)
    if user.role == "admin":
        return tenant
    return and_(tenant, SearchVector.owner_id == user.id)


def _posting_scope(user: User):
    """The tenant and ownership filter of the postings table."""
    tenant = SearchPosting.workspace_id == workspace_of(user)
    if user.role == "admin":
        return tenant
    return and_(tenant, SearchPosting.owner_id == user.id)


def store_vectors(
    db: Session,
    rows: list[dict[str, Any]],
    provider: EmbeddingProvider,
) -> int:
    """Store the vector of every given chunk.

    ``rows`` carry the chunk id, the meeting, the owner, the minutes
    item and the indexed document.  The rows of the meeting that is
    rebuilt are removed first, so a rebuild never leaves two vectors of
    the same chunk behind.
    """
    if not rows:
        return 0
    meeting_ids = sorted({int(row["meeting_id"]) for row in rows})
    db.execute(SearchVector.__table__.delete().where(SearchVector.meeting_id.in_(meeting_ids)))

    documents = [str(row["document"]) for row in rows]
    try:
        vectors = provider.embed(documents)
    except EmbeddingError:
        # A provider that cannot be reached must not take the corpus
        # down: the offline provider produces the vectors instead, and
        # the name next to them says which one it was.
        fallback = LocalHashEmbedding(settings.embedding_dimension)
        vectors = fallback.embed(documents)
        provider = fallback

    stored = 0
    for row, vector in zip(rows, vectors):
        if not vector:
            continue
        db.add(
            SearchVector(
                workspace_id=int(row["workspace_id"]),
                meeting_id=int(row["meeting_id"]),
                owner_id=int(row["owner_id"]),
                minutes_item_id=int(row["minutes_item_id"]),
                chunk_id=int(row["chunk_id"]),
                model=provider.name,
                dimension=len(vector),
                vector=pack_vector(vector),
            )
        )
        stored += 1
    db.flush()
    return stored


def candidate_chunks(db: Session, user: User, terms: Sequence[str]) -> list[int]:
    """The chunks that contain at least one of the given terms.

    This is the candidate set of the vector channel.  It is wider than
    the one the lexical channel keeps -- the lexical channel demands a
    minimum coverage of the query terms -- and it is still bounded by
    the question instead of by the size of the corpus.
    """
    wanted = sorted({term for term in terms if term})
    if not wanted:
        return []
    statement = select(SearchPosting.chunk_id).where(SearchPosting.term.in_(wanted))
    scope = _posting_scope(user)
    if scope is not None:
        statement = statement.where(scope)
    return sorted({int(chunk_id) for chunk_id in db.execute(statement).scalars().all()})


def chunk_terms(db: Session, chunk_ids: Sequence[int]) -> dict[int, set[str]]:
    """The terms of every given chunk."""
    if not chunk_ids:
        return {}
    rows = db.execute(
        select(SearchPosting.chunk_id, SearchPosting.term).where(
            SearchPosting.chunk_id.in_(chunk_ids)
        )
    ).all()
    terms: dict[int, set[str]] = {}
    for chunk_id, term in rows:
        terms.setdefault(int(chunk_id), set()).add(term)
    return terms


def expand_query(
    db: Session,
    user: User,
    seed_chunks: Sequence[tuple[int, float]],
    query_terms: set[str],
) -> dict[str, float]:
    """The terms that the best retrieved chunks have in common.

    Pseudo-relevance feedback: the chunks the lexical channel was
    confident about are read as a description of what the question is
    about, and the terms they share become part of the vector query.
    A term that many of the best chunks contain is worth more than one
    that a single chunk happens to carry.
    """
    if not seed_chunks or settings.expansion_terms <= 0:
        return {}
    chunk_ids = [chunk_id for chunk_id, _score in seed_chunks]
    rows = db.execute(
        select(SearchPosting.chunk_id, SearchPosting.term, SearchPosting.tf).where(
            SearchPosting.chunk_id.in_(chunk_ids)
        )
    ).all()
    if not rows:
        return {}

    scores = {chunk_id: score for chunk_id, score in seed_chunks}
    total_score = sum(scores.values()) or 1.0
    weights: dict[str, float] = {}
    for chunk_id, term, tf in rows:
        if term in query_terms:
            continue
        contribution = scores.get(chunk_id, 0.0) / total_score * (1.0 + _log(tf))
        weights[term] = weights.get(term, 0.0) + contribution
    if not weights:
        return {}

    ranked = sorted(weights.items(), key=lambda entry: (-entry[1], entry[0]))
    top = ranked[: settings.expansion_terms]
    best = top[0][1] or 1.0
    return {term: settings.expansion_weight * (weight / best) for term, weight in top}


def _log(value: int) -> float:
    return math.log(value) if value > 1 else 0.0


def query_vector(
    provider: EmbeddingProvider,
    query: str,
    expansion: Mapping[str, float] | None = None,
) -> list[float]:
    """The vector of the query, with the expansion folded in."""
    weights_of = getattr(provider, "weights", None)
    embed_terms = getattr(provider, "embed_terms", None)
    if callable(weights_of) and callable(embed_terms):
        weights = dict(weights_of(query))
        for term, weight in (expansion or {}).items():
            weights[term] = weights.get(term, 0.0) + weight
        return list(embed_terms(weights))
    return list(provider.embed([query])[0])


def vector_candidates(
    db: Session,
    user: User,
    provider: EmbeddingProvider,
    query_vector: list[float],
    limit: int,
    chunk_ids: Sequence[int] | None = None,
) -> list[tuple[int, float]]:
    """The candidate chunks, ranked by cosine similarity.

    The tenant and the ownership boundary are applied to the vector
    table itself, so a scan of the corpus cannot reach a row of another
    workspace or of another member.
    """
    if not query_vector:
        return []
    statement = select(
        SearchVector.chunk_id,
        SearchVector.dimension,
        SearchVector.vector,
    ).where(SearchVector.model == provider.name)
    scope = _vector_scope(user)
    if scope is not None:
        statement = statement.where(scope)
    if chunk_ids is not None:
        if not chunk_ids:
            return []
        statement = statement.where(SearchVector.chunk_id.in_(chunk_ids))
    rows = db.execute(statement).tuples().all()
    if not rows:
        return []

    dimension = len(query_vector)
    query_norm = math.sqrt(sum(value * value for value in query_vector))
    if query_norm <= 0.0:
        return []

    scored: list[tuple[int, float]] = []
    for chunk_id, stored_dimension, payload in rows:
        if int(stored_dimension) != dimension:
            continue
        vector = unpack_vector(payload, dimension)
        if not vector:
            continue
        dot = 0.0
        norm = 0.0
        for left, right in zip(vector, query_vector):
            dot += left * right
            norm += left * left
        norm = norm ** 0.5
        if norm <= 0.0:
            continue
        scored.append((int(chunk_id), dot / (norm * query_norm)))

    scored.sort(key=lambda entry: (-entry[1], entry[0]))
    floor = settings.vector_min_similarity
    return [(chunk_id, score) for chunk_id, score in scored if score >= floor][: max(1, int(limit))]
