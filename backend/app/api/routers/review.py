"""Agent review runs: streaming progress, human decision and approval.

review_events is a Server-Sent Events stream.  It authenticates with a
single-use ticket instead of a bearer token because browsers cannot set
headers on EventSource."""

from __future__ import annotations

import asyncio
import json
import secrets
import time
from datetime import date
from typing import Any

import jwt
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ...agent_graph import rule_issues
from ...ai import QwenClient
from ...application.serializers import run_dict
from ...application.events import record_audit, record_event
from ...database import SessionLocal, get_db
from ...domain.policies.model_diff import compare_minutes
from ...due_dates import resolve_due_date
from ...infrastructure.search.corpus import rebuild_meeting_corpus
from ...models import (
    ActionItem,
    AgentRun,
    Job,
    Meeting,
    MinutesVersion,
    TranscriptSegment,
    User,
)
from ...owners import owner_user_map, resolve_owner_id
from ...schemas import MinutesContent, RunDecision
from ...settings import settings
from ...utils import PENDING_LABEL, json_dumps, json_loads
from ...worker import create_job
from ..dependencies import authorize_run, current_user

# Single-use tickets for the SSE stream.  This single-process service keeps
# a bounded replay cache; move it to Redis for multi-worker scale.
_used_review_tickets: set[str] = set()

router = APIRouter()


