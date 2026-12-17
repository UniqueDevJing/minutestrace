"""Fusion and reranking: what turns two rankings into one answer.

The lexical channel and the vector channel disagree in a useful way.
The lexical channel is precise about the words of the question and blind
to everything else; the vector channel is the other way round.  Neither
one is allowed to win on its own -- their scores are not comparable
(BM25 is unbounded, a cosine similarity is not), and the interesting
cases are exactly the ones where they disagree.

That is why the fusion is **reciprocal rank fusion**: it combines the
*positions* in the two rankings, not their scores.  A document that both
channels put in the top five is better than one that only one of them
did, and a document that only the vector channel found at all still has
a chance -- which is the whole point of running a second channel.

The reranker then applies two facts that neither channel knows:

* **freshness** -- a meeting from last week says more about the present
  than a meeting from last year, and the corpus is ordered in time;
* **currency** -- a decision that a later meeting replaced is history,
  and the wording that replaced it is the one that still holds.  The
  decision lineage (see :mod:`app.infrastructure.search.lineage`) knows
  which is which.

Both are small adjustments.  They reorder what the two channels already
agree is relevant; they never promote a document that neither channel
found.
"""
from __future__ import annotations

from datetime import date
from typing import Any, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...settings import settings
from ...models import DecisionLineage, Meeting, SearchChunk, User
from ...workspaces import workspace_of
from .index import bm25_candidates, select_hits
from ..tokenizer import tokenize
from .vectors import candidate_chunks, chunk_terms, expand_query, query_vector, vector_candidates

__all__ = [
    "hybrid_candidates",
    "rrf_fuse",
    "search_hybrid",
]

#: A candidate of the fusion: (score, matched_terms, meeting_id, chunk_id).
#: The shape is the one the lexical channel produces, so that the two
#: rankings can be handed to the same hydration code.
Candidate = tuple[float, int, int, int]


def rrf_fuse(
    rankings: Sequence[Sequence[int]],
    k: int = 60,
    weights: Sequence[float] | None = None,
) -> dict[int, float]:
    """Weighted reciprocal rank fusion of several rankings of item ids.

    The score of an item is the sum of ``weight / (k + rank)`` over the
    rankings it appears in.  Only the positions matter, so the channels
    do not have to agree on what a score means.

    The weights are not decoration.  The lexical channel is the stronger
    of the two on a meeting corpus -- BM25 has been the reference
    implementation for thirty years, and the default embedding of this
    product is a hashed projection of the term vector, not a semantic
    model.  Giving both channels the same weight would let the weaker
    one overwrite the ranking of the stronger one, which is exactly what
    the measurement showed before the weights existed.
    """
    fused: dict[int, float] = {}
    for position, ranking in enumerate(rankings):
        weight = 1.0 if weights is None else float(weights[position])
        for rank, item in enumerate(ranking, start=1):
            fused[item] = fused.get(item, 0.0) + weight / (k + rank)
    return fused


def _lineage_currency(db: Session, user: User) -> tuple[set[int], set[int]]:
    """The items that were replaced, and the items that replaced one.

    Both sets are keyed by minutes item id.  A replaced decision is
    history; the decision that replaced it is the current wording of
    the same conclusion.

    The join is not a detail: ``superseded_by_id`` points at a row of
    the lineage table -- it is that row's *primary key*, not the
    minutes item it stands for.  Comparing it with the minutes item
    id of a candidate would compare two different id spaces, and the
    currency of a decision would silently never be detected.
    """
    rows = db.execute(
        select(DecisionLineage.minutes_item_id, DecisionLineage.superseded_by_id)
        .where(
            DecisionLineage.workspace_id == workspace_of(user),
            DecisionLineage.status == "superseded",
            DecisionLineage.superseded_by_id.isnot(None),
        )
    ).all()
    if not rows:
        return set(), set()

    replaced = {int(item_id) for item_id, _replacement in rows}
    replacement_ids = {
        int(replacement) for _item_id, replacement in rows if replacement is not None
    }
    # The id of the row that replaced the decision -> the minutes item
    # that row stands for.
    replacement_rows = db.execute(
        select(DecisionLineage.id, DecisionLineage.minutes_item_id).where(
            DecisionLineage.id.in_(replacement_ids)
        )
    ).all()
    replacements = {int(item_id) for _row_id, item_id in replacement_rows}
    return replaced, replacements


