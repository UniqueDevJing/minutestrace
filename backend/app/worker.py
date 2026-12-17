import hashlib
import hmac
import os
import re
import signal
import socket
import subprocess
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .agent_graph import build_review_graph
from .application.events import record_event
from .ai import QwenClient
from .config import get_settings
from .evidence import (
    chunk_transcript,
    compose_minutes_from_facts,
    dedupe_facts,
    enforce_due_evidence,
    enforce_owner_evidence,
    evidence_metrics,
    fallback_facts,
    sanitize_facts,
)
from .database import SessionLocal, init_db
from .asr import get_asr_provider
from .models import AgentRun, AgentStep, Job, JobEffect, Meeting, MeetingAsset, MinutesVersion, TranscriptSegment, WorkerHeartbeat, utcnow
from .observability.logging import get_logger
from .observability.metrics import (
    observe_job_stage,
    observe_queue_age,
    record_job_outcome,
    set_queue_depth,
)
from .schemas import MinutesContent
from .utils import digest_text, json_dumps, json_loads

logger = get_logger("minutestrace.worker")


TERMINAL_JOBS = {"succeeded", "failed", "cancelled", "dead_letter"}
WORKER_ID = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
_shutdown_event = threading.Event()


def request_shutdown(_signum: int | None = None, _frame: Any = None) -> None:
    """Stop claiming new jobs and exit cleanly once any in-flight job finishes."""
    _shutdown_event.set()


def is_shutting_down() -> bool:
    return _shutdown_event.is_set()


def install_signal_handlers() -> None:
    for sig_name in ("SIGTERM", "SIGINT"):
        sig = getattr(signal, sig_name, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, request_shutdown)
        except (ValueError, OSError):
            pass


def retry_backoff_seconds(attempt: int) -> int:
    base = max(1, int(getattr(get_settings(), "job_retry_base_seconds", 5)))
    return min(300, base * (2 ** max(0, attempt - 1)))


def get_recorded_effect(db: Session, job_id: int, effect_key: str) -> dict[str, Any] | None:
    row = db.scalar(
        select(JobEffect).where(JobEffect.job_id == job_id, JobEffect.effect_key == effect_key)
    )
    if row is None:
        return None
    return json_loads(row.result_json, {})


def record_job_effect(db: Session, job: Job, effect_key: str, result: dict[str, Any]) -> bool:
    effect = JobEffect(
        workspace_id=int(job.workspace_id or 1),
        job_id=job.id,
        effect_key=effect_key,
        result_json=json_dumps(result),
    )
    db.add(effect)
    try:
        db.flush()
        return True
    except IntegrityError:
        db.rollback()
        return False


def sign_asset(asset_id: int, expires: int) -> str:
    secret = get_settings().jwt_secret.encode()
    return hmac.new(secret, f"{asset_id}:{expires}".encode(), hashlib.sha256).hexdigest()


def public_asset_url(asset_id: int) -> str:
    expires = int(time.time()) + 3600
    signature = sign_asset(asset_id, expires)
    return f"{get_settings().public_base_url.rstrip('/')}/assets/public/{asset_id}?expires={expires}&sig={signature}"


def create_job(db: Session, kind: str, meeting_id: int, idempotency_key: str, asset_id: int | None = None, run_id: int | None = None) -> Job:
    existing = db.scalar(select(Job).where(Job.idempotency_key == idempotency_key))
    if existing and existing.status not in {"failed", "cancelled", "dead_letter"}:
        return existing
    if existing:
        limit = int(getattr(existing, "max_attempts", 0) or get_settings().job_max_attempts)
        if existing.attempt >= limit:
            return existing
        existing.status = "queued"
        existing.progress = 0
        existing.error = ""
        existing.lease_owner = ""
        existing.lease_expires_at = None
        existing.available_at = None
        existing.dead_lettered_at = None
        existing.attempt += 1
        existing.updated_at = utcnow()
        db.commit()
        return existing
    # The job inherits the tenant of the meeting it works on, so that a
    # queue query never has to join the meeting back.
    meeting = db.get(Meeting, meeting_id)
    job = Job(
        workspace_id=int(meeting.workspace_id) if meeting is not None else 1,
        kind=kind,
        meeting_id=meeting_id,
        asset_id=asset_id,
        run_id=run_id,
        idempotency_key=idempotency_key,
        max_attempts=get_settings().job_max_attempts,
    )
    db.add(job)
    try:
        db.commit()
    except IntegrityError:
        # Two requests can enqueue the same logical work concurrently. The unique
        # key is the source of truth; return the winner instead of surfacing 500.
        db.rollback()
        existing = db.scalar(select(Job).where(Job.idempotency_key == idempotency_key))
        if existing:
            return existing
        raise
    db.refresh(job)
    return job


