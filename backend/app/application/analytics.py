"""Workbench analytics: every number the dashboard shows is a SQL aggregate.

The dashboard used to load every meeting, every minutes version, every
action item and every AI call log into Python and count them there.  That
is O(全量) per page view and it made the page slower with every meeting
that was ever held -- and it also meant the "近 30 天" filter on screen
was a decoration, because the numbers behind it were all-time.

Both problems are solved the same way: the numbers are computed by the
database over an indexed, windowed set of rows, and the window is a real
parameter.  The response shape is unchanged, so the front end keeps
working while the semantics become true.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import and_, case, exists, func, select
from sqlalchemy.orm import Session

from .read_models import center_status_expression
from ..workspaces import meeting_visibility
from ..models import (
    ActionItem,
    AgentRun,
    AiCallLog,
    Meeting,
    MinutesItem,
    MinutesVersion,
    TranscriptSegment,
    User,
)

#: The windows the workbench offers.  ``all`` means "no lower bound".
RANGE_DAYS: dict[str, int | None] = {
    "7d": 7,
    "30d": 30,
    "90d": 90,
    "all": None,
}

DEFAULT_RANGE = "30d"

#: Human labels for the range keys, used by the API so the front end does
#: not have to hard-code the wording.
RANGE_LABELS = {
    "7d": "近 7 天",
    "30d": "近 30 天",
    "90d": "近 90 天",
    "all": "全部时间",
}

MEETING_STATUS_LABELS = {
    "ended": "已完成",
    "draft": "草稿",
    "scheduled": "待开始",
    "live": "进行中",
    "archived": "已归档",
}

REVIEW_STATUS_LABELS = {
    "approved": "已批准",
    "draft": "待生成",
    "waiting_human": "待审核",
}

#: The trend chart always shows the last seven days, clamped to the
#: selected range so the two never contradict each other.
TREND_DAYS = 7

#: Growth compares the last seven days with the seven days before that.
GROWTH_WINDOW_DAYS = 7


def resolve_range(range_key: str | None) -> tuple[str, datetime | None]:
    """Normalise the requested window into (key, lower bound)."""
    key = (range_key or DEFAULT_RANGE).strip().lower()
    if key not in RANGE_DAYS:
        key = DEFAULT_RANGE
    days = RANGE_DAYS[key]
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    cutoff = now - timedelta(days=days) if days else None
    return key, cutoff


def _scope(user: User):
    """The visibility filter -- the same boundary every other read uses."""
    return meeting_visibility(user)


def _apply_scope(statement, user: User, scope):
    return statement if scope is None else statement.where(scope)


def pending_verification_rows(
    db: Session,
    user: User,
    *,
    limit: int = 12,
) -> list[dict[str, Any]]:
    """The work that is still waiting for a human.

    The landing page used to lead with charts: how many meetings, how many
    minutes, how fast the model is.  Those numbers describe the system,
    not the reader.  What a reader actually wants on the first screen is
    the list of things only they can unblock -- a minutes waiting for
    approval, an action item whose owner was never confirmed, a conclusion
    that no transcript segment supports.

    Every row here comes from a SQL query over the indexed columns, so
    the list is bounded and does not grow with the archive.

    The rows carry *parts*, not finished sentences.  A row that said
    "《例会》的纪要等待人工确认" would be unreadable in every language but
    the one it was written in, so the subject and the facts travel
    separately and the interface composes them in the reader's language.
    """
    scope = _scope(user)
    today = datetime.now(timezone.utc).replace(tzinfo=None).date()
    rows: list[dict[str, Any]] = []

    # 1. Minutes that are waiting for a human decision.
    review_statement = (
        select(AgentRun, Meeting)
        .join(Meeting, Meeting.id == AgentRun.meeting_id)
        .where(AgentRun.status == "waiting_human")
    )
    if scope is not None:
        review_statement = review_statement.where(scope)
    for run, meeting in db.execute(
        review_statement.order_by(AgentRun.updated_at.desc()).limit(limit)
    ).all():
        rows.append(
            {
                "id": f"review:{run.id}",
                "kind": "review",
                "severity": "high",
                "title": meeting.title,
                "detail": {"round": run.current_round},
                "meeting_id": meeting.id,
                "meeting_title": meeting.title,
                "due_date": None,
                "route": f"/assistant/review?run={run.id}",
            }
        )

    # 2. Action items that are unconfirmed or past their deadline.
    action_statement = (
        select(ActionItem, Meeting)
        .join(Meeting, Meeting.id == ActionItem.meeting_id)
        .where(
            ActionItem.status != "done",
            (
                ActionItem.needs_confirmation.is_(True)
                | (ActionItem.due_date.isnot(None) & (ActionItem.due_date < today))
            ),
        )
    )
    if scope is not None:
        action_statement = action_statement.where(scope)
    for item, meeting in db.execute(
        action_statement.order_by(ActionItem.due_date.asc(), ActionItem.id).limit(limit)
    ).all():
        overdue = item.due_date is not None and item.due_date < today
        rows.append(
            {
                "id": f"action:{item.id}",
                "kind": "action",
                "severity": "high" if overdue else "medium",
                "title": item.title,
                "detail": {
                    "meeting": meeting.title,
                    "owner": item.owner_name,
                    "due": item.due_date.isoformat() if item.due_date else None,
                },
                "meeting_id": meeting.id,
                "meeting_title": meeting.title,
                "due_date": item.due_date.isoformat() if item.due_date else None,
                "route": f"/meetings/{meeting.id}/minutes",
            }
        )

    # 3. Approved conclusions that no transcript segment supports.
    item_statement = (
        select(MinutesItem, Meeting)
        .join(Meeting, Meeting.id == MinutesItem.meeting_id)
        .join(MinutesVersion, MinutesVersion.id == MinutesItem.minutes_version_id)
        .where(
            MinutesVersion.status == "approved",
            MinutesItem.field.in_(["decisions", "topics", "risks", "open_questions"]),
            MinutesItem.evidence_count == 0,
        )
    )
    if scope is not None:
        item_statement = item_statement.where(scope)
    for item, meeting in db.execute(
        item_statement.order_by(MinutesItem.meeting_id, MinutesItem.ordinal).limit(limit)
    ).all():
        rows.append(
            {
                "id": f"evidence:{item.id}",
                "kind": "evidence",
                "severity": "high",
                "title": item.text[:120],
                "detail": {"meeting": meeting.title, "field": item.field},
                "meeting_id": meeting.id,
                "meeting_title": meeting.title,
                "due_date": None,
                "route": f"/meetings/{meeting.id}/minutes",
            }
        )

    severity_order = {"high": 0, "medium": 1, "low": 2}
    rows.sort(key=lambda row: (severity_order.get(row["severity"], 3), row["id"]))
    return rows[:limit]


def dashboard_summary(
    db: Session,
    user: User,
    *,
    range_key: str | None = None,
    status: str | None = None,
) -> dict[str, Any]:
    """The workbench landing view, computed by the database."""
    key, cutoff = resolve_range(range_key)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    scope = _scope(user)
    status = (status or "").strip()

    # Owner and status apply everywhere; the time window applies to the
    # window-scoped numbers only -- the growth comparison always looks at
    # a fixed recent window, otherwise "the last 7 days" would depend on
    # the range the reader happened to pick.
    base_filters: list[Any] = []
    if scope is not None:
        base_filters.append(scope)
    if status:
        base_filters.append(center_status_expression() == status)
    meeting_filters = list(base_filters)
    if cutoff is not None:
        meeting_filters.append(Meeting.starts_at >= cutoff)

    # The visible meetings of the window, as a sub-query.
    #
    # Every aggregate below filters a *child* table (minutes versions,
    # action items, transcript segments, AI calls).  Joining those tables
    # to the meetings makes the database choose the child's own index and
    # scan every row of it -- so the page got slower with the whole
    # archive, not with the window.  A semi-join lets the window
    # collapse first, and the child table is then read by meeting id.
    window = select(Meeting.id).where(*meeting_filters)

    # ---- headline counters -------------------------------------------------
    total_meetings = db.scalar(
        select(func.count(Meeting.id)).where(*meeting_filters)
    ) or 0

    evidence_segments = db.scalar(
        select(func.count(TranscriptSegment.id)).where(
            TranscriptSegment.meeting_id.in_(window),
            TranscriptSegment.is_current.is_(True),
        )
    ) or 0

    pending_reviews = db.scalar(
        select(func.count(AgentRun.id)).where(
            AgentRun.meeting_id.in_(window),
            AgentRun.status == "waiting_human",
        )
    ) or 0

    open_actions = db.scalar(
        select(func.count(ActionItem.id)).where(
            ActionItem.meeting_id.in_(window),
            ActionItem.status == "open",
        )
    ) or 0

    # ---- meeting rhythm ----------------------------------------------------
    trend_start = now - timedelta(days=TREND_DAYS)
    if cutoff is not None and cutoff > trend_start:
        trend_start = cutoff
    trend_rows = db.execute(
        select(func.date(Meeting.starts_at), func.count(Meeting.id))
        .where(*meeting_filters, Meeting.starts_at >= trend_start)
        .group_by(func.date(Meeting.starts_at))
    ).all()
    trend_counts = {str(day)[:10]: int(count) for day, count in trend_rows}
    trend: list[dict[str, Any]] = []
    for offset in range(TREND_DAYS - 1, -1, -1):
        day = (now - timedelta(days=offset)).date()
        trend.append({"label": day.strftime("%m/%d"), "value": trend_counts.get(day.isoformat(), 0)})

    # ---- meeting mix -------------------------------------------------------
    status_rows = db.execute(
        select(Meeting.status, func.count(Meeting.id))
        .where(*meeting_filters)
        .group_by(Meeting.status)
    ).all()
    status_counts = {str(name): int(count) for name, count in status_rows}
    meeting_status = [
        {"label": label, "value": status_counts[name]}
        for name, label in MEETING_STATUS_LABELS.items()
        if status_counts.get(name)
    ]
    if not meeting_status:
        meeting_status = [{"label": "暂无数据", "value": 0}]

    # ---- review pipeline ---------------------------------------------------
    review_rows = db.execute(
        select(MinutesVersion.status, func.count(MinutesVersion.id))
        .where(MinutesVersion.meeting_id.in_(window))
        .group_by(MinutesVersion.status)
    ).all()
    review_counts = {str(name): int(count) for name, count in review_rows}
    review_status = [
        {"label": label, "value": review_counts[name]}
        for name, label in REVIEW_STATUS_LABELS.items()
        if review_counts.get(name)
    ]
    if not review_status:
        review_status = [{"label": "暂无数据", "value": 0}]
    review_total = sum(review_counts.values())

    # ---- minutes completion ------------------------------------------------
    has_minutes = exists(
        select(MinutesVersion.id).where(MinutesVersion.meeting_id == Meeting.id)
    )
    with_minutes = db.scalar(
        select(func.count(Meeting.id)).where(*meeting_filters, has_minutes)
    ) or 0
    completion_rate = round(with_minutes / total_meetings * 100) if total_meetings else 0

    # ---- growth ------------------------------------------------------------
    growth_now = now - timedelta(days=GROWTH_WINDOW_DAYS)
    growth_before = now - timedelta(days=GROWTH_WINDOW_DAYS * 2)
    recent_meetings = db.scalar(
        select(func.count(Meeting.id)).where(*base_filters, Meeting.starts_at >= growth_now)
    ) or 0
    previous_meetings = db.scalar(
        select(func.count(Meeting.id)).where(
            *base_filters, Meeting.starts_at >= growth_before, Meeting.starts_at < growth_now
        )
    ) or 0
    meeting_growth = (
        round((recent_meetings - previous_meetings) / previous_meetings * 100)
        if previous_meetings
        else 0
    )

    # ---- traceability ------------------------------------------------------
    traceability = db.execute(
        select(
            func.count(ActionItem.id),
            func.coalesce(
                func.sum(
                    case(
                        (
                            func.trim(ActionItem.evidence_json).notin_(["[]", "", "null"]),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ),
            func.coalesce(
                func.sum(
                    case((func.trim(ActionItem.owner_name) == "", 1), else_=0)
                ),
                0,
            ),
            func.coalesce(
                func.sum(case((func.trim(ActionItem.due_text) == "", 1), else_=0)),
                0,
            ),
        ).where(
            ActionItem.meeting_id.in_(window),
            ActionItem.status == "open",
        )
    ).one()
    action_total = int(traceability[0] or 0)
    linked_actions = int(traceability[1] or 0)
    missing_owner = int(traceability[2] or 0)
    missing_due = int(traceability[3] or 0)
    evidence_coverage = round(linked_actions / action_total * 100) if action_total else 100

    pending_review_versions = db.scalar(
        select(func.count(MinutesVersion.id)).where(
            MinutesVersion.meeting_id.in_(window),
            MinutesVersion.status == "waiting_human",
        )
    ) or 0

    # ---- deadlines ---------------------------------------------------------
    # The spoken deadline is resolved into a calendar date when the minutes
    # are written, so "overdue" and "due soon" are answered by an index
    # range scan over ``(status, due_date)`` instead of by parsing free
    # text in Python.  The meeting window is applied as a correlated
    # existence check, which keeps the deadline index as the driving one.
    today = now.date()
    soon = today + timedelta(days=7)
    in_window = exists(
        select(Meeting.id).where(Meeting.id == ActionItem.meeting_id, *meeting_filters)
    )
    deadline_row = db.execute(
        select(
            func.coalesce(func.sum(case((ActionItem.due_date < today, 1), else_=0)), 0),
            func.coalesce(
                func.sum(
                    case(
                        (
                            and_(
                                ActionItem.due_date >= today,
                                ActionItem.due_date < soon,
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ),
        ).where(
            ActionItem.status == "open",
            ActionItem.due_date.isnot(None),
            in_window,
        )
    ).one()
    overdue_actions = int(deadline_row[0] or 0)
    due_soon_actions = int(deadline_row[1] or 0)

    # ---- AI usage ----------------------------------------------------------
    ai_row = db.execute(
        select(
            func.count(AiCallLog.id),
            func.coalesce(
                func.sum(case((AiCallLog.success.is_(True), 1), else_=0)), 0
            ),
            func.avg(AiCallLog.duration_ms),
            func.coalesce(
                func.sum(AiCallLog.prompt_tokens + AiCallLog.completion_tokens), 0
            ),
        ).where(AiCallLog.meeting_id.in_(window))
    ).one()
    ai_calls = int(ai_row[0] or 0)
    ai_success = int(ai_row[1] or 0)
    ai_latency = round(float(ai_row[2] or 0))
    ai_tokens = int(ai_row[3] or 0)

    return {
        "range": {"key": key, "label": RANGE_LABELS[key], "days": RANGE_DAYS[key]},
        "status_filter": status,
        "pending_verification": pending_verification_rows(db, user),
        "stats": {
            "meetings": total_meetings,
            "pending_reviews": pending_reviews,
            "open_actions": open_actions,
            "evidence_segments": evidence_segments,
        },
        "analytics": {
            "meeting_trend": trend,
            "meeting_status": meeting_status,
            "review_status": review_status,
            "review_total": review_total,
            "minutes_completion_rate": completion_rate,
            "meeting_growth": meeting_growth,
            "traceability": {
                "evidence_coverage": evidence_coverage,
                "action_items": action_total,
                "linked_actions": linked_actions,
                "missing_owner": missing_owner,
                "missing_due": missing_due,
                "pending_review": pending_review_versions,
                "overdue_actions": overdue_actions,
                "due_soon_actions": due_soon_actions,
            },
            "ai": {
                "calls": ai_calls,
                "success_rate": round(ai_success / ai_calls * 100) if ai_calls else 100,
                "avg_latency_ms": ai_latency,
                "token_total": ai_tokens,
            },
        },
    }


__all__ = [
    "DEFAULT_RANGE",
    "RANGE_DAYS",
    "RANGE_LABELS",
    "dashboard_summary",
    "resolve_range",
]
