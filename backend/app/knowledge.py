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

Retrieval is lexical BM25 over Chinese character bigrams + latin tokens.
That is honest about what it is: no embedding provider is configured in this
deployment, and a hashed/pseudo embedding would only pretend to be semantic
search. The corpus builder is the seam where a real vector index can be
added later without changing the approval/citation contract.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Meeting, MinutesVersion, TranscriptSegment, User
from .utils import iso, json_loads

_FIELD_LABELS = {
    "topics": "议题",
    "decisions": "会议决策",
    "action_items": "行动项",
    "open_questions": "待确认",
    "risks": "风险",
    "facts": "事实",
}

# Question filler that carries no retrieval signal. Content words are kept.
_STOP_BIGRAMS = {
    "什么", "哪些", "是否", "如何", "怎么", "为何", "为什么", "请问", "一下",
    "关于", "有没有", "多少", "何时", "谁负", "负责",  # 负责 alone is filler; 负责人 bigrams still match via 责人
    "会议", "纪要", "里面", "提到", "说过", "讨论", "内容",
}
_CJK = re.compile(r"[一-鿿]")
_LATIN = re.compile(r"[a-z0-9][a-z0-9_\-]*")


def tokenize(text: str) -> list[str]:
    """Chinese bigrams (+unigrams for short runs) and latin word tokens."""
    lowered = (text or "").lower()
    tokens: list[str] = []
    for match in _LATIN.finditer(lowered):
        word = match.group(0)
        if len(word) >= 2:
            tokens.append(word)
    cjk_runs = re.findall(r"[一-鿿]+", lowered)
    for run in cjk_runs:
        if len(run) == 1:
            tokens.append(run)
            continue
        for i in range(len(run) - 1):
            bigram = run[i : i + 2]
            if bigram not in _STOP_BIGRAMS:
                tokens.append(bigram)
    return tokens


def format_timestamp(start_ms: int) -> str:
    total_seconds = max(0, int(start_ms)) // 1000
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"


def citation_dict(meeting: Meeting, version: MinutesVersion, segment: TranscriptSegment) -> dict[str, Any]:
    return {
        "meeting_id": meeting.id,
        "meeting_title": meeting.title,
        "meeting_starts_at": iso(meeting.starts_at),
        "minutes_version": version.version,
        "segment_id": segment.id,
        "speaker": segment.speaker_name or segment.speaker_label,
        "start_ms": segment.start_ms,
        "end_ms": segment.end_ms,
        "timestamp": format_timestamp(segment.start_ms),
        "quote": segment.text,
        "evidence_hash": segment.evidence_hash,
    }


def _item_text(field: str, item: dict[str, Any]) -> str:
    if field == "topics":
        title = str(item.get("title") or "").strip()
        summary = str(item.get("summary") or "").strip()
        return f"{title}：{summary}".strip("：") if summary else title
    text = str(item.get("text") or "").strip()
    if field == "action_items":
        owner = str(item.get("owner") or "待确认")
        due = str(item.get("due") or "待确认")
        text = f"{text}（负责人：{owner}；截止：{due}）"
    return text


def _evidence_ids(field: str, item: dict[str, Any]) -> list[int]:
    raw = item.get("segment_ids") if field == "facts" else item.get("evidence_segment_ids")
    ids: list[int] = []
    for value in raw or []:
        try:
            ids.append(int(value))
        except (TypeError, ValueError):
            continue
    return ids


