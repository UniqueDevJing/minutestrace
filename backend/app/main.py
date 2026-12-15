from __future__ import annotations

import csv
import hashlib
import io
import json
import mimetypes
import secrets
import threading
import time
from collections import deque
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from docx import Document
from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, Request, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas
import jwt
from pydantic import ValidationError
from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from .config import get_settings
from .ai import QwenClient
from .agent_graph import rule_issues
from .evidence import PENDING, evidence_metrics
from .knowledge import ask_approved, format_timestamp, search_approved
from .database import SessionLocal, get_db, init_db
from .models import (
    ActionItem,
    AgentRun,
    AgentStep,
    AiCallLog,
    AiModelConfig,
    Department,
    EmployeeProfile,
    Job,
    Meeting,
    MeetingAsset,
    MinutesVersion,
    PromptTemplate,
    TranscriptSegment,
    User,
    WorkerHeartbeat,
)
from .schemas import (
    ActionItemUpdate,
    AiModelConfigUpdate,
    DepartmentCreate,
    EmployeeCreate,
    EmployeeUpdate,
    KnowledgeAsk,
    LoginRequest,
    MeetingCreate,
    MinutesContent,
    MeetingUpdate,
    PromptTemplateCreate,
    RunDecision,
    SegmentUpdate,
    SpeakerMerge,
    SpeakerRenameBatch,
)
from .security import authorize_meeting, authorize_run, current_user, hash_password, issue_token, require_admin, verify_password
from .seed import seed
from .utils import iso, json_dumps, json_loads
from .url_policy import validate_provider_url
from .worker import create_job, create_transcript_version, current_segments, sign_asset


settings = get_settings()
_used_review_tickets: set[str] = set()
_DUMMY_HASH = hash_password("dummy-password-for-timing")

# --- Rate limiting / quotas (stage 0) -------------------------------------
# In-process sliding windows. The deployment runs a single API worker
# (deploy/minutestrace-api.service --workers 1 behind nginx), so this is
# effective there; multi-worker deployments must move this to shared storage
# (tracked for a later stage) and nginx limit_req remains a second layer.
_rate_lock = threading.Lock()
_rate_buckets: dict[str, deque[float]] = {}


def _prune_bucket(key: str, window_seconds: float, now: float) -> deque[float]:
    bucket = _rate_buckets.setdefault(key, deque())
    while bucket and bucket[0] <= now - window_seconds:
        bucket.popleft()
    return bucket


def _rate_limit(key: str, limit: int, window_seconds: float = 60.0) -> None:
    """Consume one slot or raise 429. ``limit <= 0`` disables the check."""
    if limit <= 0:
        return
    now = time.monotonic()
    with _rate_lock:
        bucket = _prune_bucket(key, window_seconds, now)
        if len(bucket) >= limit:
            retry_after = max(1, int(window_seconds - (now - bucket[0])) + 1)
            raise HTTPException(
                status_code=429,
                detail="请求过于频繁，请稍后再试",
                headers={"Retry-After": str(retry_after)},
            )
        bucket.append(now)


def _login_failure_key(request: Request, username: str) -> str:
    client = request.client.host if request.client else "unknown"
    return f"login:{client}:{username.lower()}"


def _login_keys(request, username):
    client = request.client.host if request.client else "unknown"
    return [_login_failure_key(request, username), f"login-ip:{client}"]


def _check_login_not_locked(request: Request, username: str) -> None:
    limit = settings.login_failure_limit_per_minute
    if limit <= 0:
        return
    now = time.monotonic()
    with _rate_lock:
        # Global per-IP bucket: rotating usernames/XFF cannot reset the limit.
        bucket = max((_prune_bucket(k, 60.0, now) for k in _login_keys(request, username)), key=len)
        if len(bucket) >= limit:
            retry_after = max(1, int(60.0 - (now - bucket[0])) + 1)
            raise HTTPException(
                status_code=429,
                detail="登录失败次数过多，请稍后再试",
                headers={"Retry-After": str(retry_after)},
            )


def _record_login_failure(request: Request, username: str) -> None:
    now = time.monotonic()
    with _rate_lock:
        for key in _login_keys(request, username):
            _prune_bucket(key, 60.0, now).append(now)
        for key in [k for k, v in _rate_buckets.items() if not v]:
            _rate_buckets.pop(key, None)


def _clear_login_failures(request: Request, username: str) -> None:
    with _rate_lock:
        _rate_buckets.pop(_login_failure_key(request, username), None)


def _enforce_job_quota(db: Session, meeting: Meeting) -> None:
    """Bound billable work per meeting owner (active + daily jobs)."""
    owner_jobs = select(func.count(Job.id)).join(Meeting, Meeting.id == Job.meeting_id).where(
        Meeting.owner_id == meeting.owner_id
    )
    if settings.max_active_jobs_per_owner > 0:
        active = db.scalar(owner_jobs.where(Job.status.in_(["queued", "running"]))) or 0
        if active >= settings.max_active_jobs_per_owner:
            raise HTTPException(status_code=429, detail="进行中的任务已达配额上限，请等待完成后再提交")
    if settings.max_jobs_per_day_per_owner > 0:
        day_start = datetime.now(timezone.utc).replace(tzinfo=None, hour=0, minute=0, second=0, microsecond=0)
        today = db.scalar(owner_jobs.where(Job.created_at >= day_start)) or 0
        if today >= settings.max_jobs_per_day_per_owner:
            raise HTTPException(status_code=429, detail="今日任务配额已用完，请明日再试")


def _existing_job(db: Session, idempotency_key: str) -> Job | None:
    job = db.scalar(select(Job).where(Job.idempotency_key == idempotency_key))
    return job if job and job.status not in {"failed", "cancelled"} else None

# extension -> (canonical media type, accepted declared types)
_ALLOWED_UPLOAD_TYPES: dict[str, tuple[str, set[str]]] = {
    ".txt": ("text/plain", {"text/plain"}),
    ".md": ("text/markdown", {"text/markdown", "text/plain"}),
    ".srt": ("application/x-subrip", {"application/x-subrip", "text/plain", "application/octet-stream"}),
    ".vtt": ("text/vtt", {"text/vtt", "text/plain", "application/octet-stream"}),
    ".pdf": ("application/pdf", {"application/pdf"}),
    ".docx": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        {"application/vnd.openxmlformats-officedocument.wordprocessingml.document"},
    ),
    ".mp3": ("audio/mpeg", {"audio/mpeg", "audio/mp3"}),
    ".wav": ("audio/wav", {"audio/wav", "audio/x-wav"}),
    ".m4a": ("audio/mp4", {"audio/mp4", "audio/x-m4a"}),
    ".mp4": ("video/mp4", {"video/mp4"}),
}


def _upload_magic_ok(extension: str, prefix: bytes) -> bool:
    """Reject files whose bytes do not match the claimed extension."""
    if extension in {".txt", ".md", ".srt", ".vtt"}:
        if b"\x00" in prefix:
            return False
        try:
            prefix.decode("utf-8")
        except UnicodeDecodeError:
            # A multi-byte character may be split at the prefix boundary.
            try:
                prefix[:-3].decode("utf-8")
            except UnicodeDecodeError:
                return False
        return True
    if extension == ".pdf":
        return prefix.startswith(b"%PDF-")
    if extension == ".docx":
        return prefix.startswith(b"PK\x03\x04")
    if extension == ".wav":
        return prefix[:4] == b"RIFF" and prefix[8:12] == b"WAVE"
    if extension in {".mp4", ".m4a"}:
        return prefix[4:8] == b"ftyp"
    if extension == ".mp3":
        return prefix.startswith(b"ID3") or (len(prefix) > 1 and prefix[0] == 0xFF and prefix[1] & 0xE0 == 0xE0)
    return False


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    with SessionLocal() as db:
        seed(db)
    yield


