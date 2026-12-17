"""Phase 5 · 多租户：workspace_id 的隔离验收。

The isolation is only worth something if it is **enforced everywhere**,
not declared in a column.  This file proves the boundary at the four
places where a row can leak:

* the object level -- a meeting of another workspace is not found;
* the collection level -- a list of another workspace is empty;
* the retrieval level -- the search corpus of another workspace is not
  reachable, not even for an administrator;
* the export level -- the action items of another workspace are not
  exported.

And it proves the upgrade path: a database written before the column
exists gains it, with every row in the workspace it started in.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, inspect, select, text

from app.database import Base, SessionLocal, engine
from app.models import (
    ActionItem,
    AgentRun,
    Meeting,
    MinutesItem,
    MinutesVersion,
    SearchChunk,
    SearchPosting,
    TranscriptSegment,
    User,
    Workspace,
)
from app.utils import json_dumps


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def db_session():
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        yield db


def _user(db, username: str, *, workspace_id: int, role: str = "employee") -> User:
    user = User(
        workspace_id=workspace_id,
        username=username,
        display_name=username,
        password_hash="x" * 60,
        role=role,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _approved_meeting(db, owner: User, *, title: str, text: str = "决定由周岚负责迁移校验。"):
    """An approved meeting with one indexable, evidence-carrying item."""
    meeting = Meeting(
        workspace_id=owner.workspace_id,
        title=title,
        starts_at=datetime.now(timezone.utc).replace(tzinfo=None),
        owner_id=owner.id,
        participants_json=json_dumps(["周岚"]),
        status="ended",
    )
    db.add(meeting)
    db.flush()
    segment = TranscriptSegment(
        workspace_id=owner.workspace_id,
        meeting_id=meeting.id,
        version=1,
        is_current=True,
        ordinal=1,
        start_ms=0,
        end_ms=4800,
        speaker_label="speaker-0",
        speaker_name="周岚",
        text=text,
        evidence_hash="c" * 32,
    )
    db.add(segment)
    db.flush()
    version = MinutesVersion(
        workspace_id=owner.workspace_id,
        meeting_id=meeting.id,
        version=1,
        status="approved",
        source_digest="d" * 64,
        content_json=json_dumps({
            "summary": "讨论迁移校验。",
            "action_items": [{
                "text": "完成迁移校验",
                "owner": "周岚",
                "due": "周五前",
                "evidence_segment_ids": [segment.id],
            }],
        }),
        created_by=owner.id,
    )
    db.add(version)
    db.flush()
    db.add(
        ActionItem(
            workspace_id=owner.workspace_id,
            meeting_id=meeting.id,
            minutes_version_id=version.id,
            title="完成迁移校验",
            owner_name="周岚",
            due_text="周五前",
            status="open",
            evidence_json=json_dumps([segment.id]),
        )
    )
    db.commit()
    return meeting, version, segment


# ---------------------------------------------------------------------------
# the boundary
# ---------------------------------------------------------------------------


def test_a_meeting_of_another_workspace_is_not_found(db_session):
    from app.application.authorization import find_visible_meeting

    alice = _user(db_session, "alice", workspace_id=1)
    bob = _user(db_session, "bob", workspace_id=2)
    meeting, _version, _segment = _approved_meeting(
        db_session, bob, title="别家会议"
    )

    assert find_visible_meeting(db_session, meeting.id, alice) is None


def test_an_administrator_does_not_cross_the_tenant_boundary(db_session):
    from app.application.authorization import find_visible_meeting

    admin = _user(db_session, "admin-a", workspace_id=1, role="admin")
    bob = _user(db_session, "bob", workspace_id=2)
    meeting, _version, _segment = _approved_meeting(
        db_session, bob, title="别家会议"
    )

    # An administrator is an administrator *inside* a workspace.  A
    # cross-tenant administrator would make the isolation decorative.
    assert find_visible_meeting(db_session, meeting.id, admin) is None


def test_a_collection_of_another_workspace_is_empty(db_session):
    from app.application.read_models import visible_meetings

    alice = _user(db_session, "alice", workspace_id=1)
    bob = _user(db_session, "bob", workspace_id=2)
    _approved_meeting(db_session, bob, title="别家会议")

    statement = visible_meetings(select(Meeting), alice)
    assert list(db_session.scalars(statement)) == []


def test_the_search_corpus_of_another_workspace_is_unreachable(db_session):
    from app.infrastructure.search.index import rebuild_meeting_corpus
    from app.knowledge import search_approved

    alice = _user(db_session, "alice", workspace_id=1)
    bob = _user(db_session, "bob", workspace_id=2)
    meeting, _version, _segment = _approved_meeting(
        db_session, bob, title="别家会议", text="迁移校验由周岚负责。"
    )
    rebuild_meeting_corpus(db_session, meeting.id, trigger="approve")

    # The corpus of the other tenant is built and searchable -- by its
    # own member.
    assert search_approved(db_session, bob, "迁移校验")
    # ... and by nobody else.
    assert search_approved(db_session, alice, "迁移校验") == []


def test_the_export_of_another_workspace_is_empty(db_session):
    from app.application.read_models import action_item_export_rows

    alice = _user(db_session, "alice", workspace_id=1, role="admin")
    bob = _user(db_session, "bob", workspace_id=2)
    _approved_meeting(db_session, bob, title="别家会议")

    # The administrator of the first workspace gets nothing from the
    # second one.
    assert action_item_export_rows(db_session, alice) == []


def test_the_corpus_carries_the_tenant_of_its_meeting(db_session):
    from app.infrastructure.search.index import rebuild_meeting_corpus

    bob = _user(db_session, "bob", workspace_id=2)
    meeting, _version, _segment = _approved_meeting(
        db_session, bob, title="别家会议", text="迁移校验由周岚负责。"
    )
    rebuild_meeting_corpus(db_session, meeting.id, trigger="approve")

    chunk = db_session.scalar(select(SearchChunk).where(SearchChunk.meeting_id == meeting.id))
    posting = db_session.scalar(select(SearchPosting).where(SearchPosting.chunk_id == chunk.id))
    item = db_session.scalar(select(MinutesItem).where(MinutesItem.meeting_id == meeting.id))

    assert chunk.workspace_id == 2
    assert posting.workspace_id == 2
    assert item.workspace_id == 2


def test_a_new_meeting_belongs_to_the_workspace_of_its_owner(db_session):
    from app.workspaces import workspace_of

    bob = _user(db_session, "bob", workspace_id=2)
    assert workspace_of(bob) == 2


# ---------------------------------------------------------------------------
# the workspace itself
# ---------------------------------------------------------------------------


def test_the_default_workspace_is_created_once(db_session):
    from app.workspaces import ensure_default_workspace

    first = ensure_default_workspace(db_session)
    db_session.commit()
    second = ensure_default_workspace(db_session)

    assert first.id == 1
    assert second.id == first.id
    assert db_session.scalar(select(Workspace).where(Workspace.id == 1)) is not None


# ---------------------------------------------------------------------------
# the upgrade path
# ---------------------------------------------------------------------------


def test_an_existing_installation_gains_the_tenant_column(tmp_path):
    """A database written before the tenant column exists is upgraded.

    Every row lands in the workspace the installation started in, and
    the indexes that carry the tenant key are created.
    """
    from app.database import apply_migrations

    legacy = create_engine(f"sqlite:///{(tmp_path / 'legacy.db').as_posix()}")
    with legacy.begin() as connection:
        connection.execute(text(
            "CREATE TABLE mt_user (id INTEGER PRIMARY KEY, username VARCHAR(50), "
            "display_name VARCHAR(80), password_hash VARCHAR(120))"
        ))
        connection.execute(text("INSERT INTO mt_user VALUES (1, 'zhou', '周岚', 'x')"))
        connection.execute(text(
            "CREATE TABLE mt_meeting (id INTEGER PRIMARY KEY, title VARCHAR(120), "
            "owner_id INTEGER NOT NULL, starts_at DATETIME NOT NULL, status VARCHAR(24))"
        ))
        connection.execute(text(
            "INSERT INTO mt_meeting VALUES (1, '旧会议', 1, '2026-12-16 09:00:00', 'ended')"
        ))
        connection.execute(text(
            "CREATE TABLE mt_search_chunk (id INTEGER PRIMARY KEY, meeting_id INTEGER NOT NULL, "
            "minutes_version_id INTEGER NOT NULL, minutes_item_id INTEGER NOT NULL, "
            "token_count INTEGER NOT NULL)"
        ))
        connection.execute(text("INSERT INTO mt_search_chunk VALUES (1, 1, 1, 1, 42)"))
        connection.execute(text(
            "CREATE TABLE mt_search_posting (id INTEGER PRIMARY KEY, term VARCHAR(64) NOT NULL, "
            "chunk_id INTEGER NOT NULL, meeting_id INTEGER NOT NULL, tf INTEGER NOT NULL)"
        ))
        connection.execute(text("INSERT INTO mt_search_posting VALUES (1, '迁移', 1, 1, 2)"))

    apply_migrations(legacy)
    apply_migrations(legacy)  # idempotent

    inspector = inspect(legacy)
    with legacy.connect() as connection:
        for table in ("mt_user", "mt_meeting", "mt_search_chunk", "mt_search_posting"):
            columns = {column["name"] for column in inspector.get_columns(table)}
            assert "workspace_id" in columns, f"{table} 缺少 workspace_id"
        # Every pre-existing row belongs to the default workspace.
        assert connection.execute(text("SELECT workspace_id FROM mt_user WHERE id = 1")).scalar() == 1
        assert connection.execute(text("SELECT workspace_id FROM mt_meeting WHERE id = 1")).scalar() == 1
        # The retrieval rows copy the tenant of their meeting.
        assert connection.execute(text("SELECT workspace_id FROM mt_search_chunk WHERE id = 1")).scalar() == 1
        assert connection.execute(text("SELECT workspace_id FROM mt_search_posting WHERE id = 1")).scalar() == 1
        # The default workspace exists.
        assert connection.execute(text("SELECT COUNT(*) FROM mt_workspace")).scalar() >= 1

    indexes = {
        index["name"]
        for table in inspector.get_table_names()
        for index in inspector.get_indexes(table)
    }
    for expected in (
        "ix_mt_search_posting_term_workspace_owner",
        "ix_mt_search_chunk_workspace_owner_len",
        "ix_mt_meeting_workspace_owner_starts_at",
    ):
        assert expected in indexes, f"升级后缺少索引 {expected}"


def test_a_row_of_the_domain_layer_never_crosses_the_tenant(db_session):
    """The review run of another workspace is invisible as well."""
    from app.application.authorization import find_visible_run

    alice = _user(db_session, "alice", workspace_id=1)
    bob = _user(db_session, "bob", workspace_id=2)
    meeting, version, _segment = _approved_meeting(
        db_session, bob, title="别家会议"
    )
    run = AgentRun(
        workspace_id=bob.workspace_id,
        meeting_id=meeting.id,
        minutes_version_id=version.id,
        status="waiting_human",
    )
    db_session.add(run)
    db_session.commit()

    assert find_visible_run(db_session, run.id, alice) is None
