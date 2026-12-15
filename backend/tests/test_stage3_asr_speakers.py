"""Stage 3: ASR provider interface, word timestamps, speaker batch
rename/merge, low-confidence-first review queue."""
import json
from datetime import datetime, timezone

import httpx
import pytest
from sqlalchemy import select

from app.asr import (
    AsrProviderUnavailable,
    DashScopeAsrProvider,
    get_asr_provider,
    normalize_sentence,
    provider_catalog,
)
from app.config import get_settings
from app.database import SessionLocal
from app.models import MeetingAsset, TranscriptSegment
from app.worker import asr_transcribe, create_transcript_version, process


def test_provider_catalog_labels_unverified_skeletons():
    catalog = {item["name"]: item for item in provider_catalog()}
    assert catalog["dashscope"] == {
        "name": "dashscope", "verified": True, "status": "default"}
    for name in ("funasr", "whisperx"):
        assert catalog[name]["verified"] is False
        assert catalog[name]["status"] == "skeleton_unverified"
    assert isinstance(get_asr_provider(), DashScopeAsrProvider)
    with pytest.raises(AsrProviderUnavailable):
        get_asr_provider("nope")


def test_unverified_provider_fails_closed_with_label(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "asr_provider", "funasr")
    with SessionLocal() as db:
        asset = MeetingAsset(meeting_id=1, file_name="a.wav", media_type="audio/wav",
                             size_bytes=1, sha256="0" * 64, storage_path="a.wav", kind="audio")
        with pytest.raises(AsrProviderUnavailable, match="未实测"):
            asr_transcribe(db, asset)


def test_normalize_sentence_words_and_confidence():
    sentence = {
        "begin_time": 1000, "end_time": 3000, "speaker_id": 2, "text": "确认上线",
        "words": [
            {"text": "确认", "begin_time": 1000, "end_time": 1800, "confidence": 0.9},
            {"text": "上线", "begin_time": 1800, "end_time": 3000, "confidence": 0.7},
            {"text": "", "begin_time": 0, "end_time": 1},
        ],
    }
    segment = normalize_sentence(sentence, offset_ms=60000)
    assert segment["speaker_label"] == "speaker-2"
    assert segment["start_ms"] == 61000
    assert [w["text"] for w in segment["words"]] == ["确认", "上线"]
    assert segment["words"][0]["start_ms"] == 61000
    assert segment["confidence"] == 0.8  # mean of word confidences
    bare = normalize_sentence({"begin_time": 0, "end_time": 5, "text": "x"})
    assert bare["words"] == [] and bare["confidence"] is None  # unknown, not invented


def test_dashscope_provider_end_to_end_with_words(client, auth, monkeypatch):
    monkeypatch.setattr(get_settings(), "llm_api_key", "local-test-placeholder")
    meeting_id = client.post("/meetings", headers=auth, json={
        "title": "ASR词级时间戳", "starts_at": datetime.now(timezone.utc).isoformat(),
    }).json()["id"]
    calls = []

    def post(url, **kwargs):
        calls.append(url)
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"output": {"task_id": "t1"}})

    def get(url, **kwargs):
        if "/tasks/" in url:
            return httpx.Response(200, request=httpx.Request("GET", url), json={
                "output": {"task_status": "SUCCEEDED", "results": [
                    {"transcription_url": "https://dashscope.aliyuncs.com/result.json"}]}})
        return httpx.Response(200, request=httpx.Request("GET", url), json={
            "transcripts": [{"sentences": [{
                "begin_time": 0, "end_time": 2000, "speaker_id": 0, "text": "确认上线。",
                "confidence": 0.62,
                "words": [{"text": "确认", "begin_time": 0, "end_time": 900, "confidence": 0.6},
                          {"text": "上线", "begin_time": 900, "end_time": 2000, "confidence": 0.64}],
            }]}]})

    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(httpx, "get", get)
    with SessionLocal() as db:
        asset = MeetingAsset(meeting_id=meeting_id, file_name="a.wav", media_type="audio/wav",
                             size_bytes=1, sha256="1" * 64, storage_path="a.wav", kind="audio")
        db.add(asset); db.commit(); db.refresh(asset)
        segments = asr_transcribe(db, asset)
        assert segments[0]["confidence"] == 0.62
        assert len(segments[0]["words"]) == 2
        version = create_transcript_version(db, meeting_id, segments, source_asset_id=asset.id)
        db.commit()
    transcript = client.get(f"/meetings/{meeting_id}/transcript", headers=auth).json()
    item = transcript["items"][0]
    assert item["confidence"] == 0.62
    assert item["words"][1] == {"text": "上线", "start_ms": 900, "end_ms": 2000, "confidence": 0.64}
    assert version == 1


def _meeting_with_segments(client, auth):
    meeting_id = client.post("/meetings", headers=auth, json={
        "title": "说话人审核", "starts_at": datetime.now(timezone.utc).isoformat(),
        "participants": ["林澄", "周岚"],
    }).json()["id"]
    segments = [
        {"start_ms": 0, "end_ms": 1000, "speaker_label": "speaker-0", "speaker_name": None,
         "text": "低置信片段。", "words": [{"text": "低置信", "start_ms": 0, "end_ms": 500}],
         "confidence": 0.41},
        {"start_ms": 1000, "end_ms": 2000, "speaker_label": "speaker-1", "speaker_name": None,
         "text": "中置信片段。", "words": [], "confidence": 0.75},
        {"start_ms": 2000, "end_ms": 3000, "speaker_label": "speaker-0", "speaker_name": None,
         "text": "未知置信片段。", "words": [], "confidence": None},
        {"start_ms": 3000, "end_ms": 4000, "speaker_label": "speaker-2", "speaker_name": "林澄",
         "text": "高置信已命名。", "words": [], "confidence": 0.97},
    ]
    with SessionLocal() as db:
        create_transcript_version(db, meeting_id, segments)
        db.commit()
    return meeting_id


