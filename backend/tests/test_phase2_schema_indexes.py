"""Phase 2 schema acceptance: the derived columns and the index plan.

The acceptance table of ``UPGRADE_PLAN_20261216.md`` asks for two things
this file proves:

* the spoken deadline and the owner name are readable as data -- a
  calendar date and an account id -- without parsing free text;
* the key queries of the product reach their rows through an index
  instead of scanning a table.

The second one is asserted with ``EXPLAIN QUERY PLAN``: the plan of every
key query has to name the index that serves it.  A full scan is not a
slower plan, it is a different plan -- it means the index does not exist
or does not match the query.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select, text

from app.application.analytics import dashboard_summary
from app.backfill import backfill_derived_columns
from app.database import Base, SessionLocal, engine
from app.due_dates import resolve_due_date
from app.models import (
    ActionItem,
    AgentRun,
    AiCallLog,
    DecisionLineage,
    EvidenceLink,
    Meeting,
    MinutesItem,
    MinutesVersion,
    SearchChunk,
    SearchPosting,
    SearchVector,
    TranscriptSegment,
    User,
)
from app.utils import json_dumps


# ---------------------------------------------------------------------------
# the deadline resolver
# ---------------------------------------------------------------------------


def test_absolute_dates_are_read_as_written():
    assert resolve_due_date("2026-03-05", date(2026, 1, 1)) == date(2026, 3, 5)
    assert resolve_due_date("2026年3月5日", date(2026, 1, 1)) == date(2026, 3, 5)
    assert resolve_due_date("3月5日", date(2026, 1, 1)) == date(2026, 3, 5)


def test_a_month_day_that_already_passed_belongs_to_next_year():
    # A meeting in March talking about "1月5日" means the next January.
    assert resolve_due_date("1月5日", date(2026, 3, 10)) == date(2027, 1, 5)


def test_weekdays_mean_the_next_occurrence():
    anchor = date(2026, 12, 16)  # a Wednesday
    assert resolve_due_date("周五前", anchor) == date(2026, 12, 18)
    assert resolve_due_date("周一", anchor) == date(2026, 12, 21)
    # Said on the Friday itself, "周五前" still means the Friday ahead.
    friday = date(2026, 12, 18)
    assert resolve_due_date("周五前", friday) == date(2026, 12, 25)


def test_week_and_month_horizons():
    anchor = date(2026, 12, 16)
    assert resolve_due_date("本周内", anchor) == date(2026, 12, 18)
    assert resolve_due_date("下周", anchor) == date(2026, 12, 25)
    assert resolve_due_date("两周内", anchor) == date(2026, 12, 30)
    assert resolve_due_date("3天内", anchor) == date(2026, 12, 19)
    assert resolve_due_date("月底", anchor) == date(2026, 12, 31)
    assert resolve_due_date("下月底", anchor) == date(2027, 1, 31)


def test_an_unresolvable_deadline_stays_unknown():
    # A wrong deadline is worse than a missing one: a missing one is
    # visibly missing.
    assert resolve_due_date("尽快", date(2026, 12, 16)) is None
    assert resolve_due_date("", date(2026, 12, 16)) is None
    assert resolve_due_date(None, date(2026, 12, 16)) is None
    assert resolve_due_date("2月30日", date(2026, 1, 1)) is None


# ---------------------------------------------------------------------------
# the derived columns
# ---------------------------------------------------------------------------


@pytest.fixture
def db_session():
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        yield db


@pytest.fixture
def owner(db_session) -> User:
    user = User(username="owner", display_name="周岚", password_hash="x" * 60)
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


def _seed_approved_meeting(db, owner: User, *, starts_at: datetime, owner_name="", due=""):
    meeting = Meeting(
        title="结构化派生列",
        starts_at=starts_at,
        owner_id=owner.id,
        participants_json=json_dumps(["周岚"]),
        status="ended",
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
        speaker_name="周岚",
        text="决定由周岚负责迁移校验，周五前完成。",
        evidence_hash="c" * 32,
    )
    db.add(segment)
    db.flush()
    content = {
        "summary": "讨论迁移校验。",
        "action_items": [
            {
                "text": "完成迁移校验",
                "owner": owner_name,
                "due": due,
                "evidence_segment_ids": [segment.id],
                "needs_confirmation": not (owner_name and due),
            }
        ],
    }
    version = MinutesVersion(
        meeting_id=meeting.id,
        version=1,
        status="approved",
        source_digest="d" * 64,
        content_json=json_dumps(content),
        created_by=owner.id,
    )
    db.add(version)
    db.flush()
    db.add(
        ActionItem(
            meeting_id=meeting.id,
            minutes_version_id=version.id,
            title="完成迁移校验",
            owner_name=owner_name,
            due_text=due,
            needs_confirmation=not (owner_name and due),
            status="open",
            evidence_json=json_dumps([segment.id]),
        )
    )
    db.commit()
    return meeting, version, segment


def test_the_corpus_writes_the_derived_columns(db_session, owner):
    from app.infrastructure.search.corpus import rebuild_meeting_corpus

    starts_at = datetime(2026, 12, 16, 9, 0)  # a Wednesday
    meeting, _version, segment = _seed_approved_meeting(
        db_session, owner, starts_at=starts_at, owner_name="周岚", due="周五前"
    )
    rebuild_meeting_corpus(db_session, meeting.id, trigger="approve")

    item = db_session.scalar(select(MinutesItem).where(MinutesItem.meeting_id == meeting.id))
    assert item.owner_text == "周岚"
    assert item.owner_id == owner.id  # the name belongs to an account
    assert item.due_text == "周五前"
    assert item.due_date == date(2026, 12, 18)
    assert item.evidence_count == 1
    assert item.needs_confirmation is False

    chunk = db_session.scalar(select(SearchChunk).where(SearchChunk.meeting_id == meeting.id))
    posting = db_session.scalar(select(SearchPosting).where(SearchPosting.chunk_id == chunk.id))
    assert posting.owner_id == owner.id
    assert posting.doc_len == chunk.token_count > 0


def test_an_unknown_owner_stays_unresolved_but_keeps_the_name(db_session, owner):
    from app.infrastructure.search.corpus import rebuild_meeting_corpus

    starts_at = datetime(2026, 12, 16, 9, 0)
    meeting, _version, _segment = _seed_approved_meeting(
        db_session, owner, starts_at=starts_at, owner_name="外部顾问", due="两周内"
    )
    rebuild_meeting_corpus(db_session, meeting.id, trigger="approve")

    item = db_session.scalar(select(MinutesItem).where(MinutesItem.meeting_id == meeting.id))
    assert item.owner_text == "外部顾问"  # the name is never lost
    assert item.owner_id is None  # but there is no invented account
    assert item.due_date == date(2026, 12, 30)


def test_the_backfill_fills_rows_written_before_the_change(db_session, owner):
    starts_at = datetime(2026, 12, 16, 9, 0)
    meeting, _version, _segment = _seed_approved_meeting(
        db_session, owner, starts_at=starts_at, owner_name="周岚", due="周五前"
    )
    # Pretend the row was written before the derived columns existed.
    db_session.execute(
        ActionItem.__table__.update()
        .where(ActionItem.meeting_id == meeting.id)
        .values(owner_id=None, due_date=None)
    )
    db_session.commit()

    changed = backfill_derived_columns(db_session)
    assert changed >= 1

    item = db_session.scalar(select(ActionItem).where(ActionItem.meeting_id == meeting.id))
    assert item.owner_id == owner.id
    assert item.due_date == date(2026, 12, 18)

    # Convergent: a second run finds nothing left to do.
    assert backfill_derived_columns(db_session) == 0


def test_the_dashboard_counts_overdue_and_upcoming_deadlines(db_session, owner):
    today = datetime.now(timezone.utc).replace(tzinfo=None)
    starts_at = today - timedelta(days=1)
    meeting, _version, _segment = _seed_approved_meeting(
        db_session, owner, starts_at=starts_at, owner_name="周岚", due="昨天"
    )
    # The deadline of the seeded meeting is in the past by construction.
    db_session.execute(
        ActionItem.__table__.update()
        .where(ActionItem.meeting_id == meeting.id)
        .values(due_date=(today - timedelta(days=3)).date(), status="open")
    )
    db_session.commit()

    summary = dashboard_summary(db_session, owner, range_key="all")
    assert summary["analytics"]["traceability"]["overdue_actions"] == 1


# ---------------------------------------------------------------------------
# the index plan
# ---------------------------------------------------------------------------


def _plan(db, statement) -> str:
    """The SQLite query plan of a statement, as one string."""
    rows = db.execute(text(f"EXPLAIN QUERY PLAN {statement.compile(db.bind, compile_kwargs={'literal_binds': True})}")).all()
    return " | ".join(str(row[-1]) for row in rows)


def _seed_scale(db, owner: User, *, meetings: int = 400) -> None:
    """Enough rows for the planner to prefer an index over a scan."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    for index in range(meetings):
        meeting = Meeting(
            title=f"规模会议 {index}",
            starts_at=now - timedelta(days=index % 120),
            owner_id=owner.id,
            participants_json=json_dumps(["周岚"]),
            status="ended",
        )
        db.add(meeting)
        db.flush()
        version = MinutesVersion(
            meeting_id=meeting.id,
            version=1,
            status="approved" if index % 3 else "draft",
            source_digest="e" * 64,
            content_json=json_dumps({"summary": "规模"}),
            created_by=owner.id,
        )
        db.add(version)
        db.flush()
        segment = TranscriptSegment(
            meeting_id=meeting.id,
            version=1,
            is_current=True,
            ordinal=0,
            start_ms=0,
            end_ms=4800,
            speaker_label="speaker-0",
            speaker_name="周岚",
            text="决定由周岚负责迁移校验。",
            evidence_hash="f" * 32,
        )
        db.add(segment)
        db.flush()
        db.add(
            ActionItem(
                meeting_id=meeting.id,
                minutes_version_id=version.id,
                title="完成迁移校验",
                owner_name="周岚",
                owner_id=owner.id,
                due_text="周五前",
                due_date=(now + timedelta(days=index % 30)).date(),
                needs_confirmation=False,
                status="open" if index % 2 else "done",
                evidence_json=json_dumps([segment.id]),
            )
        )
        db.add(
            AgentRun(
                meeting_id=meeting.id,
                minutes_version_id=version.id,
                status="waiting_human" if index % 5 == 0 else "approved",
            )
        )
        db.add(
            AiCallLog(
                meeting_id=meeting.id,
                purpose="minutes_generation" if index % 2 else "transcription",
                model="demo-model",
                success=True,
            )
        )
        db.add(
            MinutesItem(
                meeting_id=meeting.id,
                minutes_version_id=version.id,
                field="action_items",
                ordinal=0,
                text="完成迁移校验",
                owner_text="周岚",
                owner_id=owner.id,
                due_text="周五前",
                due_date=(now + timedelta(days=index % 30)).date(),
                needs_confirmation=False,
                evidence_count=1,
            )
        )
        db.add(
            EvidenceLink(
                meeting_id=meeting.id,
                minutes_item_id=0,
                segment_id=segment.id,
            )
        )
        db.flush()
        db.execute(
            EvidenceLink.__table__.update()
            .where(EvidenceLink.meeting_id == meeting.id)
            .values(minutes_item_id=db.scalar(select(func.max(MinutesItem.id)).where(MinutesItem.meeting_id == meeting.id)))
        )
        # The decision lineage of the same meeting: one row per meeting,
        # half of them replaced by the next meeting's row.
        decision = MinutesItem(
            meeting_id=meeting.id,
            minutes_version_id=version.id,
            field="decisions",
            ordinal=0,
            text="决定由周岚负责迁移校验。",
            owner_text="",
            due_text="",
            needs_confirmation=False,
            evidence_count=1,
        )
        db.add(decision)
        db.flush()
        db.add(
            DecisionLineage(
                workspace_id=owner.workspace_id,
                minutes_item_id=decision.id,
                meeting_id=meeting.id,
                decision_text="决定由周岚负责迁移校验。",
                normalized_text="决定由周岚负责迁移校验",
                decided_on=now.date(),
                status="superseded" if index % 2 else "active",
            )
        )
    db.flush()
    # The replaced decisions point at the decision of the next meeting.
    lineage = list(db.scalars(select(DecisionLineage).order_by(DecisionLineage.id)))
    for position, row in enumerate(lineage):
        if row.status == "superseded" and position + 1 < len(lineage):
            row.superseded_by_id = lineage[position + 1].id
    db.commit()
    # Give the planner the statistics it needs to prefer an index.
    db.execute(text("ANALYZE"))
    db.commit()