app = FastAPI(
    title="MinutesTrace API",
    version="1.0.0",
    description="Evidence-linked meeting intelligence with human-controlled Agent review.",
    lifespan=lifespan,
    # Interactive API discovery is useful locally but must not be public in production.
    docs_url=None if settings.environment.lower() in {"production", "prod"} else "/docs",
    redoc_url=None if settings.environment.lower() in {"production", "prod"} else "/redoc",
    openapi_url=None if settings.environment.lower() in {"production", "prod"} else "/openapi.json",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def meeting_dict(db: Session, meeting: Meeting, *, detailed: bool = False) -> dict[str, Any]:
    segment_count = db.scalar(select(func.count(TranscriptSegment.id)).where(
        TranscriptSegment.meeting_id == meeting.id, TranscriptSegment.is_current.is_(True))) or 0
    transcript_version = db.scalar(select(func.max(TranscriptSegment.version)).where(
        TranscriptSegment.meeting_id == meeting.id, TranscriptSegment.is_current.is_(True)))
    version = db.scalar(
        select(MinutesVersion)
        .where(MinutesVersion.meeting_id == meeting.id)
        .order_by(MinutesVersion.version.desc())
        .limit(1)
    )
    running_job = db.scalar(
        select(Job)
        .where(Job.meeting_id == meeting.id, Job.status.in_(["queued", "running"]))
        .order_by(Job.created_at.desc())
        .limit(1)
    )
    result = {
        "id": meeting.id,
        "title": meeting.title,
        "status": meeting.status,
        "starts_at": iso(meeting.starts_at),
        "ended_at": iso(meeting.ended_at),
        "participants": json_loads(meeting.participants_json, []),
        "agenda": meeting.agenda,
        "segment_count": segment_count,
        "transcript_version": transcript_version,
        "minutes_version": version.version if version else None,
        "minutes_status": version.status if version else None,
        "active_job": job_dict(running_job) if running_job else None,
        "updated_at": iso(meeting.updated_at),
    }
    if detailed:
        result["assets"] = [asset_dict(item) for item in db.scalars(select(MeetingAsset).where(MeetingAsset.meeting_id == meeting.id).order_by(MeetingAsset.created_at.desc()))]
        result["recent_jobs"] = [job_dict(item) for item in db.scalars(select(Job).where(Job.meeting_id == meeting.id).order_by(Job.created_at.desc()).limit(8))]
    return result


def visible_meetings(statement, user: User):
    """Apply the same owner/admin boundary to collection endpoints."""
    return statement if user.role == "admin" else statement.where(Meeting.owner_id == user.id)


def asset_dict(asset: MeetingAsset) -> dict[str, Any]:
    return {
        "id": asset.id,
        "file_name": asset.file_name,
        "media_type": asset.media_type,
        "size_bytes": asset.size_bytes,
        "kind": asset.kind,
        "created_at": iso(asset.created_at),
    }


def job_dict(job: Job) -> dict[str, Any]:
    return {
        "id": job.id,
        "kind": job.kind,
        "status": job.status,
        "progress": job.progress,
        "attempt": job.attempt,
        "max_attempts": settings.job_max_attempts,
        "error": job.error,
        "result": json_loads(job.result_json, {}),
        "updated_at": iso(job.updated_at),
    }


def segment_dict(segment: TranscriptSegment) -> dict[str, Any]:
    return {
        "id": segment.id,
        "ordinal": segment.ordinal,
        "start_ms": segment.start_ms,
        "end_ms": segment.end_ms,
        "speaker_label": segment.speaker_label,
        "speaker_name": segment.speaker_name,
        "text": segment.text,
        "evidence_hash": segment.evidence_hash,
        "words": json_loads(segment.words_json, []),
        "confidence": segment.confidence,
        "version": segment.version,
        "is_current": segment.is_current,
        "source_asset_id": segment.source_asset_id,
    }


def version_dict(db: Session, version: MinutesVersion) -> dict[str, Any]:
    content = json_loads(version.content_json, {})
    evidence_ids: set[int] = set()
    for field in ("topics", "decisions", "action_items", "open_questions", "risks"):
        for item in content.get(field) or []:
            for value in item.get("evidence_segment_ids", []) or []:
                try:
                    evidence_ids.add(int(value))
                except (TypeError, ValueError):
                    continue
    evidence_segments = []
    if evidence_ids:
        evidence_segments = [
            segment_dict(item)
            for item in db.scalars(
                select(TranscriptSegment)
                .where(TranscriptSegment.meeting_id == version.meeting_id, TranscriptSegment.id.in_(evidence_ids))
                .order_by(TranscriptSegment.ordinal)
            )
        ]
    return {
        "id": version.id,
        "version": version.version,
        "status": version.status,
        "source_digest": version.source_digest,
        "content": content,
        # The reader can render evidence immediately without a second request;
        # authorization is inherited from the already-authorized meeting.
        "evidence": evidence_segments,
        "action_items": [
            {
                "id": item.id,
                "title": item.title,
                "owner": item.owner_name,
                "due": item.due_text,
                "status": item.status,
                "evidence_segment_ids": json_loads(item.evidence_json, []),
            }
            for item in db.scalars(select(ActionItem).where(ActionItem.minutes_version_id == version.id).order_by(ActionItem.id))
        ],
        "created_at": iso(version.created_at),
    }


def _content_item_text(field: str, item: dict[str, Any]) -> str:
    if field == "topics":
        return f"{item.get('title') or ''}：{item.get('summary') or ''}".strip("：")
    return str(item.get("text") or "")


def _minutes_diff(source: dict[str, Any], revised: dict[str, Any]) -> dict[str, Any]:
    """Item-level added/removed diff so approvers see what actually changed."""
    diff: dict[str, Any] = {"summary_changed": (source.get("summary") or "") != (revised.get("summary") or "")}
    for field in ("topics", "decisions", "action_items", "open_questions", "risks"):
        before = [_content_item_text(field, item) for item in source.get(field) or []]
        after = [_content_item_text(field, item) for item in revised.get(field) or []]
        diff[field] = {
            "added": [text for text in after if text not in before],
            "removed": [text for text in before if text not in after],
        }
    return diff


def run_dict(db: Session, run: AgentRun) -> dict[str, Any]:
    revised = json_loads(run.revised_json, {})
    source_version = db.get(MinutesVersion, run.minutes_version_id)
    source = json_loads(source_version.content_json, {}) if source_version else {}
    candidate = revised or source
    evidence_ids: set[int] = set()
    for field in ("topics", "decisions", "action_items", "open_questions", "risks"):
        for item in candidate.get(field) or []:
            for value in item.get("evidence_segment_ids", []) or []:
                try:
                    evidence_ids.add(int(value))
                except (TypeError, ValueError):
                    continue
    # Evidence resolves across transcript versions: cited segments are never
    # deleted, so the approval page shows the exact original wording.
    evidence = []
    if evidence_ids:
        evidence = [
            segment_dict(item)
            for item in db.scalars(
                select(TranscriptSegment)
                .where(TranscriptSegment.meeting_id == run.meeting_id, TranscriptSegment.id.in_(evidence_ids))
                .order_by(TranscriptSegment.ordinal)
            )
        ]
    return {
        "id": run.id,
        "meeting_id": run.meeting_id,
        "minutes_version_id": run.minutes_version_id,
        "status": run.status,
        "current_round": run.current_round,
        "max_rounds": run.max_rounds,
        "score": run.score,
        "issues": json_loads(run.issues_json, []),
        "revised": revised,
        "source": source,
        "diff": _minutes_diff(source, candidate),
        "evidence": evidence,
        "decision_reason": run.decision_reason,
        "steps": [
            {
                "id": step.id,
                "sequence": step.sequence,
                "node": step.node,
                "status": step.status,
                "summary": step.summary,
                "detail": json_loads(step.detail_json, {}),
                "duration_ms": step.duration_ms,
                "created_at": iso(step.created_at),
            }
            for step in db.scalars(select(AgentStep).where(AgentStep.run_id == run.id).order_by(AgentStep.sequence))
        ],
        "updated_at": iso(run.updated_at),
    }


def health_payload(db: Session) -> dict[str, Any]:
    """Real dependency checks: DB round-trip + freshest worker heartbeat.

    ``database``: ok | error. ``worker``: ok | stale | unknown (no worker
    has ever heartbeated, e.g. API-only local dev). The payload never leaks
    connection strings or exception details to unauthenticated callers.
    """
    database = "ok"
    worker = "unknown"
    worker_age: float | None = None
    try:
        db.execute(text("SELECT 1"))
        latest = db.scalar(
            select(WorkerHeartbeat).order_by(WorkerHeartbeat.last_seen_at.desc()).limit(1)
        )
        if latest is not None:
            worker_age = max(
                0.0,
                (datetime.now(timezone.utc).replace(tzinfo=None) - latest.last_seen_at).total_seconds(),
            )
            worker = "ok" if worker_age <= settings.worker_health_stale_seconds else "stale"
    except Exception:
        db.rollback()
        database = "error"
        worker = "unknown"
    ready = database == "ok" and worker == "ok"
    return {
        # Liveness status tracks the database; readiness (DB + worker) is
        # the separate "ready" flag gated by /health/ready.
        "status": "ok" if database == "ok" else "error",
        "service": settings.app_name,
        "environment": settings.environment,
        "database": database,
        "worker": worker,
        "worker_last_seen_age_seconds": round(worker_age, 1) if worker_age is not None else None,
        "ready": ready,
    }


@app.get("/health")
def health(db: Session = Depends(get_db)) -> JSONResponse:
    """Liveness + database: 503 only when the DB is unreachable.

    Worker state is reported in the body but does not fail liveness, so
    API-only local development and browser E2E (no worker process) keep
    working; production deploys gate on /health/ready instead.
    """
    payload = health_payload(db)
    return JSONResponse(payload, status_code=200 if payload["database"] == "ok" else 503)


@app.get("/health/ready")
def health_ready(db: Session = Depends(get_db)) -> JSONResponse:
    """Readiness: DB reachable AND a worker heartbeat within the stale window."""
    payload = health_payload(db)
    return JSONResponse(payload, status_code=200 if payload["ready"] else 503)


@app.post("/auth/login")
def login(payload: LoginRequest, request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    _check_login_not_locked(request, payload.username)
    user = db.scalar(select(User).where(User.username == payload.username))
    # Dummy hash keeps timing uniform for unknown/disabled users (no enumeration).
    password_ok = verify_password(payload.password, user.password_hash if user else _DUMMY_HASH)
    if not user or not user.enabled or not password_ok:
        _record_login_failure(request, payload.username)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="账号或密码错误")
    _clear_login_failures(request, payload.username)
    return {"token": issue_token(user), "user": {"id": user.id, "username": user.username, "display_name": user.display_name, "role": user.role}}


@app.get("/auth/me")
def me(user: User = Depends(current_user)) -> dict[str, Any]:
    return {"id": user.id, "username": user.username, "display_name": user.display_name, "role": user.role}


@app.get("/dashboard")
def dashboard(db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    all_meetings = list(db.scalars(visible_meetings(select(Meeting).order_by(Meeting.starts_at.desc()), user)))
    meetings = all_meetings[:6]
    action_query = select(ActionItem).join(Meeting, Meeting.id == ActionItem.meeting_id).where(ActionItem.status == "open").order_by(ActionItem.created_at.desc())
    scoped_action_items = list(db.scalars(action_query if user.role == "admin" else action_query.where(Meeting.owner_id == user.id)))
    action_items = scoped_action_items[:8]
    minutes_query = select(MinutesVersion).join(Meeting, Meeting.id == MinutesVersion.meeting_id)
    all_minutes = list(db.scalars(minutes_query if user.role == "admin" else minutes_query.where(Meeting.owner_id == user.id)))
    calls_query = select(AiCallLog).join(Meeting, Meeting.id == AiCallLog.meeting_id, isouter=True)
    all_ai_calls = list(db.scalars(calls_query if user.role == "admin" else calls_query.where(Meeting.owner_id == user.id)))
    ai_calls = [item for item in all_ai_calls if item.meeting_id is not None]
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    trend = []
    for offset in range(6, -1, -1):
        day = (now - timedelta(days=offset)).date()
        trend.append({"label": day.strftime("%m/%d"), "value": sum(1 for item in all_meetings if item.starts_at and item.starts_at.date() == day)})
    meeting_status_labels = {"ended": "已完成", "draft": "草稿", "scheduled": "待开始", "live": "进行中", "archived": "已归档"}
    meeting_status = []
    for status_name, label in meeting_status_labels.items():
        count = sum(1 for item in all_meetings if item.status == status_name)
        if count:
            meeting_status.append({"label": label, "value": count})
    if not meeting_status:
        meeting_status = [{"label": "暂无数据", "value": 0}]
    review_status_labels = {"approved": "已批准", "draft": "待生成", "waiting_human": "待审核"}
    review_status = []
    for status_name, label in review_status_labels.items():
        count = sum(1 for item in all_minutes if item.status == status_name)
        if count:
            review_status.append({"label": label, "value": count})
    if not review_status:
        review_status = [{"label": "暂无数据", "value": 0}]
    successful_calls = sum(1 for item in ai_calls if item.success)
    token_total = sum((item.prompt_tokens or 0) + (item.completion_tokens or 0) for item in ai_calls)
    avg_latency = round(sum(item.duration_ms or 0 for item in ai_calls) / len(ai_calls)) if ai_calls else 0
    minutes_meeting_ids = {item.meeting_id for item in all_minutes}
    completion_rate = round(sum(1 for item in all_meetings if item.id in minutes_meeting_ids) / len(all_meetings) * 100) if all_meetings else 0
    recent_window = now - timedelta(days=7)
    previous_window = now - timedelta(days=14)
    recent_meetings = sum(1 for item in all_meetings if item.starts_at and item.starts_at >= recent_window)
    previous_meetings = sum(1 for item in all_meetings if item.starts_at and previous_window <= item.starts_at < recent_window)
    meeting_growth = round((recent_meetings - previous_meetings) / previous_meetings * 100) if previous_meetings else 0
    linked_actions = sum(1 for item in scoped_action_items if json_loads(item.evidence_json, []))
    missing_owner = sum(1 for item in scoped_action_items if not item.owner_name.strip() or item.owner_name.strip() in {"待确认", "未分配"})
    missing_due = sum(1 for item in scoped_action_items if not item.due_text.strip() or item.due_text.strip() in {"待确认", "未确认"})
    pending_review_count = sum(1 for item in all_minutes if item.status == "waiting_human")
    action_total = len(scoped_action_items)
    evidence_coverage = round(linked_actions / action_total * 100) if action_total else 100
    scoped_meeting_count = select(func.count(Meeting.id))
    scoped_open_actions = select(func.count(ActionItem.id)).where(ActionItem.status == "open")
    scoped_segments = select(func.count(TranscriptSegment.id)).where(TranscriptSegment.is_current.is_(True))
    if user.role != "admin":
        scoped_meeting_count = scoped_meeting_count.where(Meeting.owner_id == user.id)
        scoped_open_actions = scoped_open_actions.join(Meeting, Meeting.id == ActionItem.meeting_id).where(Meeting.owner_id == user.id)
        scoped_segments = scoped_segments.join(Meeting, Meeting.id == TranscriptSegment.meeting_id).where(Meeting.owner_id == user.id)
    pending_reviews = select(func.count(AgentRun.id)).where(AgentRun.status == "waiting_human")
    if user.role != "admin":
        pending_reviews = pending_reviews.join(Meeting, Meeting.id == AgentRun.meeting_id).where(Meeting.owner_id == user.id)
    return {
        "stats": {
            "meetings": db.scalar(scoped_meeting_count) or 0,
            "pending_reviews": db.scalar(pending_reviews) or 0,
            "open_actions": db.scalar(scoped_open_actions) or 0,
            "evidence_segments": db.scalar(scoped_segments) or 0,
        },
        "meetings": [meeting_dict(db, item) for item in meetings],
        "actions": [
            {"id": item.id, "meeting_id": item.meeting_id, "title": item.title, "owner": item.owner_name, "due": item.due_text, "status": item.status}
            for item in action_items
        ],
        "analytics": {
            "meeting_trend": trend,
            "meeting_status": meeting_status,
            "review_status": review_status,
            "review_total": len(all_minutes),
            "minutes_completion_rate": completion_rate,
            "meeting_growth": meeting_growth,
            "traceability": {
                "evidence_coverage": evidence_coverage,
                "action_items": action_total,
                "linked_actions": linked_actions,
                "missing_owner": missing_owner,
                "missing_due": missing_due,
                "pending_review": pending_review_count,
            },
            "ai": {
                "calls": len(ai_calls),
                "success_rate": round(successful_calls / len(ai_calls) * 100) if ai_calls else 100,
                "avg_latency_ms": avg_latency,
                "token_total": token_total,
            },
        },
    }


@app.get("/meetings")
def list_meetings(
    query: str = Query(default="", max_length=120),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> dict[str, Any]:
    statement = visible_meetings(select(Meeting).order_by(Meeting.starts_at.desc()), user)
    if query.strip():
        statement = statement.where(Meeting.title.like(f"%{query.strip()}%"))
    items = list(db.scalars(statement.limit(100)))
    return {"items": [meeting_dict(db, item) for item in items], "total": len(items)}


def meeting_center_rows(db: Session, meetings: list[Meeting]) -> list[dict[str, Any]]:
    """Batch-load related rows so the meeting-center table does not issue N+1 queries."""
    if not meetings:
        return []
    meeting_ids = [meeting.id for meeting in meetings]
    assets_by: dict[int, list[MeetingAsset]] = {}
    for asset in db.scalars(select(MeetingAsset).where(MeetingAsset.meeting_id.in_(meeting_ids)).order_by(MeetingAsset.created_at.desc())):
        assets_by.setdefault(asset.meeting_id, []).append(asset)
    jobs_by: dict[int, list[Job]] = {}
    for job in db.scalars(select(Job).where(Job.meeting_id.in_(meeting_ids)).order_by(Job.created_at.desc())):
        bucket = jobs_by.setdefault(job.meeting_id, [])
        if len(bucket) < 8:
            bucket.append(job)
    latest_minutes_by: dict[int, MinutesVersion] = {}
    for item in db.scalars(select(MinutesVersion).where(MinutesVersion.meeting_id.in_(meeting_ids)).order_by(MinutesVersion.version.desc())):
        latest_minutes_by.setdefault(item.meeting_id, item)
    latest_review_by: dict[int, AgentRun] = {}
    for item in db.scalars(select(AgentRun).where(AgentRun.meeting_id.in_(meeting_ids)).order_by(AgentRun.created_at.desc())):
        latest_review_by.setdefault(item.meeting_id, item)
    owners = {user.id: user.display_name for user in db.scalars(select(User).where(User.id.in_({meeting.owner_id for meeting in meetings})))}
    model = db.scalar(select(AiModelConfig).where(AiModelConfig.purpose == "minutes_generation"))
    rows = []
    for meeting in meetings:
        assets = assets_by.get(meeting.id, [])
        jobs = jobs_by.get(meeting.id, [])
        latest_minutes = latest_minutes_by.get(meeting.id)
        latest_review = latest_review_by.get(meeting.id)
        minutes_job = next((job for job in jobs if job.kind == "minutes_generation"), None)
        transcription_job = next((job for job in jobs if job.kind == "transcription"), None)
        media = next((asset for asset in assets if asset.kind == "audio"), assets[0] if assets else None)
        progress = latest_minutes and 100 or (minutes_job.progress if minutes_job else (transcription_job.progress if transcription_job else 0))
        rows.append({
            "meeting_id": meeting.id,
            "title": meeting.title,
            "audio_file": media.file_name if media else "—",
            "asset_count": len(assets),
            "status": latest_minutes.status if latest_minutes else (minutes_job.status if minutes_job else meeting.status),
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


@app.get("/meeting-center/minutes")
def meeting_center_minutes(
    query: str = Query(default="", max_length=120),
    status_filter: str = Query(default="", alias="status"),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> dict[str, Any]:
    meetings = list(db.scalars(visible_meetings(select(Meeting).order_by(Meeting.created_at.desc()).limit(200), user)))
    rows = meeting_center_rows(db, meetings)
    if query.strip():
        rows = [row for row in rows if query.strip().lower() in row["title"].lower()]
    if status_filter.strip():
        rows = [row for row in rows if row["status"] == status_filter.strip()]
    return {"items": rows, "total": len(rows)}


@app.get("/meeting-center/materials")
def meeting_center_materials(db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    meetings = {meeting.id: meeting for meeting in db.scalars(visible_meetings(select(Meeting), user))}
    owners = {user.id: user.display_name for user in db.scalars(select(User))}
    items = []
    asset_query = select(MeetingAsset).join(Meeting, Meeting.id == MeetingAsset.meeting_id).order_by(MeetingAsset.created_at.desc()).limit(200)
    if user.role != "admin":
        asset_query = asset_query.where(Meeting.owner_id == user.id)
    for asset in db.scalars(asset_query):
        meeting = meetings.get(asset.meeting_id)
        items.append(asset_dict(asset) | {"meeting_title": meeting.title if meeting else "—", "creator": owners.get(meeting.owner_id, "未知") if meeting else "未知"})
    return {"items": items, "total": len(items)}


@app.get("/meeting-center/transcription")
def meeting_center_transcription(db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    meetings = {meeting.id: meeting for meeting in db.scalars(visible_meetings(select(Meeting), user))}
    items = []
    job_query = select(Job).join(Meeting, Meeting.id == Job.meeting_id).where(Job.kind == "transcription").order_by(Job.created_at.desc()).limit(200)
    if user.role != "admin":
        job_query = job_query.where(Meeting.owner_id == user.id)
    for job in db.scalars(job_query):
        meeting = meetings.get(job.meeting_id)
        items.append(job_dict(job) | {"meeting_id": job.meeting_id, "meeting_title": meeting.title if meeting else "—"})
    return {"items": items, "total": len(items)}


@app.get("/assistant/runs")
def assistant_runs(db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    meetings = {meeting.id: meeting for meeting in db.scalars(visible_meetings(select(Meeting), user))}
    items = []
    run_query = select(AgentRun).join(Meeting, Meeting.id == AgentRun.meeting_id).order_by(AgentRun.created_at.desc()).limit(200)
    if user.role != "admin":
        run_query = run_query.where(Meeting.owner_id == user.id)
    for run in db.scalars(run_query):
        meeting = meetings.get(run.meeting_id)
        items.append(run_dict(db, run) | {"meeting_title": meeting.title if meeting else "—"})
    return {"items": items, "total": len(items)}


@app.post("/meetings", status_code=201)
def create_meeting(payload: MeetingCreate, db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    meeting = Meeting(
        title=payload.title,
        starts_at=payload.starts_at.replace(tzinfo=None),
        owner_id=user.id,
        agenda=payload.agenda,
        participants_json=json_dumps(payload.participants),
    )
    db.add(meeting)
    db.commit()
    db.refresh(meeting)
    return meeting_dict(db, meeting, detailed=True)


@app.get("/meetings/{meeting_id}")
def get_meeting(meeting_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    return meeting_dict(db, authorize_meeting(db, meeting_id, user), detailed=True)


@app.patch("/meetings/{meeting_id}")
def update_meeting(meeting_id: int, payload: MeetingUpdate, db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    meeting = authorize_meeting(db, meeting_id, user)
    values = payload.model_dump(exclude_unset=True)
    if "participants" in values:
        meeting.participants_json = json_dumps(values.pop("participants"))
    if "status" in values and values["status"] not in {"draft", "scheduled", "live", "ended", "archived"}:
        raise HTTPException(status_code=422, detail="无效会议状态")
    for field, value in values.items():
        setattr(meeting, field, value)
    db.commit()
    return meeting_dict(db, meeting, detailed=True)


@app.post("/meetings/{meeting_id}/assets", status_code=201)
async def upload_asset(
    request: Request,
    meeting_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> dict[str, Any]:
    meeting = authorize_meeting(db, meeting_id, user)
    _rate_limit(f"upload:{user.id}", settings.upload_rate_limit_per_minute)
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > settings.max_upload_bytes + 1024 * 1024:
        raise HTTPException(status_code=413, detail=f"文件不能超过 {settings.upload_limit_mb} MB")
    if settings.max_total_upload_mb_per_owner > 0:
        used = db.scalar(select(func.coalesce(func.sum(MeetingAsset.size_bytes), 0)).join(Meeting, Meeting.id == MeetingAsset.meeting_id).where(Meeting.owner_id == meeting.owner_id)) or 0
        if used >= settings.max_total_upload_mb_per_owner * 1024 * 1024:
            raise HTTPException(status_code=413, detail="上传总配额已用完")
    safe_name = Path(file.filename or "upload.bin").name
    extension = Path(safe_name).suffix.lower()
    allowed = _ALLOWED_UPLOAD_TYPES.get(extension)
    if not allowed:
        raise HTTPException(status_code=415, detail="仅支持 TXT、Markdown、SRT、VTT、PDF、DOCX、MP3、WAV、M4A、MP4 文件")
    expected_type, accepted_types = allowed
    declared_type = (file.content_type or mimetypes.guess_type(safe_name)[0] or "").lower()
    if declared_type and declared_type not in accepted_types:
        raise HTTPException(status_code=415, detail="文件类型与扩展名不匹配")
    digest = hashlib.sha256()
    meeting_dir = settings.storage_dir / str(meeting_id)
    meeting_dir.mkdir(parents=True, exist_ok=True)
    temp_path = meeting_dir / f".{time.time_ns()}.upload"
    size = 0
    prefix = b""
    try:
        with temp_path.open("wb") as output:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > settings.max_upload_bytes:
                    raise HTTPException(status_code=413, detail=f"文件不能超过 {settings.upload_limit_mb} MB")
                if len(prefix) < 8192:
                    prefix += chunk[: 8192 - len(prefix)]
                digest.update(chunk)
                output.write(chunk)
        if size == 0 or not _upload_magic_ok(extension, prefix):
            raise HTTPException(status_code=415, detail="文件内容与扩展名不匹配或文件为空")
        sha256 = digest.hexdigest()
        existing = db.scalar(select(MeetingAsset).where(MeetingAsset.meeting_id == meeting_id, MeetingAsset.sha256 == sha256))
        if existing:
            temp_path.unlink(missing_ok=True)
            return asset_dict(existing)
        final_path = meeting_dir / f"{sha256[:16]}-{safe_name}"
        temp_path.replace(final_path)
        media_type = expected_type
        kind = "audio" if media_type.startswith(("audio/", "video/")) else "document"
        asset = MeetingAsset(
            meeting_id=meeting_id,
            file_name=safe_name,
            media_type=media_type,
            size_bytes=size,
            sha256=sha256,
            storage_path=str(final_path.resolve()),
            kind=kind,
        )
        db.add(asset)
        try:
            db.commit()
        except Exception:
            db.rollback()
            final_path.unlink(missing_ok=True)
            raise
        db.refresh(asset)
        return asset_dict(asset)
    finally:
        await file.close()
        temp_path.unlink(missing_ok=True)


@app.get("/assets/public/{asset_id}", include_in_schema=False)
def public_asset(asset_id: int, expires: int, sig: str, db: Session = Depends(get_db)) -> FileResponse:
    if expires < int(time.time()) or not __import__("hmac").compare_digest(sign_asset(asset_id, expires), sig):
        raise HTTPException(status_code=403, detail="资源链接已失效")
    asset = db.get(MeetingAsset, asset_id)
    if not asset or not Path(asset.storage_path).is_file():
        raise HTTPException(status_code=404, detail="资源不存在")
    return FileResponse(asset.storage_path, media_type=asset.media_type, filename=asset.file_name)


@app.post("/meetings/{meeting_id}/transcription", status_code=202)
def queue_transcription(meeting_id: int, asset_id: int | None = None, db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    meeting = authorize_meeting(db, meeting_id, user)
    _rate_limit(f"expensive:{user.id}", settings.expensive_rate_limit_per_minute)
    if asset_id is None:
        asset_id = db.scalar(select(MeetingAsset.id).where(MeetingAsset.meeting_id == meeting_id).order_by(MeetingAsset.created_at.desc()).limit(1))
    asset = db.get(MeetingAsset, asset_id) if asset_id else None
    if not asset or asset.meeting_id != meeting_id:
        raise HTTPException(status_code=422, detail="请先上传会议录音或文本")
    if Path(asset.file_name).suffix.lower() in {".pdf", ".docx"}:
        raise HTTPException(status_code=422, detail="PDF/DOCX 暂不支持直接转写，请上传音视频或 TXT/Markdown/SRT/VTT 文本")
    idempotency_key = f"transcription:{asset.id}:{asset.sha256}"
    if not _existing_job(db, idempotency_key):
        _enforce_job_quota(db, meeting)
    job = create_job(db, "transcription", meeting_id, idempotency_key, asset_id=asset.id)
    if job.status == "failed":
        raise HTTPException(status_code=409, detail="转写已达到最大重试次数，请更换资料后重试")
    return job_dict(job)


@app.get("/meetings/{meeting_id}/transcript")
def transcript(
    meeting_id: int,
    version: int | None = Query(default=None, ge=1),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> dict[str, Any]:
    authorize_meeting(db, meeting_id, user)
    if version is None:
        segments = current_segments(db, meeting_id)
    else:
        segments = list(db.scalars(
            select(TranscriptSegment)
            .where(TranscriptSegment.meeting_id == meeting_id, TranscriptSegment.version == version)
            .order_by(TranscriptSegment.ordinal)
        ))
        if not segments:
            raise HTTPException(status_code=404, detail="转写版本不存在")
    version_rows = db.execute(
        select(
            TranscriptSegment.version,
            func.count(TranscriptSegment.id),
            func.max(TranscriptSegment.is_current),
        )
        .where(TranscriptSegment.meeting_id == meeting_id)
        .group_by(TranscriptSegment.version)
        .order_by(TranscriptSegment.version)
    ).all()
    return {
        "items": [segment_dict(item) for item in segments],
        "total": len(segments),
        "version": segments[0].version if segments else None,
        "versions": [
            {"version": row[0], "segment_count": row[1], "is_current": bool(row[2])}
            for row in version_rows
        ],
    }


@app.patch("/transcript-segments/{segment_id}")
def update_segment(segment_id: int, payload: SegmentUpdate, db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    segment = db.get(TranscriptSegment, segment_id)
    if not segment:
        raise HTTPException(status_code=404, detail="转写片段不存在")
    authorize_meeting(db, segment.meeting_id, user)
    current = current_segments(db, segment.meeting_id)
    # Editing by an older segment ID edits its current counterpart (same
    # ordinal); the cited historical row itself is never rewritten.
    target = next((item for item in current if item.ordinal == segment.ordinal), None)
    if target is None:
        raise HTTPException(status_code=409, detail="该片段在当前转写版本中不存在，请刷新后重试")
    values = payload.model_dump(exclude_unset=True)
    copied = [
        {
            "start_ms": item.start_ms,
            "end_ms": item.end_ms,
            "speaker_label": item.speaker_label,
            "speaker_name": values.get("speaker_name", item.speaker_name) if item.id == target.id else item.speaker_name,
            "text": values.get("text", item.text) if item.id == target.id else item.text,
            "words": json_loads(item.words_json, []),
            "confidence": item.confidence,
        }
        for item in current
    ]
    new_version = create_transcript_version(
        db, segment.meeting_id, copied, source_asset_id=target.source_asset_id
    )
    db.commit()
    updated = db.scalar(select(TranscriptSegment).where(
        TranscriptSegment.meeting_id == segment.meeting_id,
        TranscriptSegment.version == new_version,
        TranscriptSegment.ordinal == segment.ordinal,
    ))
    return segment_dict(updated)


def _speaker_summary(segments: list[TranscriptSegment]) -> list[dict[str, Any]]:
    summary: dict[str, dict[str, Any]] = {}
    for segment in segments:
        row = summary.setdefault(segment.speaker_label, {
            "speaker_label": segment.speaker_label,
            "speaker_name": segment.speaker_name,
            "segment_count": 0,
        })
        row["segment_count"] += 1
        if segment.speaker_name:
            row["speaker_name"] = segment.speaker_name
    return list(summary.values())


def _rewrite_speakers(
    db: Session, meeting_id: int, transform,
) -> dict[str, Any]:
    """Apply a speaker transform as ONE new transcript version.

    Historical segments (and minutes evidence citing them) are untouched;
    words/confidence carry over so review state is not lost by a rename.
    """
    current = current_segments(db, meeting_id)
    if not current:
        raise HTTPException(status_code=422, detail="请先完成会议转写")
    copied = []
    changed = 0
    for item in current:
        label, name = transform(item.speaker_label, item.speaker_name)
        if (label, name) != (item.speaker_label, item.speaker_name):
            changed += 1
        copied.append({
            "start_ms": item.start_ms, "end_ms": item.end_ms,
            "speaker_label": label, "speaker_name": name, "text": item.text,
            "words": json_loads(item.words_json, []), "confidence": item.confidence,
        })
    if not changed:
        return {"transcript_version": current[0].version, "changed_segments": 0,
                "speakers": _speaker_summary(current)}
    new_version = create_transcript_version(
        db, meeting_id, copied, source_asset_id=current[0].source_asset_id
    )
    db.commit()
    return {"transcript_version": new_version, "changed_segments": changed,
            "speakers": _speaker_summary(current_segments(db, meeting_id))}


@app.post("/meetings/{meeting_id}/speakers/rename")
def rename_speakers(
    meeting_id: int, payload: SpeakerRenameBatch,
    db: Session = Depends(get_db), user: User = Depends(current_user),
) -> dict[str, Any]:
    authorize_meeting(db, meeting_id, user)
    labels = {segment.speaker_label for segment in current_segments(db, meeting_id)}
    renames: dict[str, str] = {}
    for item in payload.renames:
        if item.speaker_label not in labels:
            raise HTTPException(status_code=422, detail=f"说话人标签不存在：{item.speaker_label}")
        if item.speaker_label in renames:
            raise HTTPException(status_code=422, detail=f"说话人标签重复：{item.speaker_label}")
        renames[item.speaker_label] = item.speaker_name.strip()
    return _rewrite_speakers(
        db, meeting_id,
        lambda label, name: (label, renames.get(label, name)),
    )


@app.post("/meetings/{meeting_id}/speakers/merge")
def merge_speakers(
    meeting_id: int, payload: SpeakerMerge,
    db: Session = Depends(get_db), user: User = Depends(current_user),
) -> dict[str, Any]:
    authorize_meeting(db, meeting_id, user)
    sources = list(dict.fromkeys(payload.source_labels))
    if len(sources) < 2:
        raise HTTPException(status_code=422, detail="合并至少需要两个不同的说话人标签")
    labels = {segment.speaker_label for segment in current_segments(db, meeting_id)}
    missing = [label for label in sources if label not in labels]
    if missing:
        raise HTTPException(status_code=422, detail=f"说话人标签不存在：{', '.join(missing)}")
    target_name = payload.speaker_name.strip() if payload.speaker_name else None

    def transform(label: str, name: str | None) -> tuple[str, str | None]:
        if label in sources:
            return payload.target_label, target_name or name
        return label, name

    return _rewrite_speakers(db, meeting_id, transform)


@app.get("/meetings/{meeting_id}/review-queue")
def speaker_review_queue(
    meeting_id: int,
    limit: int = Query(default=50, ge=1, le=500),
    db: Session = Depends(get_db), user: User = Depends(current_user),
) -> dict[str, Any]:
    """Low-confidence-first human review queue over current segments.

    Ordering: known confidence ascending (worst first), unknown confidence
    after known-low, unnamed speakers first within the same band.  Only
    segments with at least one review reason are queued.
    """
    authorize_meeting(db, meeting_id, user)
    threshold = settings.speaker_review_confidence_threshold
    queued: list[dict[str, Any]] = []
    for segment in current_segments(db, meeting_id):
        reasons: list[str] = []
        if segment.confidence is not None and segment.confidence < threshold:
            reasons.append("low_confidence")
        if segment.confidence is None:
            reasons.append("unknown_confidence")
        if not segment.speaker_name:
            reasons.append("unnamed_speaker")
        if not reasons:
            continue
        queued.append({**segment_dict(segment), "reasons": reasons})
    queued.sort(key=lambda item: (
        item["confidence"] is None,
        item["confidence"] if item["confidence"] is not None else 1.0,
        bool(item["speaker_name"]),
        item["ordinal"],
    ))
    items = [{**item, "priority_rank": rank + 1} for rank, item in enumerate(queued[:limit])]
    return {
        "items": items,
        "total": len(queued),
        "threshold": threshold,
        "low_confidence": sum(1 for item in queued if "low_confidence" in item["reasons"]),
        "unknown_confidence": sum(1 for item in queued if "unknown_confidence" in item["reasons"]),
        "unnamed_speaker": sum(1 for item in queued if "unnamed_speaker" in item["reasons"]),
    }


@app.post("/meetings/{meeting_id}/speaker-suggestions")
def speaker_suggestions(
    meeting_id: int,
    use_ai: bool = Query(default=False),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> dict[str, Any]:
    """Speaker name suggestions with honest confidence.

    Confidence is never fabricated: without a provider it is the measured
    share of the label's segments already carrying that name in the
    transcript (1.0 only when every segment agrees); with no named evidence
    the suggestion is 待确认 with confidence ``None`` (unknown), not a
    participant-order guess dressed up as 0.72.
    """
    meeting = authorize_meeting(db, meeting_id, user)
    participants = json_loads(meeting.participants_json, [])
    segments = current_segments(db, meeting_id)
    labels = list(dict.fromkeys(segment.speaker_label for segment in segments))
    ai_by_label: dict[str, dict[str, Any]] = {}
    provider_status = "not_requested"
    if use_ai and segments:
        _rate_limit(f"expensive:{user.id}", settings.expensive_rate_limit_per_minute)
        transcript = [
            {"id": item.id, "speaker": item.speaker_name or item.speaker_label, "text": item.text}
            for item in segments[:120]
        ]
        client = QwenClient(db, meeting_id)
        for item in client.suggest_speakers(participants, transcript):
            if isinstance(item, dict) and item.get("speaker_label") in labels:
                ai_by_label[str(item["speaker_label"])] = item
        provider_status = client.last_call_status
    items = []
    for label in labels:
        own = [segment for segment in segments if segment.speaker_label == label]
        named = [segment.speaker_name for segment in own if segment.speaker_name]
        ai_item = ai_by_label.get(label)
        if ai_item and ai_item.get("suggested_name") in participants:
            confidence = ai_item.get("confidence")
            items.append({
                "speaker_label": label,
                "suggested_name": ai_item["suggested_name"],
                "confidence": max(0.0, min(1.0, float(confidence)))
                if isinstance(confidence, (int, float)) else None,
                "reason": str(ai_item.get("reason") or "模型建议，请人工确认"),
                "source": "ai",
                "segment_count": len(own),
            })
        elif named:
            top = max(set(named), key=named.count)
            items.append({
                "speaker_label": label,
                "suggested_name": top,
                "confidence": round(named.count(top) / len(own), 4),
                "reason": f"该标签 {len(own)} 个片段中 {named.count(top)} 个已标注为{top}",
                "source": "transcript",
                "segment_count": len(own),
            })
        else:
            items.append({
                "speaker_label": label,
                "suggested_name": PENDING,
                "confidence": None,
                "reason": "转写中无姓名证据，无法判断" if not use_ai else "模型未提供可用建议",
                "source": "none",
                "segment_count": len(own),
            })
    return {"items": items, "provider_status": provider_status}


@app.get("/meetings/{meeting_id}/evidence-metrics")
def meeting_evidence_metrics(
    meeting_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> dict[str, Any]:
    """Evidence coverage of the latest minutes, computed live from storage."""
    authorize_meeting(db, meeting_id, user)
    version = db.scalar(
        select(MinutesVersion)
        .where(MinutesVersion.meeting_id == meeting_id)
        .order_by(MinutesVersion.version.desc())
        .limit(1)
    )
    if not version:
        raise HTTPException(status_code=404, detail="请先生成会议纪要")
    content = json_loads(version.content_json, {})
    valid_ids = set(db.scalars(
        select(TranscriptSegment.id).where(TranscriptSegment.meeting_id == meeting_id)
    ))
    current_ids = {segment.id for segment in current_segments(db, meeting_id)}
    return {
        "meeting_id": meeting_id,
        "minutes_version": version.version,
        "minutes_status": version.status,
        "metrics": evidence_metrics(content, valid_ids, current_ids),
    }


@app.post("/meetings/{meeting_id}/minutes/generate", status_code=202)
def queue_minutes(meeting_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    meeting = authorize_meeting(db, meeting_id, user)
    _rate_limit(f"expensive:{user.id}", settings.expensive_rate_limit_per_minute)
    segments = current_segments(db, meeting_id)
    if not segments:
        raise HTTPException(status_code=422, detail="请先完成会议转写")
    # Include transcript version + segment identity so re-transcription or an
    # edit produces a fresh job instead of reusing minutes from old evidence.
    source_digest = hashlib.sha256(
        "\n".join(f"v{item.version}:{item.id}:{item.text}" for item in segments).encode()
    ).hexdigest()
    idempotency_key = f"minutes:{meeting_id}:{source_digest}"
    if not _existing_job(db, idempotency_key):
        _enforce_job_quota(db, meeting)
    job = create_job(db, "minutes_generation", meeting_id, idempotency_key)
    if job.status == "failed":
        raise HTTPException(status_code=409, detail="纪要生成已达到最大重试次数，请修改转写后重试")
    return job_dict(job)


@app.get("/meetings/{meeting_id}/action-items")
def list_action_items(meeting_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    authorize_meeting(db, meeting_id, user)
    items = db.scalars(select(ActionItem).where(ActionItem.meeting_id == meeting_id).order_by(ActionItem.id))
    return {"items": [{"id": item.id, "title": item.title, "owner_name": item.owner_name,
                       "due_text": item.due_text, "status": item.status,
                       "minutes_version_id": item.minutes_version_id,
                       "evidence_segment_ids": json_loads(item.evidence_json, [])} for item in items]}


@app.patch("/meetings/{meeting_id}/action-items/{item_id}")
def update_action_item(meeting_id: int, item_id: int, payload: ActionItemUpdate,
                       db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    authorize_meeting(db, meeting_id, user)
    item = db.scalar(select(ActionItem).where(ActionItem.id == item_id, ActionItem.meeting_id == meeting_id))
    if not item:
        raise HTTPException(status_code=404, detail="行动项不存在")
    for field, value in payload.model_dump().items():
        if isinstance(value, str) and not value.strip():
            raise HTTPException(status_code=422, detail="负责人和截止时间不能为空")
        setattr(item, field, value.strip() if isinstance(value, str) else value)
    db.commit()
    return {"id": item.id, "status": item.status}


@app.get("/meetings/{meeting_id}/minutes")
def get_minutes(meeting_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    authorize_meeting(db, meeting_id, user)
    versions = list(db.scalars(select(MinutesVersion).where(MinutesVersion.meeting_id == meeting_id).order_by(MinutesVersion.version.desc())))
    return {"current": version_dict(db, versions[0]) if versions else None, "versions": [version_dict(db, item) for item in versions]}


@app.post("/meetings/{meeting_id}/review-runs", status_code=202)
def queue_review(meeting_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    meeting = authorize_meeting(db, meeting_id, user)
    _rate_limit(f"expensive:{user.id}", settings.expensive_rate_limit_per_minute)
    version = db.scalar(select(MinutesVersion).where(MinutesVersion.meeting_id == meeting_id).order_by(MinutesVersion.version.desc()).limit(1))
    if not version:
        raise HTTPException(status_code=422, detail="请先生成会议纪要")
    if version.status == "approved":
        raise HTTPException(status_code=409, detail="最新纪要已批准，不能重复审校覆盖")
    active = db.scalar(select(AgentRun).where(AgentRun.meeting_id == meeting_id, AgentRun.status.in_(["queued", "running", "waiting_human"])).order_by(AgentRun.created_at.desc()).limit(1))
    if active:
        return run_dict(db, active)
    _enforce_job_quota(db, meeting)
    run = AgentRun(meeting_id=meeting_id, minutes_version_id=version.id, status="queued")
    db.add(run)
    db.flush()
    create_job(db, "agent_review", meeting_id, f"review:{version.id}:{run.id}", run_id=run.id)
    db.refresh(run)
    return run_dict(db, run)


@app.get("/review-runs/{run_id}")
def get_review(run_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    return run_dict(db, authorize_run(db, run_id, user))


@app.post("/review-runs/{run_id}/events-ticket")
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


@app.get("/review-runs/{run_id}/events")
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


@app.post("/review-runs/{run_id}/{action}")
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
        approved = MinutesVersion(
            meeting_id=run.meeting_id,
            version=next_version,
            status="approved",
            source_digest=source.source_digest,
            content_json=json_dumps(content),
            created_by=user.id,
        )
        db.add(approved)
        db.flush()
        for item in content.get("action_items") or []:
            db.add(ActionItem(
                meeting_id=run.meeting_id,
                minutes_version_id=approved.id,
                title=str(item.get("text") or "待确认事项")[:240],
                owner_name=str(item.get("owner") or "待确认")[:80],
                due_text=str(item.get("due") or "待确认")[:80],
                evidence_json=json_dumps(item.get("evidence_segment_ids") or []),
            ))
    else:
        raise HTTPException(status_code=404, detail="未知操作")
    db.commit()
    return run_dict(db, run)


# --- Stage 4: cross-meeting evidence knowledge + exports -------------------

@app.post("/knowledge/ask")
def knowledge_ask(payload: KnowledgeAsk, db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    """Answer only from latest approved minutes, with forced citations.

    No evidence above the relevance floor -> ``refused: true`` and no
    citations; the API never fabricates an answer from drafts.
    """
    _rate_limit(f"expensive:{user.id}", settings.expensive_rate_limit_per_minute)
    return ask_approved(db, user, payload.question.strip(), limit=payload.limit)


@app.get("/knowledge/search")
def knowledge_search(
    q: str = Query(min_length=2, max_length=500),
    limit: int = Query(default=5, ge=1, le=20),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> dict[str, Any]:
    _rate_limit(f"expensive:{user.id}", settings.expensive_rate_limit_per_minute)
    return {
        "query": q,
        "scope": "latest approved minutes of visible meetings only",
        "hits": search_approved(db, user, q.strip(), limit=limit),
    }


def _csv_safe(value: Any) -> str:
    """Neutralise spreadsheet formula injection in exported cells."""
    text = "" if value is None else str(value)
    if text[:1] in {"=", "+", "-", "@", "\t", "\r"}:
        return "'" + text
    return text


def action_item_export_rows(
    db: Session,
    user: User,
    *,
    status_filter: str | None = None,
    meeting_id: int | None = None,
) -> list[dict[str, Any]]:
    """Visible action items with resolved evidence quotes (for export/MCP).

    ActionItem rows are only created when a review is approved (plus seed
    demo data), so this export cannot leak unapproved action items.
    """
    statement = (
        select(ActionItem, Meeting)
        .join(Meeting, Meeting.id == ActionItem.meeting_id)
        # Only action items of an approved minutes version may leave the
        # system (seed/demo rows for waiting-human versions are excluded).
        .join(MinutesVersion, MinutesVersion.id == ActionItem.minutes_version_id)
        .where(MinutesVersion.status == "approved")
        .order_by(Meeting.starts_at.desc(), ActionItem.id)
    )
    if user.role != "admin":
        statement = statement.where(Meeting.owner_id == user.id)
    if status_filter:
        statement = statement.where(ActionItem.status == status_filter)
    if meeting_id is not None:
        authorize_meeting(db, meeting_id, user)
        statement = statement.where(ActionItem.meeting_id == meeting_id)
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
                "due_text": item.due_text,
                "status": item.status,
                "minutes_version_id": item.minutes_version_id,
                "evidence": evidence,
            }
        )
    return rows


@app.get("/action-items/export")
def export_action_items(
    format: str = Query(default="csv", pattern="^(csv|md|json)$"),
    status: str | None = Query(default=None, pattern="^(open|in_progress|done)$"),
    meeting_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> Response:
    """Export visible action items (CSV/Markdown/JSON) with evidence quotes.

    This is the integration seam for Feishu/DingTalk/mail dispatch: those
    systems import the CSV/JSON; no external send happens without separate
    credentials and approval.
    """
    rows = action_item_export_rows(db, user, status_filter=status, meeting_id=meeting_id)
    filename = quote("行动项导出")
    if format == "json":
        body = json.dumps({"items": rows}, ensure_ascii=False, indent=2)
        return Response(
            body,
            media_type="application/json; charset=utf-8",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}.json"},
        )
    if format == "md":
        lines = ["# 行动项导出", ""]
        for row in rows:
            lines.append(
                f"- [{row['status']}] {row['title']}（会议：《{row['meeting_title']}》；"
                f"负责人：{row['owner_name']}；截止：{row['due_text']}）"
            )
            for evidence in row["evidence"]:
                lines.append(
                    f"  > 证据原文｜{evidence['speaker']} {evidence['timestamp']} "
                    f"片段#{evidence['segment_id']}：{evidence['quote']}"
                )
        if not rows:
            lines.append("暂无行动项。")
        return Response(
            "\n".join(lines) + "\n",
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}.md"},
        )
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["行动项ID", "会议ID", "会议标题", "会议时间", "行动项", "负责人", "截止", "状态", "证据原文"])
    for row in rows:
        quotes = "；".join(
            f"{e['speaker']} {e['timestamp']} 片段#{e['segment_id']}：{e['quote']}"
            for e in row["evidence"]
        )
        writer.writerow(
            [
                row["id"],
                row["meeting_id"],
                _csv_safe(row["meeting_title"]),
                row["meeting_starts_at"] or "",
                _csv_safe(row["title"]),
                _csv_safe(row["owner_name"]),
                _csv_safe(row["due_text"]),
                row["status"],
                _csv_safe(quotes),
            ]
        )
    # BOM so Excel opens the Chinese CSV as UTF-8 instead of mojibake.
    return Response(
        "\ufeff" + buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}.csv"},
    )


def export_content(
    content: dict[str, Any],
    segments_by_id: dict[int, TranscriptSegment] | None = None,
) -> list[tuple[str, list[tuple[str, bool]]]]:
    """Sections of (text, is_evidence_quote) rows.

    Stage 4: every item is followed by its evidence *original text*
    (speaker + timestamp + verbatim quote), not just segment IDs, so an
    exported document stays auditable outside the system. Evidence IDs that
    do not resolve are flagged explicitly instead of silently dropped.
    """
    segments_by_id = segments_by_id or {}
    sections: list[tuple[str, list[tuple[str, bool]]]] = [
        ("会议摘要", [(content.get("summary") or "暂无摘要", False)])
    ]
    mapping = (("议题", "topics"), ("会议决策", "decisions"), ("行动项", "action_items"), ("待确认", "open_questions"), ("风险", "risks"))
    for title, field in mapping:
        rows: list[tuple[str, bool]] = []
        for item in content.get(field) or []:
            text = item.get("text") or item.get("title") or item.get("summary") or ""
            if field == "topics" and item.get("title") and item.get("summary"):
                text = f"{item['title']}：{item['summary']}"
            if field == "action_items":
                text += f"（负责人：{item.get('owner') or '待确认'}；截止：{item.get('due') or '待确认'}）"
            evidence = item.get("evidence_segment_ids") or []
            if evidence:
                text += f" [证据片段：{', '.join(map(str, evidence))}]"
            rows.append((text, False))
            for value in evidence:
                try:
                    segment = segments_by_id.get(int(value))
                except (TypeError, ValueError):
                    segment = None
                if segment is None:
                    rows.append((f"证据原文｜片段#{value} 已不存在，请人工复核", True))
                else:
                    speaker = segment.speaker_name or segment.speaker_label
                    rows.append(
                        (
                            f"证据原文｜{speaker} {format_timestamp(segment.start_ms)} "
                            f"片段#{segment.id}：{segment.text}",
                            True,
                        )
                    )
        sections.append((title, rows or [("暂无", False)]))
    return sections


@app.get("/meetings/{meeting_id}/export")
def export_minutes(meeting_id: int, format: str = Query(default="docx", pattern="^(docx|pdf|md)$"), db: Session = Depends(get_db), user: User = Depends(current_user)) -> Response:
    meeting = authorize_meeting(db, meeting_id, user)
    version = db.scalar(select(MinutesVersion).where(MinutesVersion.meeting_id == meeting_id).order_by(MinutesVersion.version.desc()).limit(1))
    if not version:
        raise HTTPException(status_code=422, detail="还没有可导出的纪要")
    # 最新版本必须完成审批，避免导出未确认内容或静默回退到过时结论。
    if version.status != "approved":
        raise HTTPException(status_code=409, detail="最新纪要尚未审批，暂不能正式导出")
    segments_by_id = {
        segment.id: segment
        for segment in db.scalars(
            select(TranscriptSegment).where(TranscriptSegment.meeting_id == meeting_id)
        )
    }
    sections = export_content(json_loads(version.content_json, {}), segments_by_id)
    safe_title = "".join(char for char in meeting.title if char not in '\\/:*?"<>|')[:60] or "会议纪要"
    encoded_title = quote(f"{safe_title}-V{version.version}")
    if format == "md":
        lines = [
            f"# {meeting.title}",
            "",
            f"会议时间：{meeting.starts_at:%Y-%m-%d %H:%M}    纪要版本：V{version.version}（已批准）",
            "",
        ]
        for title, rows in sections:
            lines.append(f"## {title}")
            lines.append("")
            for row_text, is_quote in rows:
                lines.append(f"> {row_text}" if is_quote else f"- {row_text}")
            lines.append("")
        return Response(
            "\n".join(lines),
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{encoded_title}.md"},
        )
    if format == "docx":
        document = Document()
        document.add_heading(meeting.title, 0)
        document.add_paragraph(f"会议时间：{meeting.starts_at:%Y-%m-%d %H:%M}    纪要版本：V{version.version}（已批准，含证据原文）")
        for title, rows in sections:
            document.add_heading(title, level=1)
            for row_text, is_quote in rows:
                if is_quote:
                    paragraph = document.add_paragraph(style="Intense Quote")
                    paragraph.add_run(row_text)
                else:
                    document.add_paragraph(row_text, style="List Bullet" if len(rows) > 1 else None)
        buffer = io.BytesIO()
        document.save(buffer)
        return Response(buffer.getvalue(), media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document", headers={"Content-Disposition": f"attachment; filename*=UTF-8''{encoded_title}.docx"})
    buffer = io.BytesIO()
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdf = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4
    y = height - 52
    pdf.setFont("STSong-Light", 18)
    pdf.drawString(48, y, meeting.title[:34])
    y -= 34
    pdf.setFont("STSong-Light", 10)
    pdf.drawString(48, y, f"会议时间：{meeting.starts_at:%Y-%m-%d %H:%M}    纪要版本：V{version.version}（已批准，含证据原文）")
    for title, rows in sections:
        y -= 28
        if y < 72:
            pdf.showPage(); y = height - 52
        pdf.setFont("STSong-Light", 14); pdf.drawString(48, y, title)
        pdf.setFont("STSong-Light", 10)
        for row_text, is_quote in rows:
            indent = 70 if is_quote else 58
            chunk = 44 if is_quote else 46
            for start in range(0, len(row_text), chunk):
                y -= 18
                if y < 52:
                    pdf.showPage(); y = height - 52; pdf.setFont("STSong-Light", 10)
                pdf.drawString(indent, y, row_text[start:start + chunk])
    pdf.save()
    return Response(buffer.getvalue(), media_type="application/pdf", headers={"Content-Disposition": f"attachment; filename*=UTF-8''{encoded_title}.pdf"})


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


@app.get("/admin/observability")
def observability(db: Session = Depends(get_db), user: User = Depends(require_admin)) -> dict[str, Any]:
    return observability_payload(db, user)


@app.get("/assistant/observability")
def assistant_observability(db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    """Employee-safe observability view for the assistant workbench."""
    return observability_payload(db, user)


def model_config_dict(item: AiModelConfig) -> dict[str, Any]:
    return {
        "id": item.id,
        "purpose": item.purpose,
        "provider": item.provider,
        "model": item.model,
        "base_url": item.base_url,
        "enabled": item.enabled,
        "updated_at": iso(item.updated_at),
    }


@app.get("/admin/models")
def list_model_configs(db: Session = Depends(get_db), _: User = Depends(require_admin)) -> dict[str, Any]:
    items = list(db.scalars(select(AiModelConfig).order_by(AiModelConfig.purpose)))
    return {"items": [model_config_dict(item) for item in items]}


@app.put("/admin/models/{purpose}")
def update_model_config(
    purpose: str,
    payload: AiModelConfigUpdate,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
) -> dict[str, Any]:
    try:
        validate_provider_url(
            payload.base_url,
            settings.provider_allowed_hosts,
            allow_insecure_local=settings.environment.lower() in {"development", "test"},
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    item = db.scalar(select(AiModelConfig).where(AiModelConfig.purpose == purpose))
    if not item:
        item = AiModelConfig(purpose=purpose)
        db.add(item)
    for field, value in payload.model_dump().items():
        setattr(item, field, value)
    db.commit()
    db.refresh(item)
    return model_config_dict(item)


def prompt_dict(item: PromptTemplate) -> dict[str, Any]:
    return {
        "id": item.id,
        "purpose": item.purpose,
        "version": item.version,
        "name": item.name,
        "template": item.template,
        "variables": json_loads(item.variables_json, []),
        "enabled": item.enabled,
        "created_at": iso(item.created_at),
    }


@app.get("/admin/prompts")
def list_prompts(db: Session = Depends(get_db), _: User = Depends(require_admin)) -> dict[str, Any]:
    items = list(db.scalars(select(PromptTemplate).order_by(PromptTemplate.purpose, PromptTemplate.version.desc())))
    return {"items": [prompt_dict(item) for item in items]}


@app.post("/admin/prompts", status_code=201)
def create_prompt(payload: PromptTemplateCreate, db: Session = Depends(get_db), user: User = Depends(require_admin)) -> dict[str, Any]:
    missing = [name for name in payload.variables if "{{" + name + "}}" not in payload.template]
    if missing:
        raise HTTPException(status_code=422, detail=f"Prompt 缺少变量占位符：{', '.join(missing)}")
    latest = db.scalar(select(func.max(PromptTemplate.version)).where(PromptTemplate.purpose == payload.purpose)) or 0
    db.query(PromptTemplate).filter(PromptTemplate.purpose == payload.purpose).update({"enabled": False})
    item = PromptTemplate(
        purpose=payload.purpose,
        version=latest + 1,
        name=payload.name,
        template=payload.template,
        variables_json=json_dumps(payload.variables),
        enabled=True,
        created_by=user.id,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return prompt_dict(item)


@app.get("/admin/departments")
def list_departments(db: Session = Depends(get_db), _: User = Depends(require_admin)) -> dict[str, Any]:
    items = list(db.scalars(select(Department).order_by(Department.name)))
    return {"items": [{"id": item.id, "name": item.name, "code": item.code, "enabled": item.enabled} for item in items]}


@app.post("/admin/departments", status_code=201)
def create_department(payload: DepartmentCreate, db: Session = Depends(get_db), _: User = Depends(require_admin)) -> dict[str, Any]:
    if db.scalar(select(Department).where((Department.name == payload.name) | (Department.code == payload.code))):
        raise HTTPException(status_code=409, detail="部门名称或编码已存在")
    item = Department(name=payload.name, code=payload.code)
    db.add(item)
    db.commit()
    db.refresh(item)
    return {"id": item.id, "name": item.name, "code": item.code, "enabled": item.enabled}


@app.get("/admin/employees")
def list_employees(db: Session = Depends(get_db), _: User = Depends(require_admin)) -> dict[str, Any]:
    profiles = {item.user_id: item for item in db.scalars(select(EmployeeProfile))}
    departments = {item.id: item for item in db.scalars(select(Department))}
    items = []
    for user in db.scalars(select(User).order_by(User.created_at.desc())):
        profile = profiles.get(user.id)
        department = departments.get(profile.department_id) if profile and profile.department_id else None
        items.append(
            {
                "id": user.id,
                "username": user.username,
                "display_name": user.display_name,
                "role": user.role,
                "enabled": user.enabled,
                "title": profile.title if profile else "",
                "department_id": profile.department_id if profile else None,
                "department_name": department.name if department else "",
            }
        )
    return {"items": items}


@app.post("/admin/employees", status_code=201)
def create_employee(payload: EmployeeCreate, db: Session = Depends(get_db), _: User = Depends(require_admin)) -> dict[str, Any]:
    if db.scalar(select(User).where(User.username == payload.username)):
        raise HTTPException(status_code=409, detail="用户名已存在")
    user = User(
        username=payload.username,
        display_name=payload.display_name,
        password_hash=hash_password(payload.password),
        role=payload.role,
    )
    db.add(user)
    db.flush()
    db.add(EmployeeProfile(user_id=user.id, department_id=payload.department_id, title=payload.title))
    db.commit()
    return {"id": user.id, "username": user.username, "display_name": user.display_name, "role": user.role, "enabled": user.enabled}


@app.patch("/admin/employees/{user_id}")
def update_employee(user_id: int, payload: EmployeeUpdate, db: Session = Depends(get_db), _: User = Depends(require_admin)) -> dict[str, Any]:
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="员工不存在")
    values = payload.model_dump(exclude_unset=True)
    profile_values = {key: values.pop(key) for key in ("department_id", "title") if key in values}
    for field, value in values.items():
        setattr(user, field, value)
    profile = db.scalar(select(EmployeeProfile).where(EmployeeProfile.user_id == user.id))
    if not profile:
        profile = EmployeeProfile(user_id=user.id)
        db.add(profile)
    for field, value in profile_values.items():
        setattr(profile, field, value)
    db.commit()
    return {"id": user.id, "username": user.username, "display_name": user.display_name, "role": user.role, "enabled": user.enabled}
