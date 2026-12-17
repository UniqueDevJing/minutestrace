"""Stage 4: cross-meeting evidence retrieval over *approved* minutes only.

Trust boundaries (deliberately stricter than a generic RAG demo):

* Only the latest ``approved`` minutes version of each meeting visible to the
  caller is indexed. Drafts / waiting-human revisions never enter the corpus,
  so an unreviewed model claim cannot be quoted back as organisational fact.
* An item is indexable only if at least one of its evidence segment IDs
  resolves to a transcript segment of the *same* meeting. Items whose
  evidence was lost or forged are excluded, not answered from.
* Answers are extractive: every sentence is a verbatim approved item plus a
  structured citation (meeting, version, speaker, timestamp, segment id and
  the original quote). No LLM paraphrase is generated here, so the answer
  cannot drift from the approved wording.
* When retrieval finds nothing above the relevance floor the answer is an
  explicit refusal with zero citations, never a best-effort guess.

How it works now
----------------
Retrieval used to rebuild the whole corpus on every query: parse every
approved minutes payload out of JSON, load every transcript segment,
re-tokenize every document, then score.  That was O(全量) per request.

The corpus now lives in an inverted index (see
``app.infrastructure.search``): one row per indexable item, one chunk per
item, and postings from term to chunk.  A query tokenizes once, looks its
terms up in the postings and scores only the chunks that contain them.
The BM25 scoring口径 is unchanged, so ranking does not move -- only the
work done to produce it does.

This module remains the public face of the capability: the HTTP API, the
MCP server and the evaluation scripts all go through it.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, aliased

from .infrastructure.search.corpus import (
    FIELD_LABELS,
    citation_dict,
    display_text,
    evidence_ids,
    item_text,
)
from .infrastructure.search.index import (
    assemble_corpus,
    corpus_stats,
    ensure_corpora,
    search_indexed,
)
from .infrastructure.search.lineage import STATUS_SUPERSEDED
from .infrastructure.tokenizer import tokenize
from .models import DEFAULT_WORKSPACE_ID, DecisionLineage, Meeting, User
from .settings import settings
from .workspaces import meeting_visibility, workspace_of

__all__ = [
    "FIELD_LABELS",
    "REFUSAL",
    "approved_corpus",
    "ask_approved",
    "citation_dict",
    "corpus_stats",
    "decision_updates_for_meeting",
    "display_text",
    "ensure_corpora",
    "evidence_ids",
    "item_text",
    "list_decision_updates",
    "search_approved",
    "search_approved_with_report",
    "tokenize",
]


def approved_corpus(db: Session, user: User) -> list[dict[str, Any]]:
    """Indexable items from the latest approved version of visible meetings."""
    return assemble_corpus(db, user)


def search_approved(db: Session, user: User, query: str, limit: int = 5) -> list[dict[str, Any]]:
    """The hits of the approved corpus, ranked by the configured strategy."""
    hits, _report = search_approved_with_report(db, user, query, limit=limit)
    return hits


def resolve_strategy(strategy: str = "") -> tuple[str, str]:
    """Which channels answer a search, and what the strategy is called.

    The strategies are:

    * ``lexical`` -- the inverted index and the reranker;
    * ``hybrid`` -- the inverted index and the vector channel, fused;
    * ``bm25`` -- the inverted index alone (the baseline the evaluation
      compares against);
    * ``auto`` -- the default: the vector channel joins only when the
      embedding provider can actually provide semantics.

    The last one is the honest answer for the two providers this
    product ships with.  The offline provider is a hashed projection
    of the term vector: it finds the documents that contain the words
    of the question, which is what the inverted index already does.
    The measurement on the hard evaluation set shows the difference
    between the two providers' worth:

    ==================  ======  ======  ======  ==========
    channel             R@1     R@5      MRR     nDCG@10
    ==================  ======  ======  ======  ==========
    BM25                0.0000  0.7500  0.3333  0.5125
    BM25 + rerank       0.7500  1.0000  1.0000  0.9732
    + vector channel    0.7500  1.0000  1.0000  0.9732
    vector channel only 0.0000  0.8889  0.2968  0.4982
    ==================  ======  ======  ======  ==========

    The gain is the reranker's -- the freshness of a meeting and the
    currency of a decision.  The vector channel adds nothing with the
    offline provider, and the weight sweep confirms it: from 0.00 to
    0.60 the metrics do not move at all, because the channel never
    reaches a document the lexical channel did not reach.  With a
    semantic model it does, so the channel is switched on there.
    """
    from .infrastructure.embedding import default_provider

    chosen = (strategy or settings.retrieval_strategy or "auto").strip().lower()
    if chosen == "bm25":
        return "bm25", "bm25"
    if chosen == "lexical":
        return "lexical", "lexical"
    if chosen == "hybrid":
        return "hybrid", "hybrid"
    if chosen != "auto":
        raise ValueError(f"未知的检索策略：{chosen}")

    # "auto": the vector channel earns its cost only when the provider
    # can reach documents the words of the question do not appear in.
    provider = default_provider()
    if getattr(provider, "semantic", False):
        return "hybrid", "auto"
    return "lexical", "auto"


def search_approved_with_report(
    db: Session,
    user: User,
    query: str,
    limit: int = 5,
    strategy: str = "",
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The hits of the approved corpus, and what the search actually did.

    The report is part of the answer on purpose: an operator has to be
    able to see which channels ran, how many candidates each of them
    produced and which embedding model was used.  A ranking that cannot
    be explained is a ranking nobody can trust.
    """
    ensure_corpora(db, user)
    resolved, called = resolve_strategy(strategy)
    if resolved == "bm25":
        hits = search_indexed(db, user, query, limit=limit)
        return hits, {"strategy": "bm25", "requested": called, "channels": ["lexical"]}

    from .infrastructure.search.hybrid import search_hybrid

    if resolved == "lexical":
        # The lexical channel and the reranker, without the second
        # pass over the corpus that a vector channel costs.
        from .infrastructure.embedding import default_provider
        from .infrastructure.search.hybrid import hybrid_candidates
        from .infrastructure.search.index import select_hits

        provider = default_provider()
        candidates, report = hybrid_candidates(
            db, user, query, provider, use_vector=False, use_rerank=True
        )
        hits = select_hits(db, user, candidates, limit)
        report["strategy"] = "lexical"
        report["requested"] = called
        report["channels"] = ["lexical", "rerank"]
        report["embedding_model"] = provider.name
        return hits, report

    hits, report = search_hybrid(db, user, query, limit=limit)
    report["strategy"] = "hybrid"
    report["requested"] = called
    report["channels"] = ["lexical", "vector", "rerank"]
    return hits, report


