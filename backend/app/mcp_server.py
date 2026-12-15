"""Stage 4: MCP (Model Context Protocol) stdio server for MinutesTrace.

Exposes the same trust boundary as the HTTP API to MCP clients (Claude
Desktop, Cursor, internal agents):

* Authentication is a MinutesTrace JWT supplied via the
  ``MINUTESTRACE_MCP_TOKEN`` environment variable (the token a user gets
  from ``POST /auth/login``). Without a valid token every tool call fails;
  there is no anonymous or "local trust" mode.
* Tools only read the *latest approved* minutes of meetings visible to that
  user, always with evidence citations. Drafts are unreachable.
* The server is read-only: it cannot approve, edit, dispatch or delete.

Protocol: newline-delimited JSON-RPC 2.0 over stdio, implementing
``initialize``, ``ping``, ``tools/list`` and ``tools/call``. Implemented
directly (no extra dependency) because the surface is four tools; if
resources/prompts/sampling are needed later, switch to the official SDK.

Run:  PYTHONPATH=backend MINUTESTRACE_MCP_TOKEN=<jwt> python -m app.mcp_server
"""
from __future__ import annotations

import json
import os
import sys
from typing import Any

import jwt
from sqlalchemy import select

from .config import get_settings
from .database import SessionLocal, init_db
from .knowledge import ask_approved, search_approved
from .models import Meeting, MinutesVersion, TranscriptSegment, User
from .utils import json_loads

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
]


class ToolError(Exception):
    """User-visible tool failure (returned as isError content, not a crash)."""


def authenticate(db) -> User:
    token = os.environ.get("MINUTESTRACE_MCP_TOKEN", "").strip()
    if not token:
        raise ToolError("MINUTESTRACE_MCP_TOKEN 未设置：MCP 工具需要 MinutesTrace 登录 JWT，拒绝匿名访问")
    try:
        payload = jwt.decode(token, get_settings().jwt_secret, algorithms=["HS256"])
        user_id = int(payload["sub"])
    except (jwt.PyJWTError, KeyError, ValueError) as exc:
        raise ToolError("MINUTESTRACE_MCP_TOKEN 无效或已过期，请重新登录获取 JWT") from exc
    user = db.get(User, user_id)
    if not user or not user.enabled:
        raise ToolError("账号不可用")
    return user


def _require_text(arguments: dict[str, Any], name: str) -> str:
    value = arguments.get(name)
    if not isinstance(value, str) or not 2 <= len(value.strip()) <= 500:
        raise ToolError(f"参数 {name} 必须是 2..500 字符的字符串")
    return value.strip()


def _limit(arguments: dict[str, Any]) -> int:
    value = arguments.get("limit", 5)
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 20:
        raise ToolError("参数 limit 必须是 1..20 的整数")
    return value


def call_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(arguments, dict):
        raise ToolError("arguments 必须是对象")
    with SessionLocal() as db:
        user = authenticate(db)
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
            # Imported here to avoid a circular import at module load
            # (main imports knowledge; mcp_server is a separate entrypoint).
            from .main import action_item_export_rows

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
            except Exception as exc:  # authorize_meeting raises HTTPException 404
                raise ToolError("会议不存在或不可见") from exc
            return {"items": rows}
        if name == "get_approved_minutes":
            meeting_id = arguments.get("meeting_id")
            if not isinstance(meeting_id, int) or isinstance(meeting_id, bool):
                raise ToolError("参数 meeting_id 必须是整数")
            meeting = db.get(Meeting, meeting_id)
            if not meeting or (user.role != "admin" and meeting.owner_id != user.id):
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
                from .knowledge import citation_dict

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
    raise ToolError(f"未知工具：{name}")


def handle_message(message: dict[str, Any]) -> dict[str, Any] | None:
    """One JSON-RPC message -> response dict, or None for notifications."""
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
    init_db()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            response = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Parse error"},
            }
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue
        response = handle_message(message)
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
