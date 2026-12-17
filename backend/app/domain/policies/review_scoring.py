"""Review scoring as three dimensions instead of one flat number.

A single score cannot say *why* a review is weak: "62" might mean the
conclusions have no evidence behind them, or that the action items have no
owners and no deadlines.  Those two failures need different people to fix
them, so the score is broken into three dimensions:

``evidence``
    Every conclusion can be traced back to a transcript segment.  This
    carries the most weight, because an unsupported conclusion is the one
    failure mode this product exists to prevent.

``actionability``
    The decisions can actually be carried out: every action item has an
    owner and a deadline, and neither is still awaiting confirmation.

``structure``
    The minutes are shaped like minutes: there is a summary, there are
    topics, and the review itself completed.

The module is pure -- it takes issue dictionaries and returns numbers -- so
it belongs to the domain layer and can be tested without a database.
"""

from __future__ import annotations

from typing import Any

DIMENSION_EVIDENCE = "evidence"
DIMENSION_ACTIONABILITY = "actionability"
DIMENSION_STRUCTURE = "structure"

DIMENSIONS: tuple[str, ...] = (DIMENSION_EVIDENCE, DIMENSION_ACTIONABILITY, DIMENSION_STRUCTURE)

DIMENSION_LABELS = {
    DIMENSION_EVIDENCE: "证据完整性",
    DIMENSION_ACTIONABILITY: "可落实性",
    DIMENSION_STRUCTURE: "结构完整性",
}

#: How much one issue costs inside its own dimension.
DIMENSION_PENALTY = {
    DIMENSION_EVIDENCE: {"high": 25, "medium": 10, "low": 4},
    DIMENSION_ACTIONABILITY: {"high": 20, "medium": 8, "low": 3},
    DIMENSION_STRUCTURE: {"high": 30, "medium": 10, "low": 4},
}

#: How much each dimension contributes to the overall score.
DIMENSION_WEIGHT = {
    DIMENSION_EVIDENCE: 0.40,
    DIMENSION_ACTIONABILITY: 0.35,
    DIMENSION_STRUCTURE: 0.25,
}

#: Which dimension a field belongs to when the issue itself does not say.
FIELD_DIMENSION = {
    "topics": DIMENSION_EVIDENCE,
    "decisions": DIMENSION_EVIDENCE,
    "open_questions": DIMENSION_EVIDENCE,
    "risks": DIMENSION_EVIDENCE,
    "facts": DIMENSION_EVIDENCE,
    "evidence": DIMENSION_EVIDENCE,
    "action_items": DIMENSION_ACTIONABILITY,
}


def classify_issue(issue: dict[str, Any]) -> str:
    """The dimension an issue belongs to.

    Rule issues declare their own dimension.  A model-reported issue does
    not, so it is classified by the field it talks about; an unknown field
    falls back to the structure dimension, which is the least specific but
    never hides an issue from the score.
    """
    dimension = issue.get("dimension")
    if dimension in DIMENSIONS:
        return str(dimension)
    return FIELD_DIMENSION.get(str(issue.get("field") or ""), DIMENSION_STRUCTURE)


def score_dimensions(issues: list[dict[str, Any]]) -> dict[str, Any]:
    """Score the review on three dimensions.

    Each dimension is scored against its own penalties and the total is
    their weighted mean, so one broken dimension cannot be hidden behind
    two healthy ones.
    """
    buckets: dict[str, list[dict[str, Any]]] = {dimension: [] for dimension in DIMENSIONS}
    for issue in issues:
        if not isinstance(issue, dict):
            continue
        buckets[classify_issue(issue)].append(issue)

    detail: dict[str, Any] = {}
    weighted_total = 0.0
    for dimension in DIMENSIONS:
        penalties = DIMENSION_PENALTY[dimension]
        bucket = buckets[dimension]
        deducted = 0
        counts = {"high": 0, "medium": 0, "low": 0}
        for issue in bucket:
            severity = str(issue.get("severity") or "medium")
            if severity not in counts:
                severity = "medium"
            counts[severity] += 1
            deducted += penalties.get(severity, penalties["medium"])
        score = max(0.0, 100.0 - deducted)
        detail[dimension] = {
            "label": DIMENSION_LABELS[dimension],
            "score": round(score, 1),
            "issues": len(bucket),
            "high": counts["high"],
            "medium": counts["medium"],
            "low": counts["low"],
            "weight": DIMENSION_WEIGHT[dimension],
        }
        weighted_total += score * DIMENSION_WEIGHT[dimension]
    detail["total"] = round(weighted_total, 1)
    detail["dimensions"] = list(DIMENSIONS)
    return detail


__all__ = [
    "DIMENSION_ACTIONABILITY",
    "DIMENSION_EVIDENCE",
    "DIMENSION_LABELS",
    "DIMENSION_PENALTY",
    "DIMENSION_STRUCTURE",
    "DIMENSION_WEIGHT",
    "DIMENSIONS",
    "classify_issue",
    "score_dimensions",
]