# ---------------------------------------------------------------------------
# the upgrade path of an existing installation
# ---------------------------------------------------------------------------


def test_an_existing_installation_is_upgraded_in_place(tmp_path):
    """A database written before Phase 2 gains the columns, the indexes and
    the clean values -- without losing a row."""
    from sqlalchemy import create_engine, inspect, text

    from app.database import SCHEMA_VERSION, apply_migrations

    engine = create_engine(f"sqlite:///{(tmp_path / 'legacy.db').as_posix()}")
    with engine.begin() as connection:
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
        # The action item table as it looked before Phase 2.
        connection.execute(text(
            "CREATE TABLE mt_action_item (id INTEGER PRIMARY KEY, meeting_id INTEGER NOT NULL, "
            "minutes_version_id INTEGER NOT NULL, title VARCHAR(240) NOT NULL, "
            "owner_name VARCHAR(80) NOT NULL, due_text VARCHAR(80) NOT NULL, "
            "status VARCHAR(24) NOT NULL, evidence_json TEXT NOT NULL, "
            "created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL)"
        ))
        connection.execute(text(
            "INSERT INTO mt_action_item VALUES "
            "(1, 1, 1, '完成迁移校验', '待确认', '待确认', 'open', '[]', "
            "'2026-12-16 09:00:00', '2026-12-16 09:00:00')"
        ))
        connection.execute(text(
            "CREATE TABLE mt_search_chunk (id INTEGER PRIMARY KEY, meeting_id INTEGER NOT NULL, "
            "minutes_version_id INTEGER NOT NULL, minutes_item_id INTEGER NOT NULL, "
            "token_count INTEGER NOT NULL)"
        ))
        connection.execute(text(
            "INSERT INTO mt_search_chunk VALUES (1, 1, 1, 1, 42)"
        ))
        connection.execute(text(
            "CREATE TABLE mt_search_posting (id INTEGER PRIMARY KEY, term VARCHAR(64) NOT NULL, "
            "chunk_id INTEGER NOT NULL, meeting_id INTEGER NOT NULL, tf INTEGER NOT NULL)"
        ))
        connection.execute(text(
            "INSERT INTO mt_search_posting VALUES (1, '迁移', 1, 1, 2)"
        ))

    apply_migrations(engine)
    apply_migrations(engine)  # idempotent

    with engine.connect() as connection:
        row = connection.execute(text(
            "SELECT owner_name, due_text, needs_confirmation, owner_id, due_date "
            "FROM mt_action_item WHERE id = 1"
        )).one()
        assert row.owner_name == ""  # the sentinel left the database
        assert row.due_text == ""
        assert row.needs_confirmation == 1
        assert row.owner_id is None  # no owner was ever named
        assert row.due_date is None  # no deadline was ever spoken

        chunk = connection.execute(text(
            "SELECT owner_id FROM mt_search_chunk WHERE id = 1"
        )).one()
        assert chunk.owner_id == 1
        posting = connection.execute(text(
            "SELECT owner_id, doc_len FROM mt_search_posting WHERE id = 1"
        )).one()
        assert posting.owner_id == 1
        assert posting.doc_len == 42

        assert connection.execute(
            text("SELECT MAX(version) FROM mt_schema_version")
        ).scalar() == SCHEMA_VERSION

    indexes = {
        index["name"]
        for table in inspect(engine).get_table_names()
        for index in inspect(engine).get_indexes(table)
    }
    for expected in (
        "ix_mt_action_item_status_due",
        "ix_mt_action_item_owner_id",
        "ix_mt_search_posting_term_workspace_owner",
        "ix_mt_search_chunk_workspace_owner_len",
        "ix_mt_meeting_workspace_owner_starts_at",
    ):
        assert expected in indexes, f"升级后缺少索引 {expected}"