def approved_corpus(db: Session, user: User) -> list[dict[str, Any]]:
    """Indexable items from the latest approved version of visible meetings."""
    meeting_stmt = select(Meeting)
    if user.role != "admin":
        meeting_stmt = meeting_stmt.where(Meeting.owner_id == user.id)
    meetings = {meeting.id: meeting for meeting in db.scalars(meeting_stmt)}
    if not meetings:
        return []

    approved = list(
        db.scalars(
            select(MinutesVersion)
            .where(
                MinutesVersion.meeting_id.in_(meetings.keys()),
                MinutesVersion.status == "approved",
            )
            .order_by(MinutesVersion.meeting_id, MinutesVersion.version.desc())
        )
    )
    latest_by_meeting: dict[int, MinutesVersion] = {}
    for version in approved:
        latest_by_meeting.setdefault(version.meeting_id, version)
    if not latest_by_meeting:
        return []

    segments_by_meeting: dict[int, dict[int, TranscriptSegment]] = {}
    for segment in db.scalars(
        select(TranscriptSegment).where(
            TranscriptSegment.meeting_id.in_(latest_by_meeting.keys())
        )
    ):
        segments_by_meeting.setdefault(segment.meeting_id, {})[segment.id] = segment

    corpus: list[dict[str, Any]] = []
    for meeting_id, version in latest_by_meeting.items():
        meeting = meetings[meeting_id]
        segments = segments_by_meeting.get(meeting_id, {})
        content = json_loads(version.content_json, {})
        for field in ("topics", "decisions", "action_items", "open_questions", "risks", "facts"):
            for item in content.get(field) or []:
                if not isinstance(item, dict):
                    continue
                # Statement facts are not composed into minutes sections;
                # other fact kinds already appear as decision/action/risk
                # items and indexing both would double-count one claim.
                if field == "facts" and item.get("kind") != "statement":
                    continue
                text = _item_text(field, item)
                if not text:
                    continue
                cited = [segments[sid] for sid in _evidence_ids(field, item) if sid in segments]
                if not cited:
                    # No resolvable evidence in the same meeting: the claim
                    # must not be answerable, however relevant it looks.
                    continue
                corpus.append(
                    {
                        "field": field,
                        "field_label": _FIELD_LABELS[field],
                        "text": text,
                        "meeting": meeting,
                        "version": version,
                        "citations": [citation_dict(meeting, version, seg) for seg in cited],
                        "document": " ".join(
                            [meeting.title, text] + [seg.text for seg in cited]
                        ),
                    }
                )
    return corpus


def search_approved(db: Session, user: User, query: str, limit: int = 5) -> list[dict[str, Any]]:
    """BM25 over the approved corpus; returns hits above the relevance floor."""
    query_tokens = tokenize(query)
    if not query_tokens:
        return []
    corpus = approved_corpus(db, user)
    if not corpus:
        return []

    doc_tokens = [tokenize(entry["document"]) for entry in corpus]
    doc_freq: Counter[str] = Counter()
    for tokens in doc_tokens:
        doc_freq.update(set(tokens))
    total_docs = len(corpus)
    avg_len = sum(len(tokens) for tokens in doc_tokens) / total_docs or 1.0
    query_counter = Counter(query_tokens)
    distinct_query = set(query_tokens)

    scored: list[tuple[float, int, dict[str, Any]]] = []
    k1, b = 1.5, 0.75
    for entry, tokens in zip(corpus, doc_tokens):
        if not tokens:
            continue
        term_freq = Counter(tokens)
        matched = distinct_query & set(term_freq)
        # Relevance floor: one shared bigram out of a long question is
        # coincidence, not evidence. Short queries may match on one token.
        coverage = len(matched) / len(distinct_query)
        if not matched or coverage < 0.25:
            continue
        if len(matched) < 2 and len(distinct_query) > 2:
            continue
        score = 0.0
        for token in matched:
            idf = math.log(1 + (total_docs - doc_freq[token] + 0.5) / (doc_freq[token] + 0.5))
            tf = term_freq[token]
            denom = tf + k1 * (1 - b + b * len(tokens) / avg_len)
            score += query_counter[token] * idf * (tf * (k1 + 1)) / denom
        if score > 0:
            scored.append((score, len(matched), entry))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    hits: list[dict[str, Any]] = []
    seen_texts: set[tuple[int, str]] = set()
    for score, matched_count, entry in scored:
        key = (entry["meeting"].id, entry["text"])
        if key in seen_texts:
            continue
        seen_texts.add(key)
        hits.append(
            {
                "field": entry["field"],
                "field_label": entry["field_label"],
                "text": entry["text"],
                "score": round(score, 4),
                "matched_terms": matched_count,
                "meeting_id": entry["meeting"].id,
                "meeting_title": entry["meeting"].title,
                "minutes_version": entry["version"].version,
                "citations": entry["citations"],
            }
        )
        if len(hits) >= max(1, min(limit, 20)):
            break
    return hits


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
