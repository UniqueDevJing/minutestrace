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

from sqlalchemy.orm import Session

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
from .infrastructure.search.tokenizer import tokenize
from .models import User

__all__ = [
    "FIELD_LABELS",
    "REFUSAL",
    "approved_corpus",
    "ask_approved",
    "citation_dict",
    "corpus_stats",
    "display_text",
    "ensure_corpora",
    "evidence_ids",
    "item_text",
    "search_approved",
    "tokenize",
]


def approved_corpus(db: Session, user: User) -> list[dict[str, Any]]:
    """Indexable items from the latest approved version of visible meetings."""
    return assemble_corpus(db, user)


def search_approved(db: Session, user: User, query: str, limit: int = 5) -> list[dict[str, Any]]:
    """BM25 over the approved corpus; returns hits above the relevance floor."""
    ensure_corpora(db, user)
    return search_indexed(db, user, query, limit=limit)


REFUSAL = "已批准纪要中没有找到可引用的证据，无法回答该问题。请先确认相关会议纪要已完成人工批准，或换一种问法。"


def ask_approved(db: Session, user: User, question: str, limit: int = 5) -> dict[str, Any]:
    """Extractive answer: verbatim approved items, each with citations.

    ``refused`` is True (and citations empty) when nothing passes the
    relevance floor — the caller must surface that instead of a guess.
    """
    hits = search_approved(db, user, question, limit=limit)
    if not hits:
        return {
            "question": question,
            "refused": True,
            "answer": REFUSAL,
            "citations": [],
            "hits": [],
            "scope": "latest approved minutes of visible meetings only",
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
        for citation in hit["citations"]:
            lines.append(f"  > {citation['speaker']} {citation['timestamp']}：{citation['quote']}")
    return {
        "question": question,
        "refused": False,
        "answer": "\n".join(lines),
        "citations": citations,
        "hits": hits,
        "scope": "latest approved minutes of visible meetings only",
    }
