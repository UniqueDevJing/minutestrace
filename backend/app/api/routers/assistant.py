"""Assistant workbench: recent review runs and the safe observability view."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ...application.pagination import page_envelope, page_request
from ...application.read_models import observability_payload
from ...application.serializers import run_dict
from ...database import get_db
from ...workspaces import meeting_visibility
from ...infrastructure.search.index import corpus_stats
from ...models import AgentRun, Meeting, User
from ..dependencies import current_user

router = APIRouter()


@router.get("/assistant/runs")
def assistant_runs(
    query: str = Query(default="", max_length=120),
    status_filter: str = Query(default="", alias="status"),
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> dict[str, Any]:
    request = page_request(page, page_size)
    filters: list[Any] = []
    if user.role != "admin":
        filters.append(meeting_visibility(user))
    if query.strip():
        filters.append(Meeting.title.like(f"%{query.strip()}%"))
    if status_filter.strip():
        filters.append(AgentRun.status == status_filter.strip())
    total = int(
        db.scalar(
            select(func.count(AgentRun.id))
            .select_from(AgentRun)
            .join(Meeting, Meeting.id == AgentRun.meeting_id)
            .where(*filters)
        )
        or 0
    )
    runs = list(
        db.scalars(
            select(AgentRun)
            .join(Meeting, Meeting.id == AgentRun.meeting_id)
            .where(*filters)
            .order_by(AgentRun.created_at.desc(), AgentRun.id.desc())
            .offset(request.offset)
            .limit(request.limit)
        )
    )
    meetings = {
        meeting.id: meeting
        for meeting in db.scalars(
            select(Meeting).where(Meeting.id.in_({run.meeting_id for run in runs}))
        )
    }
    items = [
        run_dict(db, run) | {"meeting_title": meetings[run.meeting_id].title if run.meeting_id in meetings else "—"}
        for run in runs
    ]
    return page_envelope(items, total, request)


@router.get("/assistant/observability")
def assistant_observability(db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    """Employee-safe observability view for the assistant workbench."""
    payload = observability_payload(db, user)
    payload["corpus"] = corpus_stats(db, user)
    return payload
