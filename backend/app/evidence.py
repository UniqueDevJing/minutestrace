"""FRAME evidence layer: atomic facts bound to transcript segments.

Pipeline (stage 2): transcript -> chunked fact extraction (provider or
deterministic rules) -> minutes composed from facts -> deterministic
evidence/owner enforcement -> coverage metrics.

Everything here is pure/deterministic so it can be unit-tested without a
provider.  The governing rule: a claim, owner or due date that cannot be
traced to cited segment text is left *unassigned* and flagged with
``needs_confirmation`` -- never inferred, and never encoded as a magic
word that downstream code has to match against.
"""

from __future__ import annotations

import re
from typing import Any

#: An unassigned owner/due.  The flag next to it (``needs_confirmation``)
#: is what says "a human still has to fill this in"; the empty string is
#: what the database stores.
PENDING = ""
MINUTES_FIELDS = ("topics", "decisions", "action_items", "open_questions", "risks")

_DECISION_WORDS = ("决定", "确认", "同意", "采用", "通过")
_ACTION_WORDS = ("负责", "跟进", "提交", "完成", "牵头", "落实")
_RISK_WORDS = ("风险", "延期", "阻塞", "失败", "隐患")
_QUESTION_WORDS = ("待确认", "还需要", "尚未", "是否", "疑问")
_SELF_ASSIGN = ("我负责", "我来", "我跟进", "我提交", "我完成", "我牵头", "由我")
_ASSIGN_CONTEXT = ("负责", "跟进", "提交", "完成", "牵头", "落实", "由")
_DUE_PATTERN = re.compile(
    r"((?:本周|下周|本月|下月|周[一二三四五六日天]|明天|后天|月底|月初|两周内|一周内|"
    r"\d{1,2}月\d{1,2}日|\d{4}-\d{2}-\d{2})[^，。；;]{0,4}?(?:前|内)?)"
)


def chunk_transcript(
    transcript: list[dict[str, Any]], max_chars: int, *, overlap: int = 1
) -> list[list[dict[str, Any]]]:
    """Split a long meeting into provider-sized chunks.

    Consecutive chunks overlap by ``overlap`` segment(s) so a decision whose
    context straddles a boundary is still extractable; duplicate facts from
    the overlap are removed by :func:`dedupe_facts`.  A single segment
    longer than ``max_chars`` forms its own chunk (never truncated: cutting
    evidence text would corrupt citations).
    """
    if not transcript:
        return []
    if max_chars <= 0:
        raise ValueError("max_chars 必须为正数")
    chunks: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    size = 0
    for segment in transcript:
        cost = len(str(segment.get("text") or "")) + 40
        if current and size + cost > max_chars:
            chunks.append(current)
            current = list(current[-overlap:]) if overlap else []
            size = sum(len(str(item.get("text") or "")) + 40 for item in current)
        current.append(segment)
        size += cost
    if current:
        chunks.append(current)
    return chunks


def _extract_owner(text: str, speaker: str | None, known_names: set[str]) -> str:
    """Owner only from explicit assignment language in the segment itself."""
    for name in sorted(known_names, key=len, reverse=True):
        if name and (f"由{name}" in text or f"{name}负责" in text or f"{name}牵头" in text):
            return name
    if speaker and any(marker in text for marker in _SELF_ASSIGN):
        return speaker
    return PENDING


def _extract_due(text: str) -> str:
    matched = _DUE_PATTERN.search(text)
    return matched.group(1).strip() if matched else PENDING


def fallback_facts(
    transcript: list[dict[str, Any]], known_names: set[str] | None = None
) -> list[dict[str, Any]]:
    """Deterministic fact extraction used when no provider is available.

    One atomic fact per (segment, kind); segments matching no kind become
    ``statement`` facts so topic composition still has evidence to cite.
    """
    names = known_names or set()
    facts: list[dict[str, Any]] = []
    for segment in transcript:
        text = str(segment.get("text") or "").strip()
        if not text:
            continue
        speaker = segment.get("speaker_name") or segment.get("speaker")
        kinds: list[str] = []
        if any(word in text for word in _DECISION_WORDS):
            kinds.append("decision")
        if any(word in text for word in _ACTION_WORDS):
            kinds.append("action")
        if any(word in text for word in _RISK_WORDS):
            kinds.append("risk")
        if any(word in text for word in _QUESTION_WORDS):
            kinds.append("question")
        if not kinds:
            kinds = ["statement"]
        for kind in kinds:
            fact: dict[str, Any] = {
                "text": text,
                "kind": kind,
                "segment_ids": [int(segment["id"])],
                "owner": PENDING,
                "due": PENDING,
            }
            if kind == "action":
                fact["owner"] = _extract_owner(text, speaker, names)
                fact["due"] = _extract_due(text)
            facts.append(fact)
    return facts


