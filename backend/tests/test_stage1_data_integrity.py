"""Stage 1 data integrity: transcript versions, SRT/VTT, worker leases."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError

from app.database import SessionLocal, apply_migrations
from app.models import AgentRun, Job, MinutesVersion, TranscriptSegment, User, utcnow
from app.worker import claim_next_job, parse_text_transcript, process, recover_stale_jobs, renew_lease


def _meeting_with_transcript(client, auth, text_body="[00:01] 林澄：确认首发范围。\n[00:20] 周岚：我负责周五前完成检查。"):
    meeting_id = client.post(
        "/meetings",
        headers=auth,
        json={"title": "阶段1测试", "starts_at": datetime.now(timezone.utc).isoformat(),
              "participants": ["林澄", "周岚"]},
    ).json()["id"]
    client.post(
        f"/meetings/{meeting_id}/assets", headers=auth,
        files={"file": ("meeting.txt", text_body, "text/plain")},
    )
    job_id = client.post(f"/meetings/{meeting_id}/transcription", headers=auth).json()["id"]
    process(job_id)
    return meeting_id


def test_srt_and_vtt_parse_real_cues(tmp_path: Path):
    srt = tmp_path / "meeting.srt"
    srt.write_text(
        "1\n00:00:01,000 --> 00:00:04,500\n林澄：确认首发范围。\n\n"
        "2\n00:00:05,000 --> 00:00:08,000\n周岚：我负责检查。\n第二行补充。\n\n"
        "3\n00:99:00,000 --> 00:99:05,000\n无效时钟应跳过。\n\n"
        "4\n00:00:10,000 --> 00:00:09,000\n结束早于开始应跳过。\n",
        encoding="utf-8",
    )
    segments = parse_text_transcript(srt)
    assert len(segments) == 2
    assert segments[0] == {
        "start_ms": 1000, "end_ms": 4500, "speaker_label": "speaker-0",
        "speaker_name": "林澄", "text": "确认首发范围。",
    }
    assert segments[1]["text"] == "我负责检查。 第二行补充。"
    assert segments[1]["speaker_label"] == "speaker-1"

    vtt = tmp_path / "meeting.vtt"
    vtt.write_text(
        "WEBVTT - 会议\n\nNOTE 这是注释\n\nSTYLE\n::cue { color: white }\n\n"
        "cue-1\n00:01.500 --> 00:04.000 align:start position:0%\n<v 林澄>确认<b>首发</b>范围。</v>\n\n"
        "00:01:05.000 --> 00:01:08.250\n周岚：我负责检查。\n",
        encoding="utf-8",
    )
    segments = parse_text_transcript(vtt)
    assert len(segments) == 2
    assert segments[0]["start_ms"] == 1500 and segments[0]["end_ms"] == 4000
    assert segments[0]["speaker_name"] == "林澄"
    assert segments[0]["text"] == "确认首发范围。"
    assert segments[1]["start_ms"] == 65000


def test_srt_vtt_upload_and_transcribe_end_to_end(client: TestClient, auth):
    meeting_id = client.post(
        "/meetings", headers=auth,
        json={"title": "字幕导入", "starts_at": datetime.now(timezone.utc).isoformat()},
    ).json()["id"]
    upload = client.post(
        f"/meetings/{meeting_id}/assets", headers=auth,
        files={"file": ("meeting.srt",
                        "1\n00:00:01,000 --> 00:00:04,000\n林澄：确认字幕导入。\n",
                        "application/x-subrip")},
    )
    assert upload.status_code == 201, upload.text
    job_id = client.post(f"/meetings/{meeting_id}/transcription", headers=auth).json()["id"]
    process(job_id)
    transcript = client.get(f"/meetings/{meeting_id}/transcript", headers=auth).json()
    assert transcript["total"] == 1
    assert transcript["version"] == 1
    assert transcript["items"][0]["text"] == "确认字幕导入。"


def test_upload_magic_bytes_and_pdf_transcription_fail_closed(client: TestClient, auth):
    meeting_id = client.post(
        "/meetings", headers=auth,
        json={"title": "文件校验", "starts_at": datetime.now(timezone.utc).isoformat()},
    ).json()["id"]
    fake_pdf = client.post(
        f"/meetings/{meeting_id}/assets", headers=auth,
        files={"file": ("fake.pdf", b"not a pdf at all", "application/pdf")},
    )
    assert fake_pdf.status_code == 415
    real_pdf = client.post(
        f"/meetings/{meeting_id}/assets", headers=auth,
        files={"file": ("doc.pdf", b"%PDF-1.7\n%fake-body", "application/pdf")},
    )
    assert real_pdf.status_code == 201
    queued = client.post(
        f"/meetings/{meeting_id}/transcription?asset_id={real_pdf.json()['id']}", headers=auth
    )
    assert queued.status_code == 422
    assert "PDF" in queued.json()["detail"]


def test_retranscription_keeps_old_evidence_citable(client: TestClient, auth):
    meeting_id = _meeting_with_transcript(client, auth)
    first = client.get(f"/meetings/{meeting_id}/transcript", headers=auth).json()
    old_ids = [item["id"] for item in first["items"]]
    assert first["version"] == 1

    # Generate minutes citing v1 segments, then re-transcribe different text.
    process(client.post(f"/meetings/{meeting_id}/minutes/generate", headers=auth).json()["id"])
    client.post(
        f"/meetings/{meeting_id}/assets", headers=auth,
        files={"file": ("v2.txt", "[00:01] 林澄：范围改为二期。", "text/plain")},
    )
    process(client.post(f"/meetings/{meeting_id}/transcription", headers=auth).json()["id"])

    current = client.get(f"/meetings/{meeting_id}/transcript", headers=auth).json()
    assert current["version"] == 2
    assert [item["text"] for item in current["items"]] == ["范围改为二期。"]
    assert current["versions"] == [
        {"version": 1, "segment_count": 2, "is_current": False},
        {"version": 2, "segment_count": 1, "is_current": True},
    ]
    historical = client.get(f"/meetings/{meeting_id}/transcript?version=1", headers=auth).json()
    assert [item["id"] for item in historical["items"]] == old_ids
    # Minutes evidence still resolves to the v1 wording.
    minutes = client.get(f"/meetings/{meeting_id}/minutes", headers=auth).json()["current"]
    assert minutes["evidence"]
    assert {item["version"] for item in minutes["evidence"]} == {1}
    assert client.get(f"/meetings/{meeting_id}/transcript?version=99", headers=auth).status_code == 404


def test_segment_edit_creates_new_version(client: TestClient, auth):
    meeting_id = _meeting_with_transcript(client, auth)
    segment = client.get(f"/meetings/{meeting_id}/transcript", headers=auth).json()["items"][0]
    updated = client.patch(
        f"/transcript-segments/{segment['id']}", headers=auth,
        json={"text": "确认首发范围（已校对）。"},
    )
    assert updated.status_code == 200
    assert updated.json()["version"] == 2
    assert updated.json()["id"] != segment["id"]
    historical = client.get(f"/meetings/{meeting_id}/transcript?version=1", headers=auth).json()
    assert historical["items"][0]["text"] == "确认首发范围。"
    # Editing via the historical ID edits the current counterpart, not history.
    again = client.patch(
        f"/transcript-segments/{segment['id']}", headers=auth, json={"speaker_name": "林澄（主持）"}
    )
    assert again.status_code == 200
    assert again.json()["version"] == 3
    assert again.json()["text"] == "确认首发范围（已校对）。"
    assert again.json()["speaker_name"] == "林澄（主持）"


def test_approval_payload_has_full_text_diff_and_evidence(client: TestClient, auth):
    meeting_id = _meeting_with_transcript(client, auth)
    process(client.post(f"/meetings/{meeting_id}/minutes/generate", headers=auth).json()["id"])
    run = client.post(f"/meetings/{meeting_id}/review-runs", headers=auth).json()
    with SessionLocal() as db:
        job_id = db.scalar(select(Job.id).where(Job.run_id == run["id"]))
    process(job_id)
    payload = client.get(f"/review-runs/{run['id']}", headers=auth).json()
    assert payload["status"] == "waiting_human"
    assert payload["revised"]["summary"]
    assert payload["source"]["summary"]
    assert set(payload["diff"]) >= {"summary_changed", "topics", "decisions", "action_items"}
    assert payload["evidence"], "approval page needs original evidence wording"
    assert all(item["text"] for item in payload["evidence"])


def test_worker_lease_renewal_recovery_and_fencing(client: TestClient, auth):
    meeting_id = _meeting_with_transcript(client, auth)
    with SessionLocal() as db:
        owner_id = db.scalar(select(User.id).where(User.username == "demo"))
        version = MinutesVersion(
            meeting_id=meeting_id, version=99, status="draft", content_json="{}", created_by=owner_id
        )
        db.add(version)
        db.flush()
        run = AgentRun(meeting_id=meeting_id, minutes_version_id=version.id, status="running")
        db.add(run)
        db.flush()
        job = Job(
            kind="agent_review", status="queued", meeting_id=meeting_id, run_id=run.id,
            idempotency_key="lease-test", attempt=1,
        )
        db.add(job)
        db.commit()
        job_id, run_id = job.id, run.id

    with SessionLocal() as db:
        assert claim_next_job(db, lease_owner="worker-a") == job_id
        claimed = db.get(Job, job_id)
        assert claimed.lease_owner == "worker-a"
        assert claimed.lease_expires_at > utcnow()
        first_deadline = claimed.lease_expires_at
        # Only the owner can renew.
        assert renew_lease(db, job_id, "worker-b") is False
        assert renew_lease(db, job_id, "worker-a") is True
        db.refresh(claimed)
        assert claimed.lease_expires_at >= first_deadline
        # A live lease is not recovered.
        assert recover_stale_jobs(db) == 0
        # Expire the lease: periodic recovery requeues and syncs the run.
        claimed.lease_expires_at = utcnow() - timedelta(seconds=1)
        db.commit()
        assert recover_stale_jobs(db) == 1
        db.refresh(claimed)
        assert claimed.status == "queued"
        assert claimed.lease_owner == "" and claimed.lease_expires_at is None
        assert db.get(AgentRun, run_id).status == "queued"

    # Fencing: a job owned by another worker is not processed by this one.
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        job.status = "running"
        job.lease_owner = "worker-b"
        job.lease_expires_at = utcnow() + timedelta(minutes=5)
        attempt_before = job.attempt
        db.commit()
    process(job_id, lease_owner="worker-a")
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        assert job.attempt == attempt_before
        assert job.lease_owner == "worker-b"


def test_unique_constraints_reject_duplicates(client: TestClient, auth):
    meeting_id = _meeting_with_transcript(client, auth)
    with SessionLocal() as db:
        owner_id = db.scalar(select(User.id).where(User.username == "demo"))
        db.add(MinutesVersion(meeting_id=meeting_id, version=1, status="draft",
                              content_json="{}", created_by=owner_id))
        db.commit()
        db.add(MinutesVersion(meeting_id=meeting_id, version=1, status="draft",
                              content_json="{}", created_by=owner_id))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()
        segment = db.scalar(select(TranscriptSegment).where(
            TranscriptSegment.meeting_id == meeting_id, TranscriptSegment.is_current.is_(True)))
        db.add(TranscriptSegment(
            meeting_id=meeting_id, version=segment.version, ordinal=segment.ordinal,
            start_ms=0, end_ms=1, text="重复片段",
        ))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()


def test_migration_upgrades_legacy_schema(tmp_path: Path):
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    with engine.begin() as connection:
        connection.execute(text(
            "CREATE TABLE mt_job (id INTEGER PRIMARY KEY, status VARCHAR(24), heartbeat_at DATETIME)"
        ))
        connection.execute(text(
            "CREATE TABLE mt_transcript_segment (id INTEGER PRIMARY KEY, meeting_id INTEGER, "
            "ordinal INTEGER, start_ms INTEGER, end_ms INTEGER, text TEXT)"
        ))
        connection.execute(text(
            "CREATE TABLE mt_minutes_version (id INTEGER PRIMARY KEY, meeting_id INTEGER, version INTEGER)"
        ))
        connection.execute(text(
            "CREATE TABLE mt_agent_step (id INTEGER PRIMARY KEY, run_id INTEGER, sequence INTEGER)"
        ))
        connection.execute(text(
            "INSERT INTO mt_transcript_segment VALUES (1, 1, 1, 0, 1000, '旧片段')"
        ))
    apply_migrations(engine)
    apply_migrations(engine)  # idempotent
    with engine.connect() as connection:
        row = connection.execute(text(
            "SELECT version, is_current FROM mt_transcript_segment WHERE id = 1"
        )).one()
        assert row == (1, 1)
        from app.database import SCHEMA_VERSION
        assert connection.execute(text("SELECT MAX(version) FROM mt_schema_version")).scalar() == SCHEMA_VERSION
        indexes = {r[0] for r in connection.execute(text(
            "SELECT name FROM sqlite_master WHERE type = 'index'"
        ))}
        assert "uq_mt_segment_meeting_version_ordinal" in indexes
        assert "uq_mt_minutes_meeting_version" in indexes


def test_migration_fails_closed_on_duplicate_legacy_rows(tmp_path: Path):
    engine = create_engine(f"sqlite:///{tmp_path / 'dup.db'}")
    with engine.begin() as connection:
        connection.execute(text(
            "CREATE TABLE mt_minutes_version (id INTEGER PRIMARY KEY, meeting_id INTEGER, version INTEGER)"
        ))
        connection.execute(text("INSERT INTO mt_minutes_version VALUES (1, 1, 1), (2, 1, 1)"))
    with pytest.raises(RuntimeError, match="重复"):
        apply_migrations(engine)
