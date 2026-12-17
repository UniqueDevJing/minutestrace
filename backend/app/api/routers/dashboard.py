"""The workbench landing view.

Every number here comes from a SQL aggregate over an indexed, windowed
set of rows -- see :mod:`app.application.analytics`.  The endpoint keeps
the payload shape the front end already consumes and adds the two
parameters the on-screen filter claims to have: a real time window and a
real meeting-status filter.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...application.analytics import DEFAULT_RANGE, RANGE_LABELS, dashboard_summary, resolve_range
from ...application.serializers import meeting_list_dicts
from ...database import get_db
from ...workspaces import meeting_visibility
from ...models import ActionItem, Meeting, User
from ..dependencies import current_user

router = APIRouter()

#: How many rows the two lists on the page show.
RECENT_MEETINGS = 6
RECENT_ACTIONS = 8


@router.get("/dashboard")
def dashboard(
    range: Annotated[str, Query(description="时间窗：7d / 30d / 90d / all")] = DEFAULT_RANGE,
    status: Annotated[str, Query(description="会议状态筛选，空表示全部")] = "",
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> dict[str, Any]:
    summary = dashboard_summary(db, user, range_key=range, status=status)
    scope = meeting_visibility(user)
    key, cutoff = resolve_range(range)

    meeting_statement = select(Meeting).order_by(Meeting.starts_at.desc())
    if scope is not None:
        meeting_statement = meeting_statement.where(scope)
    if cutoff is not None:
        meeting_statement = meeting_statement.where(Meeting.starts_at >= cutoff)
    if status:
        meeting_statement = meeting_statement.where(Meeting.status == status)
    meetings = list(db.scalars(meeting_statement.limit(RECENT_MEETINGS)))

    # The recent action items are read through a semi-join as well, so
    # the window collapses before the action-item table is touched.
    action_window = select(Meeting.id)
    if scope is not None:
        action_window = action_window.where(scope)
    if cutoff is not None:
        action_window = action_window.where(Meeting.starts_at >= cutoff)
    if status:
        action_window = action_window.where(Meeting.status == status)
    action_items = list(
        db.scalars(
            select(ActionItem)
            .where(
                ActionItem.meeting_id.in_(action_window),
                ActionItem.status == "open",
            )
            .order_by(ActionItem.created_at.desc(), ActionItem.id.desc())
            .limit(RECENT_ACTIONS)
        )
    )

    summary["meetings"] = meeting_list_dicts(db, meetings)
    summary["actions"] = [
        {
            "id": item.id,
            "meeting_id": item.meeting_id,
            "title": item.title,
            "owner": item.owner_name,
            "due": item.due_text,
            "needs_confirmation": item.needs_confirmation,
            "status": item.status,
        }
        for item in action_items
    ]
    summary["filters"] = {
        "range": key,
        "range_label": RANGE_LABELS[key],
        "status": status,
        "options": [{"key": name, "label": label} for name, label in RANGE_LABELS.items()],
    }
    return summary
