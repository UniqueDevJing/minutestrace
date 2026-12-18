"""Phase 5: Official MCP SDK server (stdio + Streamable HTTP) for MinutesTrace.

Exposes 8 tools (5 read-only + 3 audited write tools) over the official
``mcp==2.3.0`` ``MCPServer`` SDK while enforcing the exact same tenant,
visibility, approval, and audit boundaries as the HTTP API:

* Authentication supports both HTTP ``Authorization: Bearer <jwt>`` (via
  ``MinutesTraceTokenVerifier``) and ``MINUTESTRACE_MCP_TOKEN`` (stdio).
  Anonymous access is always rejected.
* Read tools only search/return the *latest approved* minutes of meetings
  visible to the authenticated user.
* Write tools (``create_meeting``, ``update_action_item_status``,
  ``approve_minutes_version``) reuse the HTTP validation/approval invariants
  and write ``mt_domain_event`` + ``mt_audit_log`` entries in the same
  transaction.
"""
from __future__ import annotations

import argparse
import json
import os
from datetime import date, datetime, timezone
from typing import Any

import jwt
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import AnyHttpUrl, ValidationError
from sqlalchemy import func, select, update

from .application.authorization import find_visible_meeting, find_visible_run
from .application.events import record_audit, record_event
from .application.read_models import action_item_export_rows, visible_meetings
from .config import get_settings
from .database import SessionLocal, init_db
from .due_dates import resolve_due_date
from .owners import owner_user_map, resolve_owner_id
from .agent_graph import rule_issues
from .schemas import MinutesContent

PENDING_LABEL = "待确认"
from .infrastructure.search.corpus import rebuild_meeting_corpus
from .knowledge import ask_approved, citation_dict, search_approved
from .models import ActionItem, AgentRun, Meeting, MinutesVersion, TranscriptSegment, User
from .utils import json_dumps, json_loads
from .workspaces import meeting_visibility

PROTOCOL_VERSION = "2024-11-05"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "search_approved_minutes",
        "description": "Search the latest approved minutes of meetings visible to the authenticated user. Every hit carries evidence citations (speaker, timestamp, verbatim quote). Draft/unapproved minutes are never searched.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "minLength": 2, "maxLength": 500},
                "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 5},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "ask_approved_minutes",
        "description": "Ask a cross-meeting question answered extractively from approved minutes only. Returns refused=true with no citations when there is no supporting evidence; never guesses.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "question": {"type": "string", "minLength": 2, "maxLength": 500},
                "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 5},
            },
            "required": ["question"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_action_items",
        "description": "List action items from approved minutes of visible meetings, with evidence quotes. Optional status filter: open | in_progress | done.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["open", "in_progress", "done"]},
                "meeting_id": {"type": "integer"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_approved_minutes",
        "description": "Get the latest approved minutes version of one visible meeting, including evidence segment quotes. Fails if the meeting has no approved version.",
        "inputSchema": {
            "type": "object",
            "properties": {"meeting_id": {"type": "integer"}},
            "required": ["meeting_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_meetings",
        "description": "List meetings visible to the authenticated user within their workspace. Optional status filter and limit (1..50).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "create_meeting",
        "description": "Create a new meeting in the authenticated user's workspace and record domain/audit events.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "minLength": 2, "maxLength": 120},
                "starts_at": {"type": "string"},
                "agenda": {"type": "string", "maxLength": 4000, "default": ""},
                "participants": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["title"],
            "additionalProperties": False,
        },
    },
    {
        "name": "update_action_item_status",
        "description": "Update an action item's status (open | in_progress | done) within the caller's workspace visibility and record audit/domain events.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action_item_id": {"type": "integer"},
                "status": {"type": "string", "enum": ["open", "in_progress", "done"]},
            },
            "required": ["action_item_id", "status"],
            "additionalProperties": False,
        },
    },
    {
        "name": "approve_minutes_version",
        "description": "Approve a waiting_human AgentRun's revised minutes version, publishing an approved MinutesVersion, extracting ActionItems, recording audit/domain events, and rebuilding the searchable corpus.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "integer"},
            },
            "required": ["run_id"],
            "additionalProperties": False,
        },
    },
]


class ToolError(Exception):
    """User-visible tool failure (returned as isError content, not a crash)."""


def _decode_user_from_jwt(db, token: str) -> User:
    try:
        payload = jwt.decode(token, get_settings().jwt_secret, algorithms=["HS256"])
        user_id = int(payload["sub"])
    except (jwt.PyJWTError, KeyError, ValueError) as exc:
        raise ToolError("JWT 无效或已过期，请重新登录获取令牌") from exc
    user = db.get(User, user_id)
    if not user or not user.enabled:
        raise ToolError("账号不可用")
    return user