def _meeting_dates(db: Session, chunk_ids: Sequence[int]) -> dict[int, date]:
    """The day of the meeting behind each candidate."""
    if not chunk_ids:
        return {}
    rows = db.execute(
        select(SearchChunk.id, Meeting.starts_at)
        .join(Meeting, Meeting.id == SearchChunk.meeting_id)
        .where(SearchChunk.id.in_(chunk_ids))
    ).all()
    return {int(chunk_id): starts_at.date() for chunk_id, starts_at in rows}


def rerank(
    db: Session,
    user: User,
    fused: dict[int, float],
    matched: dict[int, int],
    meetings: dict[int, int],
) -> list[Candidate]:
    """Apply freshness and currency to the fused scores.

    Both facts enter as a **factor** and not as an addition.  The
    reason is the scale of the fused scores: a reciprocal rank fusion
    scores a document at ``1 / (k + rank)``, so the whole difference
    between the best document and the tenth is a few percent of the
    best one.  An additive bonus of a fixed size -- a tenth of the
    score -- is therefore *larger* than the entire relevance signal,
    and the reranker stops measuring "more relevant" and starts
    measuring "more recent".  That is the wrong order: a question
    about what a team decided in March must not be answered with the
    risk of a meeting in April.

    A factor keeps the two in the right relationship.  A document that
    is both relevant and recent keeps its lead; a document that is
    only recent is promoted *within* the band its relevance gives it,
    and never past a clearly more relevant one.
    """
    if not fused:
        return []
    chunk_ids = list(fused)
    dates = _meeting_dates(db, chunk_ids)
    item_rows = db.execute(
        select(SearchChunk.id, SearchChunk.minutes_item_id).where(
            SearchChunk.id.in_(chunk_ids)
        )
    ).all()
    item_of = {int(chunk_id): int(item_id) for chunk_id, item_id in item_rows}
    replaced, replacements = _lineage_currency(db, user)

    newest = max(dates.values()) if dates else None
    oldest = min(dates.values()) if dates else None
    span = (newest - oldest).days if newest and oldest else 0

    # The factors are measured on the scale of the fused scores
    # themselves.  A candidate that the fusion put far behind stays
    # behind -- the factors reorder what the two channels found, they
    # never promote a document nobody retrieved.

    ranked: list[Candidate] = []
    for chunk_id, raw_score in fused.items():
        item_id = item_of.get(chunk_id)
        factor = 1.0
        day = dates.get(chunk_id)
        if day and span > 0 and newest:
            recency = (day - oldest).days / span  # 0 = oldest, 1 = newest
            factor *= 1.0 + settings.rerank_freshness_weight * recency
        if item_id is not None:
            # A decision can be both: it replaces an older wording and
            # is replaced by a newer one.  The two adjustments cancel
            # out, which is what a decision in the middle of a chain
            # deserves -- it is history, but it was the current one.
            if item_id in replacements:
                factor *= 1.0 + settings.rerank_currency_weight
            if item_id in replaced:
                factor *= 1.0 - settings.rerank_currency_weight
        adjusted = raw_score * factor
        meeting_id = meetings.get(chunk_id, 0)
        ranked.append((adjusted, matched.get(chunk_id, 0), meeting_id, chunk_id))

    # The chunk id is the tie-breaker: the order has to be the same on
    # every run, or the evaluation measures noise.
    ranked.sort(key=lambda entry: (-entry[0], entry[2], entry[3]))
    return ranked