def test_the_export_filters_answer_from_the_derived_columns(db_session, owner):
    """The export narrows by owner and by deadline without reading every row."""
    from datetime import timedelta
    from app.application.read_models import action_item_export_rows

    starts_at = datetime(2026, 12, 16, 9, 0)
    meeting, version, segment = _seed_approved_meeting(
        db_session, owner, starts_at=starts_at, owner_name="周岚", due="周五前"
    )
    mine = db_session.scalar(select(ActionItem).where(ActionItem.meeting_id == meeting.id))
    mine.owner_id = owner.id
    mine.due_date = date.today() + timedelta(days=2)

    overdue = ActionItem(
        meeting_id=meeting.id,
        minutes_version_id=version.id,
        title="补齐历史遗留",
        owner_name="外部顾问",
        due_text="上周五",
        due_date=date.today() - timedelta(days=5),
        needs_confirmation=False,
        status="open",
        evidence_json=json_dumps([segment.id]),
    )
    db_session.add(overdue)
    db_session.commit()

    everyone = action_item_export_rows(db_session, owner)
    assert len(everyone) == 2

    only_mine = action_item_export_rows(db_session, owner, owner="me")
    assert [row["title"] for row in only_mine] == ["完成迁移校验"]

    late = action_item_export_rows(db_session, owner, due="overdue")
    assert [row["title"] for row in late] == ["补齐历史遗留"]

    week = action_item_export_rows(db_session, owner, due="week")
    assert [row["title"] for row in week] == ["完成迁移校验"]

    # The export carries the resolved date next to the spoken phrase.
    assert only_mine[0]["due_date"] == mine.due_date.isoformat()
    assert only_mine[0]["due_text"] == "周五前"


