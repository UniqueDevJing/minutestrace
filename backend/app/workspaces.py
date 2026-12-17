"""租户边界：工作区。

A *workspace* is the unit of isolation.  One deployment can serve several
companies, and the rule is simple: **a caller only ever reaches the rows
of the workspace they belong to** -- there is no query, export, retrieval
or MCP tool that crosses that line.

The rules live here, free of any web framework, so that the HTTP layer,
the MCP server and the worker all enforce the same boundary.

Two things are deliberate:

* ``workspace_id`` is stored on the rows themselves (see
  :class:`app.models.WorkspaceMixin`) instead of being resolved through
  a join at every read.  The retrieval index answers "which rows may
  this tenant see" with an index scan; a join per candidate row would
  put the tenant boundary back into the hot path.
* An administrator is an administrator *inside* a workspace.  There is no
  cross-tenant administrator in this product: the moment one exists, the
  isolation is gone.
"""
from __future__ import annotations

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from .models import DEFAULT_WORKSPACE_ID, Meeting, User, Workspace

__all__ = [
    "DEFAULT_WORKSPACE_ID",
    "DEFAULT_WORKSPACE_SLUG",
    "ensure_default_workspace",
    "meeting_visibility",
    "owner_visibility",
    "workspace_of",
]


#: The slug of the workspace every installation starts in.
DEFAULT_WORKSPACE_SLUG = "default"


def workspace_of(user: User) -> int:
    """The workspace a user belongs to.

    A user row written before the column existed carries ``NULL`` there;
    such a user belongs to the default workspace, which is where every
    row written before the column existed lives as well.
    """
    return int(user.workspace_id or DEFAULT_WORKSPACE_ID)


def ensure_default_workspace(db: Session) -> Workspace:
    """Make sure the default workspace exists, and return it.

    Called on every start: the migration adds the column to every table,
    but only this creates the row the column points at.  It is idempotent
    and safe to run concurrently -- a losing racer simply reads the row
    the winner inserted.
    """
    existing = db.get(Workspace, DEFAULT_WORKSPACE_ID)
    if existing is not None:
        return existing
    workspace = Workspace(
        id=DEFAULT_WORKSPACE_ID,
        name="默认工作区",
        slug=DEFAULT_WORKSPACE_SLUG,
        enabled=True,
    )
    db.add(workspace)
    db.flush()
    return workspace


def user_in_workspace(db: Session, user: User, workspace_id: int) -> bool:
    """Whether the user belongs to the given workspace."""
    return workspace_of(user) == int(workspace_id)


def meeting_visibility(user: User, meeting_class=Meeting):
    """The visibility filter of a meeting: the tenant always, the owner for members.

    Every collection endpoint filters with this one clause, so that a
    query can never reach a meeting of another workspace -- and so that
    the index that serves it is the one the tenant key leads.

    ``meeting_class`` may be an alias of ``Meeting``: a query that joins
    two meetings (the one a decision came from and the one that replaced
    it) has to apply the same rule to both sides.
    """
    tenant = meeting_class.workspace_id == workspace_of(user)
    if user.role == "admin":
        return tenant
    return and_(tenant, meeting_class.owner_id == user.id)


def owner_visibility(user: User, owner_column, workspace_column):
    """The visibility filter of a row that carries the owner and the tenant itself.

    Used by the tables that denormalise both (the retrieval index, the
    action items): the tenant clause and the owner clause are two
    equalities on one index, not two joins.
    """
    tenant = workspace_column == workspace_of(user)
    if user.role == "admin":
        return tenant
    return and_(tenant, owner_column == user.id)


def members_of_workspace(db: Session, workspace_id: int) -> list[User]:
    """The accounts of one workspace.

    The query the ``ix_mt_user_workspace_id`` index serves.
    """
    return list(
        db.scalars(
            select(User)
            .where(User.workspace_id == workspace_id, User.enabled.is_(True))
            .order_by(User.id)
        )
    )
