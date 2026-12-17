"""Transcript segment editing (each edit creates a new transcript version)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...application.serializers import segment_dict
from ...database import get_db
from ...models import TranscriptSegment, User
from ...schemas import SegmentUpdate
from ...utils import json_loads
from ...worker import create_transcript_version, current_segments
from ..dependencies import authorize_meeting, current_user

router = APIRouter()


@router.patch("/transcript-segments/{segment_id}")
def update_segment(segment_id: int, payload: SegmentUpdate, db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    segment = db.get(TranscriptSegment, segment_id)
    if not segment:
        raise HTTPException(status_code=404, detail="转写片段不存在")
    authorize_meeting(db, segment.meeting_id, user)
    current = current_segments(db, segment.meeting_id)
    # Editing by an older segment ID edits its current counterpart (same
    # ordinal); the cited historical row itself is never rewritten.
    target = next((item for item in current if item.ordinal == segment.ordinal), None)
    if target is None:
        raise HTTPException(status_code=409, detail="该片段在当前转写版本中不存在，请刷新后重试")
    values = payload.model_dump(exclude_unset=True)
    copied = [
        {
            "start_ms": item.start_ms,
            "end_ms": item.end_ms,
            "speaker_label": item.speaker_label,
            "speaker_name": values.get("speaker_name", item.speaker_name) if item.id == target.id else item.speaker_name,
            "text": values.get("text", item.text) if item.id == target.id else item.text,
            "words": json_loads(item.words_json, []),
            "confidence": item.confidence,
        }
        for item in current
    ]
    new_version = create_transcript_version(
        db, segment.meeting_id, copied, source_asset_id=target.source_asset_id
    )
    db.commit()
    updated = db.scalar(select(TranscriptSegment).where(
        TranscriptSegment.meeting_id == segment.meeting_id,
        TranscriptSegment.version == new_version,
        TranscriptSegment.ordinal == segment.ordinal,
    ))
    return segment_dict(updated)
