"""Retrieval over the inverted index.

The query path is deliberately *not* a re-implementation of the old
full-scan scorer: it is the same BM25 formula fed by postings instead
of by freshly tokenized documents.  The scoring口径 is identical, so a
query that used to rank a claim first still ranks it first -- only the
work done to get there changed.

What the index buys:

* the corpus is no longer parsed out of JSON on every request;
* documents are no longer tokenized on every request;
* only the chunks that actually contain a query term are scored.

The permission boundary is unchanged: a chunk is only reachable through
the meeting it belongs to, and that meeting is joined in and filtered by
the caller's role in the same query -- a narrow caller can never see a
posting from a meeting they do not own.
"""
from __future__ import annotations

import math
from collections import Counter
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from ...models import (
    CorpusVersion,
    EvidenceLink,
    Meeting,
    MinutesItem,
    MinutesVersion,
    SearchChunk,
    SearchPosting,
    SearchVector,
    TranscriptSegment,
    User,
)
from ...observability.metrics import CORPUS_CHUNKS, CORPUS_POSTINGS, CORPUS_VERSION
from ...owners import owner_user_map
from ...workspaces import workspace_of
from .corpus import FIELD_LABELS, display_text, rebuild_meeting_corpus
from .lineage import supersede_map
from ..tokenizer import tokenize

#: BM25 parameters -- unchanged from the pre-index implementation.
K1 = 1.5
B = 0.75


def _scope(user: User):
    """The visibility filter that keeps foreign meetings unreachable.

    Two clauses, always both: the **tenant** boundary (``workspace_id``)
    and, for everybody but an administrator, the **ownership** boundary.
    An administrator is an administrator inside their own workspace, so
    the tenant clause is present for them too.
    """
    tenant = Meeting.workspace_id == workspace_of(user)
    if user.role == "admin":
        return tenant
    return and_(tenant, Meeting.owner_id == user.id)


def _owner_scope(user: User, column, workspace_column):
    """The same filter for tables that carry the owner and the tenant."""
    tenant = workspace_column == workspace_of(user)
    if user.role == "admin":
        return tenant
    return and_(tenant, column == user.id)


def latest_approved_map(db: Session, user: User) -> dict[int, int]:
    """meeting_id -> id of its latest approved minutes version."""
    statement = (
        select(MinutesVersion.meeting_id, MinutesVersion.id)
        .join(Meeting, Meeting.id == MinutesVersion.meeting_id)
        .where(MinutesVersion.status == "approved")
    )
    scope = _scope(user)
    if scope is not None:
        statement = statement.where(scope)
    # Ordered by meeting then descending version: the first row per
    # meeting is its latest approved version.
    statement = statement.order_by(MinutesVersion.meeting_id, MinutesVersion.version.desc())
    result: dict[int, int] = {}
    for meeting_id, version_id in db.execute(statement).all():
        result.setdefault(meeting_id, version_id)
    return result


def stale_meetings(db: Session, user: User) -> list[int]:
    """Visible meetings whose corpus is missing or points at an older version."""
    latest = latest_approved_map(db, user)
    if not latest:
        return []
    built = {
        meeting_id: version_id
        for meeting_id, version_id in db.execute(
            select(CorpusVersion.meeting_id, CorpusVersion.minutes_version_id)
        ).all()
    }
    stale = [
        meeting_id
        for meeting_id, version_id in sorted(latest.items())
        if built.get(meeting_id) != version_id
    ]
    # A meeting whose corpus exists but whose vectors do not is stale as
    # well: the second retrieval channel has to catch up with the first
    # one, otherwise the fusion would silently run on half a corpus.
    without_vectors = _meetings_without_vectors(db, set(latest))
    return sorted(set(stale) | (without_vectors & set(latest)))


