"""FastAPI dependencies: authentication and object-level authorization.

The rules live in app.application.authorization and
app.application.sessions; this module only translates them into FastAPI
dependencies and HTTP status codes."""

from __future__ import annotations

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from ..application.authorization import find_visible_meeting
from ..application.sessions import session_of_token
from ..database import get_db
from ..models import AgentRun, Meeting, User
from .cookies import ACCESS_COOKIE

bearer = HTTPBearer(auto_error=False)


def current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
) -> User:
    """The caller, from the bearer header or from the auth cookie.

    The cookie is what the browser uses: the credential never has to
    reach JavaScript.  The header stays for the clients that cannot
    keep cookies -- the MCP server, the command line tools.

    A token whose session was revoked is refused here even though its
    signature is still valid.  That is what makes a logout immediate.
    """
    token = credentials.credentials if credentials else ""
    if not token:
        token = request.cookies.get(ACCESS_COOKIE, "")
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="请先登录")
    user, _session, error = session_of_token(db, token)
    if error or user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=error or "请先登录")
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