@router.get("/review-runs/{run_id}")
def get_review(run_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    return run_dict(db, authorize_run(db, run_id, user))


@router.post("/review-runs/{run_id}/compare")
def compare_review(
    run_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> dict[str, Any]:
    """Compare the review's reading of the meeting with a second model's.

    The comparison is a read-only analysis: nothing it produces is written
    back to the minutes.  The second model has to be configured under the
    ``minutes_review_compare`` purpose -- comparing the default model with
    itself would always report "no differences", which is a factually
    empty answer dressed up as a feature.
    """
    run = authorize_run(db, run_id, user)
    source = db.get(MinutesVersion, run.minutes_version_id)
    if not source:
        raise HTTPException(status_code=404, detail="审校对应的纪要版本不存在")
    original = json_loads(run.revised_json, {}) or json_loads(source.content_json, {})
    if not original:
        raise HTTPException(status_code=409, detail="审校尚未产出可对照的修订稿")

    transcript_rows = [
        {
            "id": segment.id,
            "speaker": segment.speaker_name or segment.speaker_label,
            "speaker_name": segment.speaker_name,
            "text": segment.text,
        }
        for segment in db.scalars(
            select(TranscriptSegment)
            .where(TranscriptSegment.meeting_id == run.meeting_id)
            .order_by(TranscriptSegment.ordinal)
        )
    ]

    ai = QwenClient(db, meeting_id=run.meeting_id)
    if not ai.comparison_model_name():
        raise HTTPException(
            status_code=409,
            detail="尚未配置对照模型，请在系统设置中配置 minutes_review_compare 后再对照",
        )
    compared = ai.revise_minutes_for_comparison(
        json_loads(source.content_json, {}),
        json_loads(run.issues_json, []),
        transcript_rows,
    )
    if not isinstance(compared, dict):
        raise HTTPException(
            status_code=502,
            detail=ai.last_call_error or "对照模型未返回可用结果",
        )

    # The compared reading must not be able to introduce a conclusion that
    # the deterministic rules would reject.  Its evidence is filtered
    # against the real transcript before it is shown, so a hallucinated
    # segment id shows up as "no evidence" instead of a plausible link.
    valid_ids = {int(row["id"]) for row in transcript_rows}
    for field in ("topics", "decisions", "action_items", "open_questions", "risks"):
        for item in compared.get(field) or []:
            if not isinstance(item, dict):
                continue
            item["evidence_segment_ids"] = [
                value for value in item.get("evidence_segment_ids") or [] if value in valid_ids
            ]

    diff = compare_minutes(original, compared)
    return {
        "run_id": run.id,
        "original_model": ai.review_model_name(),
        "compared_model": ai.comparison_model_name(),
        "provider_status": ai.last_call_status,
        "compared": compared,
        "diff": diff,
    }


@router.post("/review-runs/{run_id}/events-ticket")
def create_review_events_ticket(run_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    authorize_run(db, run_id, user)
    expires = int(time.time()) + 60
    ticket_id = secrets.token_urlsafe(18)
    ticket = jwt.encode(
        {"typ": "review_stream", "sub": str(user.id), "run_id": run_id, "jti": ticket_id, "exp": expires},
        settings.jwt_secret,
        algorithm="HS256",
    )
    return {"ticket": ticket, "expires_in": 60}


@router.get("/review-runs/{run_id}/events")
def review_events(
    request: Request,
    run_id: int,
    ticket: str = Query(default=""),
    last_event_id: int | None = Header(default=None, alias="Last-Event-ID"),
) -> StreamingResponse:
    try:
        claims = jwt.decode(ticket, settings.jwt_secret, algorithms=["HS256"])
        if claims.get("typ") != "review_stream" or int(claims.get("run_id")) != run_id:
            raise ValueError("审校流 ticket 无效")
        user_id = int(claims["sub"])
        ticket_id = str(claims["jti"])
    except jwt.PyJWTError as exc:
        raise HTTPException(status_code=401, detail="登录已失效") from exc
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=401, detail="登录已失效") from exc

    if ticket_id in _used_review_tickets:
        raise HTTPException(status_code=401, detail="审校流 ticket 已使用")
    if len(_used_review_tickets) > 10000:
        # shortcut: this single-process service keeps a bounded replay cache; move it to Redis for multi-worker scale.
        _used_review_tickets.clear()
    _used_review_tickets.add(ticket_id)

    with SessionLocal() as db:
        user = db.get(User, user_id)
        if not user or not user.enabled:
            raise HTTPException(status_code=401, detail="账号不可用")
        authorize_run(db, run_id, user)

    async def stream():
        last_signature = ""
        deadline = time.time() + 300
        while time.time() < deadline:
            if await request.is_disconnected():
                break
            with SessionLocal() as db:
                run = db.get(AgentRun, run_id)
                if not run:
                    yield "event: error\ndata: {\"detail\":\"审校运行不存在\"}\n\n"
                    break
                data = run_dict(db, run)
                signature = f"{run.updated_at}:{len(data['steps'])}:{run.status}"
                if signature != last_signature:
                    yield f"id: {len(data['steps'])}\nevent: run\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"
                    last_signature = signature
                if run.status in {"waiting_human", "approved", "rejected", "cancelled", "failed"}:
                    break
            yield ": keep-alive\n\n"
            await asyncio.sleep(1)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/review-runs/{run_id}/{action}")
def decide_review(run_id: int, action: str, payload: RunDecision, db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    run = authorize_run(db, run_id, user)
    if action == "cancel":
        if run.status not in {"queued", "running"}:
            raise HTTPException(status_code=409, detail="当前状态不能取消")
        next_status = "cancelled" if run.status == "queued" else "running"
        claimed = db.execute(
            update(AgentRun)
            .where(AgentRun.id == run_id, AgentRun.status.in_(["queued", "running"]), AgentRun.version == run.version)
            .values(status=next_status, cancel_requested=True, decision_reason=payload.reason, version=run.version + 1)
        )
        if claimed.rowcount != 1:
            raise HTTPException(status_code=409, detail="审校状态已被其他操作更新")
        if next_status == "cancelled":
            db.execute(update(Job).where(Job.run_id == run_id, Job.status == "queued").values(
                status="cancelled", lease_owner="", lease_expires_at=None))
        db.refresh(run)
    elif action == "resume":
        if run.status not in {"cancelled", "failed"}:
            raise HTTPException(status_code=409, detail="当前状态不能恢复")
        if run.current_round >= run.max_rounds:
            raise HTTPException(status_code=409, detail="审校轮次已用完，请重新发起审校")
        claimed = db.execute(
            update(AgentRun)
            .where(AgentRun.id == run_id, AgentRun.status.in_(["cancelled", "failed"]), AgentRun.version == run.version)
            .values(status="queued", cancel_requested=False, decision_reason=payload.reason, version=run.version + 1)
        )
        if claimed.rowcount != 1:
            raise HTTPException(status_code=409, detail="审校状态已被其他操作更新")
        db.refresh(run)
        create_job(db, "agent_review", run.meeting_id, f"review:resume:{run.id}:{run.version}", run_id=run.id)
    elif action == "reject":
        if run.status != "waiting_human":
            raise HTTPException(status_code=409, detail="审校尚未进入人工确认")
        claimed = db.execute(
            update(AgentRun)
            .where(AgentRun.id == run_id, AgentRun.status == "waiting_human", AgentRun.version == run.version)
            .values(status="rejected", decision_reason=payload.reason, version=run.version + 1)
        )
        if claimed.rowcount != 1:
            raise HTTPException(status_code=409, detail="审校状态已被其他操作更新")
        db.refresh(run)
    elif action == "approve":
        latest_id = db.scalar(select(MinutesVersion.id).where(MinutesVersion.meeting_id == run.meeting_id).order_by(MinutesVersion.version.desc()).limit(1))
        source0 = db.get(MinutesVersion, run.minutes_version_id)
        if latest_id != run.minutes_version_id or (source0 and source0.status == "approved"):
            raise HTTPException(status_code=409, detail="审校基于陈旧版本，已有更新纪要，请重新发起审校")
        if run.status != "waiting_human":
            raise HTTPException(status_code=409, detail="审校尚未进入人工确认")
        claimed = db.execute(
            update(AgentRun)
            .where(AgentRun.id == run_id, AgentRun.status == "waiting_human", AgentRun.version == run.version)
            .values(status="approved", decision_reason=payload.reason, version=run.version + 1)
        )
        if claimed.rowcount != 1:
            raise HTTPException(status_code=409, detail="审校状态已被其他操作更新")
        db.refresh(run)
        source = db.get(MinutesVersion, run.minutes_version_id)
        content = json_loads(run.revised_json, {}) or json_loads(source.content_json, {})
        # Approval is the last trust boundary.  Re-check candidate evidence at
        # commit time instead of relying on the earlier Agent graph snapshot.
        # All transcript versions are retained, so evidence cited from an
        # older version still resolves; foreign-meeting IDs never do.
        try:
            MinutesContent.model_validate(
                {key: value for key, value in content.items() if not key.startswith("_")}
            )
        except ValidationError:
            raise HTTPException(status_code=409, detail="候选修订不符合纪要 Schema，请先修订并重新确认")
        all_segments = list(db.scalars(
            select(TranscriptSegment).where(TranscriptSegment.meeting_id == run.meeting_id)
        ))
        segment_ids = {segment.id for segment in all_segments}
        transcript_rows = [
            {"id": segment.id, "speaker": segment.speaker_name or segment.speaker_label,
             "speaker_name": segment.speaker_name, "text": segment.text}
            for segment in all_segments
        ]
        blocking_issues = [
            issue for issue in rule_issues(content, segment_ids, transcript_rows)
            if issue.get("severity") == "high"
        ]
        stored_high = [i for i in json_loads(run.issues_json, []) if isinstance(i, dict) and i.get("severity") == "high" and i.get("field") != "_model_review"]
        if blocking_issues or stored_high:
            raise HTTPException(status_code=409, detail="候选修订仍含高风险问题，请先修订并重新确认")
        # Serialize version allocation per meeting on databases that support row
        # locks.  Without this, two independent review runs can both choose the
        # same next version under concurrent approval.
        db.execute(select(Meeting.id).where(Meeting.id == run.meeting_id).with_for_update()).scalar_one()
        next_version = (db.scalar(select(func.max(MinutesVersion.version)).where(MinutesVersion.meeting_id == run.meeting_id)) or 0) + 1
        # The deadline and the owner are derived once, here, so that the
        # action-item table can answer "逾期" / "我负责的" in SQL.
        meeting = db.get(Meeting, run.meeting_id)
        workspace_id = int(meeting.workspace_id or 1) if meeting is not None else 1
        approved = MinutesVersion(
            workspace_id=workspace_id,
            meeting_id=run.meeting_id,
            version=next_version,
            status="approved",
            source_digest=source.source_digest,
            content_json=json_dumps(content),
            created_by=user.id,
        )
        db.add(approved)
        db.flush()
        anchor = meeting.starts_at.date() if meeting is not None else date.today()
        owner_map = owner_user_map(db)
        for item in content.get("action_items") or []:
            owner = str(item.get("owner") or "").strip()[:80]
            due = str(item.get("due") or "").strip()[:80]
            if owner == PENDING_LABEL:
                owner = ""
            if due == PENDING_LABEL:
                due = ""
            db.add(ActionItem(
                workspace_id=workspace_id,
                meeting_id=run.meeting_id,
                minutes_version_id=approved.id,
                title=str(item.get("text") or "未命名行动项")[:240],
                owner_name=owner,
                owner_id=resolve_owner_id(owner, owner_map),
                due_text=due,
                due_date=resolve_due_date(due, anchor),
                needs_confirmation=bool(item.get("needs_confirmation")) or not owner or not due,
                evidence_json=json_dumps(item.get("evidence_segment_ids") or []),
            ))
        # The approval is the moment a claim becomes citable, so it is
        # the moment the audit trail has to have an entry: who approved
        # which version of which meeting.
        record_event(
            db,
            "minutes.approved",
            aggregate_type="meeting",
            aggregate_id=run.meeting_id,
            actor=user,
            workspace_id=workspace_id,
            payload={
                "minutes_version_id": approved.id,
                "version": next_version,
                "run_id": run.id,
                "action_items": len(content.get("action_items") or []),
            },
        )
        record_audit(
            db,
            "minutes.approve",
            target_type="minutes_version",
            target_id=approved.id,
            actor=user,
            workspace_id=workspace_id,
            detail={"meeting_id": run.meeting_id, "version": next_version},
        )
    else:
        raise HTTPException(status_code=404, detail="未知操作")
    db.commit()
    if action == "approve":
        # Approval is what makes a claim citable, so the searchable
        # corpus of this meeting is rebuilt right away: the new minutes
        # must be retrievable by cross-meeting questions immediately,
        # not on the next lazy backfill.
        rebuild_meeting_corpus(db, run.meeting_id, trigger="approve")
    return run_dict(db, run)