class MinutesTraceTokenVerifier(TokenVerifier):
    """Verifies HTTP Bearer JWT tokens for Streamable HTTP MCP requests."""

    async def verify_token(self, token: str) -> AccessToken | None:
        raw = (token or "").strip()
        if not raw:
            return None
        try:
            with SessionLocal() as db:
                user = _decode_user_from_jwt(db, raw)
                return AccessToken(
                    token=raw,
                    client_id=str(user.id),
                    scopes=["mcp"],
                )
        except ToolError:
            return None


def authenticate(db, token_override: str | None = None) -> User:
    token = (token_override or "").strip()
    if not token:
        access_token = get_access_token()
        if access_token is not None and access_token.token:
            token = access_token.token
    if not token:
        token = os.environ.get("MINUTESTRACE_MCP_TOKEN", "").strip()
    if not token:
        raise ToolError("MINUTESTRACE_MCP_TOKEN 或 Bearer JWT 未设置：拒绝匿名访问")
    return _decode_user_from_jwt(db, token)


def _require_text(arguments: dict[str, Any], name: str, min_len: int = 2, max_len: int = 500) -> str:
    value = arguments.get(name)
    if not isinstance(value, str) or not min_len <= len(value.strip()) <= max_len:
        raise ToolError(f"参数 {name} 必须是 {min_len}..{max_len} 字符的字符串")
    return value.strip()


def _require_int(arguments: dict[str, Any], name: str) -> int:
    value = arguments.get(name)
    if not isinstance(value, int) or isinstance(value, bool):
        raise ToolError(f"参数 {name} 必须是整数")
    return value


def _limit(arguments: dict[str, Any], default: int = 5, max_limit: int = 20) -> int:
    value = arguments.get("limit", default)
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= max_limit:
        raise ToolError(f"参数 limit 必须是 1..{max_limit} 的整数")
    return value


