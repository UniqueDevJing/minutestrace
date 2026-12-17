"""Pure business rules for comparing two models' readings of one meeting.

When two models review the same transcript they rarely disagree about the
facts; they disagree about *how much* to say and *which* fragment to cite.
A flat "added / removed" list hides that, so the comparison classifies every
difference into one of four kinds:

``missing``
    One model produced the conclusion and the other did not.

``added``
    The mirror of ``missing`` -- stated from the point of view of the
    compared model, so the reader can see what it brought that the original
    did not have.

``wording``
    Both models made the same point, but phrased it differently.

``evidence``
    Both models made the same point and cited the same fragment, but they
    attach a different set of segment ids -- which usually means one of
    them anchored the claim somewhere weaker.

The module is pure: it takes two minutes payloads and returns the
classified difference.  No model is called here.
"""

from __future__ import annotations

from typing import Any

DIFF_MISSING = "missing"
DIFF_ADDED = "added"
DIFF_WORDING = "wording"
DIFF_EVIDENCE = "evidence"

DIFF_TYPES = (DIFF_MISSING, DIFF_ADDED, DIFF_WORDING, DIFF_EVIDENCE)

DIFF_LABELS = {
    DIFF_MISSING: "对照模型遗漏",
    DIFF_ADDED: "对照模型新增",
    DIFF_WORDING: "措辞差异",
    DIFF_EVIDENCE: "证据差异",
}

#: The fields whose items are compared one by one.
COMPARED_FIELDS = ("topics", "decisions", "action_items", "open_questions", "risks")

FIELD_LABELS = {
    "topics": "议题",
    "decisions": "会议决策",
    "action_items": "行动项",
    "open_questions": "待确认",
    "risks": "风险",
    "summary": "会议摘要",
}

#: The characters that carry no meaning when two phrasings are compared.
#: A plain set rather than a regular expression: the domain layer may not
#: import anything but ``typing``, so the rule stays a pure lookup.
_PUNCTUATION = frozenset(
    "，。、；：！？,.;:!?（）()「」“”\"'‘’\\-—…·～~"
)


def normalize(text: str) -> str:
    """Strip the noise that makes two phrasings of one sentence differ."""
    return "".join(
        char
        for char in (text or "")
        if char not in _PUNCTUATION and not char.isspace()
    ).lower()


def bigrams(text: str) -> set[str]:
    value = normalize(text)
    if len(value) < 2:
        return {value} if value else set()
    return {value[index:index + 2] for index in range(len(value) - 1)}


def similarity(left: str, right: str) -> float:
    """Character-bigram overlap, 0..1.

    Chinese has no word boundaries, so word-level overlap does not work
    here; character bigrams are the standard cheap approximation.
    """
    left_grams = bigrams(left)
    right_grams = bigrams(right)
    if not left_grams or not right_grams:
        return 1.0 if normalize(left) == normalize(right) else 0.0
    overlap = len(left_grams & right_grams)
    return overlap / len(left_grams | right_grams)


#: Two statements about the same thing usually share at least this much of
#: their characters.  Below it they are treated as different statements.
SAME_STATEMENT_THRESHOLD = 0.45


def item_text(field: str, item: dict[str, Any]) -> str:
    if field == "topics":
        return f"{item.get('title') or ''}：{item.get('summary') or ''}".strip("：")
    return str(item.get("text") or "")


def item_evidence(item: dict[str, Any]) -> list[int]:
    values: list[int] = []
    for value in item.get("evidence_segment_ids") or []:
        try:
            values.append(int(value))
        except (TypeError, ValueError):
            continue
    return sorted(set(values))


def compare_minutes(
    original: dict[str, Any],
    compared: dict[str, Any],
) -> dict[str, Any]:
    """Classify how two models read the same meeting.

    ``original`` is the reading the review run already produced; ``compared``
    is the second model's reading of the same source material.
    """
    differences: list[dict[str, Any]] = []

    original_summary = str(original.get("summary") or "")
    compared_summary = str(compared.get("summary") or "")
    if normalize(original_summary) != normalize(compared_summary):
        differences.append({
            "type": DIFF_WORDING if similarity(original_summary, compared_summary) >= SAME_STATEMENT_THRESHOLD else DIFF_MISSING,
            "field": "summary",
            "field_label": FIELD_LABELS["summary"],
            "index": 0,
            "original": original_summary,
            "compared": compared_summary,
            "evidence": [],
        })

    for field in COMPARED_FIELDS:
        original_items = list(original.get(field) or [])
        compared_items = list(compared.get(field) or [])
        matched_original: set[int] = set()
        matched_compared: set[int] = set()

        for original_index, original_item in enumerate(original_items):
            original_text = item_text(field, original_item)
            best_index = -1
            best_score = 0.0
            for compared_index, compared_item in enumerate(compared_items):
                if compared_index in matched_compared:
                    continue
                score = similarity(original_text, item_text(field, compared_item))
                if score > best_score:
                    best_score = score
                    best_index = compared_index
            if best_index >= 0 and best_score >= SAME_STATEMENT_THRESHOLD:
                matched_original.add(original_index)
                matched_compared.add(best_index)
                compared_item = compared_items[best_index]
                original_evidence = item_evidence(original_item)
                compared_evidence = item_evidence(compared_item)
                original_text_value = item_text(field, original_item)
                compared_text_value = item_text(field, compared_item)
                if original_evidence != compared_evidence:
                    difference_type = DIFF_EVIDENCE
                elif normalize(original_text_value) != normalize(compared_text_value):
                    difference_type = DIFF_WORDING
                else:
                    continue
                differences.append({
                    "type": difference_type,
                    "field": field,
                    "field_label": FIELD_LABELS.get(field, field),
                    "index": original_index,
                    "original": original_text_value,
                    "compared": compared_text_value,
                    "evidence": original_evidence,
                    "compared_evidence": compared_evidence,
                })

        for original_index, original_item in enumerate(original_items):
            if original_index in matched_original:
                continue
            differences.append({
                "type": DIFF_MISSING,
                "field": field,
                "field_label": FIELD_LABELS.get(field, field),
                "index": original_index,
                "original": item_text(field, original_item),
                "compared": "",
                "evidence": item_evidence(original_item),
                "compared_evidence": [],
            })

        for compared_index, compared_item in enumerate(compared_items):
            if compared_index in matched_compared:
                continue
            differences.append({
                "type": DIFF_ADDED,
                "field": field,
                "field_label": FIELD_LABELS.get(field, field),
                "index": compared_index,
                "original": "",
                "compared": item_text(field, compared_item),
                "evidence": [],
                "compared_evidence": item_evidence(compared_item),
            })

    grouped: dict[str, list[dict[str, Any]]] = {kind: [] for kind in DIFF_TYPES}
    for difference in differences:
        grouped[difference["type"]].append(difference)

    return {
        "differences": differences,
        "groups": [
            {
                "type": kind,
                "label": DIFF_LABELS[kind],
                "count": len(grouped[kind]),
                "items": grouped[kind],
            }
            for kind in DIFF_TYPES
        ],
        "total": len(differences),
    }


__all__ = [
    "COMPARED_FIELDS",
    "DIFF_ADDED",
    "DIFF_EVIDENCE",
    "DIFF_LABELS",
    "DIFF_MISSING",
    "DIFF_TYPES",
    "DIFF_WORDING",
    "FIELD_LABELS",
    "SAME_STATEMENT_THRESHOLD",
    "compare_minutes",
    "item_evidence",
    "item_text",
    "normalize",
    "similarity",
]
