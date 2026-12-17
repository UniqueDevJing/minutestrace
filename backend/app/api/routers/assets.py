"""Signed, time-limited public asset links."""

from __future__ import annotations

import time
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from ...database import get_db
from ...models import MeetingAsset
from ...worker import sign_asset

router = APIRouter()


@router.get("/assets/public/{asset_id}", include_in_schema=False)
def public_asset(asset_id: int, expires: int, sig: str, db: Session = Depends(get_db)) -> FileResponse:
    if expires < int(time.time()) or not __import__("hmac").compare_digest(sign_asset(asset_id, expires), sig):
        raise HTTPException(status_code=403, detail="资源链接已失效")
    asset = db.get(MeetingAsset, asset_id)
    if not asset or not Path(asset.storage_path).is_file():
        raise HTTPException(status_code=404, detail="资源不存在")
    return FileResponse(asset.storage_path, media_type=asset.media_type, filename=asset.file_name)