def call_tool(name: str, arguments: dict[str, Any], token_override: str | None = None) -> dict[str, Any]:
    if not isinstance(arguments, dict):
        raise ToolError("arguments 必须是对象")
    with SessionLocal() as db:
        user = authenticate(db, token_override=token_override)
        if name == "search_approved_minutes":
            query = _require_text(arguments, "query")
            return {
                "query": query,
                "scope": "latest approved minutes of visible meetings only",
                "hits": search_approved(db, user, query, limit=_limit(arguments)),
            }

        if name == "ask_approved_minutes":
            return ask_approved(db, user, _require_text(arguments, "question"), limit=_limit(arguments))

        if name == "list_action_items":
            status_filter = arguments.get("status")
            if status_filter is not None and status_filter not in {"open", "in_progress", "done"}:
                raise ToolError("参数 status 只允许 open/in_progress/done")
            meeting_id = arguments.get("meeting_id")
            if meeting_id is not None and (not isinstance(meeting_id, int) or isinstance(meeting_id, bool)):
                raise ToolError("参数 meeting_id 必须是整数")
            try:
                rows = action_item_export_rows(
                    db, user, status_filter=status_filter, meeting_id=meeting_id
                )
            except Exception as exc:
                raise ToolError("会议不存在或不可见") from exc
            return {"items": rows}

        if name == "get_approved_minutes":
            meeting_id = _require_int(arguments, "meeting_id")
            meeting = find_visible_meeting(db, meeting_id, user)
            if meeting is None:
                raise ToolError("会议不存在或不可见")
            version = db.scalar(
                select(MinutesVersion)
                .where(
                    MinutesVersion.meeting_id == meeting_id,
                    MinutesVersion.status == "approved",
                )
                .order_by(MinutesVersion.version.desc())
                .limit(1)
            )
            if not version:
                raise ToolError("该会议尚无已批准纪要，草稿不可通过 MCP 读取")
            content = json_loads(version.content_json, {})
            evidence_ids: set[int] = set()
            for field in ("topics", "decisions", "action_items", "open_questions", "risks"):
                for item in content.get(field) or []:
                    for value in item.get("evidence_segment_ids") or []:
                        try:
                            evidence_ids.add(int(value))
                        except (TypeError, ValueError):
                            continue
            evidence = []
            if evidence_ids:
                evidence = [
                    citation_dict(meeting, version, segment)
                    for segment in db.scalars(
                        select(TranscriptSegment)
                        .where(
                            TranscriptSegment.meeting_id == meeting_id,
                            TranscriptSegment.id.in_(evidence_ids),
                        )
                        .order_by(TranscriptSegment.ordinal)
                    )
                ]
            return {
                "meeting_id": meeting.id,
                "meeting_title": meeting.title,
                "minutes_version": version.version,
                "status": version.status,
                "content": {k: v for k, v in content.items() if not k.startswith("_")},
                "evidence": evidence,
            }

        if name == "list_meetings":
            status_filter = arguments.get("status")
            if status_filter is not None and not isinstance(status_filter, str):
                raise ToolError("参数 status 必须是字符串")
            limit = _limit(arguments, default=20, max_limit=50)
            stmt = visible_meetings(select(Meeting), user)
            if status_filter:
                stmt = stmt.where(Meeting.status == status_filter)
            rows = list(db.scalars(stmt.order_by(Meeting.id.desc()).limit(limit)))
            return {
                "items": [
                    {
                        "id": m.id,
                        "title": m.title,
                        "status": m.status,
                        "starts_at": m.starts_at.isoformat() if m.starts_at else None,
                    }
                    for m in rows
                ]
            }

        if name == "create_meeting":
            title = _require_text(arguments, "title", min_len=2, max_len=120)
            agenda = arguments.get("agenda", "")
            if not isinstance(agenda, str) or len(agenda) > 4000:
                raise ToolError("参数 agenda 必须是长度不超过 4000 的字符串")
            participants = arguments.get("participants") or []
            if not isinstance(participants, list) or any(not isinstance(p, str) for p in participants):
                raise ToolError("参数 participants 必须是字符串列表")
            starts_raw = arguments.get("starts_at")
            if starts_raw:
                try:
                    starts_at = datetime.fromisoformat(str(starts_raw).replace("Z", "+00:00"))
                except ValueError as exc:
                    raise ToolError("参数 starts_at 必须是合法的 ISO 时间字符串") from exc
            else:
                starts_at = datetime.now(timezone.utc).replace(tzinfo=None)
            workspace_id = int(user.workspace_id or 1)
            meeting = Meeting(
                workspace_id=workspace_id,
                title=title,
                owner_id=user.id,
                starts_at=starts_at,
                agenda=agenda,
                participants_json=json_dumps([p.strip() for p in participants if p.strip()]),
            )
            db.add(meeting)
            db.flush()
            record_event(
                db,
                "meeting.created",
                aggregate_type="meeting",
                aggregate_id=meeting.id,
                actor=user,
                workspace_id=workspace_id,
                payload={"title": meeting.title, "via": "mcp"},
            )
            record_audit(
                db,
                "meeting.create",
                target_type="meeting",
                target_id=meeting.id,
                actor=user,
                workspace_id=workspace_id,
                detail={"title": meeting.title, "via": "mcp"},
            )
            db.commit()
            return {
                "id": meeting.id,
                "title": meeting.title,
                "status": meeting.status,
                "workspace_id": meeting.workspace_id,
            }

        if name == "update_action_item_status":
            action_item_id = _require_int(arguments, "action_item_id")
            status_value = arguments.get("status")
            if status_value not in {"open", "in_progress", "done"}:
                raise ToolError("参数 status 只允许 open/in_progress/done")
            item = db.get(ActionItem, action_item_id)
            if item is None:
                raise ToolError("行动项不存在或无权操作")
            visible = db.scalar(
                select(Meeting.id).where(Meeting.id == item.meeting_id, meeting_visibility(user))
            )
            if visible is None:
                raise ToolError("行动项不存在或无权操作")
            previous_status = item.status
            item.status = status_value
            record_event(
                db,
                "action_item.updated",
                aggregate_type="action_item",
                aggregate_id=item.id,
                actor=user,
                workspace_id=int(item.workspace_id or 1),
                payload={"from": previous_status, "to": status_value, "via": "mcp"},
            )
            record_audit(
                db,
                "action_item.update",
                target_type="action_item",
                target_id=item.id,
                actor=user,
                workspace_id=int(item.workspace_id or 1),
                detail={"from": previous_status, "to": status_value, "via": "mcp"},
            )
            db.commit()
            return {
                "id": item.id,
                "meeting_id": item.meeting_id,
                "previous_status": previous_status,
                "status": item.status,
            }

        if name == "approve_minutes_version":
            run_id = _require_int(arguments, "run_id")
            run = find_visible_run(db, run_id, user)
            if run is None:
                raise ToolError("审校运行不存在或无权操作")
            latest_id = db.scalar(
                select(MinutesVersion.id)
                .where(MinutesVersion.meeting_id == run.meeting_id)
                .order_by(MinutesVersion.version.desc())
                .limit(1)
            )
            source = db.get(MinutesVersion, run.minutes_version_id)
            if not source:
                raise ToolError("审校对应的纪要版本不存在")
            if latest_id != run.minutes_version_id or source.status == "approved":
                raise ToolError("审校基于陈旧版本，已有更新纪要，请重新发起审校")
            if run.status != "waiting_human":
                raise ToolError("当前审校状态不允许批准（仅 waiting_human 可批准）")
            content = json_loads(run.revised_json, {}) or json_loads(source.content_json, {})
            if not content:
                raise ToolError("没有可发布的纪要内容")
            try:
                MinutesContent.model_validate(
                    {key: value for key, value in content.items() if not key.startswith("_")}
                )
            except ValidationError as exc:
                raise ToolError("候选修订不符合纪要 Schema，请先修订并重新确认") from exc
            all_segments = list(
                db.scalars(
                    select(TranscriptSegment).where(TranscriptSegment.meeting_id == run.meeting_id)
                )
            )
            segment_ids = {segment.id for segment in all_segments}
            transcript_rows = [
                {
                    "id": segment.id,
                    "speaker": segment.speaker_name or segment.speaker_label,
                    "speaker_name": segment.speaker_name,
                    "text": segment.text,
                }
                for segment in all_segments
            ]
            blocking_issues = [
                issue
                for issue in rule_issues(content, segment_ids, transcript_rows)
                if issue.get("severity") == "high"
            ]
            stored_high = [
                i
                for i in json_loads(run.issues_json, [])
                if isinstance(i, dict) and i.get("severity") == "high" and i.get("field") != "_model_review"
            ]
            if blocking_issues or stored_high:
                raise ToolError("候选修订仍含高风险问题，请先修订并重新确认")
            claimed = db.execute(
                update(AgentRun)
                .where(
                    AgentRun.id == run_id,
                    AgentRun.status == "waiting_human",
                    AgentRun.version == run.version,
                )
                .values(status="approved", decision_reason="Approved via MCP", version=run.version + 1)
            )
            if claimed.rowcount != 1:
                raise ToolError("审校状态已被其他操作更新")
            db.refresh(run)
            db.execute(
                select(Meeting.id).where(Meeting.id == run.meeting_id).with_for_update()
            ).scalar_one()
            next_version = (
                db.scalar(
                    select(func.max(MinutesVersion.version)).where(
                        MinutesVersion.meeting_id == run.meeting_id
                    )
                )
                or 0
            ) + 1
            meeting = db.get(Meeting, run.meeting_id)
            workspace_id = int(meeting.workspace_id or 1) if meeting is not None else 1
            approved = MinutesVersion(
                workspace_id=workspace_id,
                meeting_id=run.meeting_id,
                version=next_version,
                status="approved",
                source_digest=source.source_digest,
                content_json=json_dumps(content),
                created_by=user.id,
            )
            db.add(approved)
            db.flush()
            anchor = meeting.starts_at.date() if meeting is not None else date.today()
            owner_map = owner_user_map(db)
            for item in content.get("action_items") or []:
                owner = str(item.get("owner") or "").strip()[:80]
                due = str(item.get("due") or "").strip()[:80]
                if owner == PENDING_LABEL:
                    owner = ""
                if due == PENDING_LABEL:
                    due = ""
                db.add(
                    ActionItem(
                        workspace_id=workspace_id,
                        meeting_id=run.meeting_id,
                        minutes_version_id=approved.id,
                        title=str(item.get("text") or "未命名行动项")[:240],
                        owner_name=owner,
                        owner_id=resolve_owner_id(owner, owner_map),
                        due_text=due,
                        due_date=resolve_due_date(due, anchor),
                        needs_confirmation=bool(item.get("needs_confirmation")) or not owner or not due,
                        evidence_json=json_dumps(item.get("evidence_segment_ids") or []),
                    )
                )
            record_event(
                db,
                "minutes.approved",
                aggregate_type="meeting",
                aggregate_id=run.meeting_id,
                actor=user,
                workspace_id=workspace_id,
                payload={
                    "minutes_version_id": approved.id,
                    "version": next_version,
                    "run_id": run.id,
                    "via": "mcp",
                },
            )
            record_audit(
                db,
                "minutes.approve",
                target_type="minutes_version",
                target_id=approved.id,
                actor=user,
                workspace_id=workspace_id,
                detail={"meeting_id": run.meeting_id, "version": next_version, "via": "mcp"},
            )
            db.commit()
            rebuild_meeting_corpus(db, run.meeting_id, trigger="approve")
            return {
                "run_id": run.id,
                "meeting_id": run.meeting_id,
                "minutes_version_id": approved.id,
                "version": approved.version,
                "status": approved.status,
            }

    raise ToolError(f"未知工具：{name}")


