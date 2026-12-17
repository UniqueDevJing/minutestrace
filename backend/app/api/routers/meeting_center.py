"""The meeting-center table views (minutes, materials, transcription).

All three share one pagination contract and one envelope: the filters run
in SQL, the count is the number of *matching* rows, and the page is a
window onto the result set -- so a meeting that sits on page twelve is
reachable, not merely present in the database.

The centre also offers a live stream of job status changes, so a
transcription that finishes while the page is open shows up without the
user pressing refresh.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ...application.pagination import page_envelope, page_request
from ...application.read_models import meeting_center_rows, meeting_center_scope
from ...application.serializers import asset_dict, job_dict
from ...database import SessionLocal, get_db
from ...workspaces import meeting_visibility
from ...models import Job, Meeting, MeetingAsset, User
from ..dependencies import current_user

router = APIRouter()

#: How often the stream looks for new job transitions.  The requirement is
#: "a status change is on screen within a second", and 400 ms leaves room
#: for the delivery itself.
STREAM_POLL_SECONDS = 0.4

#: A stream that produced nothing for this long is closed, so a browser
#: tab that is left open overnight does not hold a worker forever.
STREAM_IDLE_TIMEOUT = 1800.0


def _scope(user: User):
    """The ownership filter -- the same boundary every other read uses."""
    return meeting_visibility(user)


@router.get("/meeting-center/minutes")
def meeting_center_minutes(
    query: str = Query(default="", max_length=120),
    status_filter: str = Query(default="", alias="status"),
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> dict[str, Any]:
    request = page_request(page, page_size)
    meetings, total = meeting_center_scope(
        db, user, query=query, status=status_filter, request=request
    )
    rows = meeting_center_rows(db, meetings)
    return page_envelope(rows, total, request)


@router.get("/meeting-center/materials")
def meeting_center_materials(
    query: str = Query(default="", max_length=120),
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> dict[str, Any]:
    request = page_request(page, page_size)
    scope = _scope(user)
    filters: list[Any] = []
    if scope is not None:
        filters.append(scope)
    if query.strip():
        needle = f"%{query.strip()}%"
        filters.append(MeetingAsset.file_name.like(needle) | Meeting.title.like(needle))
    total = int(
        db.scalar(
            select(func.count(MeetingAsset.id))
            .select_from(MeetingAsset)
            .join(Meeting, Meeting.id == MeetingAsset.meeting_id)
            .where(*filters)
        )
        or 0
    )
    rows = db.execute(
        select(MeetingAsset, Meeting)
        .join(Meeting, Meeting.id == MeetingAsset.meeting_id)
        .where(*filters)
        .order_by(MeetingAsset.created_at.desc(), MeetingAsset.id.desc())
        .offset(request.offset)
        .limit(request.limit)
    ).all()
    owners = {
        owner.id: owner.display_name
        for owner in db.scalars(select(User).where(User.id.in_({meeting.owner_id for _asset, meeting in rows})))
    }
    items = [
        asset_dict(asset)
        | {
            "meeting_title": meeting.title,
            "creator": owners.get(meeting.owner_id, "未知"),
        }
        for asset, meeting in rows
    ]
    return page_envelope(items, total, request)


@router.get("/meeting-center/transcription")
def meeting_center_transcription(    query: str = Query(default="", max_length=120),
    status_filter: str = Query(default="", alias="status"),
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> dict[str, Any]:
    request = page_request(page, page_size)
    scope = _scope(user)
    filters: list[Any] = [Job.kind == "transcription"]
    if scope is not None:
        filters.append(scope)
    if query.strip():
        filters.append(Meeting.title.like(f"%{query.strip()}%"))
    if status_filter.strip():
        filters.append(Job.status == status_filter.strip())
    total = int(
        db.scalar(
            select(func.count(Job.id))
            .select_from(Job)
            .join(Meeting, Meeting.id == Job.meeting_id)
            .where(*filters)
        )
        or 0
    )
    rows = db.execute(
        select(Job, Meeting)
        .join(Meeting, Meeting.id == Job.meeting_id)
        .where(*filters)
        .order_by(Job.created_at.desc(), Job.id.desc())
        .offset(request.offset)
        .limit(request.limit)
    ).all()
    items = [
        job_dict(job)
        | {"meeting_id": meeting.id, "meeting_title": meeting.title}
        for job, meeting in rows
    ]
    return page_envelope(items, total, request)


@router.get("/meeting-center/dead-letters")
def meeting_center_dead_letters(
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> dict[str, Any]:
    request = page_request(page, page_size)
    scope = _scope(user)
    filters: list[Any] = [Job.status == "dead_letter"]
    if scope is not None:
        filters.append(scope)
    total = int(
        db.scalar(
            select(func.count(Job.id))
            .select_from(Job)
            .outerjoin(Meeting, Meeting.id == Job.meeting_id)
            .where(*filters)
        )
        or 0
    )
    rows = db.execute(
        select(Job, Meeting)
        .outerjoin(Meeting, Meeting.id == Job.meeting_id)
        .where(*filters)
        .order_by(Job.dead_lettered_at.desc(), Job.id.desc())
        .offset(request.offset)
        .limit(request.limit)
    ).all()
    items = [
        job_dict(job)
        | {
            "meeting_id": job.meeting_id,
            "meeting_title": meeting.title if meeting else "",
        }
        for job, meeting in rows
    ]
    return page_envelope(items, total, request)


# --------------------------------------------------------------------------
# Live status stream
# --------------------------------------------------------------------------
#
# The meeting centre used to show a status that was only correct at the
# moment the page was opened: a transcription that finished while the
# window was in the background kept saying "running" until the user
# pressed refresh.
#
# The stream tails the job table -- the same table the list reads -- and
# pushes a change whenever a job's observable state changes.  The job
# table *is* the outbox here: it already records every transition with a
# timestamp, so a second table would only duplicate state that could
# drift away from it.
#
# EventSource cannot send an Authorization header, so the stream is
# opened with a single-use ticket, the same pattern the review stream
# already uses.


@router.post("/meeting-center/events-ticket")
def meeting_center_events_ticket(user: User = Depends(current_user)) -> dict[str, Any]:
    import secrets

    import jwt

    from ...settings import settings

    expires = int(time.time()) + 60
    ticket_id = secrets.token_urlsafe(18)
    ticket = jwt.encode(
        {"typ": "meeting_stream", "sub": str(user.id), "jti": ticket_id, "exp": expires},
        settings.jwt_secret,
        algorithm="HS256",
    )
    return {"ticket": ticket, "expires_in": 60}


def _tracked_jobs(db: Session, user: User, since) -> list[Job]:
    """The jobs whose state the stream keeps an eye on.

    Two groups: the ones that are still running, and the ones that
    finished recently.  The recent window is what makes a completion
    visible even when the timestamp column only has second resolution.
    """
    statement = select(Job).join(Meeting, Meeting.id == Job.meeting_id)
    statement = statement.where(meeting_visibility(user))
    statement = statement.where(
        Job.status.in_(["queued", "running"]) | (Job.updated_at >= since)
    ).order_by(Job.updated_at.desc()).limit(200)
    return list(db.scalars(statement))


def _signature(job: Job) -> str:
    return f"{job.id}:{job.status}:{job.progress}:{job.attempt}:{job.lease_owner}"


@router.get("/meeting-center/events")
def meeting_center_events(
    request: Request,
    ticket: str = Query(default=""),
) -> StreamingResponse:
    import jwt

    from ...settings import settings

    try:
        claims = jwt.decode(ticket, settings.jwt_secret, algorithms=["HS256"])
        if claims.get("typ") != "meeting_stream":
            raise ValueError("会议中心事件流 ticket 无效")
        user_id = int(claims["sub"])
    except jwt.PyJWTError as exc:
        raise HTTPException(status_code=401, detail="登录已失效") from exc
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=401, detail="登录已失效") from exc

    with SessionLocal() as db:
        user = db.get(User, user_id)
        if not user or not user.enabled:
            raise HTTPException(status_code=401, detail="账号不可用")

    async def stream():
        from datetime import datetime, timedelta, timezone

        seen: dict[int, str] = {}
        deadline = time.time() + STREAM_IDLE_TIMEOUT
        yield "event: ready\ndata: {\"ok\":true}\n\n"
        while time.time() < deadline:
            if await request.is_disconnected():
                break
            since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=90)
            with SessionLocal() as db:
                jobs = _tracked_jobs(db, user, since)
                changes = []
                for job in jobs:
                    signature = _signature(job)
                    if seen.get(job.id) == signature:
                        continue
                    seen[job.id] = signature
                    changes.append(
                        job_dict(job)
                        | {"meeting_id": job.meeting_id, "signature": signature}
                    )
                # A job that left the tracked set is no longer interesting.
                alive = {job.id for job in jobs}
                for job_id in [key for key in seen if key not in alive]:
                    if seen[job_id].split(":")[1] in {"queued", "running"}:
                        seen.pop(job_id, None)
            if changes:
                payload = json.dumps({"jobs": changes}, ensure_ascii=False, default=str)
                yield f"event: jobs\ndata: {payload}\n\n"
            else:
                yield ": keep-alive\n\n"
            await asyncio.sleep(STREAM_POLL_SECONDS)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
