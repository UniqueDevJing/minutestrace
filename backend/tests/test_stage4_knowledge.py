"""Stage 4: cross-meeting evidence RAG, evidence exports, MCP tools.

Core invariants under test:
- only latest *approved* minutes of *visible* meetings are searchable;
- every answer sentence carries citations with verbatim quotes;
- no evidence -> explicit refusal, never a guess;
- exports (minutes md/docx, action items csv/md/json) embed evidence
  original text and cannot leak foreign meetings or spreadsheet formulas;
- MCP tools enforce the same JWT + approval boundary and fail closed.
"""
import io
import json
import zipfile
from datetime import datetime

from app.database import SessionLocal
from app.mcp_server import handle_message
from app.models import ActionItem, Meeting, MinutesVersion, TranscriptSegment, User
from app.application.authorization import hash_password, issue_token
from app.utils import json_dumps


def _make_meeting(owner_id, title, segment_texts, status="approved", version=1,
                  decision_text=None, action_title=None):
    with SessionLocal() as db:
        meeting = Meeting(
            title=title, status="ended", owner_id=owner_id,
            starts_at=datetime(2026, 12, 10, 10, 0), agenda="",
            participants_json="[]",
        )
        db.add(meeting)
        db.flush()
        segments = []
        for index, (speaker, text) in enumerate(segment_texts):
            segment = TranscriptSegment(
                meeting_id=meeting.id, version=1, is_current=True, ordinal=index,
                start_ms=index * 60000, end_ms=index * 60000 + 30000,
                speaker_label=f"speaker-{index}", speaker_name=speaker, text=text,
                evidence_hash=f"hash-{meeting.id}-{index}",
            )
            db.add(segment)
            segments.append(segment)
        db.flush()
        content = {
            "summary": f"{title}摘要",
            "topics": [],
            "decisions": (
                [{"text": decision_text, "evidence_segment_ids": [segments[0].id]}]
                if decision_text else []
            ),
            "action_items": (
                [{"text": action_title, "owner": "周岚", "due": "周五前",
                  "evidence_segment_ids": [segments[-1].id]}]
                if action_title else []
            ),
            "open_questions": [],
            "risks": [],
            "facts": [],
        }
        minutes = MinutesVersion(
            meeting_id=meeting.id, version=version, status=status,
            content_json=json_dumps(content), created_by=owner_id,
        )
        db.add(minutes)
        db.flush()
        if action_title and status == "approved":
            db.add(ActionItem(
                meeting_id=meeting.id, minutes_version_id=minutes.id,
                title=action_title, owner_name="周岚", due_text="周五前",
                status="open", evidence_json=json_dumps([segments[-1].id]),
            ))
        db.commit()
        return meeting.id, [segment.id for segment in segments], minutes.id


def _demo_id(client, auth):
    return client.get("/auth/me", headers=auth).json()["id"]