def create_mcp_server() -> MCPServer:
    base_url = get_settings().public_base_url.rstrip("/") or "http://127.0.0.1:8000"
    server = MCPServer(
        "minutestrace",
        version="1.0.0",
        instructions="MinutesTrace MCP server: read approved minutes or perform audited meeting/action-item/approval operations.",
        token_verifier=MinutesTraceTokenVerifier(),
        auth=AuthSettings(
            issuer_url=AnyHttpUrl(base_url),
            resource_server_url=AnyHttpUrl(f"{base_url}/mcp"),
            validate_token_resource=False,
        ),
    )

    @server.tool(name="search_approved_minutes", description=TOOLS[0]["description"])
    def search_approved_minutes(query: str, limit: int = 5) -> dict[str, Any]:
        return call_tool("search_approved_minutes", {"query": query, "limit": limit})

    @server.tool(name="ask_approved_minutes", description=TOOLS[1]["description"])
    def ask_approved_minutes(question: str, limit: int = 5) -> dict[str, Any]:
        return call_tool("ask_approved_minutes", {"question": question, "limit": limit})

    @server.tool(name="list_action_items", description=TOOLS[2]["description"])
    def list_action_items(status: str | None = None, meeting_id: int | None = None) -> dict[str, Any]:
        args: dict[str, Any] = {}
        if status is not None:
            args["status"] = status
        if meeting_id is not None:
            args["meeting_id"] = meeting_id
        return call_tool("list_action_items", args)

    @server.tool(name="get_approved_minutes", description=TOOLS[3]["description"])
    def get_approved_minutes(meeting_id: int) -> dict[str, Any]:
        return call_tool("get_approved_minutes", {"meeting_id": meeting_id})

    @server.tool(name="list_meetings", description=TOOLS[4]["description"])
    def list_meetings(status: str | None = None, limit: int = 20) -> dict[str, Any]:
        args: dict[str, Any] = {"limit": limit}
        if status is not None:
            args["status"] = status
        return call_tool("list_meetings", args)

    @server.tool(name="create_meeting", description=TOOLS[5]["description"])
    def create_meeting(
        title: str,
        starts_at: str | None = None,
        agenda: str = "",
        participants: list[str] | None = None,
    ) -> dict[str, Any]:
        args: dict[str, Any] = {"title": title, "agenda": agenda}
        if starts_at is not None:
            args["starts_at"] = starts_at
        if participants is not None:
            args["participants"] = participants
        return call_tool("create_meeting", args)

    @server.tool(name="update_action_item_status", description=TOOLS[6]["description"])
    def update_action_item_status(action_item_id: int, status: str) -> dict[str, Any]:
        return call_tool("update_action_item_status", {"action_item_id": action_item_id, "status": status})

    @server.tool(name="approve_minutes_version", description=TOOLS[7]["description"])
    def approve_minutes_version(run_id: int) -> dict[str, Any]:
        return call_tool("approve_minutes_version", {"run_id": run_id})

    return server


