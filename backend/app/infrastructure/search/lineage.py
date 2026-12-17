"""决策谱系：一条结论在后来的会议里被改写了什么。

The corpus answers "what did the meeting say".  The lineage answers the
question that actually matters once a team has more than one meeting:
**"is this still true?"**

A decision that a later meeting replaced must not be quoted as if it
were current.  So every decision item of an approved minutes version
gets a row in ``mt_decision_lineage``:

* it is either **active** -- nobody has contradicted it since;
* or **superseded** -- a later meeting replaced it, and the row says
  which one, on which day, with which wording.

The link is made by comparing the *normalised* text of the decisions:
punctuation, spacing and word order noise must not hide a decision
that was quietly reversed, and a decision that only rephrased the same
thing must not look like a new one.

The retrieval layer reads the lineage and marks the hits, so an answer
can say "this was updated on 2026-11-05" instead of presenting a stale
conclusion as fact.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...models import DecisionLineage, Meeting, MinutesItem
from ..tokenizer import tokenize

__all__ = [
    "SIMILARITY_THRESHOLD",
    "STATUS_ACTIVE",
    "STATUS_SUPERSEDED",
    "decision_tokens",
    "link_meeting_decisions",
    "normalize_decision",
    "supersede_map",
]


#: Two decisions are the same decision when their tokens overlap this
#: much.  Below it they are two decisions; above it the later one
#: replaced the earlier one.
SIMILARITY_THRESHOLD = 0.6

STATUS_ACTIVE = "active"
STATUS_SUPERSEDED = "superseded"

#: The characters that carry no meaning in a decision: they are the same
#: in every sentence, so they only dilute the comparison.
_NOISE = re.compile(r"[\s，。、；：！？,.;:!?（）()【】\[\]“”\"'‘’\-—_]+")


def normalize_decision(text: str) -> str:
    """The decision text without the noise that carries no meaning."""
    return _NOISE.sub("", str(text or "")).lower()


def decision_tokens(text: str) -> set[str]:
    """The tokens two decisions are compared by."""
    return set(tokenize(normalize_decision(text)))


#: How many characters at the beginning two decisions have to share
#: before they are considered the same decision.
#:
#: The subject of a decision comes first and the conclusion comes last:
#: "蓝鲸的部署方案改为双机房方案" and "蓝鲸的部署方案改为单机房方案" are
#: the same decision at two points in time, while "蓝鲸的部署方案改为
#: 双机房方案" and "毕方的部署方案改为双机房方案" are two decisions of
#: two projects that happen to be worded alike.
#:
#: A plain token overlap cannot tell the two apart -- both pairs score
#: the same, because the words that differ are few and the words that
#: match are all template.  The beginning of the text is what
#: distinguishes them, so the beginning is what is compared.
SUBJECT_PREFIX_MIN = 2


def _subject_agreement(left: str, right: str) -> bool:
    """Whether two decisions talk about the same subject.

    Two rules, both about the *beginning* of the text:

    * a decision that only adds words to another one is the same
      decision ("先在 A 客户验证清单" and "先在 A 客户验证权限自检清单");
    * otherwise the two have to start the same way -- the subject of a
      decision is what says *what* was decided, and two decisions with
      different subjects are two decisions, however similar their
      wording.
    """
    if not left or not right:
        return False
    if left in right or right in left:
        return True
    prefix = 0
    for first, second in zip(left, right):
        if first != second:
            break
        prefix += 1
    return prefix >= SUBJECT_PREFIX_MIN


def _similarity(left: str, right: str) -> float:
    """The overlap of two decisions, 0..1.

    An exact match after normalisation is 1.0 by definition; otherwise
    it is the Jaccard overlap of the two token sets.  The *containment*
    is used as well: a decision that is fully contained in a longer one
    ("先在 A 客户验证清单" vs. "先在 A 客户验证权限自检清单") is the same
    decision, even though the Jaccard of the two sets is low.
    """
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    left_tokens = decision_tokens(left)
    right_tokens = decision_tokens(right)
    if not left_tokens or not right_tokens:
        return 0.0
    intersection = len(left_tokens & right_tokens)
    if not intersection:
        return 0.0
    union = len(left_tokens | right_tokens)
    jaccard = intersection / union
    containment = max(
        intersection / len(left_tokens), intersection / len(right_tokens)
    )
    return max(jaccard, containment * 0.9)


def _is_same_decision(left: str, right: str) -> bool:
    """Whether two normalised decisions are the same decision.

    Both rules have to hold: the wording has to overlap enough
    (:func:`_similarity`), and the two have to talk about the same
    subject (:func:`_subject_agreement`).
    """
    if _similarity(left, right) < SIMILARITY_THRESHOLD:
        return False
    return _subject_agreement(left, right)


@dataclass
class _Candidate:
    """An existing decision the new one may replace."""

    row: DecisionLineage
    text: str


def _existing_decisions(
    db: Session,
    workspace_id: int,
    meeting_id: int,
) -> list[_Candidate]:
    """The decisions of the workspace that come from another meeting.

    The order is the order in time, and it is explicit rather than left
    to the database: the linking below depends on "the most recent one
    before this meeting" and "the earliest one after it", and a query
    whose order is not guaranteed would make the chain depend on the
    plan the database happened to choose.
    """
    rows = db.execute(
        select(DecisionLineage, MinutesItem)
        .join(MinutesItem, MinutesItem.id == DecisionLineage.minutes_item_id)
        .where(
            DecisionLineage.workspace_id == workspace_id,
            DecisionLineage.meeting_id != meeting_id,
        )
        .order_by(
            DecisionLineage.decided_on,
            DecisionLineage.meeting_id,
            DecisionLineage.id,
        )
    ).all()
    return [_Candidate(row=row, text=item.text) for row, item in rows]


def _is_earlier(candidate: _Candidate, meeting_id: int, decided_on: date) -> bool:
    """Whether the candidate comes from a meeting before this one.

    Only an earlier meeting can be replaced by this one.  Without that
    rule the direction of the link would depend on the order the corpus
    happened to be rebuilt in -- and a decision would end up claiming
    to supersede a later one.
    """
    if candidate.row.decided_on < decided_on:
        return True
    return candidate.row.decided_on == decided_on and candidate.row.meeting_id < meeting_id


def _best(candidates: list[_Candidate], normalized: str) -> tuple[_Candidate | None, float]:
    """The candidate that matches the decision best."""
    best: _Candidate | None = None
    best_score = 0.0
    for candidate in candidates:
        score = _similarity(normalized, normalize_decision(candidate.text))
        if score > best_score:
            best_score = score
            best = candidate
    return best, best_score


def _most_recent(
    candidates: list[_Candidate],
    normalized: str,
) -> _Candidate | None:
    """The *latest* candidate that is still the same decision.

    This is the counterweight to :func:`_best`.  When a project restates
    the same conclusion in three meetings, the first and the second
    wording are equally similar to the third one -- the text is almost
    the same in all of them.  Picking the one with the highest score
    then links the newest decision to the *oldest* wording and leaves
    the middle one dangling: a decision that was in fact replaced stays
    marked as active, and the decision that really holds now does not
    get the credit of being current.

    What the chain needs instead is the *latest* wording that was still
    in force: the second meeting is the one the third one replaces.
    The candidates arrive in chronological order, so the last match
    wins.
    """
    matched: _Candidate | None = None
    for candidate in candidates:
        if _is_same_decision(normalized, normalize_decision(candidate.text)):
            matched = candidate
    return matched


def _earliest(
    candidates: list[_Candidate],
    normalized: str,
) -> _Candidate | None:
    """The *earliest* candidate that is still the same decision.

    The mirror of :func:`_most_recent`: when an earlier meeting is
    rebuilt after a later one already replaced it, the link back has
    to point at the *first* replacement, not at the last one.  The
    candidates arrive in chronological order, so the first match wins.
    """
    for candidate in candidates:
        if _is_same_decision(normalized, normalize_decision(candidate.text)):
            return candidate
    return None


def link_meeting_decisions(
    db: Session,
    meeting_id: int,
    *,
    workspace_id: int,
    decided_on: date,
    commit: bool = False,
) -> int:
    """Link the decisions of one meeting against the earlier ones.

    Returns how many decisions were linked (new rows plus replacements).
    The operation is idempotent: the rows of this meeting are removed
    first, so a corpus rebuild does not accumulate duplicates.

    The link is **symmetric**: building the corpus of the *earlier*
    meeting must also tell the later meeting that it supersedes it.
    Otherwise the direction of the link would depend on the order the
    corpus happened to be rebuilt in -- and a decision rebuilt last
    would be marked as the current one.
    """
    from sqlalchemy import delete

    meeting = db.get(Meeting, meeting_id)
    if meeting is None:
        return 0
    items = list(
        db.scalars(
            select(MinutesItem).where(
                MinutesItem.meeting_id == meeting_id,
                MinutesItem.field == "decisions",
            )
        )
    )
    if not items:
        return 0

    db.execute(
        delete(DecisionLineage).where(
            DecisionLineage.workspace_id == workspace_id,
            DecisionLineage.meeting_id == meeting_id,
        )
    )
    db.flush()

    candidates = _existing_decisions(db, workspace_id, meeting_id)
    earlier = [c for c in candidates if _is_earlier(c, meeting_id, decided_on)]
    later = [c for c in candidates if not _is_earlier(c, meeting_id, decided_on)]

    linked = 0
    for item in items:
        normalized = normalize_decision(item.text)
        if not normalized:
            continue
        row = DecisionLineage(
            workspace_id=workspace_id,
            minutes_item_id=item.id,
            meeting_id=meeting_id,
            decision_text=item.text,
            normalized_text=normalized,
            decided_on=decided_on,
            status=STATUS_ACTIVE,
        )
        db.add(row)
        db.flush()

        # This decision replaces an earlier one.
        #
        # The one it replaces is the *latest* earlier wording of the
        # same decision -- not the one that happens to score highest.
        # In a chain of restatements the newest decision continues the
        # chain where it stood: it replaces the wording that was in
        # force, which is the last one before it.
        replaced = _most_recent(earlier, normalized)
        if replaced is not None:
            row.supersedes_id = replaced.row.id
            replaced.row.status = STATUS_SUPERSEDED
            replaced.row.superseded_by_id = row.id

        # ... and it may itself be replaced by a later one.
        #
        # Symmetrically, the later decision that replaces this one is
        # the *earliest* later wording of the same decision: a chain
        # links its members to their immediate neighbours, so that
        # "who replaced this" has one answer rather than "whoever
        # happens to be the closest match".
        superseding = _earliest(later, normalized)
        if superseding is not None:
            row.status = STATUS_SUPERSEDED
            row.superseded_by_id = superseding.row.id
            superseding.row.supersedes_id = row.id
        linked += 1
    if commit:
        db.commit()
    return linked


def supersede_map(db: Session, minutes_item_ids: list[int]) -> dict[int, dict[str, Any]]:
    """Which of the given items were replaced later, and by what.

    The result is keyed by the minutes item id, and the value carries
    the meeting, the day and the wording of the decision that replaced
    it -- enough for a reader to know that the answer they are looking
    at is out of date.
    """
    if not minutes_item_ids:
        return {}
    rows = db.execute(
        select(DecisionLineage, MinutesItem, Meeting)
        .join(MinutesItem, MinutesItem.id == DecisionLineage.minutes_item_id)
        .join(Meeting, Meeting.id == DecisionLineage.meeting_id)
        .where(
            DecisionLineage.minutes_item_id.in_(minutes_item_ids),
            DecisionLineage.status == STATUS_SUPERSEDED,
            DecisionLineage.superseded_by_id.isnot(None),
        )
    ).all()
    if not rows:
        return {}
    replacements = {
        row.superseded_by_id: (row, meeting)
        for row, _item, meeting in rows
        if row.superseded_by_id is not None
    }
    result: dict[int, dict[str, Any]] = {}
    for row, _item, _meeting in rows:
        found = replacements.get(row.superseded_by_id)
        if found is None:
            continue
        replacement, meeting = found
        result[int(row.minutes_item_id)] = {
            "minutes_item_id": int(replacement.minutes_item_id),
            "meeting_id": int(replacement.meeting_id),
            "meeting_title": meeting.title,
            "decided_on": replacement.decided_on.isoformat() if replacement.decided_on else "",
            "text": replacement.decision_text,
        }
    return result