def test_the_index_list_of_the_plan_is_complete(db_session):
    """Every index §4.7 asks for exists in the schema."""
    from sqlalchemy import inspect

    present = {
        index["name"]
        for table in inspect(engine).get_table_names()
        for index in inspect(engine).get_indexes(table)
    }
    expected = {
        "ix_mt_minutes_version_meeting_status_version",
        "ix_mt_agent_run_minutes_version",
        "ix_mt_agent_run_status_created",
        "ix_mt_action_item_status_due",
        "ix_mt_action_item_minutes_version",
        "ix_mt_ai_call_log_purpose_created",
        "ix_mt_transcript_segment_current",
        # The ones Phase 2 added on top of the list.
        "ix_mt_meeting_workspace_owner_starts_at",
        "ix_mt_action_item_status_created",
        "ix_mt_action_item_owner_id",
        "ix_mt_action_item_due_date",
        "ix_mt_minutes_item_meeting_field",
        "ix_mt_evidence_link_meeting_segment",
        "ix_mt_search_posting_term_workspace_owner",
        "ix_mt_search_chunk_workspace_owner_len",
        "ix_mt_meeting_workspace_owner_starts_at",
        "ix_mt_user_workspace_id",
    }
    missing = sorted(expected - present)
    assert not missing, "缺少索引：" + ", ".join(missing)