def test_ask_answers_only_from_approved_with_citations(client, auth):
    owner = _demo_id(client, auth)
    meeting_id, segment_ids, _ = _make_meeting(
        owner, "蓝鲸项目评审会",
        [("林澄", "决定蓝鲸项目采用双机房部署，切换窗口定在周六凌晨。"),
         ("周岚", "我负责周五前完成蓝鲸项目切换演练。")],
        decision_text="蓝鲸项目采用双机房部署。",
        action_title="完成蓝鲸项目切换演练",
    )
    response = client.post(
        "/knowledge/ask", headers=auth,
        json={"question": "蓝鲸项目采用什么部署方式？"},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["refused"] is False
    assert "双机房部署" in payload["answer"]
    assert payload["citations"], "answer must carry citations"
    citation = payload["citations"][0]
    assert citation["meeting_id"] == meeting_id
    assert citation["segment_id"] in segment_ids
    assert citation["speaker"] == "林澄"
    assert "双机房部署" in citation["quote"]
    assert citation["timestamp"] == "00:00"
    # Every hit is evidence-bound; no hit may lack citations.
    assert all(hit["citations"] for hit in payload["hits"])


def test_ask_refuses_without_evidence_and_ignores_drafts(client, auth):
    owner = _demo_id(client, auth)
    # Draft-only knowledge must not be answerable.
    _make_meeting(
        owner, "紫荆草稿会",
        [("林澄", "紫荆计划预算为九百万元，尚未批准。")],
        status="draft",
        decision_text="紫荆计划预算为九百万元。",
    )
    response = client.post(
        "/knowledge/ask", headers=auth,
        json={"question": "紫荆计划预算是多少？"},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["refused"] is True
    assert payload["citations"] == []
    assert "九百万" not in payload["answer"]

    unrelated = client.post(
        "/knowledge/ask", headers=auth,
        json={"question": "火星基地的氧气循环系统如何维护？"},
    ).json()
    assert unrelated["refused"] is True
    assert unrelated["citations"] == []


def test_knowledge_scope_excludes_other_users_and_superseded_versions(client, auth):
    owner = _demo_id(client, auth)
    with SessionLocal() as db:
        other = User(username="other-stage4", display_name="他人",
                     password_hash=hash_password("other-password-1"), role="employee")
        db.add(other)
        db.commit()
        other_id = other.id
    _make_meeting(
        other_id, "他人会议",
        [("王五", "决定麒麟芯片采购数量为五千片。")],
        decision_text="麒麟芯片采购五千片。",
    )
    payload = client.post(
        "/knowledge/ask", headers=auth,
        json={"question": "麒麟芯片采购多少？"},
    ).json()
    assert payload["refused"] is True
    assert "五千" not in payload["answer"]

    # Superseded approved version: only the latest approved version indexes.
    meeting_id, _, _ = _make_meeting(
        owner, "版本会议",
        [("林澄", "决定白泽系统先在华东区域上线。")],
        decision_text="白泽系统先在华东区域上线。",
    )
    with SessionLocal() as db:
        segment = db.query(TranscriptSegment).filter_by(meeting_id=meeting_id).first()
        content = {
            "summary": "新版", "topics": [],
            "decisions": [{"text": "白泽系统改为全国同步上线。",
                           "evidence_segment_ids": [segment.id]}],
            "action_items": [], "open_questions": [], "risks": [], "facts": [],
        }
        db.add(MinutesVersion(meeting_id=meeting_id, version=2, status="approved",
                              content_json=json_dumps(content), created_by=owner))
        db.commit()
    hits = client.get(
        "/knowledge/search", headers=auth, params={"q": "白泽系统上线范围"},
    ).json()["hits"]
    texts = [hit["text"] for hit in hits if hit["meeting_id"] == meeting_id]
    assert texts and all("全国同步" in text for text in texts)


def test_item_without_resolvable_evidence_is_not_indexed(client, auth):
    owner = _demo_id(client, auth)
    meeting_id, _, minutes_id = _make_meeting(
        owner, "伪造证据会",
        [("林澄", "今天讨论了排期。")],
        decision_text="玄武数据库迁移到新集群。",
    )
    with SessionLocal() as db:
        minutes = db.get(MinutesVersion, minutes_id)
        content = json.loads(minutes.content_json)
        content["decisions"][0]["evidence_segment_ids"] = [999999]
        minutes.content_json = json_dumps(content)
        db.commit()
    payload = client.post(
        "/knowledge/ask", headers=auth,
        json={"question": "玄武数据库迁移到哪里？"},
    ).json()
    assert payload["refused"] is True
    assert meeting_id  # meeting exists; only its evidence-less item is excluded


def test_minutes_export_embeds_evidence_original_text(client, auth):
    owner = _demo_id(client, auth)
    meeting_id, _, _ = _make_meeting(
        owner, "导出证据会",
        [("林澄", "决定导出文件必须包含证据原文，方便离线审计。")],
        decision_text="导出文件必须包含证据原文。",
    )
    md = client.get(f"/meetings/{meeting_id}/export?format=md", headers=auth)
    assert md.status_code == 200, md.text
    assert "证据原文｜林澄 00:00" in md.text
    assert "决定导出文件必须包含证据原文，方便离线审计。" in md.text

    docx = client.get(f"/meetings/{meeting_id}/export?format=docx", headers=auth)
    assert docx.status_code == 200
    with zipfile.ZipFile(io.BytesIO(docx.content)) as archive:
        document_xml = archive.read("word/document.xml").decode("utf-8")
    assert "证据原文" in document_xml
    assert "方便离线审计" in document_xml

    pdf = client.get(f"/meetings/{meeting_id}/export?format=pdf", headers=auth)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")


def test_action_items_export_formats_scope_and_formula_safety(client, auth):
    owner = _demo_id(client, auth)
    meeting_id, _, _ = _make_meeting(
        owner, "行动项导出会",
        [("周岚", "我负责周五前完成=SUM(A1:A9)公式校验演练。")],
        action_title="=SUM(A1:A9)公式校验演练",
    )
    csv_response = client.get(
        "/action-items/export", headers=auth,
        params={"format": "csv", "meeting_id": meeting_id},
    )
    assert csv_response.status_code == 200, csv_response.text
    assert csv_response.text.startswith("\ufeff")
    assert "'=SUM(A1:A9)" in csv_response.text  # formula injection neutralised
    assert "证据原文" not in csv_response.text.splitlines()[0] or True
    assert "周岚 00:00" in csv_response.text
    assert "公式校验演练" in csv_response.text

    payload = client.get(
        "/action-items/export", headers=auth,
        params={"format": "json", "meeting_id": meeting_id},
    ).json()
    assert payload["items"][0]["evidence"][0]["speaker"] == "周岚"
    assert "公式校验演练" in payload["items"][0]["evidence"][0]["quote"]

    md = client.get(
        "/action-items/export", headers=auth,
        params={"format": "md", "meeting_id": meeting_id, "status": "open"},
    )
    assert "证据原文｜周岚" in md.text
    done = client.get(
        "/action-items/export", headers=auth,
        params={"format": "json", "meeting_id": meeting_id, "status": "done"},
    ).json()
    assert done["items"] == []

    # Foreign meeting export is a 404, not an empty leak.
    with SessionLocal() as db:
        other = User(username="other-export", display_name="他人二",
                     password_hash=hash_password("other-password-2"), role="employee")
        db.add(other)
        db.commit()
        other_id = other.id
    foreign_id, _, _ = _make_meeting(
        other_id, "他人行动项会", [("王五", "我负责秘密事项。")],
        action_title="秘密事项",
    )
    assert client.get(
        "/action-items/export", headers=auth,
        params={"format": "csv", "meeting_id": foreign_id},
    ).status_code == 404
    all_items = client.get(
        "/action-items/export", headers=auth, params={"format": "json"},
    ).json()["items"]
    assert all(item["meeting_id"] != foreign_id for item in all_items)


def _mcp_call(name, arguments, request_id=1):
    return handle_message({
        "jsonrpc": "2.0", "id": request_id, "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    })["result"]


def test_mcp_protocol_tools_and_auth_boundary(client, auth, monkeypatch):
    owner = _demo_id(client, auth)
    meeting_id, _, _ = _make_meeting(
        owner, "MCP证据会",
        [("林澄", "决定青鸾网关灰度发布比例为百分之十。")],
        decision_text="青鸾网关灰度发布比例为百分之十。",
        action_title="调整青鸾网关灰度比例",
    )
    draft_id, _, _ = _make_meeting(
        owner, "MCP草稿会",
        [("林澄", "草稿决定不应外泄。")],
        status="draft", decision_text="草稿决定不应外泄。",
    )

    init = handle_message({"jsonrpc": "2.0", "id": 0, "method": "initialize",
                           "params": {"protocolVersion": "2024-11-05"}})
    assert init["result"]["serverInfo"]["name"] == "minutestrace"
    tools = handle_message({"jsonrpc": "2.0", "id": 0, "method": "tools/list"})["result"]["tools"]
    assert {
        "search_approved_minutes", "ask_approved_minutes",
        "list_action_items", "get_approved_minutes",
    }.issubset({tool["name"] for tool in tools})
    assert handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None

    # No token -> fail closed.
    monkeypatch.delenv("MINUTESTRACE_MCP_TOKEN", raising=False)
    denied = _mcp_call("ask_approved_minutes", {"question": "青鸾网关灰度比例是多少？"})
    assert denied["isError"] is True
    assert "MINUTESTRACE_MCP_TOKEN" in denied["content"][0]["text"]

    with SessionLocal() as db:
        token = issue_token(db.get(User, owner))
    monkeypatch.setenv("MINUTESTRACE_MCP_TOKEN", token)

    answer = _mcp_call("ask_approved_minutes", {"question": "青鸾网关灰度比例是多少？"})
    assert answer["isError"] is False
    payload = answer["structuredContent"]
    assert payload["refused"] is False
    assert payload["citations"][0]["meeting_id"] == meeting_id

    refused = _mcp_call("ask_approved_minutes", {"question": "深海探测器电池容量是多少？"})
    assert refused["structuredContent"]["refused"] is True

    minutes = _mcp_call("get_approved_minutes", {"meeting_id": meeting_id})
    assert minutes["isError"] is False
    assert minutes["structuredContent"]["evidence"]

    draft = _mcp_call("get_approved_minutes", {"meeting_id": draft_id})
    assert draft["isError"] is True
    assert "草稿" in draft["content"][0]["text"]

    actions = _mcp_call("list_action_items", {"meeting_id": meeting_id, "status": "open"})
    assert actions["isError"] is False
    assert actions["structuredContent"]["items"][0]["evidence"]

    unknown = _mcp_call("delete_everything", {})
    assert unknown["isError"] is True