def _text_supported(text: str, cited: list[str]) -> bool:
    """Deterministic entailment proxy: claim bigrams must appear in cited text."""
    norm = lambda s: re.sub(r"[^0-9a-z\u4e00-\u9fff]", "", s.lower())
    claim, source = norm(text), norm("".join(cited))
    if not claim or not source:
        return False
    if claim in source:
        return True
    grams = {claim[i:i+2] for i in range(len(claim)-1)}
    return bool(grams) and sum(g in source for g in grams) / len(grams) >= 0.5


def sanitize_facts(
    facts: list[dict[str, Any]], valid_ids: set[int],
    segments_by_id: dict[int, dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Drop facts citing foreign/fabricated segments; keep an audit trail."""
    kept: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for fact in facts:
        raw = fact.get("segment_ids") or []
        ids: list[int] = []
        bad: list[Any] = []
        for value in raw:
            try:
                segment_id = int(value)
            except (TypeError, ValueError):
                bad.append(value)
                continue
            (ids if segment_id in valid_ids else bad).append(
                segment_id if segment_id in valid_ids else value
            )
        if not ids:
            rejected.append({"text": str(fact.get("text") or "")[:120], "segment_ids": bad})
            continue
        if bad:
            # Partially invalid citation taints whole claim; never wash it clean.
            rejected.append({"text": str(fact.get("text") or "")[:120], "segment_ids": bad})
            continue
        if segments_by_id is not None and not _text_supported(
            str(fact.get("text") or ""),
            [str(segments_by_id[i].get("text") or "") for i in ids if i in segments_by_id],
        ):
            rejected.append({"text": str(fact.get("text") or "")[:120], "segment_ids": ids, "reason": "unsupported"})
            continue
        kept.append({**fact, "segment_ids": list(dict.fromkeys(ids))})
    return kept, rejected


def dedupe_facts(facts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge duplicate facts (chunk overlap / provider repeats), union evidence."""
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    order: list[tuple[str, str]] = []
    for fact in facts:
        key = (str(fact.get("kind") or ""), re.sub(r"\s+", "", str(fact.get("text") or "")))
        if key not in merged:
            merged[key] = {**fact, "segment_ids": list(fact.get("segment_ids") or [])}
            order.append(key)
            continue
        existing = merged[key]
        existing["segment_ids"] = list(
            dict.fromkeys(existing["segment_ids"] + list(fact.get("segment_ids") or []))
        )
        for field in ("owner", "due"):
            if not existing.get(field) and fact.get(field):
                existing[field] = fact[field]
    return [merged[key] for key in order]


def compose_minutes_from_facts(facts: list[dict[str, Any]], title: str) -> dict[str, Any]:
    """Deterministic composition: group facts by kind, cite their segments."""
    by_kind: dict[str, list[dict[str, Any]]] = {}
    for fact in facts:
        by_kind.setdefault(str(fact.get("kind")), []).append(fact)
    statements = by_kind.get("statement", [])
    summary_source = statements or by_kind.get("decision", []) or facts
    summary = "；".join(str(fact["text"]) for fact in summary_source[:3])[:500]
    if not summary:
        summary = f"《{title}》转写已完成，等待人工补充摘要。"
    topic_evidence = list(
        dict.fromkeys(
            segment_id
            for fact in (statements or facts)[:8]
            for segment_id in fact.get("segment_ids") or []
        )
    )
    return {
        "summary": summary,
        "summary_evidence_segment_ids": list(dict.fromkeys(s for f in summary_source[:3] for s in f.get("segment_ids") or [])),
        "topics": [
            {"title": "会议讨论", "summary": summary[:240], "evidence_segment_ids": topic_evidence}
        ]
        if topic_evidence
        else [],
        "decisions": [
            {
                "text": fact["text"],
                "evidence_segment_ids": list(fact["segment_ids"]),
                "needs_confirmation": False,
            }
            for fact in by_kind.get("decision", [])
        ],
        "action_items": [
            {
                "text": fact["text"],
                "owner": fact.get("owner") or "",
                "due": fact.get("due") or "",
                "evidence_segment_ids": list(fact["segment_ids"]),
                "needs_confirmation": not (fact.get("owner") and fact.get("due")),
            }
            for fact in by_kind.get("action", [])
        ],
        "open_questions": [
            {"text": fact["text"], "evidence_segment_ids": list(fact["segment_ids"])}
            for fact in by_kind.get("question", [])
        ],
        "risks": [
            {"text": fact["text"], "evidence_segment_ids": list(fact["segment_ids"])}
            for fact in by_kind.get("risk", [])
        ],
        "facts": facts,
    }


def owner_is_evidenced(
    owner: str, evidence_ids: list[int], segments_by_id: dict[int, dict[str, Any]]
) -> bool:
    """True only if cited segments explicitly assign work to ``owner``.

    A mere mention of the name, or being the speaker of an action sentence
    without self-assignment language, is not evidence of ownership.
    """
    if not owner:
        return False
    for segment_id in evidence_ids:
        segment = segments_by_id.get(segment_id)
        if not segment:
            continue
        text = str(segment.get("text") or "")
        speaker = segment.get("speaker_name") or segment.get("speaker")
        if speaker == owner and any(marker in text for marker in _SELF_ASSIGN):
            return True
        if owner in text and any(word in text for word in _ASSIGN_CONTEXT):
            return True
    return False


def enforce_owner_evidence(
    content: dict[str, Any], segments_by_id: dict[int, dict[str, Any]]
) -> list[dict[str, Any]]:
    """Clear unevidenced owners (in place); return what changed."""
    changes: list[dict[str, Any]] = []
    for index, item in enumerate(content.get("action_items") or []):
        owner = str(item.get("owner") or PENDING)
        if not owner:
            item["needs_confirmation"] = True
            continue
        if owner_is_evidenced(owner, list(item.get("evidence_segment_ids") or []), segments_by_id):
            continue
        changes.append({"index": index, "rejected_owner": owner})
        item["owner"] = PENDING
        item["needs_confirmation"] = True
    for fact in content.get("facts") or []:
        if fact.get("kind") != "action":
            continue
        owner = str(fact.get("owner") or PENDING)
        if owner and not owner_is_evidenced(
            owner, list(fact.get("segment_ids") or []), segments_by_id
        ):
            fact["owner"] = PENDING
    return changes



def due_is_evidenced(due, evidence_ids, segments_by_id):
    if not due: return False
    return any(due in str(segments_by_id.get(i,{}).get("text") or "") for i in evidence_ids)


def enforce_due_evidence(content, segments_by_id):
    changes=[]
    for index,item in enumerate(content.get("action_items") or []):
        due=str(item.get("due") or PENDING)
        if due and not due_is_evidenced(due, list(item.get("evidence_segment_ids") or []), segments_by_id):
            changes.append({"index":index,"rejected_due":due}); item["due"]=PENDING; item["needs_confirmation"]=True
    return changes


def evidence_metrics(
    content: dict[str, Any], valid_ids: set[int], current_ids: set[int]
) -> dict[str, Any]:
    """Coverage metrics computed from the actual document, never estimated."""
    per_field: dict[str, Any] = {}
    total_items = covered_items = invalid_refs = 0
    cited_current: set[int] = set()
    for field in MINUTES_FIELDS:
        items = content.get(field) or []
        covered = 0
        for item in items:
            ids = []
            for value in item.get("evidence_segment_ids") or []:
                try:
                    segment_id = int(value)
                except (TypeError, ValueError):
                    invalid_refs += 1
                    continue
                if segment_id in valid_ids:
                    ids.append(segment_id)
                else:
                    invalid_refs += 1
            if ids:
                covered += 1
                cited_current.update(segment_id for segment_id in ids if segment_id in current_ids)
        per_field[field] = {
            "items": len(items),
            "with_evidence": covered,
            "coverage": round(covered / len(items), 4) if items else None,
        }
        total_items += len(items)
        covered_items += covered
    facts = content.get("facts") or []
    facts_with_evidence = sum(
        1
        for fact in facts
        if any(
            isinstance(value, int) and value in valid_ids
            for value in fact.get("segment_ids") or []
        )
    )
    action_items = content.get("action_items") or []
    return {
        "fields": per_field,
        "total_items": total_items,
        "items_with_evidence": covered_items,
        "item_coverage": round(covered_items / total_items, 4) if total_items else None,
        "cited_segments": len(cited_current),
        "current_segments": len(current_ids),
        "segment_coverage": round(len(cited_current) / len(current_ids), 4)
        if current_ids
        else None,
        "invalid_evidence_references": invalid_refs,
        "facts": len(facts),
        "facts_with_evidence": facts_with_evidence,
        "fact_coverage": round(facts_with_evidence / len(facts), 4) if facts else None,
        "action_items_pending_owner": sum(
            1 for item in action_items if not item.get("owner")
        ),
    }