def test_review_queue_low_confidence_first(client, auth):
    meeting_id = _meeting_with_segments(client, auth)
    queue = client.get(f"/meetings/{meeting_id}/review-queue", headers=auth).json()
    assert [item["confidence"] for item in queue["items"]] == [0.41, 0.75, None]
    assert queue["items"][0]["reasons"] == ["low_confidence", "unnamed_speaker"]
    assert queue["items"][0]["priority_rank"] == 1
    assert queue["total"] == 3 and queue["low_confidence"] == 2
    assert queue["unknown_confidence"] == 1


def test_batch_rename_and_merge_create_single_versions(client, auth):
    meeting_id = _meeting_with_segments(client, auth)
    renamed = client.post(f"/meetings/{meeting_id}/speakers/rename", headers=auth, json={
        "renames": [{"speaker_label": "speaker-0", "speaker_name": "周岚"},
                    {"speaker_label": "speaker-1", "speaker_name": "陈舟"}],
    })
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["transcript_version"] == 2
    assert renamed.json()["changed_segments"] == 3
    transcript = client.get(f"/meetings/{meeting_id}/transcript", headers=auth).json()
    names = {item["speaker_label"]: item["speaker_name"] for item in transcript["items"]}
    assert names["speaker-0"] == "周岚" and names["speaker-1"] == "陈舟"
    # words/confidence survive the rename version
    assert transcript["items"][0]["words"] and transcript["items"][0]["confidence"] == 0.41
    # historical version untouched (evidence still resolves to original)
    old = client.get(f"/meetings/{meeting_id}/transcript?version=1", headers=auth).json()
    assert old["items"][0]["speaker_name"] is None

    merged = client.post(f"/meetings/{meeting_id}/speakers/merge", headers=auth, json={
        "source_labels": ["speaker-0", "speaker-1"], "target_label": "speaker-0",
        "speaker_name": "周岚",
    })
    assert merged.status_code == 200, merged.text
    assert merged.json()["transcript_version"] == 3
    transcript = client.get(f"/meetings/{meeting_id}/transcript", headers=auth).json()
    labels = [item["speaker_label"] for item in transcript["items"]]
    assert labels == ["speaker-0", "speaker-0", "speaker-0", "speaker-2"]


def test_rename_merge_validation(client, auth):
    meeting_id = _meeting_with_segments(client, auth)
    assert client.post(f"/meetings/{meeting_id}/speakers/rename", headers=auth, json={
        "renames": [{"speaker_label": "ghost", "speaker_name": "x"}]}).status_code == 422
    assert client.post(f"/meetings/{meeting_id}/speakers/merge", headers=auth, json={
        "source_labels": ["speaker-0"], "target_label": "speaker-0"}).status_code == 422
    assert client.post(f"/meetings/{meeting_id}/speakers/merge", headers=auth, json={
        "source_labels": ["speaker-0", "ghost"], "target_label": "speaker-0"}).status_code == 422
    # no version was created by the rejected calls
    transcript = client.get(f"/meetings/{meeting_id}/transcript", headers=auth).json()
    assert transcript["version"] == 1


def test_migration_adds_word_columns_to_legacy_table(tmp_path):
    from sqlalchemy import create_engine, inspect, text
    from app.database import apply_migrations

    engine = create_engine(f"sqlite:///{tmp_path}/legacy.db")
    with engine.begin() as connection:
        connection.execute(text(
            "CREATE TABLE mt_transcript_segment (id INTEGER PRIMARY KEY, meeting_id INTEGER,"
            " ordinal INTEGER, start_ms INTEGER, end_ms INTEGER, text TEXT)"))
        connection.execute(text(
            "INSERT INTO mt_transcript_segment VALUES (1, 1, 1, 0, 1000, '旧片段')"))
    apply_migrations(engine)
    columns = {c["name"] for c in inspect(engine).get_columns("mt_transcript_segment")}
    assert {"words_json", "confidence", "version", "is_current"} <= columns
    with engine.connect() as connection:
        row = connection.execute(text(
            "SELECT words_json, confidence FROM mt_transcript_segment WHERE id=1")).one()
    assert row[0] == "[]" and row[1] is None


def test_migration_backfills_null_words_json(tmp_path):
    """MySQL forbids DEFAULT on TEXT (1101): column is added nullable,
    backfilled, then tightened. A pre-existing nullable column with NULL
    rows (partial/legacy state) must be backfilled idempotently."""
    from sqlalchemy import create_engine, text
    from app.database import _MIGRATION_COLUMNS, apply_migrations

    assert "words_json" not in _MIGRATION_COLUMNS["mt_transcript_segment"]
    engine = create_engine(f"sqlite:///{tmp_path}/legacy2.db")
    with engine.begin() as connection:
        connection.execute(text(
            "CREATE TABLE mt_transcript_segment (id INTEGER PRIMARY KEY, meeting_id INTEGER,"
            " ordinal INTEGER, start_ms INTEGER, end_ms INTEGER, text TEXT, words_json TEXT)"))
        connection.execute(text(
            "INSERT INTO mt_transcript_segment VALUES (1, 1, 1, 0, 1000, '旧片段', NULL)"))
        connection.execute(text(
            "INSERT INTO mt_transcript_segment VALUES (2, 1, 2, 1000, 2000, '新片段', '[1]')"))
    apply_migrations(engine)
    apply_migrations(engine)  # idempotent
    with engine.connect() as connection:
        rows = connection.execute(text(
            "SELECT words_json FROM mt_transcript_segment ORDER BY id")).fetchall()
    assert [row[0] for row in rows] == ["[]", "[1]"]
