"""Stage 5: health checks verify DB + worker heartbeat; CI gate files exist.

/health is liveness+DB (200 even without a worker, for API-only dev/E2E);
/health/ready is the production gate: DB ok AND fresh worker heartbeat.
"""
from datetime import timedelta
from pathlib import Path

from app.database import SessionLocal
from app.models import WorkerHeartbeat, utcnow
from app.worker import touch_worker_heartbeat

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_health_reports_database_and_unknown_worker(client):
    response = client.get("/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["database"] == "ok"
    assert payload["worker"] == "unknown"
    assert payload["ready"] is False
    # No connection details leak to unauthenticated callers.
    assert "sqlite" not in response.text and "mysql" not in response.text


def test_readiness_requires_fresh_worker_heartbeat(client):
    assert client.get("/health/ready").status_code == 503

    with SessionLocal() as db:
        touch_worker_heartbeat(db, worker_id="test-worker:1")
    ready = client.get("/health/ready")
    assert ready.status_code == 200, ready.text
    payload = ready.json()
    assert payload["worker"] == "ok"
    assert payload["ready"] is True
    assert payload["worker_last_seen_age_seconds"] is not None

    # Age the heartbeat beyond the stale window: readiness must fail while
    # liveness stays green (API itself is fine, jobs would queue forever).
    with SessionLocal() as db:
        row = db.query(WorkerHeartbeat).filter_by(worker_id="test-worker:1").one()
        row.last_seen_at = utcnow() - timedelta(hours=1)
        db.commit()
    stale = client.get("/health/ready")
    assert stale.status_code == 503
    assert stale.json()["worker"] == "stale"
    assert client.get("/health").status_code == 200


def test_heartbeat_upsert_keeps_single_row_per_worker(client):
    with SessionLocal() as db:
        touch_worker_heartbeat(db, worker_id="test-worker:2")
        touch_worker_heartbeat(db, worker_id="test-worker:2")
        rows = db.query(WorkerHeartbeat).filter_by(worker_id="test-worker:2").all()
    assert len(rows) == 1


def test_ci_and_security_workflows_are_pinned_and_gated():
    ci = (REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "pull_request:" in ci
    assert "ruff check" in ci
    assert "--cov=backend/app" in ci
    assert "pip-audit" in ci
    assert "npm audit" in ci
    assert "test:e2e" in ci

    security = (REPO_ROOT / ".github/workflows/security-scan.yml").read_text(encoding="utf-8")
    assert "codeql-action/init@" in security
    assert "gitleaks-action@" in security

    # Every third-party action is pinned to a full commit SHA, never a
    # mutable tag, across all workflows.
    import re

    for workflow in (REPO_ROOT / ".github/workflows").glob("*.yml"):
        for uses in re.findall(r"uses:\s*(\S+)", workflow.read_text(encoding="utf-8")):
            assert re.search(r"@[0-9a-f]{40}$", uses), f"{workflow.name}: unpinned action {uses}"

    deploy = (REPO_ROOT / ".github/workflows/deploy-production.yml").read_text(encoding="utf-8")
    assert "/health/ready" in deploy
    install = (REPO_ROOT / "deploy/install-server.sh").read_text(encoding="utf-8")
    assert "/health/ready" in install
