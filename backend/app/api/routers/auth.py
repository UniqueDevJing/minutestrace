"""Login and the current-user probe."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...application.authorization import issue_token, verify_password
from ...database import get_db
from ...models import User
from ...schemas import LoginRequest
from ..dependencies import current_user
from ..guards import (
    _DUMMY_HASH,
    _check_login_not_locked,
    _clear_login_failures,
    _record_login_failure,
)

router = APIRouter()


@router.post("/auth/login")
def login(payload: LoginRequest, request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    _check_login_not_locked(request, payload.username)
    user = db.scalar(select(User).where(User.username == payload.username))
    # Dummy hash keeps timing uniform for unknown/disabled users (no enumeration).
    password_ok = verify_password(payload.password, user.password_hash if user else _DUMMY_HASH)
    if not user or not user.enabled or not password_ok:
        _record_login_failure(request, payload.username)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="账号或密码错误")
    _clear_login_failures(request, payload.username)
    return {"token": issue_token(user), "user": {"id": user.id, "username": user.username, "display_name": user.display_name, "role": user.role}}


@router.get("/auth/me")
def me(user: User = Depends(current_user)) -> dict[str, Any]:
    return {"id": user.id, "username": user.username, "display_name": user.display_name, "role": user.role}
