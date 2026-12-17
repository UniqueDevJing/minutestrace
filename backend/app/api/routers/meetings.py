"""Meetings, their assets, transcript, speakers, minutes and review runs."""

from __future__ import annotations

import hashlib
import io
import mimetypes
import time
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote

from docx import Document
from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ...ai import QwenClient
from ...application.pagination import page_envelope, page_request
from ...workspaces import meeting_visibility, workspace_of
from ...application.events import record_audit
from ...application.serializers import (
    asset_dict,
    job_dict,
    meeting_dict,
    meeting_list_dicts,
    run_dict,
    segment_dict,
    version_dict,
)
from ...database import get_db
from ...domain.policies.review_scoring import score_dimensions
from ...evidence import PENDING, evidence_metrics
from ...infrastructure.export.documents import confidence_section, evidence_appendix, export_content
from ...infrastructure.storage.uploads import ALLOWED_UPLOAD_TYPES, upload_magic_ok
from ...knowledge import decision_updates_for_meeting
from ...models import (
    ActionItem,
    AgentRun,
    Meeting,
    MeetingAsset,
    MinutesVersion,
    TranscriptSegment,
    User,
)
from ...observability.metrics import record_export
from ...schemas import (
    ActionItemUpdate,
    MeetingCreate,
    MeetingUpdate,
    SpeakerMerge,
    SpeakerRenameBatch,
)
from ...settings import settings
from ...utils import json_dumps, json_loads
from ...worker import create_job, create_transcript_version, current_segments
from ..dependencies import authorize_meeting, current_user
from ..guards import _enforce_job_quota, _existing_job, _rate_limit

router = APIRouter()


