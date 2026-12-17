import pytest

from app.worker import parse_text_transcript


def test_worker_recovers_stale_jobs_with_bounded_retries(client):
    from datetime import timedelta
    from app.config import get_settings
    from app.database import SessionLocal
    from app.models import Job, utcnow
    from app.worker import recover_stale_jobs
    with SessionLocal() as db:
        stale = utcnow() - timedelta(seconds=get_settings().worker_stale_seconds + 10)
        retry = Job(kind='transcription', status='running', attempt=1, heartbeat_at=stale, idempotency_key='audit-retry')
        exhausted = Job(kind='transcription', status='running', attempt=get_settings().job_max_attempts, heartbeat_at=stale, idempotency_key='audit-exhausted')
        db.add_all([retry, exhausted]); db.commit()
        recover_stale_jobs(db)
        db.refresh(retry); db.refresh(exhausted)
        assert retry.status == 'queued'
        assert exhausted.status == 'dead_letter'


@pytest.mark.parametrize('line', ['[00:60] 张三：确认发布', '[00:99:01] 张三：确认发布', '[00:01:99] 张三：确认发布'])
def test_invalid_timestamp_cannot_become_evidence(tmp_path, line):
    source = tmp_path / 'invalid.txt'
    source.write_text(line, encoding='utf-8')
    assert parse_text_transcript(source) == []


@pytest.mark.parametrize('line,expected', [('[00:00] 张三：开始', 0), ('[01:02:03] 张三：结束', 3723000)])
def test_valid_timestamp_preserves_evidence_time(tmp_path, line, expected):
    source = tmp_path / 'valid.txt'
    source.write_text(line, encoding='utf-8')
    assert parse_text_transcript(source)[0]['start_ms'] == expected


def test_draft_cannot_be_exported_as_final_minutes(client, auth):
    from datetime import datetime, timezone
    from app.worker import process
    meeting = client.post('/meetings', headers=auth, json={
        'title': '审批边界测试', 'starts_at': datetime.now(timezone.utc).isoformat(),
        'participants': ['张三'], 'agenda': '发布确认',
    })
    assert meeting.status_code == 201
    meeting_id = meeting.json()['id']
    upload = client.post(f'/meetings/{meeting_id}/assets', headers=auth,
                         files={'file': ('audit.txt', '[00:01] 张三：我负责周五发布。', 'text/plain')})
    assert upload.status_code == 201
    job = client.post(f'/meetings/{meeting_id}/transcription', headers=auth)
    assert job.status_code == 202
    process(job.json()['id'])
    job = client.post(f'/meetings/{meeting_id}/minutes/generate', headers=auth)
    assert job.status_code == 202
    process(job.json()['id'])
    # 已完成任务被重放时不得追加纪要版本。
    process(job.json()['id'])
    assert len(client.get(f'/meetings/{meeting_id}/minutes', headers=auth).json()['versions']) == 1
    for fmt in ['pdf', 'docx']:
        response = client.get(f'/meetings/{meeting_id}/export?format={fmt}', headers=auth)
        assert response.status_code == 409, '未经审批的草稿不能作为正式纪要导出'
