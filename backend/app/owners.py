"""Resolve an owner name to the account that owns it.

The minutes record who owns an action item as a *name*, because that is
what the transcript says.  The database, however, can only filter on
identifiers: "我负责的" needs an id, not a string comparison.

This module bridges the two.  It matches a name against the accounts of
this installation -- the display name first, the login name second -- and
returns the account id, or ``None`` when the name belongs to somebody who
has no account here (an external participant, or a participant that was
never invited).

A ``None`` is a legitimate answer and not a failure: the item still
carries the name in ``owner_name`` / ``owner_text``, so the human-readable
value is never lost.  What is missing is only the *join key* -- and an
invented key would be worse than an absent one.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import User

__all__ = ["owner_user_map", "resolve_owner_id"]


def owner_user_map(db: Session) -> dict[str, int]:
    """Map every known account name to its user id.

    One query for the whole install; callers resolve many owners against
    it instead of issuing one lookup per owner.
    """
    rows = db.execute(select(User.id, User.display_name, User.username)).all()
    mapping: dict[str, int] = {}
    for user_id, display_name, username in rows:
        for candidate in (display_name, username):
            name = str(candidate or "").strip()
            if name and name not in mapping:
                mapping[name] = int(user_id)
    return mapping


def resolve_owner_id(owner_text: str | None, mapping: dict[str, int]) -> int | None:
    """The account id behind an owner name, or ``None`` when unknown."""
    name = str(owner_text or "").strip()
    if not name:
        return None
    return mapping.get(name)