@router.get("/meetings")
def list_meetings(
    query: str = Query(default="", max_length=120),
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> dict[str, Any]:
    """The meeting list: filtered in SQL, counted honestly, paged.

    The filter used to be applied after a hard limit, so a meeting on the
    two-hundredth page could never be found; the count used to be the
    length of the page, which made "total" a fiction.
    """
    request = page_request(page, page_size)
    filters: list[Any] = []
    if user.role != "admin":
        filters.append(meeting_visibility(user))
    if query.strip():
        filters.append(Meeting.title.like(f"%{query.strip()}%"))
    total = int(db.scalar(select(func.count(Meeting.id)).where(*filters)) or 0)
    statement = (
        select(Meeting)
        .where(*filters)
        .order_by(Meeting.starts_at.desc(), Meeting.id.desc())
        .offset(request.offset)
        .limit(request.limit)
    )
    items = list(db.scalars(statement))
    return page_envelope(meeting_list_dicts(db, items), total, request)


@router.post("/meetings", status_code=201)
def create_meeting(payload: MeetingCreate, db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    meeting = Meeting(
        workspace_id=workspace_of(user),
        title=payload.title,
        starts_at=payload.starts_at.replace(tzinfo=None),
        owner_id=user.id,
        agenda=payload.agenda,
        participants_json=json_dumps(payload.participants),
    )
    db.add(meeting)
    db.commit()
    db.refresh(meeting)
    return meeting_dict(db, meeting, detailed=True)


@router.get("/meetings/{meeting_id}")
def get_meeting(meeting_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    return meeting_dict(db, authorize_meeting(db, meeting_id, user), detailed=True)


@router.patch("/meetings/{meeting_id}")
def update_meeting(meeting_id: int, payload: MeetingUpdate, db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    meeting = authorize_meeting(db, meeting_id, user)
    values = payload.model_dump(exclude_unset=True)
    if "participants" in values:
        meeting.participants_json = json_dumps(values.pop("participants"))
    if "status" in values and values["status"] not in {"draft", "scheduled", "live", "ended", "archived"}:
        raise HTTPException(status_code=422, detail="无效会议状态")
    for field, value in values.items():
        setattr(meeting, field, value)
    db.commit()
    return meeting_dict(db, meeting, detailed=True)


@router.post("/meetings/{meeting_id}/assets", status_code=201)
async def upload_asset(
    request: Request,
    meeting_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> dict[str, Any]:
    meeting = authorize_meeting(db, meeting_id, user)
    _rate_limit(f"upload:{user.id}", settings.upload_rate_limit_per_minute)
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > settings.max_upload_bytes + 1024 * 1024:
        raise HTTPException(status_code=413, detail=f"文件不能超过 {settings.upload_limit_mb} MB")
    if settings.max_total_upload_mb_per_owner > 0:
        used = db.scalar(select(func.coalesce(func.sum(MeetingAsset.size_bytes), 0)).join(Meeting, Meeting.id == MeetingAsset.meeting_id).where(Meeting.owner_id == meeting.owner_id, Meeting.workspace_id == meeting.workspace_id)) or 0
        if used >= settings.max_total_upload_mb_per_owner * 1024 * 1024:
            raise HTTPException(status_code=413, detail="上传总配额已用完")
    safe_name = Path(file.filename or "upload.bin").name
    extension = Path(safe_name).suffix.lower()
    allowed = ALLOWED_UPLOAD_TYPES.get(extension)
    if not allowed:
        raise HTTPException(status_code=415, detail="仅支持 TXT、Markdown、SRT、VTT、PDF、DOCX、MP3、WAV、M4A、MP4 文件")
    expected_type, accepted_types = allowed
    declared_type = (file.content_type or mimetypes.guess_type(safe_name)[0] or "").lower()
    if declared_type and declared_type not in accepted_types:
        raise HTTPException(status_code=415, detail="文件类型与扩展名不匹配")
    digest = hashlib.sha256()
    meeting_dir = settings.storage_dir / str(meeting_id)
    meeting_dir.mkdir(parents=True, exist_ok=True)
    temp_path = meeting_dir / f".{time.time_ns()}.upload"
    size = 0
    prefix = b""
    try:
        with temp_path.open("wb") as output:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > settings.max_upload_bytes:
                    raise HTTPException(status_code=413, detail=f"文件不能超过 {settings.upload_limit_mb} MB")
                if len(prefix) < 8192:
                    prefix += chunk[: 8192 - len(prefix)]
                digest.update(chunk)
                output.write(chunk)
        if size == 0 or not upload_magic_ok(extension, prefix):
            raise HTTPException(status_code=415, detail="文件内容与扩展名不匹配或文件为空")
        sha256 = digest.hexdigest()
        existing = db.scalar(select(MeetingAsset).where(MeetingAsset.meeting_id == meeting_id, MeetingAsset.sha256 == sha256))
        if existing:
            temp_path.unlink(missing_ok=True)
            return asset_dict(existing)
        final_path = meeting_dir / f"{sha256[:16]}-{safe_name}"
        temp_path.replace(final_path)
        media_type = expected_type
        kind = "audio" if media_type.startswith(("audio/", "video/")) else "document"
        asset = MeetingAsset(
            workspace_id=int(meeting.workspace_id or 1),
            meeting_id=meeting_id,
            file_name=safe_name,
            media_type=media_type,
            size_bytes=size,
            sha256=sha256,
            storage_path=str(final_path.resolve()),
            kind=kind,
        )
        db.add(asset)
        try:
            db.commit()
        except Exception:
            db.rollback()
            final_path.unlink(missing_ok=True)
            raise
        db.refresh(asset)
        return asset_dict(asset)
    finally:
        await file.close()
        temp_path.unlink(missing_ok=True)


@router.post("/meetings/{meeting_id}/transcription", status_code=202)
def queue_transcription(meeting_id: int, asset_id: int | None = None, db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    meeting = authorize_meeting(db, meeting_id, user)
    _rate_limit(f"expensive:{user.id}", settings.expensive_rate_limit_per_minute)
    if asset_id is None:
        asset_id = db.scalar(select(MeetingAsset.id).where(MeetingAsset.meeting_id == meeting_id).order_by(MeetingAsset.created_at.desc()).limit(1))
    asset = db.get(MeetingAsset, asset_id) if asset_id else None
    if not asset or asset.meeting_id != meeting_id:
        raise HTTPException(status_code=422, detail="请先上传会议录音或文本")
    if Path(asset.file_name).suffix.lower() in {".pdf", ".docx"}:
        raise HTTPException(status_code=422, detail="PDF/DOCX 暂不支持直接转写，请上传音视频或 TXT/Markdown/SRT/VTT 文本")
    idempotency_key = f"transcription:{asset.id}:{asset.sha256}"
    if not _existing_job(db, idempotency_key):
        _enforce_job_quota(db, meeting)
    job = create_job(db, "transcription", meeting_id, idempotency_key, asset_id=asset.id)
    if job.status == "failed":
        raise HTTPException(status_code=409, detail="转写已达到最大重试次数，请更换资料后重试")
    return job_dict(job)


@router.get("/meetings/{meeting_id}/transcript")
def transcript(
    meeting_id: int,
    version: int | None = Query(default=None, ge=1),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> dict[str, Any]:
    authorize_meeting(db, meeting_id, user)
    if version is None:
        segments = current_segments(db, meeting_id)
    else:
        segments = list(db.scalars(
            select(TranscriptSegment)
            .where(TranscriptSegment.meeting_id == meeting_id, TranscriptSegment.version == version)
            .order_by(TranscriptSegment.ordinal)
        ))
        if not segments:
            raise HTTPException(status_code=404, detail="转写版本不存在")
    version_rows = db.execute(
        select(
            TranscriptSegment.version,
            func.count(TranscriptSegment.id),
            func.max(TranscriptSegment.is_current),
        )
        .where(TranscriptSegment.meeting_id == meeting_id)
        .group_by(TranscriptSegment.version)
        .order_by(TranscriptSegment.version)
    ).all()
    return {
        "items": [segment_dict(item) for item in segments],
        "total": len(segments),
        "version": segments[0].version if segments else None,
        "versions": [
            {"version": row[0], "segment_count": row[1], "is_current": bool(row[2])}
            for row in version_rows
        ],
    }


def _speaker_summary(segments: list[TranscriptSegment]) -> list[dict[str, Any]]:
    summary: dict[str, dict[str, Any]] = {}
    for segment in segments:
        row = summary.setdefault(segment.speaker_label, {
            "speaker_label": segment.speaker_label,
            "speaker_name": segment.speaker_name,
            "segment_count": 0,
        })
        row["segment_count"] += 1
        if segment.speaker_name:
            row["speaker_name"] = segment.speaker_name
    return list(summary.values())


def _rewrite_speakers(
    db: Session, meeting_id: int, transform,
) -> dict[str, Any]:
    """Apply a speaker transform as ONE new transcript version.

    Historical segments (and minutes evidence citing them) are untouched;
    words/confidence carry over so review state is not lost by a rename.
    """
    current = current_segments(db, meeting_id)
    if not current:
        raise HTTPException(status_code=422, detail="请先完成会议转写")
    copied = []
    changed = 0
    for item in current:
        label, name = transform(item.speaker_label, item.speaker_name)
        if (label, name) != (item.speaker_label, item.speaker_name):
            changed += 1
        copied.append({
            "start_ms": item.start_ms, "end_ms": item.end_ms,
            "speaker_label": label, "speaker_name": name, "text": item.text,
            "words": json_loads(item.words_json, []), "confidence": item.confidence,
        })
    if not changed:
        return {"transcript_version": current[0].version, "changed_segments": 0,
                "speakers": _speaker_summary(current)}
    new_version = create_transcript_version(
        db, meeting_id, copied, source_asset_id=current[0].source_asset_id
    )
    db.commit()
    return {"transcript_version": new_version, "changed_segments": changed,
            "speakers": _speaker_summary(current_segments(db, meeting_id))}


@router.post("/meetings/{meeting_id}/speakers/rename")
def rename_speakers(
    meeting_id: int, payload: SpeakerRenameBatch,
    db: Session = Depends(get_db), user: User = Depends(current_user),
) -> dict[str, Any]:
    authorize_meeting(db, meeting_id, user)
    labels = {segment.speaker_label for segment in current_segments(db, meeting_id)}
    renames: dict[str, str] = {}
    for item in payload.renames:
        if item.speaker_label not in labels:
            raise HTTPException(status_code=422, detail=f"说话人标签不存在：{item.speaker_label}")
        if item.speaker_label in renames:
            raise HTTPException(status_code=422, detail=f"说话人标签重复：{item.speaker_label}")
        renames[item.speaker_label] = item.speaker_name.strip()
    return _rewrite_speakers(
        db, meeting_id,
        lambda label, name: (label, renames.get(label, name)),
    )


@router.post("/meetings/{meeting_id}/speakers/merge")
def merge_speakers(
    meeting_id: int, payload: SpeakerMerge,
    db: Session = Depends(get_db), user: User = Depends(current_user),
) -> dict[str, Any]:
    authorize_meeting(db, meeting_id, user)
    sources = list(dict.fromkeys(payload.source_labels))
    if len(sources) < 2:
        raise HTTPException(status_code=422, detail="合并至少需要两个不同的说话人标签")
    labels = {segment.speaker_label for segment in current_segments(db, meeting_id)}
    missing = [label for label in sources if label not in labels]
    if missing:
        raise HTTPException(status_code=422, detail=f"说话人标签不存在：{', '.join(missing)}")
    target_name = payload.speaker_name.strip() if payload.speaker_name else None

    def transform(label: str, name: str | None) -> tuple[str, str | None]:
        if label in sources:
            return payload.target_label, target_name or name
        return label, name

    return _rewrite_speakers(db, meeting_id, transform)


@router.get("/meetings/{meeting_id}/review-queue")
def speaker_review_queue(
    meeting_id: int,
    limit: int = Query(default=50, ge=1, le=500),
    db: Session = Depends(get_db), user: User = Depends(current_user),
) -> dict[str, Any]:
    """Low-confidence-first human review queue over current segments.

    Ordering: known confidence ascending (worst first), unknown confidence
    after known-low, unnamed speakers first within the same band.  Only
    segments with at least one review reason are queued.
    """
    authorize_meeting(db, meeting_id, user)
    threshold = settings.speaker_review_confidence_threshold
    queued: list[dict[str, Any]] = []
    for segment in current_segments(db, meeting_id):
        reasons: list[str] = []
        if segment.confidence is not None and segment.confidence < threshold:
            reasons.append("low_confidence")
        if segment.confidence is None:
            reasons.append("unknown_confidence")
        if not segment.speaker_name:
            reasons.append("unnamed_speaker")
        if not reasons:
            continue
        queued.append({**segment_dict(segment), "reasons": reasons})
    queued.sort(key=lambda item: (
        item["confidence"] is None,
        item["confidence"] if item["confidence"] is not None else 1.0,
        bool(item["speaker_name"]),
        item["ordinal"],
    ))
    items = [{**item, "priority_rank": rank + 1} for rank, item in enumerate(queued[:limit])]
    return {
        "items": items,
        "total": len(queued),
        "threshold": threshold,
        "low_confidence": sum(1 for item in queued if "low_confidence" in item["reasons"]),
        "unknown_confidence": sum(1 for item in queued if "unknown_confidence" in item["reasons"]),
        "unnamed_speaker": sum(1 for item in queued if "unnamed_speaker" in item["reasons"]),
    }


@router.post("/meetings/{meeting_id}/speaker-suggestions")
def speaker_suggestions(
    meeting_id: int,
    use_ai: bool = Query(default=False),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> dict[str, Any]:
    """Speaker name suggestions with honest confidence.

    Confidence is never fabricated: without a provider it is the measured
    share of the label's segments already carrying that name in the
    transcript (1.0 only when every segment agrees); with no named evidence
    the suggestion is 待确认 with confidence ``None`` (unknown), not a
    participant-order guess dressed up as 0.72.
    """
    meeting = authorize_meeting(db, meeting_id, user)
    participants = json_loads(meeting.participants_json, [])
    segments = current_segments(db, meeting_id)
    labels = list(dict.fromkeys(segment.speaker_label for segment in segments))
    ai_by_label: dict[str, dict[str, Any]] = {}
    provider_status = "not_requested"
    if use_ai and segments:
        _rate_limit(f"expensive:{user.id}", settings.expensive_rate_limit_per_minute)
        transcript = [
            {"id": item.id, "speaker": item.speaker_name or item.speaker_label, "text": item.text}
            for item in segments[:120]
        ]
        client = QwenClient(db, meeting_id)
        for item in client.suggest_speakers(participants, transcript):
            if isinstance(item, dict) and item.get("speaker_label") in labels:
                ai_by_label[str(item["speaker_label"])] = item
        provider_status = client.last_call_status
    items = []
    for label in labels:
        own = [segment for segment in segments if segment.speaker_label == label]
        named = [segment.speaker_name for segment in own if segment.speaker_name]
        ai_item = ai_by_label.get(label)
        if ai_item and ai_item.get("suggested_name") in participants:
            confidence = ai_item.get("confidence")
            items.append({
                "speaker_label": label,
                "suggested_name": ai_item["suggested_name"],
                "confidence": max(0.0, min(1.0, float(confidence)))
                if isinstance(confidence, (int, float)) else None,
                "reason": str(ai_item.get("reason") or "模型建议，请人工确认"),
                "source": "ai",
                "segment_count": len(own),
            })
        elif named:
            top = max(set(named), key=named.count)
            items.append({
                "speaker_label": label,
                "suggested_name": top,
                "confidence": round(named.count(top) / len(own), 4),
                "reason": f"该标签 {len(own)} 个片段中 {named.count(top)} 个已标注为{top}",
                "source": "transcript",
                "segment_count": len(own),
            })
        else:
            items.append({
                "speaker_label": label,
                "suggested_name": PENDING,
                "confidence": None,
                "reason": "转写中无姓名证据，无法判断" if not use_ai else "模型未提供可用建议",
                "source": "none",
                "segment_count": len(own),
            })
    return {"items": items, "provider_status": provider_status}


@router.get("/meetings/{meeting_id}/evidence-metrics")
def meeting_evidence_metrics(
    meeting_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> dict[str, Any]:
    """Evidence coverage of the latest minutes, computed live from storage."""
    authorize_meeting(db, meeting_id, user)
    version = db.scalar(
        select(MinutesVersion)
        .where(MinutesVersion.meeting_id == meeting_id)
        .order_by(MinutesVersion.version.desc())
        .limit(1)
    )
    if not version:
        raise HTTPException(status_code=404, detail="请先生成会议纪要")
    content = json_loads(version.content_json, {})
    valid_ids = set(db.scalars(
        select(TranscriptSegment.id).where(TranscriptSegment.meeting_id == meeting_id)
    ))
    current_ids = {segment.id for segment in current_segments(db, meeting_id)}
    return {
        "meeting_id": meeting_id,
        "minutes_version": version.version,
        "minutes_status": version.status,
        "metrics": evidence_metrics(content, valid_ids, current_ids),
    }


@router.post("/meetings/{meeting_id}/minutes/generate", status_code=202)
def queue_minutes(meeting_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    meeting = authorize_meeting(db, meeting_id, user)
    _rate_limit(f"expensive:{user.id}", settings.expensive_rate_limit_per_minute)
    segments = current_segments(db, meeting_id)
    if not segments:
        raise HTTPException(status_code=422, detail="请先完成会议转写")
    # Include transcript version + segment identity so re-transcription or an
    # edit produces a fresh job instead of reusing minutes from old evidence.
    source_digest = hashlib.sha256(
        "\n".join(f"v{item.version}:{item.id}:{item.text}" for item in segments).encode()
    ).hexdigest()
    idempotency_key = f"minutes:{meeting_id}:{source_digest}"
    if not _existing_job(db, idempotency_key):
        _enforce_job_quota(db, meeting)
    job = create_job(db, "minutes_generation", meeting_id, idempotency_key)
    if job.status == "failed":
        raise HTTPException(status_code=409, detail="纪要生成已达到最大重试次数，请修改转写后重试")
    return job_dict(job)


@router.get("/meetings/{meeting_id}/action-items")
def list_action_items(meeting_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    authorize_meeting(db, meeting_id, user)
    items = db.scalars(select(ActionItem).where(ActionItem.meeting_id == meeting_id).order_by(ActionItem.id))
    return {"items": [{"id": item.id, "title": item.title, "owner_name": item.owner_name,
                       "due_text": item.due_text, "status": item.status,
                       "minutes_version_id": item.minutes_version_id,
                       "evidence_segment_ids": json_loads(item.evidence_json, [])} for item in items]}


@router.patch("/meetings/{meeting_id}/action-items/{item_id}")
def update_action_item(meeting_id: int, item_id: int, payload: ActionItemUpdate,
                       db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    authorize_meeting(db, meeting_id, user)
    item = db.scalar(select(ActionItem).where(ActionItem.id == item_id, ActionItem.meeting_id == meeting_id))
    if not item:
        raise HTTPException(status_code=404, detail="行动项不存在")
    for field, value in payload.model_dump().items():
        if isinstance(value, str) and not value.strip():
            raise HTTPException(status_code=422, detail="负责人和截止时间不能为空")
        setattr(item, field, value.strip() if isinstance(value, str) else value)
    db.commit()
    return {"id": item.id, "status": item.status}


@router.get("/meetings/{meeting_id}/minutes")
def get_minutes(meeting_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    meeting = authorize_meeting(db, meeting_id, user)
    versions = list(db.scalars(select(MinutesVersion).where(MinutesVersion.meeting_id == meeting_id).order_by(MinutesVersion.version.desc())))
    return {
        "current": version_dict(db, versions[0]) if versions else None,
        "versions": [version_dict(db, item) for item in versions],
        # The decisions of this meeting that a later meeting replaced.
        # The reader has to see it next to the decision itself, not in
        # a list of its own: a conclusion that no longer holds must not
        # be read as if it did.
        "decision_updates": decision_updates_for_meeting(db, meeting),
    }


@router.post("/meetings/{meeting_id}/review-runs", status_code=202)
def queue_review(meeting_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    meeting = authorize_meeting(db, meeting_id, user)
    _rate_limit(f"expensive:{user.id}", settings.expensive_rate_limit_per_minute)
    version = db.scalar(select(MinutesVersion).where(MinutesVersion.meeting_id == meeting_id).order_by(MinutesVersion.version.desc()).limit(1))
    if not version:
        raise HTTPException(status_code=422, detail="请先生成会议纪要")
    if version.status == "approved":
        raise HTTPException(status_code=409, detail="最新纪要已批准，不能重复审校覆盖")
    active = db.scalar(select(AgentRun).where(AgentRun.meeting_id == meeting_id, AgentRun.status.in_(["queued", "running", "waiting_human"])).order_by(AgentRun.created_at.desc()).limit(1))
    if active:
        return run_dict(db, active)
    _enforce_job_quota(db, meeting)
    run = AgentRun(workspace_id=int(meeting.workspace_id or 1), meeting_id=meeting_id, minutes_version_id=version.id, status="queued")
    db.add(run)
    db.flush()
    create_job(db, "agent_review", meeting_id, f"review:{version.id}:{run.id}", run_id=run.id)
    db.refresh(run)
    return run_dict(db, run)


@router.get("/meetings/{meeting_id}/export")
def export_minutes(meeting_id: int, format: str = Query(default="docx", pattern="^(docx|pdf|md)$"), db: Session = Depends(get_db), user: User = Depends(current_user)) -> Response:
    try:
        return _export_minutes(meeting_id, format, db, user)
    except Exception:
        record_export(format, "failed")
        raise


def _export_minutes(meeting_id: int, format: str, db: Session, user: User) -> Response:
    meeting = authorize_meeting(db, meeting_id, user)
    version = db.scalar(select(MinutesVersion).where(MinutesVersion.meeting_id == meeting_id).order_by(MinutesVersion.version.desc()).limit(1))
    if not version:
        raise HTTPException(status_code=422, detail="还没有可导出的纪要")
    # 最新版本必须完成审批，避免导出未确认内容或静默回退到过时结论。
    if version.status != "approved":
        raise HTTPException(status_code=409, detail="最新纪要尚未审批，暂不能正式导出")
    segments_by_id = {
        segment.id: segment
        for segment in db.scalars(
            select(TranscriptSegment).where(TranscriptSegment.meeting_id == meeting_id)
        )
    }
    content = json_loads(version.content_json, {})
    # The trust block: what the review found, in the three dimensions a
    # reader can act on.  An exported document is read by people who never
    # see the screen, so it has to carry its own audit trail.
    latest_run = db.scalar(
        select(AgentRun)
        .where(AgentRun.meeting_id == meeting_id)
        .order_by(AgentRun.updated_at.desc(), AgentRun.id.desc())
        .limit(1)
    )
    score_detail = score_dimensions(json_loads(latest_run.issues_json, [])) if latest_run else None
    sections = export_content(content, segments_by_id)
    appendix_title, appendix_rows = evidence_appendix(content, segments_by_id)
    confidence_title, confidence_rows = confidence_section(score_detail)
    sections = [(confidence_title, confidence_rows), *sections, (appendix_title, appendix_rows)]
    safe_title = "".join(char for char in meeting.title if char not in '\\/:*?"<>|')[:60] or "会议纪要"
    encoded_title = quote(f"{safe_title}-V{version.version}")
    # A document that leaves the system is an event of its own: the audit
    # trail says who took which approved minutes out of the workspace.
    record_audit(
        db,
        "minutes.export",
        target_type="minutes_version",
        target_id=version.id,
        actor=user,
        workspace_id=int(meeting.workspace_id or 1),
        detail={"meeting_id": meeting.id, "format": format, "version": version.version},
    )
    db.commit()
    if format == "md":
        lines = [
            f"# {meeting.title}",
            "",
            f"会议时间：{meeting.starts_at:%Y-%m-%d %H:%M}    纪要版本：V{version.version}（已批准）",
            "",
        ]
        for title, rows in sections:
            lines.append(f"## {title}")
            lines.append("")
            for row_text, is_quote in rows:
                lines.append(f"> {row_text}" if is_quote else f"- {row_text}")
            lines.append("")
        record_export(format, "succeeded")
        return Response(
            "\n".join(lines),
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{encoded_title}.md"},
        )
    if format == "docx":
        document = Document()
        document.add_heading(meeting.title, 0)
        document.add_paragraph(f"会议时间：{meeting.starts_at:%Y-%m-%d %H:%M}    纪要版本：V{version.version}（已批准，含证据原文）")
        for title, rows in sections:
            document.add_heading(title, level=1)
            for row_text, is_quote in rows:
                if is_quote:
                    paragraph = document.add_paragraph(style="Intense Quote")
                    paragraph.add_run(row_text)
                else:
                    document.add_paragraph(row_text, style="List Bullet" if len(rows) > 1 else None)
        buffer = io.BytesIO()
        document.save(buffer)
        record_export(format, "succeeded")
        return Response(buffer.getvalue(), media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document", headers={"Content-Disposition": f"attachment; filename*=UTF-8''{encoded_title}.docx"})
    buffer = io.BytesIO()
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdf = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4
    y = height - 52
    pdf.setFont("STSong-Light", 18)
    pdf.drawString(48, y, meeting.title[:34])
    y -= 34
    pdf.setFont("STSong-Light", 10)
    pdf.drawString(48, y, f"会议时间：{meeting.starts_at:%Y-%m-%d %H:%M}    纪要版本：V{version.version}（已批准，含证据原文）")
    for title, rows in sections:
        y -= 28
        if y < 72:
            pdf.showPage(); y = height - 52
        pdf.setFont("STSong-Light", 14); pdf.drawString(48, y, title)
        pdf.setFont("STSong-Light", 10)
        for row_text, is_quote in rows:
            indent = 70 if is_quote else 58
            chunk = 44 if is_quote else 46
            for start in range(0, len(row_text), chunk):
                y -= 18
                if y < 52:
                    pdf.showPage(); y = height - 52; pdf.setFont("STSong-Light", 10)
                pdf.drawString(indent, y, row_text[start:start + chunk])
    pdf.save()
    record_export(format, "succeeded")
    return Response(buffer.getvalue(), media_type="application/pdf", headers={"Content-Disposition": f"attachment; filename*=UTF-8''{encoded_title}.pdf"})
