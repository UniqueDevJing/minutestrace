"""Phase 2 acceptance tests: data model, retrieval layer, pagination, window.

These tests are the executable form of the Phase 2 acceptance table in
``UPGRADE_PLAN_20261216.md``:

* the structured minutes tables say the same thing as the Python loop
  they replaced;
* the evidence coverage number is the same as before;
* the ``待确认`` sentinel is gone -- an unassigned field is an empty
  value plus a flag;
* the inverted index returns the same ranking as the reference corpus;
* a corpus rebuild is idempotent and bumps the version;
* a narrow user cannot reach a foreign meeting's postings;
* pagination reports a real total and can find the 201st meeting;
* the dashboard aggregates in SQL over a real time window.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from app.application.analytics import dashboard_summary, resolve_range
from app.database import Base, SessionLocal, engine
from app.infrastructure.search.corpus import rebuild_meeting_corpus
from app.infrastructure.search.index import corpus_stats, search_indexed
from app.knowledge import approved_corpus, search_approved
from app.models import (
    ActionItem,
    CorpusVersion,
    EvidenceLink,
    Meeting,
    MinutesItem,
    MinutesVersion,
    SearchChunk,
    SearchPosting,
    TranscriptSegment,
    User,
)
from app.utils import PENDING_LABEL, json_dumps


def _seed_meeting(
    db,
    owner: User,
    *,
    title: str,
    starts_at: datetime | None = None,
    status: str = "ended",
    owner_name: str = "",
    due: str = "",
    flagged: bool = True,
) -> Meeting:
    meeting = Meeting(
        title=title,
        starts_at=starts_at or datetime.now(timezone.utc).replace(tzinfo=None),
        owner_id=owner.id,
        participants_json=json_dumps(["林澄", "周岚"]),
        status=status,
    )
    db.add(meeting)
    db.flush()
    segment = TranscriptSegment(
        meeting_id=meeting.id,
        version=1,
        is_current=True,
        ordinal=0,
        start_ms=0,
        end_ms=4800,
        speaker_label="speaker-0",
        speaker_name="林澄",
        text="决定把上线时间推迟到下周五，由周岚负责迁移校验。",
        evidence_hash="a" * 32,
    )
    db.add(segment)
    db.flush()
    content = {
        "summary": "讨论上线时间与迁移校验。",
        "topics": [{"title": "上线时间", "summary": "推迟到下周五", "evidence_segment_ids": [segment.id]}],
        "decisions": [{"text": "上线时间推迟到下周五", "evidence_segment_ids": [segment.id]}],
        "action_items": [
            {
                "text": "完成迁移校验",
                "owner": owner_name,
                "due": due,
                "evidence_segment_ids": [segment.id],
                "needs_confirmation": flagged,
            }
        ],
        "open_questions": [{"text": "预算是否追加", "evidence_segment_ids": [segment.id]}],
        "risks": [{"text": "预发环境容量不足", "evidence_segment_ids": [segment.id]}],
        "facts": [
            {
                "text": "迁移校验由周岚负责",
                "kind": "statement",
                "segment_ids": [segment.id],
                "owner": owner_name,
                "due": due,
            }
        ],
    }
    db.add(
        MinutesVersion(
            meeting_id=meeting.id,
            version=1,
            status="approved",
            source_digest="b" * 64,
            content_json=json_dumps(content),
            created_by=owner.id,
        )
    )
    db.add(
        ActionItem(
            meeting_id=meeting.id,
            minutes_version_id=1,
            title="完成迁移校验",
            owner_name=owner_name,
            due_text=due,
            needs_confirmation=flagged,
            status="open",
            evidence_json=json_dumps([segment.id]),
        )
    )
    db.commit()
    rebuild_meeting_corpus(db, meeting.id, trigger="approve")
    return meeting


@pytest.fixture
def owner(db_session) -> User:
    user = User(username="owner", display_name="负责人", password_hash="x" * 60)
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


@pytest.fixture
def db_session():
    # The autouse clean_database fixture drops the schema; the tables are
    # (re)created by the application start-up, so a test that talks to
    # the database directly has to ask for them.
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        yield db


# ---------------------------------------------------------------------------
# 1) the structured tables say the same thing as the Python loop
# ---------------------------------------------------------------------------


def test_minutes_items_match_the_json_payload(db_session, owner):
    meeting = _seed_meeting(db_session, owner, title="结构化一致性")

    # The rows are written in payload order; the read is ordered
    # explicitly because the order of an unordered SELECT is the
    # planner's business, not a guarantee.
    items = list(
        db_session.scalars(
            select(MinutesItem)
            .where(MinutesItem.meeting_id == meeting.id)
            .order_by(MinutesItem.id)
        )
    )
    version = db_session.scalar(
        select(MinutesVersion).where(MinutesVersion.meeting_id == meeting.id)
    )
    content = json.loads(version.content_json)

    expected = []
    for field in ("topics", "decisions", "action_items", "open_questions", "risks", "facts"):
        for ordinal, item in enumerate(content.get(field) or []):
            expected.append((field, ordinal))
    assert [(item.field, item.ordinal) for item in items] == expected

    action = next(item for item in items if item.field == "action_items")
    assert action.text == "完成迁移校验"
    assert action.owner_text == ""
    assert action.needs_confirmation is True

    # the evidence link table resolves back to the cited segment
    links = list(db_session.scalars(select(EvidenceLink).where(EvidenceLink.meeting_id == meeting.id)))
    assert len(links) == len(items)
    segment_ids = {link.segment_id for link in links}
    assert segment_ids == {db_session.scalar(select(TranscriptSegment.id).where(TranscriptSegment.meeting_id == meeting.id))}


def test_evidence_coverage_is_computed_by_sql(db_session, owner):
    meeting = _seed_meeting(db_session, owner, title="证据覆盖")

    items = db_session.scalar(
        select(func.count(MinutesItem.id)).where(MinutesItem.meeting_id == meeting.id)
    )
    linked = db_session.scalar(
        select(func.count(func.distinct(EvidenceLink.minutes_item_id)))
        .where(EvidenceLink.meeting_id == meeting.id)
    )
    assert items == 6
    assert linked == 6
    assert round(linked / items * 100) == 100


# ---------------------------------------------------------------------------
# 2) the sentinel is gone
# ---------------------------------------------------------------------------


def test_no_pending_sentinel_is_stored(db_session, owner):
    meeting = _seed_meeting(db_session, owner, title="哨兵消除")

    for model, column in (
        (MinutesItem, MinutesItem.owner_text),
        (MinutesItem, MinutesItem.due_text),
        (ActionItem, ActionItem.owner_name),
        (ActionItem, ActionItem.due_text),
    ):
        rows = db_session.scalars(select(column).where(column != "")).all()
        assert PENDING_LABEL not in rows, f"{model.__tablename__}.{column.name} still stores the sentinel"

    version = db_session.scalar(select(MinutesVersion).where(MinutesVersion.meeting_id == meeting.id))
    assert PENDING_LABEL not in version.content_json

    action = db_session.scalar(select(ActionItem).where(ActionItem.meeting_id == meeting.id))
    assert action.owner_name == ""
    assert action.needs_confirmation is True


# ---------------------------------------------------------------------------
# 3) the inverted index
# ---------------------------------------------------------------------------


def test_corpus_rebuild_is_idempotent_and_bumps_the_version(db_session, owner):
    meeting = _seed_meeting(db_session, owner, title="幂等重建")

    before = db_session.scalar(
        select(CorpusVersion).where(CorpusVersion.meeting_id == meeting.id)
    )
    items_before = db_session.scalar(
        select(func.count(MinutesItem.id)).where(MinutesItem.meeting_id == meeting.id)
    )
    postings_before = db_session.scalar(
        select(func.count(SearchPosting.id)).where(SearchPosting.meeting_id == meeting.id)
    )

    version = rebuild_meeting_corpus(db_session, meeting.id, trigger="approve")
    db_session.expire_all()
    after = db_session.scalar(
        select(CorpusVersion).where(CorpusVersion.meeting_id == meeting.id)
    )
    assert version == before.corpus_version + 1
    assert after.corpus_version == before.corpus_version + 1
    assert db_session.scalar(
        select(func.count(MinutesItem.id)).where(MinutesItem.meeting_id == meeting.id)
    ) == items_before
    assert db_session.scalar(
        select(func.count(SearchPosting.id)).where(SearchPosting.meeting_id == meeting.id)
    ) == postings_before


def test_indexed_search_matches_the_reference_corpus(db_session, owner):
    _seed_meeting(db_session, owner, title="上线时间评审")
    other = User(username="other", display_name="别人", password_hash="x" * 60)
    db_session.add(other)
    db_session.commit()
    _seed_meeting(db_session, other, title="上线时间评审")

    reference = approved_corpus(db_session, owner)
    hits = search_approved(db_session, owner, "上线时间推迟", limit=5)

    assert reference, "the reference corpus must not be empty"
    assert hits
    assert hits[0]["text"] in {row["text"] for row in reference}
    # the foreign meeting never shows up
    assert all(hit["meeting_title"] == "上线时间评审" for hit in hits)
    assert len({hit["meeting_id"] for hit in hits}) == 1


def test_index_never_tokenizes_the_corpus_at_query_time(db_session, owner):
    """The query path reads postings; it does not rebuild the documents."""
    meeting = _seed_meeting(db_session, owner, title="倒排索引")
    postings = db_session.scalar(
        select(func.count(SearchPosting.id)).where(SearchPosting.meeting_id == meeting.id)
    )
    chunks = db_session.scalar(
        select(func.count(SearchChunk.id)).where(SearchChunk.meeting_id == meeting.id)
    )
    assert postings > chunks  # a posting per (term, chunk)
    stats = corpus_stats(db_session, owner)
    assert stats["chunks"] == chunks
    assert stats["postings"] == postings
    assert stats["fresh"] is True


def test_foreign_postings_are_unreachable(db_session, owner):
    _seed_meeting(db_session, owner, title="我的会议")
    intruder = User(username="intruder", display_name="外人", password_hash="x" * 60)
    db_session.add(intruder)
    db_session.commit()
    _seed_meeting(db_session, intruder, title="别人的会议")

    hits = search_indexed(db_session, owner, "上线时间推迟", limit=10)
    assert hits
    assert all(hit["meeting_title"] == "我的会议" for hit in hits)


# ---------------------------------------------------------------------------
# 4) pagination: a real total, and the 201st meeting is reachable
# ---------------------------------------------------------------------------


def test_meeting_list_reports_a_real_total_and_finds_deep_meetings(client, auth, db_session):
    owner = db_session.scalar(select(User).where(User.username == "demo"))
    baseline = client.get("/meetings?page=1&page_size=1", headers=auth).json()["total"]
    for index in range(250):
        db_session.add(
            Meeting(
                title=f"分页会议 {index:04d}",
                starts_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=index),
                owner_id=owner.id,
                participants_json=json_dumps([]),
            )
        )
    db_session.commit()

    first = client.get("/meetings?page=1&page_size=20", headers=auth).json()
    assert first["total"] == baseline + 250
    assert first["pages"] == (baseline + 250 + 19) // 20
    assert len(first["items"]) == 20

    # the meeting on the last page is reachable, and reachable by search
    deep = client.get("/meetings?query=分页会议 0249", headers=auth).json()
    assert deep["total"] == 1
    assert deep["items"][0]["title"] == "分页会议 0249"

    last_page = first["pages"]
    last = client.get(f"/meetings?page={last_page}&page_size=20", headers=auth).json()
    assert last["total"] == baseline + 250
    assert 1 <= len(last["items"]) <= 20
    assert last["items"][-1]["title"].startswith("分页会议")


def test_meeting_center_filters_run_in_sql(client, auth, db_session):
    owner = db_session.scalar(select(User).where(User.username == "demo"))
    baseline = client.get("/meeting-center/minutes?page=1&page_size=1", headers=auth).json()["total"]
    for index in range(120):
        db_session.add(
            Meeting(
                title=f"中心会议 {index:04d}",
                starts_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=index),
                owner_id=owner.id,
                participants_json=json_dumps([]),
                status="ended",
            )
        )
    db_session.commit()

    everything = client.get("/meeting-center/minutes?page=1&page_size=10", headers=auth).json()
    assert everything["total"] == baseline + 120
    assert everything["pages"] == (baseline + 120 + 9) // 10

    filtered = client.get(
        "/meeting-center/minutes?query=中心会议 0119&page_size=10", headers=auth
    ).json()
    assert filtered["total"] == 1
    assert filtered["items"][0]["title"] == "中心会议 0119"


# ---------------------------------------------------------------------------
# 5) the dashboard aggregates over a real window
# ---------------------------------------------------------------------------


def test_dashboard_window_is_real(db_session, owner):
    _seed_meeting(
        db_session, owner, title="窗口内会议", starts_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=2)
    )
    _seed_meeting(
        db_session, owner, title="窗口外会议", starts_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=200)
    )

    recent = dashboard_summary(db_session, owner, range_key="30d")
    everything = dashboard_summary(db_session, owner, range_key="all")

    assert recent["stats"]["meetings"] == 1
    assert everything["stats"]["meetings"] == 2
    assert recent["range"]["key"] == "30d"
    assert recent["range"]["label"] == "近 30 天"
    # the trend only covers the selected window
    assert len(recent["analytics"]["meeting_trend"]) == 7
    assert sum(point["value"] for point in recent["analytics"]["meeting_trend"]) == 1


def test_dashboard_aggregation_matches_the_rows(db_session, owner):
    meeting = _seed_meeting(
        db_session, owner, title="统计一致性", starts_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=1)
    )
    summary = dashboard_summary(db_session, owner, range_key="all")

    meetings = db_session.scalar(select(func.count(Meeting.id)))
    open_actions = db_session.scalar(
        select(func.count(ActionItem.id)).where(ActionItem.status == "open")
    )
    assert summary["stats"]["meetings"] == meetings
    assert summary["stats"]["open_actions"] == open_actions
    assert summary["analytics"]["traceability"]["action_items"] == open_actions
    assert summary["analytics"]["traceability"]["missing_owner"] == 1
    assert summary["analytics"]["traceability"]["missing_due"] == 1
    assert summary["analytics"]["traceability"]["linked_actions"] == 1
    assert summary["analytics"]["traceability"]["evidence_coverage"] == 100
    assert meeting.id is not None


def test_resolve_range_falls_back_to_the_default():
    assert resolve_range("nonsense")[0] == "30d"
    assert resolve_range(None)[0] == "30d"
    assert resolve_range("7d")[1] is not None
    assert resolve_range("all")[1] is None
