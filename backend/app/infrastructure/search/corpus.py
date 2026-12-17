"""Corpus construction: minutes payload -> queryable rows + inverted index.

The retrieval corpus used to be rebuilt from scratch on *every* query:
all approved minutes were parsed out of JSON, all transcript segments
were loaded, and every document was tokenized again before BM25 could
run.  That is O(全量) per keystroke and it is the only algorithm-level
bottleneck in the product.

This module turns the same corpus into rows:

``mt_minutes_item``    one row per structured item (议题/决策/行动项/…)
``mt_evidence_link``   item -> transcript segment relations
``mt_search_chunk``    one searchable block per item, with its token count
``mt_search_posting``  the inverted index: term -> chunk + term frequency
``mt_corpus_version``  per-meeting corpus state, bumped on every rebuild

The trust boundary is preserved exactly: only the latest *approved*
version of a meeting is indexed, and only items whose evidence resolves
to a transcript segment of the *same* meeting become searchable.
"""
from __future__ import annotations

import threading
import time
from collections import Counter
from dataclasses import dataclass, field as dataclass_field
from typing import Any

from sqlalchemy import delete, insert, select, update
from sqlalchemy.orm import Session

from ...models import (
    CorpusVersion,
    DecisionLineage,
    EvidenceLink,
    Meeting,
    MinutesItem,
    MinutesVersion,
    SearchChunk,
    SearchPosting,
    SearchVector,
    TranscriptSegment,
)
from ...observability.metrics import record_corpus_build
from ...due_dates import resolve_due_date
from ...owners import owner_user_map, resolve_owner_id
from ...utils import PENDING_LABEL, format_timestamp, iso, json_loads
from ..embedding import default_provider
from .lineage import link_meeting_decisions
from ..tokenizer import tokenize
from .vectors import store_vectors

#: Display label per minutes field.
FIELD_LABELS = {
    "topics": "议题",
    "decisions": "会议决策",
    "action_items": "行动项",
    "open_questions": "待确认",
    "risks": "风险",
    "facts": "事实",
}

#: Fields that become searchable rows, in the order they are written.
INDEXED_FIELDS = ("topics", "decisions", "action_items", "open_questions", "risks", "facts")

#: Corpus rebuilds are rare (on approval, plus a lazy backfill), so one
#: process-wide lock is enough -- and it keeps two workers from building
#: the same meeting at the same time.
_BUILD_LOCK = threading.Lock()


@dataclass
class PreparedItem:
    """One indexable item, resolved against the transcript."""

    field: str
    ordinal: int
    text: str
    owner_text: str
    due_text: str
    needs_confirmation: bool
    fact_kind: str
    evidence: list[TranscriptSegment] = dataclass_field(default_factory=list)
    document: str = ""
    tokens: list[str] = dataclass_field(default_factory=list)


def citation_dict(meeting: Meeting, version: MinutesVersion, segment: TranscriptSegment) -> dict[str, Any]:
    """The citation payload attached to every retrieved claim."""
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


def item_text(field: str, item: dict[str, Any]) -> str:
    """The clean item text, without the owner/due suffix."""
    if field == "topics":
        title = str(item.get("title") or "").strip()
        summary = str(item.get("summary") or "").strip()
        return f"{title}：{summary}".strip("：") if summary else title
    return str(item.get("text") or "").strip()


def display_text(field: str, text: str, owner_text: str = "", due_text: str = "") -> str:
    """The item text as the user sees it (owner/due appended for actions).

    The owner/due that were never assigned are shown with the display
    label; the *stored* value stays empty.  The rendering is kept
    byte-compatible with the pre-index implementation so that the
    indexed document -- and therefore every BM25 score -- is unchanged.
    """
    if field == "action_items":
        owner = owner_text or PENDING_LABEL
        due = due_text or PENDING_LABEL
        return f"{text}（负责人：{owner}；截止：{due}）"
    return text


def evidence_ids(field: str, item: dict[str, Any]) -> list[int]:
    raw = item.get("segment_ids") if field == "facts" else item.get("evidence_segment_ids")
    ids: list[int] = []
    for value in raw or []:
        try:
            ids.append(int(value))
        except (TypeError, ValueError):
            continue
    return ids


def _owner_and_due(field: str, item: dict[str, Any]) -> tuple[str, str]:
    """The owner/due of an item, normalised to "unassigned means empty".

    Minutes written before the sentinel was removed still carry the old
    magic word; it is folded into the empty value here so the index holds
    the same thing either way.
    """
    if field != "action_items":
        return "", ""
    owner = str(item.get("owner") or "").strip()
    due = str(item.get("due") or "").strip()
    if owner == PENDING_LABEL:
        owner = ""
    if due == PENDING_LABEL:
        due = ""
    return owner, due


def _needs_confirmation(
    field: str, owner_text: str, due_text: str, flagged: bool = False
) -> bool:
    """Whether the item still misses a field the human has to fill in.

    The flag is a fact about the data, not a magic string that has to be
    matched: an unassigned owner or due date *is* the condition.
    """
    if field != "action_items":
        return False
    return bool(flagged) or not owner_text or not due_text