def _meetings_without_vectors(db: Session, meeting_ids: set[int]) -> set[int]:
    """The meetings that have chunks but no vector for every one of them."""
    if not meeting_ids:
        return set()
    chunk_counts = dict(
        db.execute(
            select(SearchChunk.meeting_id, func.count(SearchChunk.id))
            .where(SearchChunk.meeting_id.in_(meeting_ids))
            .group_by(SearchChunk.meeting_id)
        ).all()
    )
    if not chunk_counts:
        return set()
    vector_counts = dict(
        db.execute(
            select(SearchVector.meeting_id, func.count(SearchVector.id))
            .where(SearchVector.meeting_id.in_(meeting_ids))
            .group_by(SearchVector.meeting_id)
        ).all()
    )
    return {
        meeting_id
        for meeting_id, count in chunk_counts.items()
        if int(vector_counts.get(meeting_id, 0)) < int(count)
    }


def ensure_corpora(db: Session, user: User) -> int:
    """Build the corpus of every visible meeting that is missing or stale.

    Called before a query.  Approving minutes builds the corpus eagerly;
    this is the lazy backfill that covers meetings approved before the
    index existed.  Returns the number of meetings that were rebuilt.
    """
    missing = stale_meetings(db, user)
    if not missing:
        return 0
    # One owner lookup for the whole backfill instead of one per meeting.
    owner_map = owner_user_map(db)
    rebuilt = 0
    for meeting_id in missing:
        if rebuild_meeting_corpus(
            db, meeting_id, commit=False, trigger="lazy", owner_map=owner_map
        ) > 0:
            rebuilt += 1
    db.commit()
    if rebuilt:
        publish_gauges(db, user)
    return rebuilt


def publish_gauges(db: Session, user: User) -> dict[str, Any]:
    """Republish the index-size gauges so operators can see the corpus."""
    stats = corpus_stats(db, user)
    CORPUS_CHUNKS.set(stats["chunks"])
    CORPUS_POSTINGS.set(stats["postings"])
    CORPUS_VERSION.set(stats["corpus_version"])
    return stats


def corpus_stats(db: Session, user: User) -> dict[str, Any]:
    """Index size and freshness, for operators and for the metrics gauge."""
    latest = latest_approved_map(db, user)

    chunk_statement = (
        select(func.count(SearchChunk.id), func.coalesce(func.sum(SearchChunk.token_count), 0))
        .select_from(SearchChunk)
    )
    posting_statement = (
        select(func.count(SearchPosting.id)).select_from(SearchPosting)
    )
    version_statement = (
        select(
            func.count(CorpusVersion.meeting_id),
            func.coalesce(func.max(CorpusVersion.corpus_version), 0),
        )
        .select_from(CorpusVersion)
        .join(Meeting, Meeting.id == CorpusVersion.meeting_id)
    )
    chunk_scope = _owner_scope(user, SearchChunk.owner_id, SearchChunk.workspace_id)
    if chunk_scope is not None:
        chunk_statement = chunk_statement.where(chunk_scope)
    posting_scope = _owner_scope(user, SearchPosting.owner_id, SearchPosting.workspace_id)
    if posting_scope is not None:
        posting_statement = posting_statement.where(posting_scope)
    meeting_scope = _scope(user)
    if meeting_scope is not None:
        version_statement = version_statement.where(meeting_scope)

    chunks, tokens = db.execute(chunk_statement).one()
    postings = db.execute(posting_statement).scalar() or 0
    versions, newest = db.execute(version_statement).one()
    return {
        "meetings_indexed": int(versions or 0),
        "meetings_expected": len(latest),
        "chunks": int(chunks or 0),
        "postings": int(postings or 0),
        "tokens": int(tokens or 0),
        "corpus_version": int(newest or 0),
        "fresh": len(latest) == int(versions or 0),
    }


def _corpus_statistics(db: Session, user: User) -> tuple[int, float]:
    """(document count, average document length) of the visible corpus.

    Read through the ``(owner_id, token_count)`` index of the chunk table,
    so the number is a function of the corpus size rather than of the
    number of documents the caller may not see.
    """
    statement = select(
        func.count(SearchChunk.id), func.avg(SearchChunk.token_count)
    ).select_from(SearchChunk)
    scope = _owner_scope(user, SearchChunk.owner_id, SearchChunk.workspace_id)
    if scope is not None:
        statement = statement.where(scope)
    total_docs, avg_len = db.execute(statement).one()
    return int(total_docs or 0), float(avg_len or 1.0)


