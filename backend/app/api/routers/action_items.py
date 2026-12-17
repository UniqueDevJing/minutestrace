"""Cross-meeting action items and bulk operations.

Two things the per-meeting endpoints could not do:

* **One view of "what do I still have to do".**  Action items are written
  in one meeting and followed up in another, so the per-meeting list
  answers the wrong question.  ``GET /action-items`` spans every meeting
  the caller can see and filters by owner and deadline in SQL.

* **Finishing them in bulk.**  The table in the workbench is a table, so
  people select rows and press a button.  ``PATCH /action-items/batch``
  applies one change to many rows, and it refuses to touch a row the
  caller cannot see -- a bulk operation must not be a way around the
  ownership boundary.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...application.authorization import ResourceNotFoundError
from ...application.events import record_audit, record_event
from ...application.pagination import page_request
from ...application.read_models import action_item_page
from ...database import get_db
from ...workspaces import meeting_visibility
from ...models import ActionItem, Meeting, User
from ..dependencies import current_user

router = APIRouter()

#: A bulk operation is bounded so a mistake cannot rewrite the whole
#: table; the UI never sends more than one screenful anyway.
MAX_BATCH = 200


class ActionItemBatchUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ids: list[int] = Field(min_length=1, max_length=MAX_BATCH)
    status: Literal["open", "in_progress", "done"] | None = None
    owner_name: str | None = Field(default=None, max_length=80)
    due_text: str | None = Field(default=None, max_length=80)
    #: Changing the owner or the deadline invalidates the confirmation
    #: flag: a human edited the field, so it no longer needs confirming.
    confirm_fields: bool = False


@router.get("/action-items")
def list_action_items(
    status: str | None = Query(default=None, pattern="^(open|in_progress|done)$"),
    meeting_id: int | None = Query(default=None),
    owner: str | None = Query(default=None, description="`me` 或负责人显示名"),
    due: str | None = Query(default=None, pattern="^(overdue|week|none)$"),
    query: str | None = Query(default=None, description="按行动项或会议标题搜索"),
    page: int | None = Query(default=None, ge=1),
    page_size: int | None = Query(default=None, ge=1, le=100),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> dict[str, Any]:
    """The cross-meeting action-item view.

    ``overdue`` and ``week`` are answered by the ``(status, due_date)``
    index, ``me`` by the owner index, and the search by the database --
    never by reading the rows and comparing them in Python.
    """
    request = page_request(page, page_size)
    try:
        return action_item_page(
            db,
            user,
            status_filter=status,
            meeting_id=meeting_id,
            owner=owner,
            due=due,
            query=query,
            request=request,
        )
    except ResourceNotFoundError as exc:
        raise HTTPException(status_code=404, detail="会议不存在") from exc


@router.patch("/action-items/batch")
def batch_update_action_items(
    payload: ActionItemBatchUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> dict[str, Any]:
    """Apply one change to many action items.

    Rows outside the caller's visibility are reported, not silently
    skipped: a bulk action that quietly did half of what was asked for
    is worse than one that says so.
    """
    if payload.status is None and payload.owner_name is None and payload.due_text is None:
        raise HTTPException(status_code=422, detail="没有要修改的字段")
    if payload.owner_name is not None and not payload.owner_name.strip():
        raise HTTPException(status_code=422, detail="负责人不能为空")
    if payload.due_text is not None and not payload.due_text.strip():
        raise HTTPException(status_code=422, detail="截止时间不能为空")

    unique_ids = list(dict.fromkeys(payload.ids))
    rows = list(
        db.scalars(select(ActionItem).where(ActionItem.id.in_(unique_ids)))
    )
    found = {item.id: item for item in rows}

    # The tenant clause applies to administrators as well: an
    # administrator of one workspace may not edit the action items of
    # another one.
    visible_meeting_ids = set(
        db.scalars(
            select(Meeting.id).where(
                Meeting.id.in_([item.meeting_id for item in rows] or [0]),
                meeting_visibility(user),
            )
        )
    )

    updated: list[int] = []
    skipped: list[dict[str, Any]] = []
    for item_id in unique_ids:
        item = found.get(item_id)
        if item is None or item.meeting_id not in visible_meeting_ids:
            skipped.append({"id": item_id, "reason": "不存在或无权操作"})
            continue
        if payload.status is not None:
            item.status = payload.status
        if payload.owner_name is not None:
            item.owner_name = payload.owner_name.strip()
        if payload.due_text is not None:
            item.due_text = payload.due_text.strip()
        if payload.confirm_fields and (payload.owner_name is not None or payload.due_text is not None):
            item.needs_confirmation = False
        updated.append(item_id)

    if updated:
        record_event(
            db,
            "action_item.batch_updated",
            aggregate_type="action_item",
            aggregate_id=updated[0],
            actor=user,
            payload={"action_item_ids": updated, "skipped": len(skipped)},
        )
        record_audit(
            db,
            "action_item.update",
            target_type="action_item",
            target_id=updated[0],
            actor=user,
            detail={"ids": updated, "skipped": len(skipped)},
        )
    db.commit()
    return {
        "updated": updated,
        "updated_count": len(updated),
        "skipped": skipped,
        "skipped_count": len(skipped),
    }


__all__ = ["router"]
