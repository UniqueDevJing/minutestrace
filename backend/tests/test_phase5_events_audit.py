"""Phase 5 · 领域事件与审计流。

The claim of the audit trail is narrow and testable:

* **谁在何时批准了哪条纪要** -- an approval writes an entry that names
  the actor, the meeting and the version;
* an event is written **in the same transaction** as the change it
  describes, so the two can never drift apart;
* a **refusal** is recorded too -- a denied login is exactly what an
  operator looks for;
* the trail is **tenant scoped** and **administrator only**.
"""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.database import SessionLocal
from app.models import AuditLog, DomainEvent, Job, User
from app.worker import process


def _admin_auth(client: TestClient) -> dict[str, str]:
    response = client.post("/auth/login", json={"username": "admin", "password": "demo123456"})
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['token']}"}


def _member_auth(client: TestClient) -> dict[str, str]:
    response = client.post("/auth/login", json={"username": "demo", "password": "demo123456"})
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['token']}"}


def _meeting_with_approved_minutes(client: TestClient, auth: dict[str, str]) -> int:
    """A meeting whose minutes are approved, and therefore auditable."""
    created = client.post(
        "/meetings",
        headers=auth,
        json={
            "title": "审计流评审",
            "starts_at": datetime.now(timezone.utc).isoformat(),
            "participants": ["林澄"],
            "agenda": "确认审计口径",
        },
    )
    meeting_id = created.json()["id"]
    client.post(
        f"/meetings/{meeting_id}/assets",
        headers=auth,
        files={"file": ("meeting.txt", "[00:01] 林澄：确认导出必须留痕。", "text/plain")},
    )
    queued = client.post(f"/meetings/{meeting_id}/transcription", headers=auth)
    process(queued.json()["id"])
    queued = client.post(f"/meetings/{meeting_id}/minutes/generate", headers=auth)
    process(queued.json()["id"])
    run = client.post(f"/meetings/{meeting_id}/review-runs", headers=auth).json()
    with SessionLocal() as db:
        job_id = db.scalar(select(Job).where(Job.run_id == run["id"])).id
    process(job_id)
    approved = client.post(f"/review-runs/{run['id']}/approve", headers=auth, json={"reason": "确认归档"})
    assert approved.status_code == 200, approved.json()
    return meeting_id


# ---------------------------------------------------------------------------
# the approval
# ---------------------------------------------------------------------------


def test_the_approval_leaves_an_entry_that_names_who_and_what(client: TestClient):
    auth = _admin_auth(client)
    meeting_id = _meeting_with_approved_minutes(client, auth)

    trail = client.get("/audit?action=minutes.approve", headers=auth).json()
    assert trail["total"] >= 1
    entry = trail["items"][0]
    assert entry["action"] == "minutes.approve"
    assert entry["target_type"] == "minutes_version"
    assert entry["outcome"] == "success"
    assert entry["occurred_at"]
    assert entry["detail"]["meeting_id"] == meeting_id
    assert entry["actor_id"] is not None


def test_the_approval_also_writes_a_domain_event(client: TestClient):
    auth = _admin_auth(client)
    meeting_id = _meeting_with_approved_minutes(client, auth)

    events = client.get("/events?event_type=minutes.approved", headers=auth).json()
    assert events["total"] >= 1
    event = events["items"][0]
    assert event["aggregate_type"] == "meeting"
    assert event["aggregate_id"] == meeting_id
    assert event["payload"]["version"] >= 1


def test_the_generated_minutes_and_the_finished_review_are_events(client: TestClient):
    auth = _admin_auth(client)
    _meeting_with_approved_minutes(client, auth)

    generated = client.get("/events?event_type=minutes.generated", headers=auth).json()
    assert generated["total"] >= 1
    reviewed = client.get("/events?event_type=review.completed", headers=auth).json()
    assert reviewed["total"] >= 1


def test_the_export_leaves_an_entry(client: TestClient):
    auth = _admin_auth(client)
    meeting_id = _meeting_with_approved_minutes(client, auth)

    response = client.get(f"/meetings/{meeting_id}/export?format=md", headers=auth)
    assert response.status_code == 200

    trail = client.get("/audit?action=minutes.export", headers=auth).json()
    assert trail["total"] >= 1
    entry = trail["items"][0]
    assert entry["detail"]["meeting_id"] == meeting_id
    assert entry["detail"]["format"] == "md"


# ---------------------------------------------------------------------------
# the refusals
# ---------------------------------------------------------------------------


def test_a_refused_login_is_recorded(client: TestClient):
    response = client.post("/auth/login", json={"username": "demo", "password": "wrong-password"})
    assert response.status_code == 401

    with SessionLocal() as db:
        entries = list(
            db.scalars(
                select(AuditLog)
                .where(AuditLog.action == "auth.login", AuditLog.outcome == "denied")
                .order_by(AuditLog.id.desc())
            )
        )
    assert entries, "被拒绝的登录必须留下审计记录"
    assert entries[0].detail_json


def test_a_successful_login_is_recorded(client: TestClient):
    _admin_auth(client)
    with SessionLocal() as db:
        entries = list(
            db.scalars(
                select(AuditLog)
                .where(AuditLog.action == "auth.login", AuditLog.outcome == "success")
                .order_by(AuditLog.id.desc())
            )
        )
    assert entries


# ---------------------------------------------------------------------------
# the transaction
# ---------------------------------------------------------------------------


def test_the_event_is_written_in_the_same_transaction_as_the_change():
    """A rolled back change leaves no event behind.

    The event is added to the session but never committed on its own,
    so it cannot describe a change that was thrown away.
    """
    from app.application.events import record_event
    from app.database import Base, engine

    # The fixture that drops the tables runs before every test; this one
    # does not start the application, so the schema is created here.
    Base.metadata.create_all(bind=engine)

    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.username == "demo"))
        before = db.scalar(select(DomainEvent.id).order_by(DomainEvent.id.desc()))
        record_event(
            db,
            "test.rolled_back",
            aggregate_type="meeting",
            aggregate_id=1,
            actor=user,
            payload={"note": "never committed"},
        )
        db.flush()
        db.rollback()

        after = db.scalar(select(DomainEvent.id).order_by(DomainEvent.id.desc()))
    assert after == before


# ---------------------------------------------------------------------------
# the access boundary
# ---------------------------------------------------------------------------


def test_the_audit_is_administrator_only(client: TestClient):
    member = _member_auth(client)
    assert client.get("/audit", headers=member).status_code == 403
    assert client.get("/events", headers=member).status_code == 403
    # Without any credential the request is unauthenticated, not merely
    # unprivileged.
    client.cookies.clear()
    assert client.get("/audit").status_code == 401


def test_the_audit_is_tenant_scoped(client: TestClient):
    """An administrator sees their own workspace, never another one."""
    auth = _admin_auth(client)
    _meeting_with_approved_minutes(client, auth)

    from app.workspaces import workspace_of

    with SessionLocal() as db:
        admin = db.scalar(select(User).where(User.username == "admin"))
        foreign = AuditLog(
            workspace_id=workspace_of(admin) + 100,
            action="minutes.approve",
            target_type="minutes_version",
            target_id=999999,
            actor_id=admin.id,
            outcome="success",
            detail_json="{}",
        )
        db.add(foreign)
        db.commit()
        foreign_id = foreign.id

    trail = client.get("/audit?action=minutes.approve", headers=auth).json()
    assert trail["total"] >= 1
    assert foreign_id not in {entry["id"] for entry in trail["items"]}
