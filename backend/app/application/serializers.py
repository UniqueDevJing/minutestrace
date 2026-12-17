"""Row -> JSON projections.

These functions are the single place where ORM rows become API payloads.
Keeping them out of the route handlers means the HTTP layer, the MCP
server and the export writers all describe a meeting the same way."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..domain.policies.minutes_diff import minutes_diff
from ..domain.policies.review_scoring import score_dimensions
from ..models import (
    ActionItem,
    AgentRun,
    AgentStep,
    AiModelConfig,
    Job,
    Meeting,
    MeetingAsset,
    MinutesVersion,
    PromptTemplate,
    TranscriptSegment,
)
from ..settings import settings
from ..utils import iso, json_loads


def meeting_dict(db: Session, meeting: Meeting, *, detailed: bool = False) -> dict[str, Any]:
    segment_count = db.scalar(select(func.count(TranscriptSegment.id)).where(
        TranscriptSegment.meeting_id == meeting.id, TranscriptSegment.is_current.is_(True))) or 0
    transcript_version = db.scalar(select(func.max(TranscriptSegment.version)).where(
        TranscriptSegment.meeting_id == meeting.id, TranscriptSegment.is_current.is_(True)))
    version = db.scalar(
        select(MinutesVersion)
        .where(MinutesVersion.meeting_id == meeting.id)
        .order_by(MinutesVersion.version.desc())
        .limit(1)
    )
    running_job = db.scalar(
        select(Job)
        .where(Job.meeting_id == meeting.id, Job.status.in_(["queued", "running"]))
        .order_by(Job.created_at.desc())
        .limit(1)
    )
    result = {
        "id": meeting.id,
        "title": meeting.title,
        "status": meeting.status,
        "starts_at": iso(meeting.starts_at),
        "ended_at": iso(meeting.ended_at),
        "participants": json_loads(meeting.participants_json, []),
        "agenda": meeting.agenda,
        "segment_count": segment_count,
        "transcript_version": transcript_version,
        "minutes_version": version.version if version else None,
        "minutes_status": version.status if version else None,
        "active_job": job_dict(running_job) if running_job else None,
        "updated_at": iso(meeting.updated_at),
    }
    if detailed:
        result["assets"] = [asset_dict(item) for item in db.scalars(select(MeetingAsset).where(MeetingAsset.meeting_id == meeting.id).order_by(MeetingAsset.created_at.desc()))]
        result["recent_jobs"] = [job_dict(item) for item in db.scalars(select(Job).where(Job.meeting_id == meeting.id).order_by(Job.created_at.desc()).limit(8))]
    return result


def meeting_list_dicts(db: Session, meetings: list[Meeting]) -> list[dict[str, Any]]:
    """The list projection of a page of meetings, in four queries.

    ``meeting_dict`` asks the database four questions per meeting, which
    is fine for one meeting and a hundred queries for a page of twenty.
    This projection asks them about the whole page at once.
    """
    if not meetings:
        return []
    meeting_ids = [meeting.id for meeting in meetings]
    segment_counts = {
        meeting_id: int(count)
        for meeting_id, count in db.execute(
            select(TranscriptSegment.meeting_id, func.count(TranscriptSegment.id))
            .where(
                TranscriptSegment.meeting_id.in_(meeting_ids),
                TranscriptSegment.is_current.is_(True),
            )
            .group_by(TranscriptSegment.meeting_id)
        ).all()
    }
    transcript_versions = {
        meeting_id: version
        for meeting_id, version in db.execute(
            select(TranscriptSegment.meeting_id, func.max(TranscriptSegment.version))
            .where(
                TranscriptSegment.meeting_id.in_(meeting_ids),
                TranscriptSegment.is_current.is_(True),
            )
            .group_by(TranscriptSegment.meeting_id)
        ).all()
    }
    latest_versions: dict[int, MinutesVersion] = {}
    for version in db.scalars(
        select(MinutesVersion)
        .where(MinutesVersion.meeting_id.in_(meeting_ids))
        .order_by(MinutesVersion.meeting_id, MinutesVersion.version.desc(), MinutesVersion.id.desc())
    ):
        latest_versions.setdefault(version.meeting_id, version)
    active_jobs: dict[int, Job] = {}
    for job in db.scalars(
        select(Job)
        .where(
            Job.meeting_id.in_(meeting_ids),
            Job.status.in_(["queued", "running"]),
        )
        .order_by(Job.meeting_id, Job.created_at.desc(), Job.id.desc())
    ):
        active_jobs.setdefault(job.meeting_id, job)

    rows: list[dict[str, Any]] = []
    for meeting in meetings:
        version = latest_versions.get(meeting.id)
        running_job = active_jobs.get(meeting.id)
        rows.append(
            {
                "id": meeting.id,
                "title": meeting.title,
                "status": meeting.status,
                "starts_at": iso(meeting.starts_at),
                "ended_at": iso(meeting.ended_at),
                "participants": json_loads(meeting.participants_json, []),
                "agenda": meeting.agenda,
                "segment_count": segment_counts.get(meeting.id, 0),
                "transcript_version": transcript_versions.get(meeting.id),
                "minutes_version": version.version if version else None,
                "minutes_status": version.status if version else None,
                "active_job": job_dict(running_job) if running_job else None,
                "updated_at": iso(meeting.updated_at),
            }
        )
    return rows


def asset_dict(asset: MeetingAsset) -> dict[str, Any]:
    return {
        "id": asset.id,
        "file_name": asset.file_name,
        "media_type": asset.media_type,
        "size_bytes": asset.size_bytes,
        "kind": asset.kind,
        "created_at": iso(asset.created_at),
    }


def job_dict(job: Job) -> dict[str, Any]:
    return {
        "id": job.id,
        "kind": job.kind,
        "status": job.status,
        "progress": job.progress,
        "attempt": job.attempt,
        "max_attempts": getattr(job, "max_attempts", None) or settings.job_max_attempts,
        "available_at": iso(getattr(job, "available_at", None)),
        "dead_lettered_at": iso(getattr(job, "dead_lettered_at", None)),
        "error": job.error,
        "result": json_loads(job.result_json, {}),
        "updated_at": iso(job.updated_at),
    }


def segment_dict(segment: TranscriptSegment) -> dict[str, Any]:
    return {
        "id": segment.id,
        "ordinal": segment.ordinal,
        "start_ms": segment.start_ms,
        "end_ms": segment.end_ms,
        "speaker_label": segment.speaker_label,
        "speaker_name": segment.speaker_name,
        "text": segment.text,
        "evidence_hash": segment.evidence_hash,
        "words": json_loads(segment.words_json, []),
        "confidence": segment.confidence,
        "version": segment.version,
        "is_current": segment.is_current,
        "source_asset_id": segment.source_asset_id,
    }


def version_dict(db: Session, version: MinutesVersion) -> dict[str, Any]:
    content = json_loads(version.content_json, {})
    evidence_ids: set[int] = set()
    for field in ("topics", "decisions", "action_items", "open_questions", "risks"):
        for item in content.get(field) or []:
            for value in item.get("evidence_segment_ids", []) or []:
                try:
                    evidence_ids.add(int(value))
                except (TypeError, ValueError):
                    continue
    evidence_segments = []
    if evidence_ids:
        evidence_segments = [
            segment_dict(item)
            for item in db.scalars(
                select(TranscriptSegment)
                .where(TranscriptSegment.meeting_id == version.meeting_id, TranscriptSegment.id.in_(evidence_ids))
                .order_by(TranscriptSegment.ordinal)
            )
        ]
    return {
        "id": version.id,
        "version": version.version,
        "status": version.status,
        "source_digest": version.source_digest,
        "content": content,
        # The reader can render evidence immediately without a second request;
        # authorization is inherited from the already-authorized meeting.
        "evidence": evidence_segments,
        "action_items": [
            {
                "id": item.id,
                "title": item.title,
                "owner": item.owner_name,
                "due": item.due_text,
                "needs_confirmation": item.needs_confirmation,
                "status": item.status,
                "evidence_segment_ids": json_loads(item.evidence_json, []),
            }
            for item in db.scalars(select(ActionItem).where(ActionItem.minutes_version_id == version.id).order_by(ActionItem.id))
        ],
        "created_at": iso(version.created_at),
    }


def run_dict(db: Session, run: AgentRun) -> dict[str, Any]:
    revised = json_loads(run.revised_json, {})
    source_version = db.get(MinutesVersion, run.minutes_version_id)
    source = json_loads(source_version.content_json, {}) if source_version else {}
    candidate = revised or source
    evidence_ids: set[int] = set()
    for field in ("topics", "decisions", "action_items", "open_questions", "risks"):
        for item in candidate.get(field) or []:
            for value in item.get("evidence_segment_ids", []) or []:
                try:
                    evidence_ids.add(int(value))
                except (TypeError, ValueError):
                    continue
    # Evidence resolves across transcript versions: cited segments are never
    # deleted, so the approval page shows the exact original wording.
    evidence = []
    if evidence_ids:
        evidence = [
            segment_dict(item)
            for item in db.scalars(
                select(TranscriptSegment)
                .where(TranscriptSegment.meeting_id == run.meeting_id, TranscriptSegment.id.in_(evidence_ids))
                .order_by(TranscriptSegment.ordinal)
            )
        ]
    return {
        "id": run.id,
        "meeting_id": run.meeting_id,
        "minutes_version_id": run.minutes_version_id,
        "status": run.status,
        "current_round": run.current_round,
        "max_rounds": run.max_rounds,
        "score": run.score,
        # The three dimensions are recomputed from the stored issues, so a
        # score and its breakdown can never drift apart.
        "score_detail": score_dimensions(json_loads(run.issues_json, [])),
        "issues": json_loads(run.issues_json, []),
        "revised": revised,
        "source": source,
        "diff": minutes_diff(source, candidate),
        "evidence": evidence,
        "decision_reason": run.decision_reason,
        "steps": [
            {
                "id": step.id,
                "sequence": step.sequence,
                "node": step.node,
                "status": step.status,
                "summary": step.summary,
                "detail": json_loads(step.detail_json, {}),
                "duration_ms": step.duration_ms,
                "created_at": iso(step.created_at),
            }
            for step in db.scalars(select(AgentStep).where(AgentStep.run_id == run.id).order_by(AgentStep.sequence))
        ],
        "updated_at": iso(run.updated_at),
    }


def model_config_dict(item: AiModelConfig) -> dict[str, Any]:
    return {
        "id": item.id,
        "purpose": item.purpose,
        "provider": item.provider,
        "model": item.model,
        "base_url": item.base_url,
        "enabled": item.enabled,
        "updated_at": iso(item.updated_at),
    }


def prompt_dict(item: PromptTemplate) -> dict[str, Any]:
    return {
        "id": item.id,
        "purpose": item.purpose,
        "version": item.version,
        "name": item.name,
        "template": item.template,
        "variables": json_loads(item.variables_json, []),
        "enabled": item.enabled,
        "created_at": iso(item.created_at),
    }
