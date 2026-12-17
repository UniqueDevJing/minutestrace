"""Read models: the queries that back the list and detail views.

They live in the application layer (not in the HTTP handlers) because
more than one transport needs them: the REST API and the MCP server both
read action items and observability summaries."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from ..models import (
    ActionItem,
    AgentRun,
    AiCallLog,
    AiModelConfig,
    Job,
    Meeting,
    MeetingAsset,
    MinutesVersion,
    TranscriptSegment,
    User,
)
from ..utils import format_timestamp, iso, json_loads
from .authorization import ResourceNotFoundError, find_visible_meeting
from .pagination import PageRequest, count_rows, page_envelope
from .serializers import job_dict


def visible_meetings(statement, user: User):
    """Apply the same owner/admin boundary to collection endpoints."""
    return statement if user.role == "admin" else statement.where(Meeting.owner_id == user.id)


def center_status_expression():
    """The status the meeting centre shows, as a SQL expression.

    The centre shows the status of the newest minutes version; if there
    is none, the status of the newest minutes-generation job; if there is
    none either, the meeting's own status.  Expressing that in SQL is
    what makes "filter by status" a *database* filter instead of a
    Python filter that only ever saw the first page.
    """
    latest_minutes = (
        select(MinutesVersion.status)
        .where(MinutesVersion.meeting_id == Meeting.id)
        .order_by(MinutesVersion.version.desc(), MinutesVersion.id.desc())
        .limit(1)
        .scalar_subquery()
    )
    latest_job = (
        select(Job.status)
        .where(Job.meeting_id == Meeting.id, Job.kind == "minutes_generation")
        .order_by(Job.created_at.desc(), Job.id.desc())
        .limit(1)
        .scalar_subquery()
    )
    return func.coalesce(latest_minutes, latest_job, Meeting.status)


def center_filters(user: User, query: str = "", status: str = "") -> list[Any]:
    """The filters of the meeting centre, expressed in SQL."""
    filters: list[Any] = []
    if user.role != "admin":
        filters.append(Meeting.owner_id == user.id)
    if query.strip():
        filters.append(Meeting.title.like(f"%{query.strip()}%"))
    if status.strip():
        filters.append(center_status_expression() == status.strip())
    return filters


def meeting_center_scope(
    db: Session,
    user: User,
    *,
    query: str = "",
    status: str = "",
    request: PageRequest,
) -> tuple[list[Meeting], int]:
    """One page of meetings plus the *real* number of matching meetings.

    The count and the page share the same filters, so the total can never
    disagree with what the next page contains.
    """
    filters = center_filters(user, query, status)
    total = int(db.scalar(select(func.count(Meeting.id)).where(*filters)) or 0)
    statement = (
        select(Meeting)
        .where(*filters)
        .order_by(Meeting.created_at.desc(), Meeting.id.desc())
        .offset(request.offset)
        .limit(request.limit)
    )
    return list(db.scalars(statement)), total


def meeting_center_rows(db: Session, meetings: list[Meeting]) -> list[dict[str, Any]]:
    """Batch-load related rows so the meeting-center table does not issue N+1 queries."""
    if not meetings:
        return []
    meeting_ids = [meeting.id for meeting in meetings]
    assets_by: dict[int, list[MeetingAsset]] = {}
    for asset in db.scalars(select(MeetingAsset).where(MeetingAsset.meeting_id.in_(meeting_ids)).order_by(MeetingAsset.created_at.desc())):
        assets_by.setdefault(asset.meeting_id, []).append(asset)
    # Only the newest job of each kind is needed: the row shows the
    # minutes-generation job when there is one, otherwise the newest
    # transcription job.
    latest_minutes_job: dict[int, Job] = {}
    latest_transcription_job: dict[int, Job] = {}
    for job in db.scalars(
        select(Job)
        .where(Job.meeting_id.in_(meeting_ids), Job.kind.in_(["minutes_generation", "transcription"]))
        .order_by(Job.created_at.desc(), Job.id.desc())
    ):
        bucket = latest_minutes_job if job.kind == "minutes_generation" else latest_transcription_job
        bucket.setdefault(job.meeting_id, job)
    latest_minutes_by: dict[int, MinutesVersion] = {}
    for item in db.scalars(select(MinutesVersion).where(MinutesVersion.meeting_id.in_(meeting_ids)).order_by(MinutesVersion.version.desc(), MinutesVersion.id.desc())):
        latest_minutes_by.setdefault(item.meeting_id, item)
    latest_review_by: dict[int, AgentRun] = {}
    for item in db.scalars(select(AgentRun).where(AgentRun.meeting_id.in_(meeting_ids)).order_by(AgentRun.created_at.desc(), AgentRun.id.desc())):
        latest_review_by.setdefault(item.meeting_id, item)
    owners = {user.id: user.display_name for user in db.scalars(select(User).where(User.id.in_({meeting.owner_id for meeting in meetings})))}
    model = db.scalar(select(AiModelConfig).where(AiModelConfig.purpose == "minutes_generation"))
    rows = []
    for meeting in meetings:
        assets = assets_by.get(meeting.id, [])
        minutes_job = latest_minutes_job.get(meeting.id)
        transcription_job = latest_transcription_job.get(meeting.id)
        latest_minutes = latest_minutes_by.get(meeting.id)
        latest_review = latest_review_by.get(meeting.id)
        media = next((asset for asset in assets if asset.kind == "audio"), assets[0] if assets else None)
        # Progress and status have to describe the same thing.  A minutes
        # row is created the moment generation is requested, so the mere
        # existence of a version row does not mean the work is done -- only
        # an approved version does.
        running_minutes = minutes_job is not None and minutes_job.status in ("queued", "running")
        running_transcription = (
            transcription_job is not None and transcription_job.status in ("queued", "running")
        )
        if running_minutes:
            status = minutes_job.status
            progress = minutes_job.progress
        elif latest_minutes is not None and latest_minutes.status == "approved":
            status = latest_minutes.status
            progress = 100
        elif running_transcription:
            status = transcription_job.status
            progress = transcription_job.progress
        elif latest_minutes is not None:
            status = latest_minutes.status
            progress = minutes_job.progress if minutes_job else 0
        elif transcription_job is not None:
            status = transcription_job.status
            progress = transcription_job.progress
        else:
            status = meeting.status
            progress = 0
        rows.append({
            "meeting_id": meeting.id,
            "title": meeting.title,
            "audio_file": media.file_name if media else "—",
            "asset_count": len(assets),
            "status": status,
            "progress": progress,
            "model": model.model if model and model.enabled else "未配置",
            "creator": owners.get(meeting.owner_id, "未知"),
            "created_at": iso(meeting.created_at),
            "meeting_status": meeting.status,
            "minutes_version": latest_minutes.version if latest_minutes else None,
            "review_status": latest_review.status if latest_review else None,
            "active_job": job_dict(minutes_job or transcription_job) if (minutes_job or transcription_job) else None,
        })
    return rows


def _action_item_statement(
    db: Session,
    user: User,
    *,
    status_filter: str | None = None,
    meeting_id: int | None = None,
    owner: str | None = None,
    due: str | None = None,
    query: str | None = None,
):
    """The statement behind every cross-meeting action-item view.

    ``owner`` accepts ``me`` (the caller's own items) or a display name.
    ``due`` accepts ``overdue`` / ``week`` / ``none``.  Both are answered
    by the index on the columns they filter -- ``(status, due_date)`` for
    the deadline and ``(owner_id)`` for the owner -- instead of by reading
    every row and comparing in Python.
    """
    statement = (
        select(ActionItem, Meeting)
        .join(Meeting, Meeting.id == ActionItem.meeting_id)
        # Only action items of an approved minutes version may leave the
        # system (seed/demo rows for waiting-human versions are excluded).
        .join(MinutesVersion, MinutesVersion.id == ActionItem.minutes_version_id)
        .where(MinutesVersion.status == "approved")
    )
    if user.role != "admin":
        statement = statement.where(Meeting.owner_id == user.id)
    if status_filter:
        statement = statement.where(ActionItem.status == status_filter)
    if meeting_id is not None:
        if find_visible_meeting(db, meeting_id, user) is None:
            raise ResourceNotFoundError("会议不存在")
        statement = statement.where(ActionItem.meeting_id == meeting_id)
    owner = (owner or "").strip()
    if owner == "me":
        statement = statement.where(ActionItem.owner_id == user.id)
    elif owner:
        statement = statement.where(ActionItem.owner_name == owner)
    due = (due or "").strip()
    if due == "overdue":
        statement = statement.where(
            ActionItem.due_date.isnot(None),
            ActionItem.due_date < date.today(),
            ActionItem.status != "done",
        )
    elif due == "week":
        today = date.today()
        statement = statement.where(
            ActionItem.due_date.isnot(None),
            ActionItem.due_date >= today,
            ActionItem.due_date < today + timedelta(days=7),
        )
    elif due == "none":
        statement = statement.where(ActionItem.due_date.is_(None))
    query = (query or "").strip()
    if query:
        statement = statement.where(
            ActionItem.title.ilike(f"%{query}%") | Meeting.title.ilike(f"%{query}%")
        )
    return statement


def _action_item_rows(pairs: list[tuple[ActionItem, Meeting]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item, meeting in pairs:
        rows.append(
            {
                "id": item.id,
                "meeting_id": meeting.id,
                "meeting_title": meeting.title,
                "meeting_starts_at": iso(meeting.starts_at),
                "title": item.title,
                "owner_name": item.owner_name,
                "owner_id": item.owner_id,
                "due_text": item.due_text,
                "due_date": item.due_date.isoformat() if item.due_date else None,
                "needs_confirmation": item.needs_confirmation,
                "status": item.status,
                "minutes_version_id": item.minutes_version_id,
                "evidence_json": item.evidence_json,
            }
        )
    return rows


def action_item_page(
    db: Session,
    user: User,
    *,
    status_filter: str | None = None,
    meeting_id: int | None = None,
    owner: str | None = None,
    due: str | None = None,
    query: str | None = None,
    request: PageRequest | None = None,
) -> dict[str, Any]:
    """One page of the cross-meeting action-item view.

    The list is the SQL answer to "what do I still have to do": it spans
    every meeting the caller can see, filters by owner and deadline in the
    database, and counts the *filtered* set so the pager is honest.
    """
    statement = _action_item_statement(
        db,
        user,
        status_filter=status_filter,
        meeting_id=meeting_id,
        owner=owner,
        due=due,
        query=query,
    )
    total = count_rows(db, statement)
    page = request or PageRequest(page=1, page_size=20)
    statement = statement.order_by(
        # Overdue first, then by deadline, then by the meeting date.
        case((ActionItem.status != "done", 0), else_=1),
        ActionItem.due_date.is_(None),
        ActionItem.due_date.asc(),
        Meeting.starts_at.desc(),
        ActionItem.id,
    ).limit(page.limit).offset(page.offset)
    pairs = list(db.execute(statement))
    items = _action_item_rows(pairs)
    evidence_by_item = _action_item_evidence(db, items)
    for item in items:
        item["evidence"] = evidence_by_item.get(item["id"], [])
        item.pop("evidence_json", None)
    return page_envelope(items, total, page)


def _action_item_evidence(
    db: Session, items: list[dict[str, Any]]
) -> dict[int, list[dict[str, Any]]]:
    """Resolve the cited segments of the given items."""
    segment_ids: set[int] = set()
    for item in items:
        for value in json_loads(item.get("evidence_json"), []):
            try:
                segment_ids.add(int(value))
            except (TypeError, ValueError):
                continue
    if not segment_ids:
        return {}
    segments = {
        segment.id: segment
        for segment in db.scalars(
            select(TranscriptSegment).where(TranscriptSegment.id.in_(segment_ids))
        )
    }
    evidence_by_item: dict[int, list[dict[str, Any]]] = {}
    for item in items:
        quotes: list[dict[str, Any]] = []
        for value in json_loads(item.get("evidence_json"), []):
            try:
                segment = segments.get(int(value))
            except (TypeError, ValueError):
                segment = None
            # Evidence must belong to the same meeting; foreign IDs are
            # dropped rather than quoted across the ownership boundary.
            if segment is not None and segment.meeting_id == item["meeting_id"]:
                quotes.append(
                    {
                        "segment_id": segment.id,
                        "speaker": segment.speaker_name or segment.speaker_label,
                        "timestamp": format_timestamp(segment.start_ms),
                        "quote": segment.text,
                    }
                )
        evidence_by_item[item["id"]] = quotes
    return evidence_by_item


def action_item_export_rows(
    db: Session,
    user: User,
    *,
    status_filter: str | None = None,
    meeting_id: int | None = None,
    owner: str | None = None,
    due: str | None = None,
) -> list[dict[str, Any]]:
    """Visible action items with resolved evidence quotes (for export/MCP).

    ActionItem rows are only created when a review is approved (plus seed
    demo data), so this export cannot leak unapproved action items.
    """
    statement = _action_item_statement(
        db,
        user,
        status_filter=status_filter,
        meeting_id=meeting_id,
        owner=owner,
        due=due,
    ).order_by(Meeting.starts_at.desc(), ActionItem.id)
    pairs = list(db.execute(statement))
    segment_ids: set[int] = set()
    for item, _meeting in pairs:
        for value in json_loads(item.evidence_json, []):
            try:
                segment_ids.add(int(value))
            except (TypeError, ValueError):
                continue
    segments = {}
    if segment_ids:
        segments = {
            segment.id: segment
            for segment in db.scalars(
                select(TranscriptSegment).where(TranscriptSegment.id.in_(segment_ids))
            )
        }
    rows: list[dict[str, Any]] = []
    for item, meeting in pairs:
        evidence = []
        for value in json_loads(item.evidence_json, []):
            try:
                segment = segments.get(int(value))
            except (TypeError, ValueError):
                segment = None
            # Evidence must belong to the same meeting; foreign IDs are
            # dropped rather than quoted across the ownership boundary.
            if segment is not None and segment.meeting_id == meeting.id:
                evidence.append(
                    {
                        "segment_id": segment.id,
                        "speaker": segment.speaker_name or segment.speaker_label,
                        "timestamp": format_timestamp(segment.start_ms),
                        "quote": segment.text,
                    }
                )
        rows.append(
            {
                "id": item.id,
                "meeting_id": meeting.id,
                "meeting_title": meeting.title,
                "meeting_starts_at": iso(meeting.starts_at),
                "title": item.title,
                "owner_name": item.owner_name,
                "owner_id": item.owner_id,
                "due_text": item.due_text,
                "due_date": item.due_date.isoformat() if item.due_date else None,
                "needs_confirmation": item.needs_confirmation,
                "status": item.status,
                "minutes_version_id": item.minutes_version_id,
                "evidence": evidence,
            }
        )
    return rows


def observability_payload(db: Session, user: User) -> dict[str, Any]:
    if user.role == "admin":
        jobs = list(db.scalars(select(Job).order_by(Job.created_at.desc()).limit(30)))
        calls = list(db.scalars(select(AiCallLog).order_by(AiCallLog.created_at.desc()).limit(30)))
        job_summary = select(Job)
        call_summary = select(AiCallLog)
    else:
        job_query = select(Job).join(Meeting, Meeting.id == Job.meeting_id).where(Meeting.owner_id == user.id).order_by(Job.created_at.desc()).limit(30)
        call_query = select(AiCallLog).join(Meeting, Meeting.id == AiCallLog.meeting_id).where(Meeting.owner_id == user.id).order_by(AiCallLog.created_at.desc()).limit(30)
        jobs = list(db.scalars(job_query))
        calls = list(db.scalars(call_query))
        job_summary = select(Job).join(Meeting, Meeting.id == Job.meeting_id).where(Meeting.owner_id == user.id)
        call_summary = select(AiCallLog).join(Meeting, Meeting.id == AiCallLog.meeting_id).where(Meeting.owner_id == user.id)
    by_purpose = {}
    for item in calls:
        bucket = by_purpose.setdefault(item.purpose, {"calls": 0, "success": 0, "tokens": 0, "duration_ms": 0})
        bucket["calls"] += 1
        bucket["success"] += int(item.success)
        bucket["tokens"] += item.prompt_tokens + item.completion_tokens
        bucket["duration_ms"] += item.duration_ms
    return {
        "jobs": [job_dict(item) | {"meeting_id": item.meeting_id, "attempt": item.attempt, "created_at": iso(item.created_at)} for item in jobs],
        "ai_calls": [
            {
                "id": item.id, "meeting_id": item.meeting_id, "purpose": item.purpose, "model": item.model,
                "success": item.success, "prompt_tokens": item.prompt_tokens, "completion_tokens": item.completion_tokens,
                "duration_ms": item.duration_ms, "error": item.error, "created_at": iso(item.created_at),
            }
            for item in calls
        ],
        "summary": {
            "jobs_queued": sum(1 for item in db.scalars(job_summary) if item.status == "queued"),
            "jobs_failed": sum(1 for item in db.scalars(job_summary) if item.status == "failed"),
            "ai_calls": sum(1 for _ in db.scalars(call_summary)),
            "ai_failures": sum(1 for item in db.scalars(call_summary) if not item.success),
            "by_purpose": by_purpose,
        },
    }
