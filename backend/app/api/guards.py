"""Request guards: rate limiting, login lockout and job quotas.

In-process sliding windows.  The deployment runs a single API worker
(deploy/minutestrace-api.service --workers 1 behind nginx), so this is
effective there; multi-worker deployments must move this to shared storage
and nginx limit_req remains a second layer."""

from __future__ import annotations

import threading
import time
from collections import deque
from datetime import datetime, timezone

from fastapi import HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..application.authorization import hash_password
from ..models import Job, Meeting
from ..settings import settings

# --- Rate limiting / quotas (stage 0) -------------------------------------
# In-process sliding windows. The deployment runs a single API worker
# (deploy/minutestrace-api.service --workers 1 behind nginx), so this is
# effective there; multi-worker deployments must move this to shared storage
# (tracked for a later stage) and nginx limit_req remains a second layer.
_rate_lock = threading.Lock()
_rate_buckets: dict[str, deque[float]] = {}

# Dummy hash keeps timing uniform for unknown/disabled users (no enumeration).
_DUMMY_HASH = hash_password("dummy-password-for-timing")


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
        Meeting.owner_id == meeting.owner_id,
        Meeting.workspace_id == meeting.workspace_id,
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