def latest_approved_version(db: Session, meeting_id: int) -> MinutesVersion | None:
    """The latest approved minutes version of one meeting."""
    return db.scalar(
        select(MinutesVersion)
        .where(MinutesVersion.meeting_id == meeting_id, MinutesVersion.status == "approved")
        .order_by(MinutesVersion.version.desc())
        .limit(1)
    )


def prepare_items(
    content: dict[str, Any],
    meeting_title: str,
    segments: dict[int, TranscriptSegment],
) -> list[PreparedItem]:
    """Resolve the indexable items of one minutes payload.

    The trust rules live here: statement facts only, items with a
    non-empty text, and evidence that resolves inside the same meeting.
    """
    prepared: list[PreparedItem] = []
    for field in INDEXED_FIELDS:
        ordinal = 0
        for item in content.get(field) or []:
            if not isinstance(item, dict):
                continue
            # Statement facts are not composed into minutes sections;
            # other fact kinds already appear as decision/action/risk
            # items and indexing both would double-count one claim.
            if field == "facts" and item.get("kind") != "statement":
                continue
            text = item_text(field, item)
            if not text:
                continue
            cited = [segments[sid] for sid in evidence_ids(field, item) if sid in segments]
            if not cited:
                # No resolvable evidence in the same meeting: the claim
                # must not be answerable, however relevant it looks.
                continue
            owner_text, due_text = _owner_and_due(field, item)
            display = display_text(field, text, owner_text, due_text)
            document = " ".join([meeting_title, display] + [segment.text for segment in cited])
            prepared.append(
                PreparedItem(
                    field=field,
                    ordinal=ordinal,
                    text=text,
                    owner_text=owner_text,
                    due_text=due_text,
                    needs_confirmation=_needs_confirmation(
                        field,
                        owner_text,
                        due_text,
                        bool(item.get("needs_confirmation")),
                    ),
                    fact_kind=str(item.get("kind") or "") if field == "facts" else "",
                    evidence=cited,
                    document=document,
                    tokens=tokenize(document),
                )
            )
            ordinal += 1
    return prepared


def _purge(db: Session, meeting_id: int, workspace_id: int) -> None:
    """Remove every derived row of one meeting (rebuild is idempotent).

    The decision lineage goes first: it points at the minutes items,
    and a database with real foreign keys would refuse to delete an
    item that is still referenced.  The rows that *point at* this
    meeting's decisions are released first as well -- a decision that
    was replaced here must not stay marked as replaced by a row that
    no longer exists.

    Every delete carries the tenant: the rows of one workspace are
    never touched by the rebuild of another one, even if a meeting id
    were reused.
    """
    stale = list(
        db.scalars(
            select(DecisionLineage.id).where(
                DecisionLineage.workspace_id == workspace_id,
                DecisionLineage.meeting_id == meeting_id,
            )
        )
    )
    if stale:
        db.execute(
            update(DecisionLineage)
            .where(
                DecisionLineage.workspace_id == workspace_id,
                DecisionLineage.superseded_by_id.in_(stale),
            )
            .values(status="active", superseded_by_id=None)
        )
    db.execute(
        delete(DecisionLineage).where(
            DecisionLineage.workspace_id == workspace_id,
            DecisionLineage.meeting_id == meeting_id,
        )
    )
    db.execute(delete(SearchVector).where(SearchVector.meeting_id == meeting_id))
    db.execute(delete(SearchPosting).where(SearchPosting.meeting_id == meeting_id))
    db.execute(delete(SearchChunk).where(SearchChunk.meeting_id == meeting_id))
    db.execute(delete(EvidenceLink).where(EvidenceLink.meeting_id == meeting_id))
    db.execute(delete(MinutesItem).where(MinutesItem.meeting_id == meeting_id))
    db.execute(delete(CorpusVersion).where(CorpusVersion.meeting_id == meeting_id))


