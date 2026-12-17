"""领域事件与审计流。

Two records, two questions:

* a **domain event** answers *"what happened"* -- "the minutes of
  meeting 7 were approved", "the action item 12 was completed".  It is
  written in the same transaction as the change it describes, so the
  two cannot drift apart: there is never a change without its event, and
  never an event without its change.
* an **audit entry** answers *"who did it"* -- and, just as important,
  *"who tried and was refused"*.  A denied write is exactly the entry an
  operator looks for, so refusals are recorded too.

Both carry the tenant, the actor and the request id.  The request id is
what ties an entry to the log lines and the traces of the same request,
so an operator can reconstruct one interaction end to end.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import AuditLog, DomainEvent, User
from ..observability.context import get_request_id
from ..utils import json_dumps
from ..workspaces import workspace_of

__all__ = [
    "audit_entries",
    "domain_events",
    "record_audit",
    "record_event",
]


def _actor_workspace(actor: User | None) -> int:
    """The tenant an entry belongs to.

    A system action (a worker finishing a job) has no actor; it belongs
    to the workspace of the aggregate it acted on, which the caller
    passes in explicitly.
    """
    return workspace_of(actor) if actor is not None else 1


def record_event(
    db: Session,
    event_type: str,
    *,
    aggregate_type: str,
    aggregate_id: int,
    actor: User | None = None,
    workspace_id: int | None = None,
    payload: dict[str, Any] | None = None,
    request_id: str | None = None,
) -> DomainEvent:
    """Record a domain event.

    The row is added to the session but **not** committed: the caller
    commits it together with the change it describes.  That is what makes
    the event trustworthy -- it cannot describe a change that was rolled
    back.
    """
    event = DomainEvent(
        workspace_id=int(workspace_id) if workspace_id is not None else _actor_workspace(actor),
        event_type=event_type,
        aggregate_type=aggregate_type,
        aggregate_id=int(aggregate_id),
        actor_id=actor.id if actor is not None else None,
        request_id=request_id or get_request_id() or "",
        payload_json=json_dumps(payload or {}),
    )
    db.add(event)
    return event


def record_audit(
    db: Session,
    action: str,
    *,
    target_type: str,
    target_id: int | None = None,
    actor: User | None = None,
    workspace_id: int | None = None,
    detail: dict[str, Any] | None = None,
    request_id: str | None = None,
    outcome: str = "success",
    ip: str = "",
    user_agent: str = "",
    commit: bool = False,
) -> AuditLog:
    """Record an audit entry.

    ``commit=True`` is for the refusals: a denied write is rolled back
    by the caller, and an audit entry that disappears with it would be
    worthless.
    """
    entry = AuditLog(
        workspace_id=int(workspace_id) if workspace_id is not None else _actor_workspace(actor),
        action=action,
        target_type=target_type,
        target_id=target_id,
        actor_id=actor.id if actor is not None else None,
        request_id=request_id or get_request_id() or "",
        outcome=outcome,
        ip=(ip or "")[:64],
        user_agent=(user_agent or "")[:240],
        detail_json=json_dumps(detail or {}),
    )
    db.add(entry)
    if commit:
        db.commit()
    return entry


def audit_entries(
    db: Session,
    user: User,
    *,
    action: str = "",
    target_type: str = "",
    outcome: str = "",
    actor_id: int | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[AuditLog], int]:
    """The audit trail of the caller's workspace, newest first."""
    filters = [AuditLog.workspace_id == workspace_of(user)]
    if action:
        filters.append(AuditLog.action == action)
    if target_type:
        filters.append(AuditLog.target_type == target_type)
    if outcome:
        filters.append(AuditLog.outcome == outcome)
    if actor_id is not None:
        filters.append(AuditLog.actor_id == actor_id)
    total = int(db.scalar(select(func.count(AuditLog.id)).where(*filters)) or 0)
    statement = (
        select(AuditLog)
        .where(*filters)
        .order_by(AuditLog.occurred_at.desc(), AuditLog.id.desc())
        .limit(max(1, min(limit, 200)))
        .offset(max(0, offset))
    )
    return list(db.scalars(statement)), total


def domain_events(
    db: Session,
    user: User,
    *,
    event_type: str = "",
    aggregate_type: str = "",
    aggregate_id: int | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[DomainEvent], int]:
    """The domain events of the caller's workspace, newest first."""
    filters = [DomainEvent.workspace_id == workspace_of(user)]
    if event_type:
        filters.append(DomainEvent.event_type == event_type)
    if aggregate_type:
        filters.append(DomainEvent.aggregate_type == aggregate_type)
    if aggregate_id is not None:
        filters.append(DomainEvent.aggregate_id == aggregate_id)
    total = int(db.scalar(select(func.count(DomainEvent.id)).where(*filters)) or 0)
    statement = (
        select(DomainEvent)
        .where(*filters)
        .order_by(DomainEvent.occurred_at.desc(), DomainEvent.id.desc())
        .limit(max(1, min(limit, 200)))
        .offset(max(0, offset))
    )
    return list(db.scalars(statement)), total
