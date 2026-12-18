from __future__ import annotations

import asyncio

from sqlalchemy import select

from app.application.authorization import hash_password
from app.database import SessionLocal
from app.mcp_server import TOOLS, ToolError, call_tool, mcp_server
from app.models import ActionItem, AgentRun, AuditLog, DomainEvent, Meeting, MinutesVersion, TranscriptSegment, User, utcnow
from app.utils import json_dumps


def _login(client, username: str, password: str = "Pass1234!") -> str:
    resp = client.post("/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200
    return resp.json()["token"]


def test_mcp_sdk_registers_all_eight_tools():
    sdk_tools = asyncio.run(mcp_server.list_tools())
    sdk_names = {t.name for t in sdk_tools}
    expected = {
        "search_approved_minutes",
        "ask_approved_minutes",
        "list_action_items",
        "get_approved_minutes",
        "list_meetings",
        "create_meeting",
        "update_action_item_status",
        "approve_minutes_version",
    }
    assert sdk_names == expected
    assert {t["name"] for t in TOOLS} == expected


def test_mcp_streamable_http_requires_bearer_auth(client):
    unauth = client.post(
        "/mcp/",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"Accept": "application/json, text/event-stream"},
    )
    assert unauth.status_code == 401

    token = _login(client, "demo", "demo123456")
    authed = client.post(
        "/mcp/",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        },
    )
    assert authed.status_code == 200
    assert "approve_minutes_version" in authed.text


def test_mcp_write_tools_enforce_visibility_approval_and_audit(client):
    with SessionLocal() as db:
        u1 = User(
            username="mcp_u1",
            display_name="mcp_u1",
            role="member",
            workspace_id=1,
            password_hash=hash_password("Pass1234!"),
        )
        u2 = User(
            username="mcp_u2",
            display_name="mcp_u2",
            role="member",
            workspace_id=2,
            password_hash=hash_password("Pass1234!"),
        )
        db.add_all([u1, u2])
        db.flush()

        m_other = Meeting(
            workspace_id=2,
            title="其他租户会议",
            owner_id=u2.id,
            starts_at=utcnow(),
            participants_json="[]",
        )
        db.add(m_other)
        db.flush()
        mv_other = MinutesVersion(
            workspace_id=2,
            meeting_id=m_other.id,
            version=1,
            status="draft",
            source_digest="d",
            content_json=json_dumps({"action_items": [{"text": "跨租户任务", "evidence_segment_ids": []}]}),
            created_by=u2.id,
        )
        db.add(mv_other)
        db.flush()
        ai_other = ActionItem(
            workspace_id=2,
            meeting_id=m_other.id,
            minutes_version_id=mv_other.id,
            title="跨租户任务",
            status="open",
        )
        db.add(ai_other)
        db.commit()
        ai_other_id = ai_other.id

    token1 = _login(client, "mcp_u1")

    # 1) create_meeting writes meeting + domain event + audit log
    created = call_tool("create_meeting", {"title": "MCP 创建评审会", "participants": ["张三"]}, token_override=token1)
    meeting_id = created["id"]
    listed = call_tool("list_meetings", {"limit": 20}, token_override=token1)
    assert any(item["id"] == meeting_id for item in listed["items"])

    # 2) Cross-workspace action item update must be rejected
    try:
        call_tool("update_action_item_status", {"action_item_id": ai_other_id, "status": "done"}, token_override=token1)
        raise AssertionError("expected ToolError for cross-workspace action item")
    except ToolError:
        pass

    # 3) approve_minutes_version approves waiting_human run, emits ActionItem + audit + corpus
    with SessionLocal() as db:
        u1 = db.scalar(select(User).where(User.username == "mcp_u1"))
        seg = TranscriptSegment(
            workspace_id=1,
            meeting_id=meeting_id,
            version=1,
            is_current=True,
            ordinal=1,
            start_ms=0,
            end_ms=1500,
            speaker_label="speaker-0",
            speaker_name="张三",
            text="张三本周五前完成 MCP 上线",
            evidence_hash="e1",
        )
        db.add(seg)
        db.flush()
        draft = MinutesVersion(
            workspace_id=1,
            meeting_id=meeting_id,
            version=1,
            status="draft",
            source_digest="d1",
            content_json=json_dumps(
                {
                    "summary": "讨论 MCP 上线",
                    "summary_evidence_segment_ids": [seg.id],
                    "topics": [
                        {"title": "MCP 上线", "summary": "确认周五前上线", "evidence_segment_ids": [seg.id]}
                    ],
                    "decisions": [{"text": "本周五前完成 MCP 上线", "evidence_segment_ids": [seg.id]}],
                    "action_items": [
                        {
                            "text": "完成 MCP 上线",
                            "owner": "张三",
                            "due": "本周五",
                            "evidence_segment_ids": [seg.id],
                        }
                    ],
                    "open_questions": [],
                    "risks": [],
                }
            ),
            created_by=u1.id,
        )
        db.add(draft)
        db.flush()
        run = AgentRun(
            workspace_id=1,
            meeting_id=meeting_id,
            minutes_version_id=draft.id,
            status="waiting_human",
            current_round=1,
            max_rounds=2,
            score=0.95,
        )
        db.add(run)
        db.commit()
        run_id = run.id

    approved = call_tool("approve_minutes_version", {"run_id": run_id}, token_override=token1)
    assert approved["status"] == "approved"
    assert approved["version"] == 2

    # Verify newly approved action item can be updated via MCP and all audits are recorded
    with SessionLocal() as db:
        ai = db.scalar(select(ActionItem).where(ActionItem.meeting_id == meeting_id))
        assert ai is not None
        ai_id = ai.id

    updated = call_tool("update_action_item_status", {"action_item_id": ai_id, "status": "done"}, token_override=token1)
    assert updated["status"] == "done"

    with SessionLocal() as db:
        audits = {row.action for row in db.scalars(select(AuditLog).where(AuditLog.workspace_id == 1))}
        events = {row.event_type for row in db.scalars(select(DomainEvent).where(DomainEvent.workspace_id == 1))}
        assert {"meeting.create", "minutes.approve", "action_item.update"}.issubset(audits)
        assert {"meeting.created", "minutes.approved", "action_item.updated"}.issubset(events)