mcp_server = create_mcp_server()


def build_mcp_http_app(server: MCPServer):
    return server.streamable_http_app(
        streamable_http_path="/",
        stateless_http=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )


def handle_message(message: dict[str, Any]) -> dict[str, Any] | None:
    """In-process JSON-RPC helper for unit tests and stdio compatibility."""
    method = message.get("method")
    message_id = message.get("id")
    params = message.get("params") or {}
    if method == "notifications/initialized" or (
        isinstance(method, str) and method.startswith("notifications/")
    ):
        return None
    if method == "initialize":
        requested = params.get("protocolVersion")
        result = {
            "protocolVersion": requested if isinstance(requested, str) else PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "minutestrace", "version": "1.0.0"},
        }
        return {"jsonrpc": "2.0", "id": message_id, "result": result}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": message_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": message_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        try:
            payload = call_tool(str(name), arguments)
            result = {
                "content": [
                    {"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}
                ],
                "structuredContent": payload,
                "isError": False,
            }
        except ToolError as exc:
            result = {
                "content": [{"type": "text", "text": str(exc)}],
                "isError": True,
            }
        return {"jsonrpc": "2.0", "id": message_id, "result": result}
    return {
        "jsonrpc": "2.0",
        "id": message_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="MinutesTrace MCP server")
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http"],
        default="stdio",
    )
    args = parser.parse_args()
    init_db()
    mcp_server.run(transport=args.transport)


if __name__ == "__main__":
    main()