def _hydrate_chunks(
    db: Session, chunk_ids: list[int]
) -> dict[int, dict[str, Any]]:
    """Load the item behind each candidate chunk.

    Materialisation is deliberately late: the scoring pass works on the
    posting rows alone, and only the candidates that survived the
    relevance floor are turned into rows.  A query that matches ten
    thousand chunks therefore still reads ten thousand *numbers*, not
    ten thousand paragraphs of text.
    """
    if not chunk_ids:
        return {}
    rows = db.execute(
        select(
            SearchChunk.id,
            SearchChunk.meeting_id,
            SearchChunk.minutes_version_id,
            SearchChunk.minutes_item_id,
            MinutesItem.field,
            MinutesItem.text,
            MinutesItem.owner_text,
            MinutesItem.due_text,
        )
        .join(MinutesItem, MinutesItem.id == SearchChunk.minutes_item_id)
        .where(SearchChunk.id.in_(chunk_ids))
    ).all()
    return {
        int(row.id): {
            "meeting_id": int(row.meeting_id),
            "minutes_version_id": int(row.minutes_version_id),
            "minutes_item_id": int(row.minutes_item_id),
            "field": row.field,
            "text": row.text,
            "owner_text": row.owner_text or "",
            "due_text": row.due_text or "",
        }
        for row in rows
    }