def rebuild_meeting_corpus(
    db: Session,
    meeting_id: int,
    *,
    commit: bool = True,
    trigger: str = "approve",
    owner_map: dict[str, int] | None = None,
) -> int:
    """(Re)build the searchable corpus of one meeting.

    Returns the new corpus version (0 when the meeting has no approved
    minutes and therefore nothing to index).  The operation is
    idempotent: the previous rows of this meeting are purged first.

    ``owner_map`` lets a caller that rebuilds many meetings resolve the
    owner names with a single lookup instead of one per meeting.
    """
    started = time.perf_counter()
    with _BUILD_LOCK:
        meeting = db.get(Meeting, meeting_id)
        if meeting is None:
            return 0
        version = latest_approved_version(db, meeting_id)
        previous = db.scalar(
            select(CorpusVersion.corpus_version).where(CorpusVersion.meeting_id == meeting_id)
        )
        # The tenant is denormalised onto every derived row: the
        # retrieval filter reads it straight out of the index instead of
        # joining the meeting back for every candidate.
        workspace_id = int(meeting.workspace_id or 1)
        _purge(db, meeting_id, workspace_id)
        if version is None:
            if commit:
                db.commit()
            return 0
        owner_id = int(meeting.owner_id)
        if owner_map is None:
            owner_map = owner_user_map(db)
        # A relative deadline only means something relative to the day the
        # meeting was held.
        anchor = meeting.starts_at.date()

        # Evidence may cite segments of *older* transcript versions: they
        # are never deleted, so the exact original wording stays citable.
        segments = {
            segment.id: segment
            for segment in db.scalars(
                select(TranscriptSegment).where(TranscriptSegment.meeting_id == meeting_id)
            )
        }
        content = json_loads(version.content_json, {})
        prepared = prepare_items(content, meeting.title, segments)

        item_rows = [
            MinutesItem(
                workspace_id=workspace_id,
                meeting_id=meeting_id,
                minutes_version_id=version.id,
                field=entry.field,
                ordinal=entry.ordinal,
                text=entry.text,
                owner_text=entry.owner_text,
                owner_id=resolve_owner_id(entry.owner_text, owner_map),
                due_text=entry.due_text,
                due_date=resolve_due_date(entry.due_text, anchor),
                needs_confirmation=entry.needs_confirmation,
                evidence_count=len(entry.evidence),
                fact_kind=entry.fact_kind,
            )
            for entry in prepared
        ]
        db.add_all(item_rows)
        db.flush()  # assign the item ids the links and chunks point at

        link_rows: list[dict[str, Any]] = []
        chunk_rows: list[SearchChunk] = []
        posting_rows: list[dict[str, Any]] = []
        token_total = 0
        for entry, row in zip(prepared, item_rows):
            for segment in entry.evidence:
                link_rows.append(
                    {
                        "workspace_id": workspace_id,
                        "meeting_id": meeting_id,
                        "minutes_item_id": row.id,
                        "segment_id": segment.id,
                    }
                )
            chunk = SearchChunk(
                workspace_id=workspace_id,
                meeting_id=meeting_id,
                owner_id=owner_id,
                minutes_version_id=version.id,
                minutes_item_id=row.id,
                token_count=len(entry.tokens),
            )
            chunk_rows.append(chunk)
            token_total += len(entry.tokens)

        # The evidence links and the postings are the two tables that grow
        # with the size of the corpus, so they are written with a single
        # executemany each instead of one statement per row.
        if link_rows:
            db.execute(insert(EvidenceLink), link_rows)
        db.add_all(chunk_rows)
        db.flush()

        for entry, chunk in zip(prepared, chunk_rows):
            for term, frequency in Counter(entry.tokens).items():
                posting_rows.append(
                    {
                        "term": term,
                        "chunk_id": chunk.id,
                        "workspace_id": workspace_id,
                        "meeting_id": meeting_id,
                        "owner_id": owner_id,
                        "tf": frequency,
                        "doc_len": chunk.token_count,
                    }
                )
        if posting_rows:
            db.execute(insert(SearchPosting), posting_rows)
        db.add(
            CorpusVersion(
                workspace_id=workspace_id,
                meeting_id=meeting_id,
                minutes_version_id=version.id,
                corpus_version=(previous or 0) + 1,
                item_count=len(item_rows),
                chunk_count=len(chunk_rows),
                token_total=token_total,
            )
        )
        # The second retrieval channel: one vector per chunk, so that a
        # question can also reach the document that is about the same
        # thing without using the same words.
        store_vectors(
            db,
            [
                {
                    "workspace_id": workspace_id,
                    "meeting_id": meeting_id,
                    "owner_id": owner_id,
                    "minutes_item_id": row.id,
                    "chunk_id": chunk.id,
                    "document": entry.document,
                }
                for entry, row, chunk in zip(prepared, item_rows, chunk_rows)
            ],
            default_provider(),
        )
        # The decisions of this meeting are linked against the earlier
        # ones, so that a conclusion a later meeting replaced can be
        # marked as such instead of being quoted as current.
        link_meeting_decisions(
            db,
            meeting_id,
            workspace_id=workspace_id,
            decided_on=anchor,
        )
        if commit:
            db.commit()
        record_corpus_build(
            trigger,
            "succeeded",
            time.perf_counter() - started,
            chunks=len(chunk_rows),
            postings=len(posting_rows),
            corpus_version=(previous or 0) + 1,
        )
        return (previous or 0) + 1


def meetings_missing_corpus(db: Session, meeting_ids: list[int]) -> list[int]:
    """Which of the given meetings have no corpus row yet."""
    if not meeting_ids:
        return []
    built = set(
        db.scalars(
            select(CorpusVersion.meeting_id).where(CorpusVersion.meeting_id.in_(meeting_ids))
        )
    )
    return [meeting_id for meeting_id in meeting_ids if meeting_id not in built]


__all__ = [
    "FIELD_LABELS",
    "INDEXED_FIELDS",
    "PreparedItem",
    "citation_dict",
    "display_text",
    "evidence_ids",
    "item_text",
    "latest_approved_version",
    "meetings_missing_corpus",
    "prepare_items",
    "rebuild_meeting_corpus",
]
