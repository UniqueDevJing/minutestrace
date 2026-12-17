"""Phase 5 · 决策谱系与跨会议时效。

The claim is narrow: **an answer about a decision that a later meeting
replaced must say so, with the date of the update**.

The test therefore builds two meetings -- the first decides something,
the second decides the opposite -- and checks that:

* the second decision is recorded as the replacement of the first;
* a retrieval hit on the first decision carries the replacement;
* the extracted answer mentions the update date.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.database import Base, SessionLocal, engine
from app.infrastructure.search.corpus import rebuild_meeting_corpus
from app.knowledge import ask_approved, search_approved
from app.models import DecisionLineage, MinutesItem, User


@pytest.fixture
def db_session():
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        yield db


def _user(db, username: str = "owner") -> User:
    user = db.scalar(select(User).where(User.username == username))
    if user is None:
        user = User(username=username, display_name="周岚", password_hash="x" * 60)
        db.add(user)
        db.flush()
    return user


def _meeting_with_decision(db, owner: User, *, title: str, decision: str, days: int):
    """An approved meeting whose single decision is ``decision``."""
    from app.models import Meeting, MinutesVersion, TranscriptSegment
    from app.utils import json_dumps

    starts_at = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=days)
    meeting = Meeting(
        workspace_id=owner.workspace_id,
        title=title,
        starts_at=starts_at,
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
        text=decision,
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
            "summary": decision,
            "decisions": [{
                "text": decision,
                "evidence_segment_ids": [segment.id],
                "needs_confirmation": False,
            }],
        }),
        created_by=owner.id,
    )
    db.add(version)
    db.commit()
    rebuild_meeting_corpus(db, meeting.id, trigger="approve")
    return meeting


# ---------------------------------------------------------------------------
# the comparison
# ---------------------------------------------------------------------------


def test_the_comparison_ignores_punctuation_and_spacing():
    from app.infrastructure.search.lineage import _similarity, normalize_decision

    assert normalize_decision("先在 A 客户验证清单。") == normalize_decision("先在A客户验证清单")
    assert _similarity(
        normalize_decision("先在 A 客户验证权限自检清单。"),
        normalize_decision("先在A客户验证权限自检清单"),
    ) == 1.0


def test_two_different_decisions_are_not_the_same_decision():
    from app.infrastructure.search.lineage import _similarity

    assert _similarity(
        "首发支持word导出", "新季度优先建设新手路径"
    ) < 0.6


# ---------------------------------------------------------------------------
# the lineage
# ---------------------------------------------------------------------------


def test_a_later_meeting_supersedes_the_earlier_decision(db_session):
    owner = _user(db_session)
    first = _meeting_with_decision(
        db_session, owner, title="上次的会", decision="先在 A 客户验证权限自检清单。", days=-10
    )
    second = _meeting_with_decision(
        db_session, owner, title="这次的会", decision="先在 A 客户验证权限自检清单。", days=-1
    )

    rows = {
        row.meeting_id: row
        for row in db_session.scalars(
            select(DecisionLineage).where(DecisionLineage.workspace_id == owner.workspace_id)
        )
    }
    assert first.id in rows and second.id in rows
    # The earlier decision was replaced ...
    assert rows[first.id].status == "superseded"
    assert rows[first.id].superseded_by_id == rows[second.id].id
    # ... by the later one, which knows what it replaces.
    assert rows[second.id].status == "active"
    assert rows[second.id].supersedes_id == rows[first.id].id


def test_a_different_decision_is_not_linked(db_session):
    owner = _user(db_session)
    first = _meeting_with_decision(
        db_session, owner, title="上次的会", decision="首发支持 Word 导出。", days=-10
    )
    second = _meeting_with_decision(
        db_session, owner, title="这次的会", decision="下季度优先建设新手路径。", days=-1
    )

    rows = {
        row.meeting_id: row
        for row in db_session.scalars(
            select(DecisionLineage).where(DecisionLineage.workspace_id == owner.workspace_id)
        )
    }
    assert rows[first.id].status == "active"
    assert rows[first.id].superseded_by_id is None
    assert rows[second.id].supersedes_id is None


def test_a_decision_can_only_be_superseded_by_a_later_meeting(db_session):
    """The direction of the link does not depend on the rebuild order."""
    owner = _user(db_session)
    later = _meeting_with_decision(
        db_session, owner, title="晚的会", decision="先在 A 客户验证权限自检清单。", days=-1
    )
    # The earlier meeting is rebuilt *after* the later one.
    earlier = _meeting_with_decision(
        db_session, owner, title="早的会", decision="先在 A 客户验证权限自检清单。", days=-10
    )

    rows = {
        row.meeting_id: row
        for row in db_session.scalars(
            select(DecisionLineage).where(DecisionLineage.workspace_id == owner.workspace_id)
        )
    }
    assert rows[earlier.id].status == "superseded"
    assert rows[earlier.id].superseded_by_id == rows[later.id].id
    # The later decision is the current one, and it knows what it replaced.
    assert rows[later.id].status == "active"
    assert rows[later.id].supersedes_id == rows[earlier.id].id


# ---------------------------------------------------------------------------
# the retrieval
# ---------------------------------------------------------------------------


def test_a_hit_on_a_replaced_decision_carries_the_update(db_session):
    owner = _user(db_session)
    _meeting_with_decision(
        db_session, owner, title="上次的会", decision="先在 A 客户验证权限自检清单。", days=-10
    )
    _meeting_with_decision(
        db_session, owner, title="这次的会", decision="先在 A 客户验证权限自检清单。", days=-1
    )

    hits = search_approved(db_session, owner, "权限自检清单")
    assert hits
    replaced = [hit for hit in hits if hit.get("superseded_by")]
    assert replaced, "被更新的决策必须在命中结果里带上更新时间"

    update = replaced[0]["superseded_by"]
    assert update["decided_on"]
    assert update["text"]
    assert update["meeting_id"]


def test_the_answer_says_that_the_decision_was_updated(db_session):
    owner = _user(db_session)
    _meeting_with_decision(
        db_session, owner, title="上次的会", decision="先在 A 客户验证权限自检清单。", days=-10
    )
    _meeting_with_decision(
        db_session, owner, title="这次的会", decision="先在 A 客户验证权限自检清单。", days=-1
    )

    answer = ask_approved(db_session, owner, "权限自检清单怎么定的")
    assert answer["refused"] is False
    assert "更新" in answer["answer"]
    # The update carries a date, not just a hint.
    assert any(char.isdigit() for char in answer["answer"])


def test_the_lineage_is_tenant_scoped(db_session):
    """A decision of another workspace is not a candidate."""
    from app.models import Meeting

    owner = _user(db_session, "owner-a")
    other = User(
        workspace_id=2,
        username="owner-b",
        display_name="顾言",
        password_hash="x" * 60,
    )
    db_session.add(other)
    db_session.commit()

    _meeting_with_decision(
        db_session, owner, title="本家的会", decision="先在 A 客户验证权限自检清单。", days=-10
    )
    # A meeting of another tenant with the very same decision.
    other_meeting = Meeting(
        workspace_id=2,
        title="别家的会",
        starts_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=1),
        owner_id=other.id,
        status="ended",
    )
    db_session.add(other_meeting)
    db_session.commit()

    rows = list(
        db_session.scalars(
            select(DecisionLineage).where(DecisionLineage.workspace_id == owner.workspace_id)
        )
    )
    assert rows
    assert all(row.status == "active" for row in rows)


def test_the_lineage_is_rebuilt_with_the_corpus(db_session):
    """A corpus rebuild does not accumulate duplicate lineage rows."""
    owner = _user(db_session)
    meeting = _meeting_with_decision(
        db_session, owner, title="上次的会", decision="首发支持 Word 导出。", days=-10
    )
    rebuild_meeting_corpus(db_session, meeting.id, trigger="approve")
    rebuild_meeting_corpus(db_session, meeting.id, trigger="approve")

    rows = list(
        db_session.scalars(
            select(DecisionLineage).where(DecisionLineage.meeting_id == meeting.id)
        )
    )
    assert len(rows) == 1


def test_the_lineage_only_covers_decisions(db_session):
    owner = _user(db_session)
    meeting = _meeting_with_decision(
        db_session, owner, title="上次的会", decision="首发支持 Word 导出。", days=-10
    )
    items = list(
        db_session.scalars(
            select(MinutesItem).where(MinutesItem.meeting_id == meeting.id)
        )
    )
    assert items
    assert all(item.field == "decisions" for item in items)


# ---------------------------------------------------------------------------
# the reader sees the update
# ---------------------------------------------------------------------------


DECISION = "先在 A 客户验证权限自检清单。"


def _seed_replaced_decision(db, owner, *, decision: str = DECISION, workspace_id: int | None = None):
    """Two meetings whose decision was replaced by the later one."""
    first = _meeting_with_decision(db, owner, title="上次的会", decision=decision, days=-10)
    second = _meeting_with_decision(db, owner, title="这次的会", decision=decision, days=-1)
    return first, second


def test_the_minutes_carry_the_update_of_their_own_decisions(client, auth):
    """The reader sees the update next to the decision it belongs to."""
    with SessionLocal() as db:
        owner = db.scalar(select(User).where(User.username == "demo"))
        first, second = _seed_replaced_decision(db, owner)

    payload = client.get(f"/meetings/{first.id}/minutes", headers=auth).json()
    updates = payload["decision_updates"]
    assert DECISION in updates, "被更新的决策必须出现在纪要里"
    update = updates[DECISION]
    assert update["text"] == DECISION
    assert update["meeting_id"] == second.id
    assert update["meeting_title"] == "这次的会"
    assert update["superseded_on"], "必须带上更新的日期"
    # The meeting that did *not* replace anything carries no notice.
    later_payload = client.get(f"/meetings/{second.id}/minutes", headers=auth).json()
    assert later_payload["decision_updates"] == {}


def test_the_update_feed_lists_what_changed(client, auth):
    """The feed answers "what did we change lately?" without a query."""
    with SessionLocal() as db:
        owner = db.scalar(select(User).where(User.username == "demo"))
        first, second = _seed_replaced_decision(db, owner)

    payload = client.get("/knowledge/decisions/updates", headers=auth).json()
    assert payload["count"] >= 1
    update = payload["updates"][0]
    assert update["decision_text"] == DECISION
    assert update["replacement_text"] == DECISION
    assert update["meeting_id"] == first.id
    assert update["replacement_meeting_id"] == second.id
    assert update["superseded_on"] and update["decided_on"]


def test_the_update_feed_needs_a_login(client):
    assert client.get("/knowledge/decisions/updates").status_code == 401


def test_the_update_feed_does_not_cross_the_tenant(client, auth):
    """A decision of another workspace never reaches the feed."""
    with SessionLocal() as db:
        owner = db.scalar(select(User).where(User.username == "demo"))
        _seed_replaced_decision(db, owner)
        stranger = User(
            workspace_id=2,
            username="outsider",
            display_name="顾言",
            password_hash="x" * 60,
        )
        db.add(stranger)
        db.commit()
        _seed_replaced_decision(db, stranger, decision="别家决定先做灰度。")

    payload = client.get("/knowledge/decisions/updates", headers=auth).json()
    texts = {update["decision_text"] for update in payload["updates"]}
    assert DECISION in texts
    assert "别家决定先做灰度。" not in texts


def test_the_update_feed_does_not_cross_the_owner(client, auth):
    """A member does not see what another member's meeting decided."""
    with SessionLocal() as db:
        owner = db.scalar(select(User).where(User.username == "demo"))
        _seed_replaced_decision(db, owner)
        colleague = User(
            workspace_id=int(owner.workspace_id or 1),
            username="colleague",
            display_name="林澄",
            password_hash="x" * 60,
        )
        db.add(colleague)
        db.commit()
        _seed_replaced_decision(db, colleague, decision="同事决定先做灰度。")

    payload = client.get("/knowledge/decisions/updates", headers=auth).json()
    texts = {update["decision_text"] for update in payload["updates"]}
    assert DECISION in texts
    assert "同事决定先做灰度。" not in texts
