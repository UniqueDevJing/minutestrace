from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app import worker
from app.application.authorization import hash_password
from app.database import SessionLocal, init_db
from app.models import Job, JobEffect, Meeting, MeetingAsset, MinutesVersion, TranscriptSegment, User, utcnow


@pytest.fixture(autouse=True)
def _ensure_tables():
    init_db()


def _seed_user_and_meeting(db, username: str, workspace_id: int = 1):
    user = User(
        username=username,
        display_name=username,
        role="member",
        workspace_id=workspace_id,
        password_hash=hash_password("Pass1234!"),
    )
    db.add(user)
    db.flush()
    meeting = Meeting(
        workspace_id=workspace_id,
        title=f"{username}-meeting",
        owner_id=user.id,
        starts_at=utcnow(),
        participants_json='["张三"]',
    )
    db.add(meeting)
    db.flush()
    return user, meeting


def test_delayed_retry_available_at_and_dead_letter(tmp_path: Path):
    with SessionLocal() as db:
        _, meeting = _seed_user_and_meeting(db, "p57_retry_user")
        job = worker.create_job(db, "transcription", meeting.id, f"p57-retry-{meeting.id}", asset_id=None)
        job.max_attempts = 2
        job.available_at = utcnow() + timedelta(minutes=5)
        db.commit()
        job_id = job.id

    with SessionLocal() as db:
        assert worker.claim_next_job(db, lease_owner="w1") is None

    with SessionLocal() as db:
        j = db.get(Job, job_id)
        j.available_at = utcnow() - timedelta(seconds=1)
        db.commit()

    with SessionLocal() as db:
        claimed = worker.claim_next_job(db, lease_owner="w1")
        assert claimed == job_id

    # Attempt 1 fails (missing asset) -> requeued with future available_at
    worker.process(job_id, lease_owner="w1")
    with SessionLocal() as db:
        j = db.get(Job, job_id)
        assert j.status == "queued"
        assert j.attempt == 1
        assert j.available_at is not None and j.available_at > utcnow()
        j.available_at = utcnow() - timedelta(seconds=1)
        db.commit()

    # Attempt 2 fails -> exhausted -> dead_letter
    worker.process(job_id, lease_owner="w1")
    with SessionLocal() as db:
        j = db.get(Job, job_id)
        assert j.status == "dead_letter"
        assert j.dead_lettered_at is not None


def test_dead_letter_endpoint_is_workspace_scoped(client):
    with SessionLocal() as db:
        u1, m1 = _seed_user_and_meeting(db, "p57_dlq_u1", workspace_id=1)
        _, m2 = _seed_user_and_meeting(db, "p57_dlq_u2", workspace_id=2)
        j1 = worker.create_job(db, "transcription", m1.id, f"p57-dlq-1-{m1.id}")
        j1.status = "dead_letter"
        j1.dead_lettered_at = utcnow()
        j2 = worker.create_job(db, "transcription", m2.id, f"p57-dlq-2-{m2.id}")
        j2.status = "dead_letter"
        j2.dead_lettered_at = utcnow()
        db.commit()
        j1_id, j2_id = j1.id, j2.id

    login = client.post("/auth/login", json={"username": "p57_dlq_u1", "password": "Pass1234!"})
    assert login.status_code == 200
    token = login.json()["token"]
    resp = client.get("/meeting-center/dead-letters", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    ids = {item["id"] for item in resp.json()["items"]}
    assert j1_id in ids
    assert j2_id not in ids


def test_job_effect_idempotency_after_worker_kill(tmp_path: Path):
    transcript_file = tmp_path / "notes.txt"
    transcript_file.write_text("[00:01] 张三：决定下周上线检索功能。\n", encoding="utf-8")

    with SessionLocal() as db:
        user, meeting = _seed_user_and_meeting(db, "p57_effect_user")
        asset = MeetingAsset(
            workspace_id=1,
            meeting_id=meeting.id,
            file_name="notes.txt",
            media_type="text/plain",
            sha256=f"sha-{meeting.id}",
            storage_path=str(transcript_file),
            size_bytes=transcript_file.stat().st_size,
            kind="transcript",
        )
        db.add(asset)
        db.flush()
        job = worker.create_job(db, "transcription", meeting.id, f"p57-effect-{meeting.id}", asset_id=asset.id)
        db.commit()
        job_id, meeting_id = job.id, meeting.id

    # First run records transcript_version effect, then simulate worker crash before job marked succeeded
    with SessionLocal() as db:
        j = db.get(Job, job_id)
        j.status = "running"
        j.attempt = 1
        j.lease_owner = "dead-worker"
        j.lease_expires_at = utcnow() - timedelta(seconds=10)
        worker.transcribe_job(db, j)
        j.status = "running"  # simulate kill before status=succeeded commit
        db.commit()

    # Stale lease recovery requeues the job
    with SessionLocal() as db:
        assert worker.recover_stale_jobs(db) >= 1
        j = db.get(Job, job_id)
        j.available_at = utcnow() - timedelta(seconds=1)
        db.commit()

    # Re-deliver to a new worker -> must NOT create a second transcript version
    worker.process(job_id, lease_owner="w2")
    with SessionLocal() as db:
        j = db.get(Job, job_id)
        assert j.status == "succeeded"
        versions = db.scalar(
            select(func.count(func.distinct(TranscriptSegment.version))).where(
                TranscriptSegment.meeting_id == meeting_id
            )
        )
        assert versions == 1
        effects = db.scalar(select(func.count(JobEffect.id)).where(JobEffect.job_id == job_id))
        assert effects == 1
        # Duplicate effect insertion is rejected by unique constraint
        assert worker.record_job_effect(db, j, "transcript_version", {"duplicate": True}) is False


def test_minutes_job_effect_idempotency(tmp_path: Path):
    with SessionLocal() as db:
        _, meeting = _seed_user_and_meeting(db, "p57_min_effect")
        seg = TranscriptSegment(
            workspace_id=1,
            meeting_id=meeting.id,
            version=1,
            is_current=True,
            ordinal=1,
            start_ms=0,
            end_ms=2000,
            speaker_label="speaker-0",
            speaker_name="张三",
            text="张三负责本周五前完成发布",
            evidence_hash="h1",
        )
        db.add(seg)
        db.flush()
        job = worker.create_job(db, "minutes_generation", meeting.id, f"p57-min-{meeting.id}")
        db.commit()
        job_id, meeting_id = job.id, meeting.id

    worker.process(job_id, lease_owner="w1")
    with SessionLocal() as db:
        j = db.get(Job, job_id)
        j.status = "queued"  # simulate forced re-delivery
        j.available_at = None
        db.commit()

    worker.process(job_id, lease_owner="w2")
    with SessionLocal() as db:
        count = db.scalar(select(func.count(MinutesVersion.id)).where(MinutesVersion.meeting_id == meeting_id))
        assert count == 1


def test_sigterm_graceful_shutdown_stops_claiming():
    try:
        worker.request_shutdown()
        assert worker.is_shutting_down() is True
        with SessionLocal() as db:
            assert worker.claim_next_job(db, lease_owner="w-shut") is None
    finally:
        worker._shutdown_event.clear()