REFUSAL = "已批准纪要中没有找到可引用的证据，无法回答该问题。请先确认相关会议纪要已完成人工批准，或换一种问法。"


def _update_payload(
    row: DecisionLineage,
    replacement: DecisionLineage,
    origin: Meeting,
    newer: Meeting,
) -> dict[str, Any]:
    """One replaced decision, in the shape both readers need."""
    return {
        "decision_text": row.decision_text,
        "decided_on": row.decided_on.isoformat() if row.decided_on else "",
        "superseded_on": replacement.decided_on.isoformat() if replacement.decided_on else "",
        "replacement_text": replacement.decision_text,
        "meeting_id": int(origin.id),
        "meeting_title": origin.title,
        "replacement_meeting_id": int(newer.id),
        "replacement_meeting_title": newer.title,
    }


def decision_updates_for_meeting(db: Session, meeting: Meeting) -> dict[str, dict[str, Any]]:
    """Which decisions of this meeting a later meeting replaced.

    The result is keyed by the wording of the original decision, so the
    minutes view can put the update right under the decision it belongs
    to.  Only the *approved* corpus carries a lineage, so a draft never
    claims that its wording was replaced.
    """
    workspace_id = int(meeting.workspace_id or DEFAULT_WORKSPACE_ID)
    replacement = aliased(DecisionLineage)
    newer = aliased(Meeting)
    rows = db.execute(
        select(DecisionLineage, replacement, newer)
        .join(replacement, replacement.id == DecisionLineage.superseded_by_id)
        .join(newer, newer.id == replacement.meeting_id)
        .where(
            DecisionLineage.workspace_id == workspace_id,
            DecisionLineage.meeting_id == meeting.id,
            DecisionLineage.status == STATUS_SUPERSEDED,
            DecisionLineage.superseded_by_id.isnot(None),
        )
    ).all()
    updates: dict[str, dict[str, Any]] = {}
    for row, newer_row, newer_meeting in rows:
        payload = _update_payload(row, newer_row, meeting, newer_meeting)
        updates[row.decision_text] = {
            "decided_on": payload["decided_on"],
            "superseded_on": payload["superseded_on"],
            "text": payload["replacement_text"],
            "meeting_id": payload["replacement_meeting_id"],
            "meeting_title": payload["replacement_meeting_title"],
        }
    return updates