def test_no_index_is_kept_without_a_query_behind_it(db_session):
    """Every index that is not a primary key, a unique constraint or a
    foreign key has to serve a query that the product actually runs."""
    from sqlalchemy import inspect

    # The indexes that exist only to satisfy a foreign key or a unique
    # constraint: they are not a choice, they are a consequence.
    structural = {
        "ix_mt_user_username",
        "ix_mt_meeting_title",
        "ix_mt_meeting_status",
        "ix_mt_meeting_starts_at",
        "ix_mt_asset_meeting_id",
        "ix_mt_asset_sha256",
        "ix_mt_job_kind",
        "ix_mt_job_meeting_id",
        "ix_mt_job_asset_id",
        "ix_mt_transcript_segment_version",
        "ix_mt_transcript_segment_is_current",
        "ix_mt_minutes_item_field",
        "ix_mt_evidence_link_segment_id",
        "ix_mt_search_chunk_meeting_id",
        "ix_mt_search_chunk_minutes_item_id",
        "ix_mt_search_posting_chunk_id",
        "ix_mt_search_posting_meeting_id",
        "ix_mt_corpus_version_minutes_version_id",
        "ix_mt_agent_run_meeting_id",
        "ix_mt_agent_step_run_id",
        "ix_mt_ai_call_log_meeting_id",
        "ix_mt_ai_call_log_request_id",
        "ix_mt_ai_model_config_purpose",
        "ix_mt_prompt_template_purpose",
        "ix_mt_prompt_template_version",
        "ix_mt_employee_profile_user_id",
        "ix_mt_worker_heartbeat_worker_id",
        "ix_mt_worker_heartbeat_last_seen_at",
        # The slug of a workspace is unique; the index exists because of
        # that constraint, not because of a query.
        "ix_mt_workspace_slug",
    }
    served = {
        "ix_mt_minutes_version_meeting_status_version",
        "ix_mt_minutes_version_status",
        "ix_mt_agent_run_minutes_version",
        "ix_mt_agent_run_status_created",
        "ix_mt_action_item_status_created",
        "ix_mt_action_item_status_due",
        "ix_mt_action_item_owner_id",
        "ix_mt_action_item_due_date",
        "ix_mt_action_item_needs_confirmation",
        "ix_mt_action_item_minutes_version",
        "ix_mt_action_item_meeting_id",
        "ix_mt_minutes_item_meeting_field",
        "ix_mt_evidence_link_meeting_segment",
        "ix_mt_meeting_workspace_owner_starts_at",
        "ix_mt_search_posting_term_workspace_owner",
        "ix_mt_search_posting_owner_id",
        "ix_mt_search_chunk_workspace_owner_len",
        "ix_mt_user_workspace_id",
        "ix_mt_ai_call_log_purpose_created",
        "ix_mt_transcript_segment_current",
        # The worker polls the queue by status.
        "ix_mt_job_status",
        # Phase 5: the audit trail and the event stream are read by
        # workspace and time, by actor, and by aggregate.
        "ix_mt_audit_log_workspace_time",
        "ix_mt_audit_log_workspace_actor",
        "ix_mt_domain_event_workspace_type_time",
        "ix_mt_domain_event_workspace_aggregate",
        # The sessions of one user, one family and one refresh token.
        "ix_mt_auth_session_user",
        "ix_mt_auth_session_family",
        "ix_mt_auth_session_refresh_hash",
        # Phase 5: the decisions a later meeting replaced are read per
        # workspace (the whole feed) and per meeting (the minutes view).
        "ix_mt_decision_lineage_workspace_status",
        "ix_mt_decision_lineage_workspace_meeting",
        # Phase 5.6: the vector channel reads the vectors of the visible
        # corpus (workspace and owner), and the corpus rebuild deletes
        # the vectors of the meeting it rebuilds.
        "ix_mt_search_vector_workspace_owner",
        "ix_mt_search_vector_meeting_id",
        # Phase 5.7: delayed retry claim window, DLQ ordering, and effect lookup.
        "ix_mt_job_available_at",
        "ix_mt_job_dead_lettered_at",
        "ix_mt_job_effect_job_id",
    }
    present = {
        index["name"]
        for table in inspect(engine).get_table_names()
        for index in inspect(engine).get_indexes(table)
    }
    orphaned = sorted(present - structural - served)
    assert not orphaned, "以下索引没有查询支撑：" + ", ".join(orphaned)


