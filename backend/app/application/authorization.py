"""Access rules and credential primitives, free of any web framework.

Two kinds of rule live here:

* Credential helpers (hashing, verification, token issuing).  They are
  used by the HTTP login route, by the seed script and by the MCP server.
* Visibility rules (find_visible_meeting / find_visible_run).  They
  answer "may this user see this row?" and return None instead of
  raising an HTTP error, so the transport layer decides how to report the
  refusal.  Refusing foreign rows as "not found" rather than "forbidden"
  is deliberate: it keeps resource IDs from being enumerable.

Two boundaries are enforced here, in this order:

* the **tenant** boundary -- a row of another workspace is not visible,
  not even to an administrator;
* the **ownership** boundary -- a member only sees the meetings they
  own, an administrator sees every meeting of their own workspace.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import AgentRun, Meeting, User
from ..workspaces import workspace_of



class ResourceNotFoundError(Exception):
    """The requested row is missing or outside the caller visibility."""


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_password(password: str, password_hash: str) -> bool:
    return bcrypt.checkpw(password.encode(), password_hash.encode())


def issue_token(user: User) -> str:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {"sub": str(user.id), "role": user.role, "iat": now, "exp": now + timedelta(minutes=settings.jwt_ttl_minutes)},
        settings.jwt_secret,
        algorithm="HS256",
    )


def find_visible_meeting(db: Session, meeting_id: int, user: User) -> Meeting | None:
    """Return the meeting when it exists and is visible to the given user.

    The tenant boundary comes first: a meeting of another workspace is
    invisible even to an administrator.  An administrator is an
    administrator *inside* a workspace; a cross-tenant administrator
    would make the isolation decorative.
    """
    meeting = db.get(Meeting, meeting_id)
    if not meeting:
        return None
    if int(meeting.workspace_id or 1) != workspace_of(user):
        return None
    if user.role != "admin" and meeting.owner_id != user.id:
        return None
    return meeting


def find_visible_run(db: Session, run_id: int, user: User) -> AgentRun | None:
    """Return the review run when it exists and is visible to the given user."""
    run = db.get(AgentRun, run_id)
    if not run:
        return None
    if find_visible_meeting(db, run.meeting_id, user) is None:
        return None
    return run