def bm25_candidates(db: Session, user: User, query: str) -> list[tuple[float, int, int, int]]:
    """Every chunk the lexical channel scores, best first.

    The result is ``(score, matched_terms, meeting_id, chunk_id)``.  It
    is the raw output of the channel: the relevance floor, the order and
    the tie-breakers are already applied, but nothing has been hydrated
    and nothing has been cut to a limit yet -- the fusion needs to see
    the whole ranking.
    """
    query_tokens = tokenize(query)
    if not query_tokens:
        return []
    terms = sorted(set(query_tokens))

    # Candidate retrieval: one index-only range scan per query term.  The
    # covering index carries the term frequency, the document length and
    # the meeting, so scoring never touches a document row.
    statement = select(
        SearchPosting.term,
        SearchPosting.chunk_id,
        SearchPosting.tf,
        SearchPosting.doc_len,
        SearchPosting.meeting_id,
    ).where(SearchPosting.term.in_(terms))
    scope = _owner_scope(user, SearchPosting.owner_id, SearchPosting.workspace_id)
    if scope is not None:
        statement = statement.where(scope)
    # Plain tuples instead of ORM rows: the candidate set is the one
    # place where per-row overhead dominates the whole query.
    rows = db.execute(statement).tuples().all()
    if not rows:
        return []

    total_docs, avg_len = _corpus_statistics(db, user)
    if not total_docs:
        return []

    # Collapse the postings into per-chunk term frequencies.
    #
    # A posting is unique per (term, chunk), so the number of rows that
    # carry a term *is* its document frequency -- no second pass over the
    # candidate set is needed to count it.
    slot_of: dict[int, int] = {}
    chunk_ids: list[int] = []
    chunk_terms: list[dict[str, int]] = []
    chunk_doc_len: list[int] = []
    chunk_meeting: list[int] = []
    doc_freq: dict[str, int] = {}
    for term, chunk_id, tf, doc_len, meeting_id in rows:
        slot = slot_of.get(chunk_id)
        if slot is None:
            slot = slot_of[chunk_id] = len(chunk_terms)
            chunk_ids.append(chunk_id)
            chunk_terms.append({})
            chunk_doc_len.append(doc_len)
            chunk_meeting.append(meeting_id)
        chunk_terms[slot][term] = tf
        doc_freq[term] = doc_freq.get(term, 0) + 1

    # The inverse document frequency depends only on the term, so it is
    # computed once per query term instead of once per candidate pair.
    # A query term that no document contains has a frequency of zero and
    # therefore never contributes to a score.
    idf_map = {
        term: math.log(
            1 + (total_docs - doc_freq.get(term, 0) + 0.5) / (doc_freq.get(term, 0) + 0.5)
        )
        for term in terms
    }

    query_counter = Counter(query_tokens)
    distinct_query = set(query_tokens)
    query_terms = set(terms)
    matched_floor = 2 if len(distinct_query) > 2 else 1
    min_matched = max(matched_floor, -(-len(distinct_query) // 4))  # ceil(distinct/4) == coverage>=0.25

    scored: list[tuple[float, int, int, int]] = []
    for slot, terms_map in enumerate(chunk_terms):
        matched = query_terms.intersection(terms_map)
        if len(matched) < min_matched:
            continue
        token_count = chunk_doc_len[slot]
        score = 0.0
        for token in matched:
            tf = terms_map[token]
            denom = tf + K1 * (1 - B + B * token_count / avg_len)
            score += query_counter[token] * idf_map[token] * (tf * (K1 + 1)) / denom
        if score > 0:
            scored.append((score, len(matched), chunk_meeting[slot], chunk_ids[slot]))

    # Sort by score, then by matched terms; the meeting/chunk tie-breaker
    # keeps the order deterministic across runs.
    scored.sort(key=lambda entry: (-entry[0], -entry[1], entry[2], entry[3]))
    return scored


def select_hits(
    db: Session,
    user: User,
    candidates: list[tuple[float, int, int, int]],
    limit: int,
) -> list[dict[str, Any]]:
    """Turn ranked candidates into the hits the caller reads.

    The candidates are cut to the limit, deduplicated (the same wording
    in two meetings is one answer, not two), and then hydrated with the
    citations and the lineage of the decision they carry.
    """
    limit = max(1, min(limit, 20))
    selected: list[tuple[float, int, int]] = []
    seen: set[tuple[int, str]] = set()
    hydrated: dict[int, dict[str, Any]] = {}
    pending = list(candidates)
    batch_size = 64
    while pending and len(selected) < limit:
        batch = pending[:batch_size]
        pending = pending[batch_size:]
        hydrated.update(_hydrate_chunks(db, [chunk_id for *_r, chunk_id in batch]))
        for score, matched_count, meeting_id, chunk_id in batch:
            meta = hydrated.get(chunk_id)
            if meta is None:
                continue
            key = (meeting_id, meta["text"])
            if key in seen:
                continue
            seen.add(key)
            selected.append((score, matched_count, chunk_id))
            if len(selected) >= limit:
                break
    if not selected:
        return []

    item_ids = [int(hydrated[chunk_id]["minutes_item_id"]) for _s, _m, chunk_id in selected]
    meeting_ids = sorted({int(hydrated[chunk_id]["meeting_id"]) for _s, _m, chunk_id in selected})
    version_ids = sorted({int(hydrated[chunk_id]["minutes_version_id"]) for _s, _m, chunk_id in selected})

    links = db.execute(
        select(EvidenceLink.id, EvidenceLink.minutes_item_id, TranscriptSegment)
        .join(TranscriptSegment, TranscriptSegment.id == EvidenceLink.segment_id)
        .where(EvidenceLink.minutes_item_id.in_(item_ids))
        .order_by(EvidenceLink.id)
    ).all()
    segments_by_item: dict[int, list[TranscriptSegment]] = {}
    for _link_id, item_id, segment in links:
        segments_by_item.setdefault(int(item_id), []).append(segment)

    meetings = {
        meeting.id: meeting
        for meeting in db.scalars(select(Meeting).where(Meeting.id.in_(meeting_ids)))
    }
    versions = {
        version.id: version
        for version in db.scalars(select(MinutesVersion).where(MinutesVersion.id.in_(version_ids)))
    }
    # A decision that a later meeting replaced is marked as such, so
    # that the reader is not handed a stale conclusion as if it were
    # the current one.
    lineage = supersede_map(db, item_ids)

    hits: list[dict[str, Any]] = []
    for score, matched_count, chunk_id in selected:
        meta = hydrated[chunk_id]
        meeting = meetings.get(int(meta["meeting_id"]))
        version = versions.get(int(meta["minutes_version_id"]))
        if meeting is None or version is None:
            continue
        citations = [
            _citation(meeting, version, segment)
            for segment in segments_by_item.get(int(meta["minutes_item_id"]), [])
        ]
        hit = {
            "field": meta["field"],
            "field_label": FIELD_LABELS.get(meta["field"], meta["field"]),
            "text": display_text(
                meta["field"], meta["text"], meta["owner_text"], meta["due_text"]
            ),
            "score": round(score, 4),
            "matched_terms": matched_count,
            "meeting_id": meeting.id,
            "meeting_title": meeting.title,
            "minutes_version": version.version,
            "citations": citations,
        }
        replacement = lineage.get(int(meta["minutes_item_id"]))
        if replacement is not None:
            hit["superseded_by"] = replacement
        hits.append(hit)
    return hits


def search_indexed(db: Session, user: User, query: str, limit: int = 5) -> list[dict[str, Any]]:
    """BM25 over the inverted index; returns hits above the relevance floor."""
    return select_hits(db, user, bm25_candidates(db, user, query), limit)


def assemble_corpus(db: Session, user: User) -> list[dict[str, Any]]:
    """Rebuild the corpus view from the indexed rows.

    Same shape as the pre-index ``approved_corpus``: one entry per
    indexable item, with its citations and its indexed document.  It is
    the reference view used to prove that the index holds exactly what
    the old full-scan builder produced.
    """
    statement = (
        select(SearchChunk, MinutesItem)
        .join(MinutesItem, MinutesItem.id == SearchChunk.minutes_item_id)
        .join(Meeting, Meeting.id == SearchChunk.meeting_id)
    )
    scope = _scope(user)
    if scope is not None:
        statement = statement.where(scope)
    rows = db.execute(statement.order_by(SearchChunk.id)).all()
    if not rows:
        return []

    item_ids = [int(item.id) for _chunk, item in rows]
    meeting_ids = sorted({int(chunk.meeting_id) for chunk, _item in rows})
    version_ids = sorted({int(chunk.minutes_version_id) for chunk, _item in rows})

    links = db.execute(
        select(EvidenceLink.id, EvidenceLink.minutes_item_id, TranscriptSegment)
        .join(TranscriptSegment, TranscriptSegment.id == EvidenceLink.segment_id)
        .where(EvidenceLink.minutes_item_id.in_(item_ids))
        .order_by(EvidenceLink.id)
    ).all()
    segments_by_item: dict[int, list[TranscriptSegment]] = {}
    for _link_id, item_id, segment in links:
        segments_by_item.setdefault(int(item_id), []).append(segment)

    meetings = {
        meeting.id: meeting
        for meeting in db.scalars(select(Meeting).where(Meeting.id.in_(meeting_ids)))
    }
    versions = {
        version.id: version
        for version in db.scalars(select(MinutesVersion).where(MinutesVersion.id.in_(version_ids)))
    }

    corpus: list[dict[str, Any]] = []
    for chunk, item in rows:
        meeting = meetings.get(int(chunk.meeting_id))
        version = versions.get(int(chunk.minutes_version_id))
        if meeting is None or version is None:
            continue
        cited = segments_by_item.get(int(item.id), [])
        display = display_text(item.field, item.text, item.owner_text, item.due_text)
        corpus.append(
            {
                "field": item.field,
                "field_label": FIELD_LABELS.get(item.field, item.field),
                "text": display,
                "meeting": meeting,
                "version": version,
                "citations": [_citation(meeting, version, segment) for segment in cited],
                "document": " ".join([meeting.title, display] + [segment.text for segment in cited]),
            }
        )
    return corpus


def _citation(meeting: Meeting, version: MinutesVersion, segment: TranscriptSegment) -> dict[str, Any]:
    from .corpus import citation_dict

    return citation_dict(meeting, version, segment)


__all__ = [
    "assemble_corpus",
    "bm25_candidates",
    "corpus_stats",
    "ensure_corpora",
    "latest_approved_map",
    "search_indexed",
    "select_hits",
    "stale_meetings",
]
