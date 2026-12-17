from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.asr import AsrProviderUnavailable, get_asr_provider, normalize_sentence, provider_catalog
from app.database import SessionLocal, init_db
from app.models import MeetingAsset


def test_bot_provider_skips_diarization_sets_full_confidence_and_empty_words(tmp_path: Path):
    init_db()
    manifest = tmp_path / "bot_tracks.json"
    manifest.write_text(
        json.dumps(
            {
                "tracks": [
                    {"speaker": "张三", "start_ms": 0, "end_ms": 1800, "text": "本周完成检索上线。"},
                    {"speaker": "李四", "start_ms": 2000, "end_ms": 3500, "text": "收到，我来跟进压测。"},
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    asset = MeetingAsset(
        workspace_id=1,
        meeting_id=1,
        file_name="bot_tracks.json",
        media_type="application/json",
        size_bytes=manifest.stat().st_size,
        sha256="bot-sha-1",
        storage_path=str(manifest),
        kind="audio",
    )

    provider = get_asr_provider("bot")
    assert provider.verified is True
    with SessionLocal() as db:
        segments = provider.transcribe(db, asset, offset_ms=100)

    assert len(segments) == 2
    assert segments[0]["speaker_name"] == "张三"
    assert segments[0]["speaker_label"] == "张三"
    assert segments[0]["start_ms"] == 100
    assert segments[0]["end_ms"] == 1900
    assert segments[0]["confidence"] == 1.0
    assert segments[0]["words"] == []
    assert segments[1]["speaker_name"] == "李四"
    assert segments[1]["confidence"] == 1.0
    assert segments[1]["words"] == []


def test_bot_provider_does_not_leak_confidence_to_other_providers(tmp_path: Path):
    # Unknown confidence on standard sentence normalization must remain None
    seg = normalize_sentence({"begin_time": 0, "end_time": 1000, "text": "普通语音片段"})
    assert seg["confidence"] is None

    empty_asset = MeetingAsset(
        workspace_id=1,
        meeting_id=1,
        file_name="empty.wav",
        media_type="audio/wav",
        size_bytes=0,
        sha256="bot-empty",
        storage_path=str(tmp_path / "missing.json"),
        kind="audio",
    )
    provider = get_asr_provider("bot")
    with SessionLocal() as db:
        with pytest.raises(AsrProviderUnavailable):
            provider.transcribe(db, empty_asset)

    catalog = {item["name"]: item for item in provider_catalog()}
    assert catalog["bot"]["verified"] is True
    assert catalog["bot"]["status"] == "bot_per_speaker"
    assert catalog["funasr"]["verified"] is False