def parse_text_transcript(path: Path) -> list[dict[str, Any]]:
    if path.suffix.lower() in {".srt", ".vtt"}:
        return parse_subtitle_transcript(path)
    lines = [line.strip() for line in path.read_text(encoding="utf-8", errors="ignore").splitlines() if line.strip()]
    segments = []
    for line in lines:
        matched = re.match(r"(?:\[(\d{1,2}):(\d{2})(?::(\d{2}))?\]\s*)?(?:([^：:]{1,24})[：:])?\s*(.+)", line)
        if not matched:
            continue
        hours_or_minutes, minutes_or_seconds, seconds, speaker, text = matched.groups()
        # 分秒超出范围不能被归一化为看似有效的证据时间。
        if minutes_or_seconds is not None and int(minutes_or_seconds) >= 60:
            continue
        if seconds is not None and int(seconds) >= 60:
            continue
        # A plain line can be a title, header, or unrelated note. It is not
        # transcript evidence unless it has a timestamp or an explicit speaker
        # delimiter. Keep this fail-closed so downstream minutes never cite
        # unstructured text as if it came from a person speaking.
        if hours_or_minutes is None and speaker is None:
            continue
        segment_index = len(segments)
        if seconds is None:
            start_ms = ((int(hours_or_minutes or 0) * 60) + int(minutes_or_seconds or 0)) * 1000
        else:
            start_ms = ((int(hours_or_minutes or 0) * 3600) + int(minutes_or_seconds or 0) * 60 + int(seconds)) * 1000
        if start_ms == 0 and segment_index:
            start_ms = segment_index * 15000
        segments.append(
            {
                "start_ms": start_ms,
                "end_ms": start_ms + 15000,
                "speaker_label": f"speaker-{segment_index % 3}",
                "speaker_name": speaker,
                "text": text,
            }
        )
    return segments


_CUE_TIME = r"(?:(\d+):)?(\d{1,2}):(\d{2})[,.](\d{1,3})"
_CUE_RANGE = re.compile(rf"^{_CUE_TIME}\s*-->\s*{_CUE_TIME}")


def _cue_ms(hours: str | None, minutes: str, seconds: str, millis: str) -> int | None:
    if int(minutes) >= 60 or int(seconds) >= 60:
        return None
    return ((int(hours or 0) * 3600 + int(minutes) * 60 + int(seconds)) * 1000
            + int(millis.ljust(3, "0")))


def parse_subtitle_transcript(path: Path) -> list[dict[str, Any]]:
    """Parse real SRT/WebVTT cues (index/header/settings/tags/speaker voice).

    Invalid cues (bad clock values, end <= start, empty text) are skipped
    rather than normalised into fake evidence; a file with no valid cue
    yields no segments and the job fails closed upstream.
    """
    raw = path.read_text(encoding="utf-8-sig", errors="ignore")
    blocks = re.split(r"\r?\n\s*\r?\n", raw)
    segments: list[dict[str, Any]] = []
    speaker_labels: dict[str, str] = {}
    for block in blocks:
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if not lines or lines[0].startswith(("WEBVTT", "NOTE", "STYLE", "REGION")):
            continue
        timing_index = next((i for i, line in enumerate(lines) if "-->" in line), None)
        if timing_index is None:
            continue
        matched = _CUE_RANGE.match(lines[timing_index])
        if not matched:
            continue
        start_ms = _cue_ms(*matched.groups()[:4])
        end_ms = _cue_ms(*matched.groups()[4:])
        if start_ms is None or end_ms is None or end_ms <= start_ms:
            continue
        text = " ".join(lines[timing_index + 1:]).strip()
        speaker = None
        voice = re.match(r"<v(?:\.[^>\s]+)?\s+([^>]+)>", text)
        if voice:
            speaker, text = voice.group(1).strip(), text[voice.end():]
        text = re.sub(r"<[^>]+>", "", text).strip()
        if speaker is None:
            named = re.match(r"([^：:]{1,24})[：:]\s*(.+)", text)
            if named:
                speaker, text = named.group(1).strip(), named.group(2).strip()
        if not text:
            continue
        label_key = speaker or "speaker-0"
        if label_key not in speaker_labels:
            speaker_labels[label_key] = f"speaker-{len(speaker_labels)}"
        segments.append({
            "start_ms": start_ms,
            "end_ms": end_ms,
            "speaker_label": speaker_labels[label_key],
            "speaker_name": speaker,
            "text": text,
        })
    return segments


