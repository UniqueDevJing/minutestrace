"""Pure business rules for diffing two minutes revisions.

The domain layer holds deterministic rules and nothing else: no web
framework, no ORM, no I/O.  Everything here is a function of its
arguments only, so the rules can be unit-tested in isolation and reused
by the HTTP layer, the MCP server and the export writers alike."""

from __future__ import annotations

from typing import Any


def content_item_text(field: str, item: dict[str, Any]) -> str:
    if field == "topics":
        return f"{item.get('title') or ''}：{item.get('summary') or ''}".strip("：")
    return str(item.get("text") or "")


def minutes_diff(source: dict[str, Any], revised: dict[str, Any]) -> dict[str, Any]:
    """Item-level added/removed diff so approvers see what actually changed."""
    diff: dict[str, Any] = {"summary_changed": (source.get("summary") or "") != (revised.get("summary") or "")}
    for field in ("topics", "decisions", "action_items", "open_questions", "risks"):
        before = [content_item_text(field, item) for item in source.get(field) or []]
        after = [content_item_text(field, item) for item in revised.get(field) or []]
        diff[field] = {
            "added": [text for text in after if text not in before],
            "removed": [text for text in before if text not in after],
        }
    return diff
