"""登录、刷新、注销与当前用户探针。

The session model (see :mod:`app.application.sessions`) is what makes a
logout immediate: the access token points at a session row, and a
revoked session refuses the token even though its signature is still
valid.

The transport is a cookie (see :mod:`app.api.cookies`), so that a
credential never reaches JavaScript.  The body of the login response
still carries the token for the clients that need it -- the MCP server
and command line tools -- but the browser never uses it.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...application.authorization import verify_password
from ...application.events import record_audit
from ...application.sessions import (
    active_sessions,
    issue_session,
    revoke_family,
    rotate_session,
    revoke_session,
    session_of_token,
)
from ...database import get_db
from ...models import AuthSession, User
from ...schemas import LoginRequest
from ..cookies import (
    ACCESS_COOKIE,
    clear_auth_cookies,
    read_refresh_token,
    set_auth_cookies,
)
from ..dependencies import current_user
from ..guards import (
    _DUMMY_HASH,
    _check_login_not_locked,
    _clear_login_failures,
    _record_login_failure,
)

router = APIRouter()


def _client_ip(request: Request) -> str:
    """The address of the caller, as far as the proxy chain tells."""
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()[:64]
    return (request.client.host if request.client else "")[:64]


@router.post("/auth/login")
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _check_login_not_locked(request, payload.username)
    user = db.scalar(select(User).where(User.username == payload.username))
    # Dummy hash keeps timing uniform for unknown/disabled users (no enumeration).
    password_ok = verify_password(payload.password, user.password_hash if user else _DUMMY_HASH)
    if not user or not user.enabled or not password_ok:
        _record_login_failure(request, payload.username)
        # A refused login is an audit entry of its own: who tried, from
        # where, and with which account name.
        record_audit(
            db,
            "auth.login",
            target_type="user",
            target_id=user.id if user else None,
            actor=user if (user and user.enabled) else None,
            detail={"username": payload.username},
            outcome="denied",
            ip=_client_ip(request),
            user_agent=request.headers.get("user-agent", ""),
            commit=True,
        )
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="账号或密码错误")
    _clear_login_failures(request, payload.username)

    session, access_token, refresh_token = issue_session(
        db,
        user,
        ip=_client_ip(request),
        user_agent=request.headers.get("user-agent", ""),
    )
    record_audit(
        db,
        "auth.login",
        target_type="user",
        target_id=user.id,
        actor=user,
        detail={"username": payload.username, "session_id": session.id},
        ip=_client_ip(request),
        user_agent=request.headers.get("user-agent", ""),
    )
    db.commit()
    set_auth_cookies(response, access_token, refresh_token)
    return {
        "token": access_token,
        "refresh_token": refresh_token,
        "expires_in": session.access_expires_at,
        "user": {
            "id": user.id,
            "username": user.username,
            "display_name": user.display_name,
            "role": user.role,
        },
    }


@router.post("/auth/refresh")
def refresh(request: Request, response: Response, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Exchange the refresh cookie for a new pair of tokens.

    The refresh token is single use.  Presenting one that was already
    exchanged revokes the whole login -- the token was copied.
    """
    token = read_refresh_token(request)
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="缺少刷新凭证")
    user, session, access_token, refresh_token, error = rotate_session(
        db,
        token,
        ip=_client_ip(request),
        user_agent=request.headers.get("user-agent", ""),
    )
    if error:
        record_audit(
            db,
            "auth.refresh",
            target_type="user",
            target_id=None,
            outcome="denied",
            detail={"reason": error},
            ip=_client_ip(request),
            user_agent=request.headers.get("user-agent", ""),
            commit=True,
        )
        clear_auth_cookies(response)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=error)
    record_audit(
        db,
        "auth.refresh",
        target_type="user",
        target_id=user.id,
        actor=user,
        detail={"session_id": session.id},
        ip=_client_ip(request),
        user_agent=request.headers.get("user-agent", ""),
    )
    db.commit()
    set_auth_cookies(response, access_token, refresh_token)
    return {
        "token": access_token,
        "refresh_token": refresh_token,
        "expires_in": session.access_expires_at,
        "user": {
            "id": user.id,
            "username": user.username,
            "display_name": user.display_name,
            "role": user.role,
        },
    }


@router.post("/auth/logout")
def logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> dict[str, Any]:
    """End the session.

    The whole family of tokens is revoked, so the access token that
    carried this request stops working **immediately** -- not after the
    twelve hours its signature would allow.
    """
    _user, session, _error = session_of_token(db, _bearer_token(request))
    if session is not None:
        revoke_session(db, session)
        record_audit(
            db,
            "auth.logout",
            target_type="user",
            target_id=user.id,
            actor=user,
            detail={"session_id": session.id},
            ip=_client_ip(request),
            user_agent=request.headers.get("user-agent", ""),
        )
        db.commit()
    clear_auth_cookies(response)
    return {"ok": True}


def _bearer_token(request: Request) -> str:
    """The access token of the request, from the header or the cookie."""
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return request.cookies.get(ACCESS_COOKIE, "")


@router.get("/auth/me")
def me(user: User = Depends(current_user)) -> dict[str, Any]:
    return {"id": user.id, "username": user.username, "display_name": user.display_name, "role": user.role}


@router.get("/auth/sessions")
def list_sessions(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    """The sessions of the caller that are still usable.

    "Log out the other devices" needs this list; it is also the honest
    answer to "where is my account logged in right now".
    """
    _user, current, _error = session_of_token(db, _bearer_token(request))
    rows = active_sessions(db, user)
    return {
        "items": [
            {
                "id": row.id,
                "current": bool(current and row.id == current.id),
                "issued_at": row.issued_at.isoformat() if row.issued_at else "",
                "expires_at": row.refresh_expires_at.isoformat() if row.refresh_expires_at else "",
                "user_agent": row.user_agent,
                "ip": row.ip,
            }
            for row in rows
        ]
    }


@router.delete("/auth/sessions/{session_id}")
def revoke_one_session(
    session_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> dict[str, Any]:
    """Revoke one of the caller's sessions (one device)."""
    row = db.get(AuthSession, session_id)
    if not row or row.user_id != user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="会话不存在")
    revoke_family(db, row.family_id)
    record_audit(
        db,
        "auth.revoke_session",
        target_type="user",
        target_id=user.id,
        actor=user,
        detail={"session_id": session_id},
    )
    db.commit()
    return {"ok": True}
