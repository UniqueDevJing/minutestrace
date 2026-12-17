import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
import httpx
import pytest
from sqlalchemy import select
from app.database import SessionLocal
from app.models import AiCallLog
from app.ai import QwenClient
from app.config import get_settings


def test_identical_audio_chunks_keep_meeting_ownership(client, tmp_path, monkeypatch):
    from app import worker
    from app.models import Meeting, MeetingAsset

    meetings = []
    with SessionLocal() as db:
        for index in range(2):
            meeting = Meeting(title=f'分片归属 {index}', owner_id=1, starts_at=datetime.now(timezone.utc))
            db.add(meeting)
            db.flush()
            source = tmp_path / f'source-{index}.wav'
            source.write_bytes(bytes([index]))
            asset = MeetingAsset(meeting_id=meeting.id, file_name=source.name, media_type='audio/wav',
                                 size_bytes=1, sha256=f'source-{index}', storage_path=str(source), kind='audio')
            db.add(asset)
            db.flush()
            meetings.append((meeting.id, asset.id))
        db.commit()

    monkeypatch.setattr(worker, '_probe_duration_ms', lambda _: 2400000)

    def make_chunks(command, **_):
        directory = Path(command[-1]).parent
        directory.mkdir(parents=True, exist_ok=True)
        for index in range(2):
            (directory / f'part-{index:03d}.wav').write_bytes(f'same-{index}'.encode())

    monkeypatch.setattr(worker.subprocess, 'run', make_chunks)
    with SessionLocal() as db:
        for meeting_id, asset_id in meetings:
            chunks = worker.split_audio_assets(db, db.get(MeetingAsset, asset_id))
            assert [chunk.meeting_id for chunk, _ in chunks] == [meeting_id, meeting_id]


def test_failed_worker_rolls_back_partial_writes_and_exhausts_retries(client, auth, monkeypatch):
    from app import worker
    from app.models import Meeting, Job
    meeting_id = client.post('/meetings', headers=auth, json={
        'title':'事务恢复测试', 'starts_at':datetime.now(timezone.utc).isoformat()
    }).json()['id']
    with SessionLocal() as db:
        job = Job(kind='transcription', meeting_id=meeting_id, status='queued',
                  idempotency_key='rollback-worker')
        db.add(job); db.commit(); job_id=job.id
    def fail_after_write(db, job):
        db.get(Meeting, meeting_id).title='不应提交的半成品'
        db.flush()
        raise RuntimeError('injected partial-write failure')
    monkeypatch.setattr(worker, 'transcribe_job', fail_after_write)
    for _ in range(get_settings().job_max_attempts + 1):
        worker.process(job_id)
    with SessionLocal() as db:
        job=db.get(Job, job_id)
        assert job.status == 'dead_letter'
        assert job.attempt == get_settings().job_max_attempts
        assert 'injected' in job.error
        assert db.get(Meeting, meeting_id).title == '事务恢复测试'


@pytest.mark.parametrize('failure', ['timeout', '429', 'invalid_json'])
def test_asr_failure_is_logged_without_partial_segments(client, auth, monkeypatch, failure):
    from app.worker import asr_transcribe
    from app.models import MeetingAsset, TranscriptSegment
    monkeypatch.setattr(get_settings(), 'llm_api_key', 'local-test-placeholder')
    meeting_id=client.post('/meetings', headers=auth, json={
        'title':'ASR故障注入', 'starts_at':datetime.now(timezone.utc).isoformat()
    }).json()['id']
    def post(*args, **kwargs):
        if failure == 'timeout': raise httpx.ReadTimeout('injected ASR timeout')
        return httpx.Response(429 if failure == '429' else 200,
                              request=httpx.Request('POST','http://localhost/asr'), json={})
    monkeypatch.setattr(httpx, 'post', post)
    with SessionLocal() as db:
        asset=MeetingAsset(id=999, meeting_id=meeting_id, file_name='test.wav',
                           media_type='audio/wav', size_bytes=44, sha256='0'*64,
                           storage_path='test.wav', kind='audio')
        with pytest.raises(Exception):
            asr_transcribe(db, asset)
        log=db.scalar(select(AiCallLog).order_by(AiCallLog.id.desc()))
        assert log.purpose == 'transcription' and not log.success and log.error
        assert db.scalar(select(TranscriptSegment).where(TranscriptSegment.meeting_id==meeting_id)) is None


def test_separate_worker_process_handles_real_queued_text_job(client, auth):
    meeting = client.post('/meetings', headers=auth, json={'title':'独立进程转写测试','starts_at':datetime.now(timezone.utc).isoformat()}).json()['id']
    assert client.post(f'/meetings/{meeting}/assets', headers=auth,
                       files={'file':('worker.txt','[00:01] 张三：确认发布。','text/plain')}).status_code == 201
    job = client.post(f'/meetings/{meeting}/transcription', headers=auth).json()['id']
    command = [sys.executable, '-c', f'from app.worker import process; process({job})']
    for _ in range(2):
        result = subprocess.run(command, cwd=Path(__file__).parents[1], capture_output=True, timeout=40)
        assert result.returncode == 0, result.stderr.decode(errors='replace')[-500:]
    transcript = client.get(f'/meetings/{meeting}/transcript', headers=auth).json()
    assert transcript['total'] == 1
    assert transcript['items'][0]['text'] == '确认发布。'


@pytest.mark.parametrize('failure', ['timeout','429','invalid_json'])
def test_provider_outage_is_logged_and_returns_fallback(client, monkeypatch, failure):
    monkeypatch.setattr(get_settings(), 'llm_api_key', 'local-test-placeholder')
    calls=[]
    def post(*args, **kwargs):
        calls.append(1)
        if failure == 'timeout': raise httpx.ReadTimeout('injected timeout')
        request=httpx.Request('POST','http://localhost/test')
        if failure == '429': return httpx.Response(429,request=request)
        return httpx.Response(200,request=request,json={'choices':[{'message':{'content':'{invalid}'}}]})
    monkeypatch.setattr(httpx, 'post', post)
    with SessionLocal() as db:
        assert QwenClient(db).json_call('minutes_generation','system','test') is None
        log=db.scalar(select(AiCallLog).order_by(AiCallLog.id.desc()))
        assert log is not None and log.success is False and log.error
        assert len(calls) == 1  # 重试由有上限的任务层负责，不在供应商调用内无限重试。


def test_malformed_review_payload_is_not_treated_as_empty_success(client, monkeypatch):
    monkeypatch.setattr(get_settings(), 'llm_api_key', 'local-test-placeholder')
    request = httpx.Request('POST', 'http://localhost/test')
    monkeypatch.setattr(
        httpx,
        'post',
        lambda *args, **kwargs: httpx.Response(
            200,
            request=request,
            json={'choices': [{'message': {'content': '{"wrong": []}'}}]},
        ),
    )
    with SessionLocal() as db:
        client_instance = QwenClient(db)
        assert client_instance.review_minutes({}, []) == []
        assert client_instance.last_call_status == 'failed'
