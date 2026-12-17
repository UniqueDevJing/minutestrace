"""会话：签发、轮换、吊销与复用检测。

The credential primitives live here, free of any web framework, so that
the HTTP login route, the MCP server and the tests all use the same
rules.

The model is the one every modern system converges on, and the reason
each part exists is worth stating:

* **a session row** -- so that a logout can *revoke* something.  A
  stateless token cannot be taken back; a token that points at a row
  can.  This is what turns "登出后最长 12 小时仍有效" into "登出即时失效".
* **rotation** -- the refresh token is single use.  Every refresh
  produces a new one and retires the old one.  A long-lived credential
  that never changes is a credential that leaks forever.
* **reuse detection** -- if a *retired* refresh token is presented
  again, the token was copied.  The correct response is to revoke the
  whole family, because we cannot tell which copy is the thief's.
* **the family** -- the chain of tokens of one login.  It is the unit
  that gets revoked, so a logout really does end the session.
"""
from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone

import jwt
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import AuthSession, User
from ..workspaces import workspace_of

__all__ = [
    "REFRESH_REUSE_REASON",
    "REVOKED_LOGOUT",
    "REVOKED_ROTATED",
    "hash_token",
    "issue_session",
    "revoke_family",
    "rotate_session",
    "session_of_token",
    "token_payload",
]


#: The reason written on a session whose token was replaced by a rotation.
REVOKED_ROTATED = "rotated"
#: The reason written on a session that was logged out.
REVOKED_LOGOUT = "logout"
#: The reason written on a family that was revoked because a retired
#: refresh token was presented again.
REFRESH_REUSE_REASON = "refresh_reuse"


def hash_token(token: str) -> str:
    """The stored form of a refresh token.

    SHA-256 of a high-entropy random string: the hash cannot be turned
    back into the token, and a leaked table is not a leaked credential.
    """
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def token_payload(user: User, session: AuthSession) -> dict[str, object]:
    """The claims of an access token.

    ``sid`` is the session the token belongs to.  Without it the token
    could not be revoked, which is the whole point of the session.
    """
    settings = get_settings()
    now = _now()
    return {
        "sub": str(user.id),
        "role": user.role,
        "sid": session.id,
        "jti": uuid.uuid4().hex,
        "iat": now,
        "exp": now + timedelta(minutes=settings.jwt_ttl_minutes),
    }


def issue_session(
    db: Session,
    user: User,
    *,
    family_id: str | None = None,
    ip: str = "",
    user_agent: str = "",
) -> tuple[AuthSession, str, str]:
    """Create a session and its two tokens.

    Returns ``(session, access_token, refresh_token)``.  The refresh
    token is returned **once** and never stored: only its hash goes
    into the database.
    """
    settings = get_settings()
    now = _now()
    refresh_token = secrets.token_urlsafe(48)
    session = AuthSession(
        workspace_id=workspace_of(user),
        user_id=user.id,
        family_id=family_id or uuid.uuid4().hex,
        refresh_hash=hash_token(refresh_token),
        issued_at=now,
        access_expires_at=now + timedelta(minutes=settings.jwt_ttl_minutes),
        refresh_expires_at=now + timedelta(days=settings.refresh_ttl_days),
        ip=(ip or "")[:64],
        user_agent=(user_agent or "")[:240],
    )
    db.add(session)
    db.flush()
    access_token = jwt.encode(
        token_payload(user, session), settings.jwt_secret, algorithm="HS256"
    )
    return session, access_token, refresh_token


def session_of_token(db: Session, token: str) -> tuple[User | None, AuthSession | None, str]:
    """Resolve an access token to its user and session.

    Returns ``(user, session, error)``.  ``error`` is empty when the
    token is good.  A token whose session was revoked is refused even
    though the signature is still valid -- that is the immediate
    logout.
    """
    settings = get_settings()
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
        user_id = int(payload["sub"])
    except (jwt.PyJWTError, KeyError, ValueError):
        return None, None, "登录已失效"
    user = db.get(User, user_id)
    if not user or not user.enabled:
        return None, None, "账号不可用"
    sid = payload.get("sid")
    if sid is None:
        # A token issued before the session table existed.  It carries
        # no session, so it cannot be revoked; it expires on its own.
        return user, None, ""
    session = db.get(AuthSession, int(sid))
    if session is None:
        return None, None, "登录已失效"
    if session.revoked_at is not None:
        return None, None, "登录已失效"
    if session.user_id != user.id:
        return None, None, "登录已失效"
    return user, session, ""


def rotate_session(
    db: Session,
    refresh_token: str,
    *,
    ip: str = "",
    user_agent: str = "",
) -> tuple[User | None, AuthSession | None, str, str, str]:
    """Exchange a refresh token for a new pair.

    Returns ``(user, session, access_token, refresh_token, error)``.

    A *reused* -- that is, already rotated -- refresh token revokes the
    whole family: the token was copied, and we cannot tell which copy
    belongs to the thief.
    """
    now = _now()
    digest = hash_token(refresh_token)
    session = db.scalar(
        select(AuthSession).where(AuthSession.refresh_hash == digest)
    )
    if session is None:
        return None, None, "", "", "刷新凭证无效"
    if session.revoked_at is not None and session.revoked_reason == REVOKED_ROTATED:
        # The token was already exchanged: this is a replay.
        revoke_family(db, session.family_id, reason=REFRESH_REUSE_REASON)
        db.commit()
        return None, None, "", "", "刷新凭证已被使用，出于安全已注销该会话"
    if session.revoked_at is not None:
        return None, None, "", "", "会话已注销"
    if session.refresh_expires_at <= now:
        return None, None, "", "", "刷新凭证已过期"
    user = db.get(User, session.user_id)
    if not user or not user.enabled:
        return None, None, "", "", "账号不可用"

    # The old member of the family is retired and remembers its
    # successor; the new member takes its place.
    new_session, access_token, new_refresh = issue_session(
        db, user, family_id=session.family_id, ip=ip, user_agent=user_agent
    )
    session.rotated_to_id = new_session.id
    session.revoked_at = now
    session.revoked_reason = REVOKED_ROTATED
    db.flush()
    return user, new_session, access_token, new_refresh, ""


def revoke_family(db: Session, family_id: str, *, reason: str = REVOKED_LOGOUT) -> int:
    """Revoke every session of one login.  Returns how many were revoked."""
    now = _now()
    result = db.execute(
        update(AuthSession)
        .where(AuthSession.family_id == family_id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=now, revoked_reason=reason[:120])
    )
    return int(result.rowcount or 0)


def revoke_session(db: Session, session: AuthSession, *, reason: str = REVOKED_LOGOUT) -> None:
    """Revoke one session and its family."""
    revoke_family(db, session.family_id, reason=reason)


def active_sessions(db: Session, user: User) -> list[AuthSession]:
    """The sessions of one user that are still usable.

    The query the ``ix_mt_auth_session_user`` index serves: it is what
    "log out the other devices" reads.
    """
    return list(
        db.scalars(
            select(AuthSession)
            .where(AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None))
            .order_by(AuthSession.issued_at.desc())
        )
    )
