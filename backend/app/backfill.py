"""Fill the derived columns of rows written before Phase 2.

Phase 2 gave the minutes two columns that are *derived* from what the
transcript already said: the calendar date a spoken deadline points at
(``due_date``) and the account an owner name belongs to (``owner_id``).
Rows written before that change hold NULL there, which would make
"逾期" and "我负责的" under-report exactly the meetings that need them
most.

The backfill is naturally convergent: it only touches rows whose derived
value is still missing, so on a healthy database it costs one cheap
query and changes nothing, and on an old one it does the work once.  There
is no version marker to keep in step with the schema and no state that
can drift away from the data it describes.
"""

from __future__ import annotations

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from .due_dates import resolve_due_date
from .models import ActionItem, EvidenceLink, Meeting, MinutesItem
from .owners import owner_user_map, resolve_owner_id

__all__ = ["backfill_derived_columns"]


def _meeting_dates(db: Session, meeting_ids: set[int]) -> dict[int, object]:
    """The day each meeting was held -- the anchor of every relative date."""
    if not meeting_ids:
        return {}
    rows = db.execute(
        select(Meeting.id, Meeting.starts_at).where(Meeting.id.in_(meeting_ids))
    ).all()
    return {int(row[0]): row[1].date() for row in rows if row[1] is not None}


def _backfill_action_items(db: Session, owners: dict[str, int]) -> int:
    """Resolve the deadline and the owner of the action items that need it."""
    changed = 0
    due_rows = db.execute(
        select(ActionItem.id, ActionItem.meeting_id, ActionItem.due_text).where(
            ActionItem.due_date.is_(None),
            func.trim(func.coalesce(ActionItem.due_text, "")) != "",
        )
    ).all()
    if due_rows:
        anchors = _meeting_dates(db, {int(row[1]) for row in due_rows})
        updates = []
        for item_id, _meeting_id, due_text in due_rows:
            anchor = anchors.get(int(_meeting_id))
            if anchor is None:
                continue
            resolved = resolve_due_date(due_text, anchor)
            if resolved is not None:
                updates.append({"id": int(item_id), "due_date": resolved})
        if updates:
            db.execute(update(ActionItem), updates)
            changed += len(updates)

    owner_rows = db.execute(
        select(ActionItem.id, ActionItem.owner_name).where(
            ActionItem.owner_id.is_(None),
            func.trim(func.coalesce(ActionItem.owner_name, "")) != "",
        )
    ).all()
    if owner_rows:
        updates = []
        for item_id, owner_name in owner_rows:
            resolved = resolve_owner_id(owner_name, owners)
            if resolved is not None:
                updates.append({"id": int(item_id), "owner_id": resolved})
        if updates:
            db.execute(update(ActionItem), updates)
            changed += len(updates)
    return changed


def _backfill_minutes_items(db: Session, owners: dict[str, int]) -> int:
    """Resolve the deadline, the owner and the evidence count of the items."""
    changed = 0
    due_rows = db.execute(
        select(MinutesItem.id, MinutesItem.meeting_id, MinutesItem.due_text).where(
            MinutesItem.due_date.is_(None),
            func.trim(func.coalesce(MinutesItem.due_text, "")) != "",
        )
    ).all()
    if due_rows:
        anchors = _meeting_dates(db, {int(row[1]) for row in due_rows})
        updates = []
        for item_id, meeting_id, due_text in due_rows:
            anchor = anchors.get(int(meeting_id))
            if anchor is None:
                continue
            resolved = resolve_due_date(due_text, anchor)
            if resolved is not None:
                updates.append({"id": int(item_id), "due_date": resolved})
        if updates:
            db.execute(update(MinutesItem), updates)
            changed += len(updates)

    owner_rows = db.execute(
        select(MinutesItem.id, MinutesItem.owner_text).where(
            MinutesItem.owner_id.is_(None),
            func.trim(func.coalesce(MinutesItem.owner_text, "")) != "",
        )
    ).all()
    if owner_rows:
        updates = []
        for item_id, owner_text in owner_rows:
            resolved = resolve_owner_id(owner_text, owners)
            if resolved is not None:
                updates.append({"id": int(item_id), "owner_id": resolved})
        if updates:
            db.execute(update(MinutesItem), updates)
            changed += len(updates)

    # The evidence count is the number of transcript segments the item
    # cites -- which the relation table already holds.
    counts = dict(
        db.execute(
            select(EvidenceLink.minutes_item_id, func.count(EvidenceLink.id)).group_by(
                EvidenceLink.minutes_item_id
            )
        ).all()
    )
    if counts:
        empty = db.execute(
            select(MinutesItem.id).where(MinutesItem.evidence_count == 0)
        ).all()
        updates = [
            {"id": int(row[0]), "evidence_count": int(counts[int(row[0])])}
            for row in empty
            if int(row[0]) in counts
        ]
        if updates:
            db.execute(update(MinutesItem), updates)
            changed += len(updates)
    return changed


def backfill_derived_columns(db: Session) -> int:
    """Fill every derived column that is still missing.

    Returns the number of rows that were updated.
    """
    owners = owner_user_map(db)
    changed = _backfill_action_items(db, owners)
    changed += _backfill_minutes_items(db, owners)
    if changed:
        db.commit()
    return changed
