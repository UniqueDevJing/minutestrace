"""Liveness, readiness and the Prometheus exposition endpoint."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse, Response
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from ...database import get_db
from ...models import Job, WorkerHeartbeat
from ...observability import metrics_payload
from ...observability.metrics import observe_queue_age, set_queue_depth
from ...settings import settings

router = APIRouter()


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
    queue_depth = 0
    oldest_queued_seconds: float | None = None
    try:
        queue_depth = db.scalar(
            select(func.count(Job.id)).where(Job.status == "queued")
        ) or 0
        oldest = db.scalar(
            select(func.min(Job.created_at)).where(Job.status == "queued")
        )
        if oldest is not None:
            oldest_queued_seconds = max(
                0.0,
                (datetime.now(timezone.utc).replace(tzinfo=None) - oldest).total_seconds(),
            )
    except Exception:
        db.rollback()
    # Queue depth is one of the two numbers an operator must be able to
    # read at a glance; publishing it on every health probe keeps the
    # gauge fresh even when nothing else is hitting the API.
    set_queue_depth(queue_depth)
    if oldest_queued_seconds is not None:
        observe_queue_age(oldest_queued_seconds)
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


@router.get("/health")
def health(db: Session = Depends(get_db)) -> JSONResponse:
    """Liveness + database: 503 only when the DB is unreachable.

    Worker state is reported in the body but does not fail liveness, so
    API-only local development and browser E2E (no worker process) keep
    working; production deploys gate on /health/ready instead.
    """
    payload = health_payload(db)
    return JSONResponse(payload, status_code=200 if payload["database"] == "ok" else 503)


@router.get("/health/ready")
def health_ready(db: Session = Depends(get_db)) -> JSONResponse:
    """Readiness: DB reachable AND a worker heartbeat within the stale window."""
    payload = health_payload(db)
    return JSONResponse(payload, status_code=200 if payload["ready"] else 503)


@router.get("/metrics", include_in_schema=False)
def metrics() -> Response:
    """Prometheus exposition endpoint.

    Exposes the HTTP metrics plus the business signals that matter for
    this product: queue depth, job stage latency, retrieval leg cost and
    model spend.
    """
    body, content_type = metrics_payload()
    return Response(content=body, media_type=content_type)
