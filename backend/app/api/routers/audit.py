"""审计流与领域事件的查询端点。

The trail is only useful if it can be read back.  Two endpoints:

* ``GET /audit``  -- the audit entries of the caller's workspace
  ("who approved which version of which meeting, and when");
* ``GET /events`` -- the domain events of the caller's workspace
  ("what happened in the product").

Both are administrator-only: an audit trail that every member can read
is an audit trail that leaks.  The tenant boundary is the same one every
other read uses -- an administrator sees their own workspace, never
another one.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from ...application.events import audit_entries, domain_events
from ...application.pagination import page_envelope, page_request
from ...database import get_db
from ...models import User
from ...utils import json_loads
from ..dependencies import require_admin

router = APIRouter()


def _audit_dict(entry) -> dict[str, Any]:
    return {
        "id": entry.id,
        "action": entry.action,
        "target_type": entry.target_type,
        "target_id": entry.target_id,
        "actor_id": entry.actor_id,
        "occurred_at": entry.occurred_at.isoformat() if entry.occurred_at else "",
        "request_id": entry.request_id,
        "outcome": entry.outcome,
        "ip": entry.ip,
        "detail": json_loads(entry.detail_json, {}),
    }


def _event_dict(event) -> dict[str, Any]:
    return {
        "id": event.id,
        "event_type": event.event_type,
        "aggregate_type": event.aggregate_type,
        "aggregate_id": event.aggregate_id,
        "actor_id": event.actor_id,
        "occurred_at": event.occurred_at.isoformat() if event.occurred_at else "",
        "request_id": event.request_id,
        "payload": json_loads(event.payload_json, {}),
    }


@router.get("/audit")
def read_audit(
    action: str = Query(default="", max_length=60),
    target_type: str = Query(default="", max_length=40),
    outcome: str = Query(default="", max_length=20),
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=200)] = 50,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
) -> dict[str, Any]:
    request = page_request(page, page_size)
    entries, total = audit_entries(
        db,
        user,
        action=action.strip(),
        target_type=target_type.strip(),
        outcome=outcome.strip(),
        limit=request.page_size,
        offset=(request.page - 1) * request.page_size,
    )
    return page_envelope([_audit_dict(entry) for entry in entries], total, request)


@router.get("/events")
def read_events(
    event_type: str = Query(default="", max_length=60),
    aggregate_type: str = Query(default="", max_length=40),
    aggregate_id: Annotated[int | None, Query(ge=1)] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=200)] = 50,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
) -> dict[str, Any]:
    request = page_request(page, page_size)
    events, total = domain_events(
        db,
        user,
        event_type=event_type.strip(),
        aggregate_type=aggregate_type.strip(),
        aggregate_id=aggregate_id,
        limit=request.page_size,
        offset=(request.page - 1) * request.page_size,
    )
    return page_envelope([_event_dict(event) for event in events], total, request)


__all__ = ["router"]