def list_decision_updates(db: Session, user: User, limit: int = 20) -> list[dict[str, Any]]:
    """The decisions of the workspace that a later meeting replaced.

    This is the "时效" half of the lineage.  The search marks a stale hit
    only when somebody happens to ask for it; this list shows what
    changed without having to remember the old wording first.

    Both ends of the link are checked against the visibility of the
    caller: a member must not learn what another member's meeting
    decided, and a decision of another workspace never appears here.
    """
    origin = aliased(Meeting)
    newer = aliased(Meeting)
    replacement = aliased(DecisionLineage)
    rows = db.execute(
        select(DecisionLineage, replacement, origin, newer)
        .join(replacement, replacement.id == DecisionLineage.superseded_by_id)
        .join(origin, origin.id == DecisionLineage.meeting_id)
        .join(newer, newer.id == replacement.meeting_id)
        .where(
            DecisionLineage.workspace_id == workspace_of(user),
            DecisionLineage.status == STATUS_SUPERSEDED,
            DecisionLineage.superseded_by_id.isnot(None),
            meeting_visibility(user, origin),
            meeting_visibility(user, newer),
        )
        .order_by(replacement.decided_on.desc(), DecisionLineage.id.desc())
        .limit(max(1, int(limit)))
    ).all()
    return [
        _update_payload(row, replacement_row, origin_meeting, newer_meeting)
        for row, replacement_row, origin_meeting, newer_meeting in rows
    ]


def ask_approved(db: Session, user: User, question: str, limit: int = 5, strategy: str = "") -> dict[str, Any]:
    """Extractive answer: verbatim approved items, each with citations.

    ``refused`` is True (and citations empty) when nothing passes the
    relevance floor — the caller must surface that instead of a guess.
    """
    hits, report = search_approved_with_report(db, user, question, limit=limit, strategy=strategy)
    if not hits:
        return {
            "question": question,
            "refused": True,
            "answer": REFUSAL,
            "citations": [],
            "hits": [],
            "scope": "latest approved minutes of visible meetings only",
            "retrieval": report,
        }
    lines: list[str] = []
    citations: list[dict[str, Any]] = []
    seen_segments: set[int] = set()
    for hit in hits:
        refs = []
        for citation in hit["citations"]:
            refs.append(
                f"《{citation['meeting_title']}》V{citation['minutes_version']} "
                f"{citation['speaker']} {citation['timestamp']} 片段#{citation['segment_id']}"
            )
            if citation["segment_id"] not in seen_segments:
                seen_segments.add(citation["segment_id"])
                citations.append(citation)
        lines.append(f"- [{hit['field_label']}] {hit['text']}（证据：{'；'.join(refs)}）")
        replacement = hit.get("superseded_by")
        if replacement:
            # The decision was replaced later: saying so is the whole
            # point of the lineage.  A reader who does not see it will
            # act on a conclusion that no longer holds.
            lines.append(
                f"  > ⚠ 该结论已被 {replacement['decided_on']} 的会议更新为："
                f"{replacement['text']}"
            )
        for citation in hit["citations"]:
            lines.append(f"  > {citation['speaker']} {citation['timestamp']}：{citation['quote']}")
    return {
        "question": question,
        "refused": False,
        "answer": "\n".join(lines),
        "citations": citations,
        "hits": hits,
        "scope": "latest approved minutes of visible meetings only",
        "retrieval": report,
    }