def test_the_key_queries_reach_their_rows_through_an_index(db_session, owner):
    _seed_scale(db_session, owner, meetings=400)

    cases: list[tuple[str, object, str]] = [
        (
            "检索候选",
            select(SearchPosting.term, SearchPosting.chunk_id, SearchPosting.tf).where(
                SearchPosting.term.in_(["迁移", "校验"]),
                SearchPosting.workspace_id == owner.workspace_id,
                SearchPosting.owner_id == owner.id,
            ),
            "ix_mt_search_posting_term_workspace_owner",
        ),
        (
            "语料统计",
            select(func.count(SearchChunk.id), func.avg(SearchChunk.token_count)).where(
                SearchChunk.workspace_id == owner.workspace_id,
                SearchChunk.owner_id == owner.id,
            ),
            "ix_mt_search_chunk_workspace_owner_len",
        ),
        (
            "最新已批准版本",
            select(MinutesVersion.id)
            .where(MinutesVersion.meeting_id == 1, MinutesVersion.status == "approved")
            .order_by(MinutesVersion.version.desc()),
            "ix_mt_minutes_version_meeting_status_version",
        ),
        (
            "按纪要版本查行动项",
            select(ActionItem.id).where(ActionItem.minutes_version_id == 1),
            "ix_mt_action_item_minutes_version",
        ),
        (
            "逾期行动项",
            select(ActionItem.id).where(
                ActionItem.status == "open", ActionItem.due_date < date.today()
            ),
            "ix_mt_action_item_status_due",
        ),
        (
            "待人工确认的审校",
            select(AgentRun.id).where(AgentRun.status == "waiting_human"),
            "ix_mt_agent_run_status_created",
        ),
        (
            "按用途的模型调用",
            select(AiCallLog.id).where(AiCallLog.purpose == "minutes_generation"),
            "ix_mt_ai_call_log_purpose_created",
        ),
        (
            "当前转写片段",
            select(TranscriptSegment.id).where(
                TranscriptSegment.meeting_id == 1,
                TranscriptSegment.version == 1,
                TranscriptSegment.is_current.is_(True),
            ),
            # The unique constraint on (meeting_id, version, ordinal) is
            # narrower than the explicit index and answers the same
            # equality prefix, so the planner is free to prefer either.
            ("ix_mt_transcript_segment_current", "sqlite_autoindex_mt_transcript_segment_1"),
        ),
        (
            "会议列表",
            select(Meeting.id).where(
                Meeting.workspace_id == owner.workspace_id,
                Meeting.owner_id == owner.id,
                Meeting.starts_at >= datetime(2020, 1, 1),
            ),
            "ix_mt_meeting_workspace_owner_starts_at",
        ),
        (
            "结构化条目",
            select(MinutesItem.id).where(MinutesItem.meeting_id == 1, MinutesItem.field == "action_items"),
            "ix_mt_minutes_item_meeting_field",
        ),
        (
            "证据关系",
            select(EvidenceLink.id).where(
                EvidenceLink.meeting_id == 1, EvidenceLink.segment_id == 1
            ),
            "ix_mt_evidence_link_meeting_segment",
        ),
        (
            "决策更新流",
            select(DecisionLineage.id).where(
                DecisionLineage.workspace_id == owner.workspace_id,
                DecisionLineage.status == "superseded",
                DecisionLineage.superseded_by_id.isnot(None),
            ),
            "ix_mt_decision_lineage_workspace_status",
        ),
        (
            "某次会议的决策谱系",
            select(DecisionLineage.id).where(
                DecisionLineage.workspace_id == owner.workspace_id,
                DecisionLineage.meeting_id == 1,
            ),
            "ix_mt_decision_lineage_workspace_meeting",
        ),
        (
            "向量通道读取可见语料",
            select(SearchVector.chunk_id).where(
                SearchVector.workspace_id == owner.workspace_id,
                SearchVector.owner_id == owner.id,
            ),
            "ix_mt_search_vector_workspace_owner",
        ),
        (
            "重建语料时删除旧向量",
            select(SearchVector.id).where(SearchVector.meeting_id == 1),
            "ix_mt_search_vector_meeting_id",
        ),
    ]

    missed: list[str] = []
    for label, statement, expected in cases:
        allowed = (expected,) if isinstance(expected, str) else expected
        plan = _plan(db_session, statement)
        if not any(index in plan for index in allowed):
            missed.append(f"{label}: 期望 {list(allowed)} 之一，实际 {plan}")
    assert not missed, "以下查询没有命中索引：\n  " + "\n  ".join(missed)


def test_no_key_query_falls_back_to_a_full_scan(db_session, owner):
    _seed_scale(db_session, owner, meetings=400)

    statements = [
        select(SearchPosting.chunk_id).where(SearchPosting.term.in_(["迁移"])),
        select(func.count(SearchChunk.id)).where(
            SearchChunk.workspace_id == owner.workspace_id, SearchChunk.owner_id == owner.id
        ),
        select(ActionItem.id).where(ActionItem.status == "open", ActionItem.due_date < date.today()),
        select(AgentRun.id).where(AgentRun.status == "waiting_human"),
        select(AiCallLog.id).where(AiCallLog.purpose == "minutes_generation"),
        select(Meeting.id).where(
            Meeting.workspace_id == owner.workspace_id, Meeting.owner_id == owner.id
        ),
    ]
    scanned: list[str] = []
    for statement in statements:
        plan = _plan(db_session, statement)
        # "SCAN <table>" is a full table scan; "SEARCH <table> USING INDEX"
        # is an index lookup.
        for part in plan.split(" | "):
            if part.startswith("SCAN mt_"):
                scanned.append(part)
    assert not scanned, "以下查询走了全表扫描：\n  " + "\n  ".join(scanned)
