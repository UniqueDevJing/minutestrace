"""FastAPI dependencies: authentication and object-level authorization.

The rules live in app.application.authorization; this module only
translates them into FastAPI dependencies and HTTP status codes."""

from __future__ import annotations

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from ..application.authorization import find_visible_meeting
from ..config import get_settings
from ..database import get_db
from ..models import AgentRun, Meeting, User

bearer = HTTPBearer(auto_error=False)


def current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
) -> User:
    if not credentials:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="请先登录")
    try:
        payload = jwt.decode(credentials.credentials, get_settings().jwt_secret, algorithms=["HS256"])
        user_id = int(payload["sub"])
    except (jwt.PyJWTError, KeyError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="登录已失效") from exc
    user = db.get(User, user_id)
    if not user or not user.enabled:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="账号不可用")
    return user


def require_admin(user: User = Depends(current_user)) -> User:
    if user.role != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="需要管理员权限")
    return user


def authorize_meeting(db: Session, meeting_id: int, user: User) -> Meeting:
    """Enforce object-level meeting access before any related resource is read or changed."""
    meeting = find_visible_meeting(db, meeting_id, user)
    if meeting is None:
        # Return 404 for foreign resources so IDs cannot be enumerated.
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="会议不存在")
    return meeting


def authorize_run(db: Session, run_id: int, user: User) -> AgentRun:
    """Apply the same ownership boundary to review runs and their event stream."""
    run = db.get(AgentRun, run_id)
    if not run:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="审校运行不存在")
    authorize_meeting(db, run.meeting_id, user)
    return run