def _probe_duration_ms(path: Path) -> int | None:
    settings = get_settings()
    try:
        result = subprocess.run(
            [settings.ffmpeg_path, "-hide_banner", "-i", str(path)],
            capture_output=True,
            text=True,
            check=False,
            timeout=settings.ffmpeg_timeout_seconds,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    matched = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", result.stderr)
    if not matched:
        return None
    hours, minutes, seconds = matched.groups()
    return int((int(hours) * 3600 + int(minutes) * 60 + float(seconds)) * 1000)


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def split_audio_assets(db: Session, asset: MeetingAsset) -> list[tuple[MeetingAsset, int]]:
    settings = get_settings()
    path = Path(asset.storage_path)
    duration_ms = _probe_duration_ms(path)
    limit_ms = settings.asr_segment_minutes * 60 * 1000
    if not duration_ms or duration_ms <= limit_ms:
        return [(asset, 0)]
    chunk_dir = path.parent / "chunks" / str(asset.id)
    chunk_dir.mkdir(parents=True, exist_ok=True)
    pattern = chunk_dir / "part-%03d.wav"
    try:
        subprocess.run(
            [
                settings.ffmpeg_path,
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-i",
                str(path),
                "-vn",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-c:a",
                "pcm_s16le",
                "-f",
                "segment",
                "-segment_time",
                str(settings.asr_segment_minutes * 60),
                "-reset_timestamps",
                "1",
                str(pattern),
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=settings.ffmpeg_timeout_seconds,
        )
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        # shortcut: if ffmpeg is unavailable, let the provider handle the original file.
        return [(asset, 0)]
    files = sorted(chunk_dir.glob("part-*.wav"))
    if len(files) <= 1:
        return [(asset, 0)]
    chunks: list[tuple[MeetingAsset, int]] = []
    for index, chunk_path in enumerate(files):
        sha256 = _file_sha256(chunk_path)
        chunk = db.scalar(select(MeetingAsset).where(
            MeetingAsset.meeting_id == asset.meeting_id,
            MeetingAsset.sha256 == sha256,
            MeetingAsset.kind == "audio_chunk",
        ))
        if not chunk:
            chunk = MeetingAsset(
                workspace_id=int(asset.workspace_id),
                meeting_id=asset.meeting_id,
                file_name=chunk_path.name,
                media_type="audio/wav",
                size_bytes=chunk_path.stat().st_size,
                sha256=sha256,
                storage_path=str(chunk_path.resolve()),
                kind="audio_chunk",
                metadata_json=json_dumps({"source_asset_id": asset.id, "chunk_index": index}),
            )
            db.add(chunk)
            db.flush()
        chunks.append((chunk, index * limit_ms))
    db.commit()
    return chunks


def asr_transcribe(db: Session, asset: MeetingAsset, offset_ms: int = 0) -> list[dict[str, Any]]:
    """Delegate to the configured ASR provider (default: DashScope cloud).

    Kept as the worker entry point so job processing and tests do not care
    which provider produced the segments; unverified local adapters fail
    closed inside the provider instead of falling back silently.
    """
    provider = get_asr_provider()
    asset_url = public_asset_url(asset.id) if provider.name == "dashscope" else None
    return provider.transcribe(db, asset, offset_ms, asset_url=asset_url)


def transcribe_job(db: Session, job: Job) -> None:
    recorded = get_recorded_effect(db, job.id, "transcript_version")
    if recorded is not None:
        job.progress = 100
        job.result_json = json_dumps(recorded)
        return
    asset = db.get(MeetingAsset, job.asset_id) if job.asset_id is not None else None
    if not asset:
        raise RuntimeError("没有可转写的会议资料")
    path = Path(asset.storage_path)
    suffix = path.suffix.lower()
    if suffix in {".pdf", ".docx"}:
        raise RuntimeError("PDF/DOCX 暂不支持直接转写，请上传音视频或 TXT/Markdown/SRT/VTT 文本")
    if suffix in {".txt", ".md", ".srt", ".vtt"}:
        segments = parse_text_transcript(path)
    else:
        chunks = split_audio_assets(db, asset)
        segments = []
        for chunk_index, (chunk, offset_ms) in enumerate(chunks):
            part = asr_transcribe(db, chunk, offset_ms)
            if len(chunks) > 1:
                for segment in part:
                    segment["speaker_label"] = f"part-{chunk_index + 1:02d}-{segment['speaker_label']}"
            segments.extend(part)
            job.progress = min(95, 10 + int((chunk_index + 1) / len(chunks) * 80))
            db.commit()
    if not segments:
        raise RuntimeError("资料中没有可用的转写内容")
    version = create_transcript_version(db, job.meeting_id, segments, source_asset_id=asset.id)
    result_payload = {"segments": len(segments), "transcript_version": version}
    record_job_effect(db, job, "transcript_version", result_payload)
    job.progress = 100
    job.result_json = json_dumps(result_payload)


def _validated_words(raw: Any) -> list[dict[str, Any]]:
    """Keep only well-formed word timestamps; drop malformed entries."""
    words: list[dict[str, Any]] = []
    for word in raw or []:
        if not isinstance(word, dict):
            continue
        text = str(word.get("text") or "").strip()
        try:
            start_ms, end_ms = int(word["start_ms"]), int(word["end_ms"])
        except (KeyError, TypeError, ValueError):
            continue
        if not text or end_ms < start_ms:
            continue
        item: dict[str, Any] = {"text": text, "start_ms": start_ms, "end_ms": end_ms}
        confidence = _validated_confidence(word.get("confidence"))
        if confidence is not None:
            item["confidence"] = confidence
        words.append(item)
    return words


def _validated_confidence(raw: Any) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    return max(0.0, min(1.0, float(raw)))


def create_transcript_version(
    db: Session,
    meeting_id: int,
    segments: list[dict[str, Any]],
    source_asset_id: int | None = None,
) -> int:
    """Append a new current transcript version; older versions stay citable."""
    # Serialise version allocation per meeting where row locks exist.
    db.execute(select(Meeting.id).where(Meeting.id == meeting_id).with_for_update()).scalar_one()
    # The tenant is copied from the meeting so that a transcript row can
    # never be read across a workspace boundary.
    workspace_id = int(
        db.scalar(select(Meeting.workspace_id).where(Meeting.id == meeting_id)) or 1
    )
    next_version = (
        db.scalar(select(func.max(TranscriptSegment.version)).where(
            TranscriptSegment.meeting_id == meeting_id)) or 0
    ) + 1
    db.execute(
        update(TranscriptSegment)
        .where(TranscriptSegment.meeting_id == meeting_id, TranscriptSegment.is_current.is_(True))
        .values(is_current=False)
    )
    for ordinal, segment in enumerate(segments, 1):
        db.add(TranscriptSegment(
            workspace_id=workspace_id,
            meeting_id=meeting_id,
            version=next_version,
            is_current=True,
            source_asset_id=source_asset_id,
            ordinal=ordinal,
            start_ms=int(segment["start_ms"]),
            end_ms=int(segment["end_ms"]),
            speaker_label=str(segment.get("speaker_label") or "speaker-0"),
            speaker_name=segment.get("speaker_name"),
            text=str(segment["text"]),
            evidence_hash=digest_text([str(segment["text"])]),
            words_json=json_dumps(_validated_words(segment.get("words"))),
            confidence=_validated_confidence(segment.get("confidence")),
        ))
    db.flush()
    return next_version


def current_segments(db: Session, meeting_id: int) -> list[TranscriptSegment]:
    return list(db.scalars(
        select(TranscriptSegment)
        .where(TranscriptSegment.meeting_id == meeting_id, TranscriptSegment.is_current.is_(True))
        .order_by(TranscriptSegment.ordinal)
    ))


def fallback_minutes(segments: list[TranscriptSegment]) -> dict[str, Any]:
    """Deterministic minutes via the same FRAME fact layer as the model path."""
    transcript = [
        {"id": item.id, "speaker": item.speaker_name or item.speaker_label,
         "speaker_name": item.speaker_name, "text": item.text}
        for item in segments
    ]
    known = {item.speaker_name for item in segments if item.speaker_name}
    return compose_minutes_from_facts(fallback_facts(transcript, known), "会议")


def _sanitize_minutes_evidence(content: dict[str, Any], valid_ids: set[int]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Keep only evidence belonging to this meeting, while preserving an audit trail.

    Silently dropping an invalid reference made a provider response look valid to
    reviewers.  The normalized document remains safe to render, and ``invalid``
    is persisted in metadata so the review agent can fail closed with a human-
    visible finding.
    """
    invalid: list[dict[str, Any]] = []
    for field in ("topics", "decisions", "action_items", "open_questions", "risks"):
        for index, item in enumerate(content.get(field) or []):
            raw_ids = item.get("evidence_segment_ids", [])
            kept: list[int] = []
            rejected: list[Any] = []
            for value in raw_ids:
                try:
                    segment_id = int(value)
                except (TypeError, ValueError):
                    rejected.append(value)
                    continue
                if segment_id in valid_ids:
                    kept.append(segment_id)
                else:
                    rejected.append(value)
            item["evidence_segment_ids"] = kept
            if rejected:
                invalid.append({"field": field, "index": index, "segment_ids": rejected})
    return content, invalid


def minutes_job(db: Session, job: Job) -> None:
    """FRAME pipeline: chunk -> atomic facts -> compose -> enforce -> metrics.

    Long meetings are chunked for fact extraction (overlap de-duplicated);
    composition sees only compact evidence-bound facts.  Provider failure on
    any chunk falls back to deterministic extraction for that chunk and is
    recorded in _meta instead of silently producing a partial document.
    """
    recorded = get_recorded_effect(db, job.id, "minutes_version")
    if recorded is not None:
        job.progress = 100
        job.result_json = json_dumps(recorded)
        return
    meeting = db.get(Meeting, job.meeting_id)
    segments = current_segments(db, job.meeting_id)
    if not meeting or not segments:
        raise RuntimeError("请先完成会议转写")
    participants = [str(name) for name in json_loads(meeting.participants_json, [])]
    known_names = set(participants) | {item.speaker_name for item in segments if item.speaker_name}
    transcript = [
        {"id": item.id, "start_ms": item.start_ms, "end_ms": item.end_ms,
         "speaker": item.speaker_name or item.speaker_label,
         "speaker_name": item.speaker_name, "text": item.text}
        for item in segments
    ]
    valid_ids = {item.id for item in segments}
    segments_by_id = {item["id"]: item for item in transcript}
    client = QwenClient(db, meeting.id)
    if not client.enabled:
        client.last_call_status = "unavailable"
        client.last_call_error = "未配置模型 API 密钥"
    chunks = chunk_transcript(transcript, get_settings().minutes_chunk_chars)
    facts: list[dict[str, Any]] = []
    rejected_facts: list[dict[str, Any]] = []
    model_chunks = fallback_chunks = 0
    for chunk in chunks:
        extracted = client.extract_facts(chunk, meeting.title) if client.enabled else None
        if extracted is None:
            extracted = fallback_facts(chunk, known_names)
            fallback_chunks += 1
        else:
            model_chunks += 1
        kept, rejected = sanitize_facts(extracted, valid_ids, segments_by_id)
        facts.extend(kept)
        rejected_facts.extend(rejected)
    facts = dedupe_facts(facts)
    if not facts:
        raise RuntimeError("转写中没有可提取的事实，无法生成纪要")
    generated = client.compose_minutes(facts, meeting.title) if client.enabled else None
    if generated is not None and model_chunks:
        generation_source = "model" if not fallback_chunks else "mixed"
    elif generated is not None:
        generation_source = "mixed"
    else:
        generation_source = "rules_fallback"
    content = MinutesContent.model_validate(
        generated or compose_minutes_from_facts(facts, meeting.title)
    ).model_dump(mode="json")
    content["facts"] = facts
    content, invalid_evidence = _sanitize_minutes_evidence(content, valid_ids)
    owner_changes = enforce_owner_evidence(content, segments_by_id)
    enforce_due_evidence(content, segments_by_id)
    metrics = evidence_metrics(content, valid_ids, valid_ids)
    content["_meta"] = {
        "transcript_version": segments[0].version,
        "generation_source": generation_source,
        "provider_status": client.last_call_status,
        "provider_error": client.last_call_error[:240] if client.last_call_error else "",
        "invalid_evidence_references": invalid_evidence,
        "rejected_facts": rejected_facts,
        "owner_rejections": owner_changes,
        "chunks": len(chunks),
        "model_chunks": model_chunks,
        "fallback_chunks": fallback_chunks,
        "fact_count": len(facts),
        "evidence_metrics": metrics,
    }
    # Keep version numbers monotonic when more than one worker generates a
    # document for the same meeting at the same time (MySQL row lock; SQLite
    # remains deterministic for local development).
    db.execute(select(Meeting.id).where(Meeting.id == meeting.id).with_for_update()).scalar_one()
    next_version = (db.scalar(select(func.max(MinutesVersion.version)).where(MinutesVersion.meeting_id == meeting.id)) or 0) + 1
    version = MinutesVersion(
        workspace_id=int(meeting.workspace_id or 1),
        meeting_id=meeting.id,
        version=next_version,
        status="draft",
        source_digest=digest_text([segment.text for segment in segments]),
        content_json=json_dumps(content),
        created_by=meeting.owner_id,
    )
    db.add(version)
    db.flush()
    record_event(
        db,
        "minutes.generated",
        aggregate_type="meeting",
        aggregate_id=meeting.id,
        workspace_id=int(meeting.workspace_id or 1),
        payload={
            "minutes_version_id": version.id,
            "version": next_version,
            "generation_source": generation_source,
            "provider_status": client.last_call_status,
        },
    )
    result_payload = {
        "minutes_version_id": version.id,
        "generation_source": generation_source,
        "provider_status": client.last_call_status,
        "invalid_evidence_references": len(invalid_evidence),
        "fact_count": len(facts),
        "chunks": len(chunks),
        "item_coverage": metrics["item_coverage"],
        "segment_coverage": metrics["segment_coverage"],
    }
    record_job_effect(db, job, "minutes_version", result_payload)
    job.progress = 100
    job.result_json = json_dumps(result_payload)


def review_job(db: Session, job: Job) -> None:
    recorded = get_recorded_effect(db, job.id, "agent_review")
    if recorded is not None:
        job.progress = 100
        job.result_json = json_dumps(recorded)
        return
    run = db.get(AgentRun, job.run_id)
    if not run:
        raise RuntimeError("Agent 运行不存在")
    version = db.get(MinutesVersion, run.minutes_version_id)
    segments = current_segments(db, run.meeting_id)
    transcript = [
        {"id": item.id, "start_ms": item.start_ms, "end_ms": item.end_ms, "speaker": item.speaker_name or item.speaker_label, "text": item.text}
        for item in segments
    ]
    state: dict[str, Any] = {
        "minutes": json_loads(run.revised_json, {}) or json_loads(version.content_json, {}),
        "transcript": transcript,
        "issues": [],
        "score": 0.0,
        "passed": False,
        "current_round": run.current_round,
        "max_rounds": run.max_rounds,
    }
    claimed = db.execute(update(AgentRun).where(AgentRun.id == run.id, AgentRun.status.in_(["queued", "running"]), AgentRun.cancel_requested.is_(False)).values(status="running"))
    db.commit()
    if claimed.rowcount != 1:
        db.execute(update(AgentRun).where(AgentRun.id == run.id).values(status="cancelled"))
        job.status = "cancelled"; db.commit(); return
    graph = build_review_graph(QwenClient(db, run.meeting_id))
    sequence = db.scalar(select(func.max(AgentStep.sequence)).where(AgentStep.run_id == run.id)) or 0
    for update_event in graph.stream(state, stream_mode="updates"):
        db.refresh(run)
        if run.cancel_requested:
            run.status = "cancelled"
            job.status = "cancelled"
            db.commit()
            return
        for node, changes in update_event.items():
            started = time.perf_counter()
            state.update(changes)
            sequence += 1
            run.current_round = state["current_round"]
            run.score = state["score"]
            run.issues_json = json_dumps(state["issues"])
            run.revised_json = json_dumps(state["minutes"])
            db.add(
                AgentStep(
                    run_id=run.id,
                    sequence=sequence,
                    node=node,
                    summary="审查纪要完整性与可落实性" if node == "audit" else "按问题清单生成修订稿",
                    detail_json=json_dumps(changes),
                    duration_ms=int((time.perf_counter() - started) * 1000),
                )
            )
            db.commit()
    db.refresh(run)
    if run.cancel_requested:
        run.status = "cancelled"; job.status = "cancelled"; db.commit(); return
    claimed = db.execute(update(AgentRun).where(AgentRun.id == run.id, AgentRun.status == "running", AgentRun.cancel_requested.is_(False)).values(status="waiting_human"))
    if claimed.rowcount != 1:
        db.rollback(); db.refresh(run); run.status = "cancelled"; job.status = "cancelled"; db.commit(); return
    db.refresh(run)
    result_payload = {"run_id": run.id, "score": run.score}
    record_job_effect(db, job, "agent_review", result_payload)
    job.progress = 100
    job.result_json = json_dumps(result_payload)
    record_event(
        db,
        "review.completed",
        aggregate_type="agent_run",
        aggregate_id=run.id,
        workspace_id=int(run.workspace_id or 1),
        payload={
            "meeting_id": run.meeting_id,
            "score": run.score,
            "status": run.status,
            "rounds": run.current_round,
        },
    )


def _lease_deadline() -> datetime:
    return utcnow() + timedelta(seconds=get_settings().worker_stale_seconds)


def renew_lease(db: Session, job_id: int, lease_owner: str) -> bool:
    """Extend the lease only if this worker still owns the running job."""
    changed = db.execute(
        update(Job)
        .where(Job.id == job_id, Job.status == "running", Job.lease_owner == lease_owner)
        .values(heartbeat_at=utcnow(), lease_expires_at=_lease_deadline())
    )
    db.commit()
    return changed.rowcount == 1


def _heartbeat_loop(job_id: int, lease_owner: str, stop: threading.Event) -> None:
    interval = max(0.05, float(get_settings().worker_heartbeat_seconds))
    while not stop.wait(interval):
        try:
            with SessionLocal() as db:
                if not renew_lease(db, job_id, lease_owner):
                    return  # lease lost (recovered by another worker); stop renewing
        except Exception:
            # A transient DB error must not kill the job; the next tick retries
            # and the lease duration leaves several ticks of slack.
            continue


def process(job_id: int, lease_owner: str | None = None) -> None:
    owner = lease_owner or WORKER_ID
    stop_heartbeat = threading.Event()
    heartbeat: threading.Thread | None = None
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if not job or job.status in TERMINAL_JOBS:
            return
        if job.status == "running" and job.lease_owner and job.lease_owner != owner:
            return  # another worker owns this job (fencing)
        job.attempt += 1
        job.status = "running"
        job.progress = 5
        job.heartbeat_at = utcnow()
        job.lease_owner = owner
        job.lease_expires_at = _lease_deadline()
        db.commit()
        heartbeat = threading.Thread(
            target=_heartbeat_loop, args=(job_id, owner, stop_heartbeat), daemon=True
        )
        heartbeat.start()
        started_at = time.perf_counter()
        outcome = "succeeded"
        try:
            if job.kind == "transcription":
                transcribe_job(db, job)
            elif job.kind == "minutes_generation":
                minutes_job(db, job)
            elif job.kind == "agent_review":
                review_job(db, job)
            else:
                raise RuntimeError(f"未知任务类型：{job.kind}")
            db.refresh(job)
            if job.lease_owner != owner:
                # Lease was recovered by another worker mid-run; do not
                # overwrite its state with our (stale) result.
                db.rollback()
                outcome = "superseded"
                return
            if job.status not in TERMINAL_JOBS:
                job.status = "succeeded"
            job.progress = 100
        except Exception as exc:
            outcome = "failed"
            # 清除失败步骤尚未提交的数据，并恢复可用事务后再记录重试状态。
            db.rollback()
            job = db.get(Job, job_id)
            if job.lease_owner not in ("", owner):
                return
            should_retry = job.attempt < (int(getattr(job, "max_attempts", 0) or get_settings().job_max_attempts))
            job.status = "queued" if should_retry else "dead_letter"
            job.available_at = (
                utcnow() + timedelta(seconds=retry_backoff_seconds(job.attempt))
                if should_retry
                else None
            )
            job.dead_lettered_at = None if should_retry else utcnow()
            job.error = str(exc)[:2000]
            if job.run_id:
                run = db.get(AgentRun, job.run_id)
                if run:
                    run.status = "queued" if should_retry else "failed"
            outcome = "retrying" if should_retry else "dead_letter"
        finally:
            stop_heartbeat.set()
            if heartbeat:
                heartbeat.join(timeout=2)
            job = db.get(Job, job_id)
            if job and job.lease_owner == owner:
                job.heartbeat_at = utcnow()
                if job.status != "running":
                    job.lease_owner = ""
                    job.lease_expires_at = None
                db.commit()
            duration = time.perf_counter() - started_at
            observe_job_stage(job.kind if job else "unknown", job.kind if job else "unknown", duration)
            record_job_outcome(job.kind if job else "unknown", outcome)
            logger.info(
                "job_finished",
                extra={
                    "kind": job.kind if job else "unknown",
                    "outcome": outcome,
                    "duration_ms": int(duration * 1000),
                    "job_id": job_id,
                    "attempt": job.attempt if job else 0,
                },
            )


def claim_next_job(db: Session, lease_owner: str | None = None) -> int | None:
    if is_shutting_down():
        return None
    owner = lease_owner or WORKER_ID
    now = utcnow()
    job = db.scalar(
        select(Job)
        .where(
            Job.status == "queued",
            or_(Job.available_at.is_(None), Job.available_at <= now),
        )
        .order_by(Job.created_at)
        .limit(1)
    )
    if not job:
        return None
    # How long did this job wait before a worker picked it up?  This is the
    # number operators need when the queue looks stuck.
    queued_seconds = max(0.0, (now - job.created_at).total_seconds())
    observe_queue_age(queued_seconds)
    changed = db.execute(
        update(Job)
        .where(
            Job.id == job.id,
            Job.status == "queued",
            or_(Job.available_at.is_(None), Job.available_at <= now),
        )
        .values(
            status="running",
            heartbeat_at=now,
            lease_owner=owner,
            lease_expires_at=_lease_deadline(),
        )
    )
    db.commit()
    return job.id if changed.rowcount == 1 else None


def _stale_condition(cutoff: datetime):
    now = utcnow()
    return or_(
        Job.lease_expires_at < now,
        Job.lease_expires_at.is_(None) & (Job.heartbeat_at < cutoff),
        Job.lease_expires_at.is_(None) & Job.heartbeat_at.is_(None),
    )


def recover_stale_jobs(db: Session) -> int:
    """Requeue/fail jobs whose lease expired. Safe to run periodically.

    Each job is transitioned with a conditional update keyed on the lease
    expiry observed, so a worker that renews concurrently wins the race and
    its job is not stolen.
    """
    cutoff = utcnow() - timedelta(seconds=get_settings().worker_stale_seconds)
    stale = list(db.scalars(select(Job).where(Job.status == "running", _stale_condition(cutoff))))
    recovered = 0
    for job in stale:
        limit = int(getattr(job, "max_attempts", 0) or get_settings().job_max_attempts)
        should_retry = job.attempt < limit
        next_status = "queued" if should_retry else "dead_letter"
        condition = Job.lease_expires_at.is_(None) if job.lease_expires_at is None else (
            Job.lease_expires_at == job.lease_expires_at
        )
        changed = db.execute(
            update(Job)
            .where(Job.id == job.id, Job.status == "running", condition)
            .values(
                status=next_status,
                error="任务租约过期，已自动恢复" if should_retry else "任务超过最大重试次数，已转入死信队列",
                lease_owner="",
                lease_expires_at=None,
                available_at=(
                    utcnow() + timedelta(seconds=retry_backoff_seconds(job.attempt))
                    if should_retry
                    else None
                ),
                dead_lettered_at=None if should_retry else utcnow(),
            )
        )
        if changed.rowcount != 1:
            continue
        recovered += 1
        if job.run_id:
            # 审校状态必须跟随任务恢复结果，耗尽重试不能继续显示排队。
            db.execute(
                update(AgentRun)
                .where(AgentRun.id == job.run_id, AgentRun.status == "running")
                .values(status="queued" if should_retry else "failed")
            )
    db.commit()
    return recovered



def touch_worker_heartbeat(db: Session, worker_id: str | None = None) -> None:
    """Upsert this worker's liveness row (read by /health/ready)."""
    identity = worker_id or WORKER_ID
    row = db.scalar(select(WorkerHeartbeat).where(WorkerHeartbeat.worker_id == identity))
    if row is None:
        row = WorkerHeartbeat(
            worker_id=identity,
            hostname=socket.gethostname(),
            pid=os.getpid(),
            started_at=utcnow(),
            last_seen_at=utcnow(),
        )
        db.add(row)
    else:
        row.last_seen_at = utcnow()
        row.pid = os.getpid()
    db.commit()


def _worker_heartbeat_loop(stop: threading.Event) -> None:
    # Runs on its own thread so a long transcription job cannot make a
    # healthy worker look dead to /health/ready.
    interval = max(1.0, min(float(get_settings().worker_heartbeat_seconds), 30.0))
    while not stop.wait(interval):
        try:
            with SessionLocal() as db:
                touch_worker_heartbeat(db)
        except Exception:
            continue  # transient DB error; next tick retries


def run_forever() -> None:
    init_db()
    install_signal_handlers()
    with SessionLocal() as db:
        # No seed() here: API lifespan owns seeding. API+Worker starting
        # together on a fresh DB otherwise race the seed inserts and one
        # process dies on a unique constraint (found in stage-5 smoke).
        recover_stale_jobs(db)
        touch_worker_heartbeat(db)
    stop_heartbeat = threading.Event()
    threading.Thread(target=_worker_heartbeat_loop, args=(stop_heartbeat,), daemon=True).start()
    last_recovery = time.monotonic()
    try:
        while not _shutdown_event.is_set():
            # Periodic recovery: a worker that dies mid-job must not strand the
            # job until the next process restart.
            if time.monotonic() - last_recovery >= get_settings().worker_recovery_interval_seconds:
                with SessionLocal() as db:
                    recover_stale_jobs(db)
                last_recovery = time.monotonic()
            with SessionLocal() as db:
                job_id = claim_next_job(db)
                # Publish the queue depth so the metric is fresh even when no
                # job is running.
                try:
                    depth = db.scalar(select(func.count(Job.id)).where(Job.status == "queued")) or 0
                    set_queue_depth(depth)
                except Exception:
                    db.rollback()
            if job_id:
                process(job_id)
            else:
                _shutdown_event.wait(1.5)
    finally:
        stop_heartbeat.set()


if __name__ == "__main__":
    run_forever()