def _coverage_floor(query_terms: set[str]) -> int:
    """How many terms a document has to hold to answer the question.

    The same rule the lexical channel uses: a document that matches a
    quarter of the terms of the question is a candidate, and one that
    matches fewer is not.  Without it, a question about the budget would
    be answered with every document that mentions the project.
    """
    distinct = len(query_terms)
    if distinct <= 2:
        return 1
    return max(2, -(-distinct // 4))  # ceil(distinct / 4)


def _grounded_candidates(
    db: Session,
    user: User,
    chunk_ids: Sequence[int],
    query_terms: set[str],
    expansion_terms: set[str],
) -> list[int]:
    """The candidates that are about the question, and nothing else.

    A candidate has to hold enough of the question to be about it: the
    terms of the question count fully, the terms of the expansion count
    half -- a document that shares the neighbourhood of the question is
    a softer match, not a different topic.

    This is the rule that keeps the channel from answering a question
    the corpus cannot answer.  A document that shares nothing is not a
    fuzzy match, it is an unrelated text that happens to have a few
    characters in common -- and returning it would turn a refusal into
    a guess.
    """
    if not chunk_ids:
        return []
    terms = chunk_terms(db, list(chunk_ids))
    floor = _coverage_floor(query_terms)
    kept: list[int] = []
    for chunk_id, chunk_term_set in terms.items():
        matched = len(chunk_term_set & query_terms)
        if matched >= floor:
            kept.append(chunk_id)
            continue
        softened = matched + 0.5 * len(chunk_term_set & expansion_terms)
        if softened >= floor:
            kept.append(chunk_id)
    return sorted(kept)


def hybrid_candidates(
    db: Session,
    user: User,
    query: str,
    provider,
    *,
    use_vector: bool = True,
    use_rerank: bool = True,
) -> tuple[list[Candidate], dict[str, Any]]:
    """The fused ranking of both channels, and what happened on the way."""
    lexical = bm25_candidates(db, user, query)
    lexical_ranking = [chunk_id for _score, _matched, _meeting, chunk_id in lexical]
    matched = {chunk_id: count for _score, count, _meeting, chunk_id in lexical}
    meetings = {chunk_id: meeting for _score, _matched, meeting, chunk_id in lexical}

    # The terms of the best lexical hits expand the query of the vector
    # channel: a question about "发布" and a document about "证据跳转"
    # are connected by the meeting they belong to.
    query_terms = set(tokenize(query))
    seed = [
        (chunk_id, score)
        for score, _matched_count, _meeting, chunk_id in lexical[: max(3, settings.expansion_terms // 2)]
    ]
    expansion = expand_query(db, user, seed, query_terms)

    vector_ranking: list[int] = []
    vector_hits: list[tuple[int, float]] = []
    if use_vector:
        vector = query_vector(provider, query, expansion)
        # The candidate set of the second channel: every chunk that holds
        # a term of the question or of the expansion.  It is wider than
        # the one the lexical channel keeps -- that one demands a
        # minimum coverage of the query terms -- and it is the set the
        # vector channel is allowed to reach.
        candidates = candidate_chunks(db, user, query_terms | set(expansion))
        candidates = _grounded_candidates(
            db, user, candidates, query_terms, set(expansion)
        )
        vector_hits = vector_candidates(
            db, user, provider, vector, settings.vector_candidates, chunk_ids=candidates
        )
        vector_ranking = [chunk_id for chunk_id, _similarity in vector_hits]

    fused = rrf_fuse(
        [lexical_ranking, vector_ranking],
        k=settings.rrf_k,
        weights=[settings.rrf_lexical_weight, settings.rrf_vector_weight],
    )
    # A document that neither channel found must not appear: the fusion
    # only reorders what was retrieved.
    candidates = (
        rerank(db, user, fused, matched, meetings)
        if use_rerank
        else [
            (score, matched.get(chunk_id, 0), meetings.get(chunk_id, 0), chunk_id)
            for chunk_id, score in fused.items()
        ]
    )
    candidates.sort(key=lambda entry: (-entry[0], entry[2], entry[3]))

    report = {
        "lexical_hits": len(lexical),
        "vector_hits": len(vector_hits),
        "fused_hits": len(fused),
        "expanded_terms": len(expansion),
        "embedding_model": provider.name if provider else "none",
        "vector_similarity": {str(chunk_id): round(score, 4) for chunk_id, score in vector_hits[:20]},
    }
    return candidates, report


def search_hybrid(
    db: Session,
    user: User,
    query: str,
    limit: int = 5,
    provider=None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The answer of both channels, fused and reranked."""
    from ..embedding import default_provider

    active = provider or default_provider()
    candidates, report = hybrid_candidates(db, user, query, active)
    hits = select_hits(db, user, candidates, limit)
    return hits, report
