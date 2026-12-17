"""Action-item export (CSV / Markdown / JSON) with evidence quotes."""

from __future__ import annotations

import csv
import io
import json
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy.orm import Session

from ...application.authorization import ResourceNotFoundError
from ...application.read_models import action_item_export_rows
from ...database import get_db
from ...models import User
from ...utils import pending_label
from ..dependencies import current_user

router = APIRouter()


def _csv_safe(value: Any) -> str:
    """Neutralise spreadsheet formula injection in exported cells."""
    text = "" if value is None else str(value)
    if text[:1] in {"=", "+", "-", "@", "\t", "\r"}:
        return "'" + text
    return text


def _deadline(row: dict[str, Any]) -> str:
    """The spoken deadline, with the calendar date it resolves to.

    Both are shown: the phrase is what the meeting actually said, and the
    date is what a dispatcher can put into a calendar.
    """
    text = pending_label(row.get("due_text"))
    due_date = row.get("due_date")
    if not due_date:
        return text
    return f"{text}（{due_date}）"


@router.get("/action-items/export")
def export_action_items(
    format: str = Query(default="csv", pattern="^(csv|md|json)$"),
    status: str | None = Query(default=None, pattern="^(open|in_progress|done)$"),
    meeting_id: int | None = Query(default=None),
    owner: str | None = Query(default=None, description="`me` 或负责人显示名"),
    due: str | None = Query(default=None, pattern="^(overdue|week|none)$"),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> Response:
    """Export visible action items (CSV/Markdown/JSON) with evidence quotes.

    This is the integration seam for Feishu/DingTalk/mail dispatch: those
    systems import the CSV/JSON; no external send happens without separate
    credentials and approval.

    ``owner`` narrows the export to one owner (``me`` for the caller) and
    ``due`` to a deadline window (``overdue`` / ``week`` / ``none``).
    """
    try:
        rows = action_item_export_rows(
            db,
            user,
            status_filter=status,
            meeting_id=meeting_id,
            owner=owner,
            due=due,
        )
    except ResourceNotFoundError as exc:
        raise HTTPException(status_code=404, detail="会议不存在") from exc
    filename = quote("行动项导出")
    if format == "json":
        body = json.dumps({"items": rows}, ensure_ascii=False, indent=2)
        return Response(
            body,
            media_type="application/json; charset=utf-8",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}.json"},
        )
    if format == "md":
        lines = ["# 行动项导出", ""]
        for row in rows:
            lines.append(
                f"- [{row['status']}] {row['title']}（会议：《{row['meeting_title']}》；"
                f"负责人：{pending_label(row['owner_name'])}；截止：{_deadline(row)}）"
            )
            for evidence in row["evidence"]:
                lines.append(
                    f"  > 证据原文｜{evidence['speaker']} {evidence['timestamp']} "
                    f"片段#{evidence['segment_id']}：{evidence['quote']}"
                )
        if not rows:
            lines.append("暂无行动项。")
        return Response(
            "\n".join(lines) + "\n",
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}.md"},
        )
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["行动项ID", "会议ID", "会议标题", "会议时间", "行动项", "负责人", "截止", "状态", "证据原文"])
    for row in rows:
        quotes = "；".join(
            f"{e['speaker']} {e['timestamp']} 片段#{e['segment_id']}：{e['quote']}"
            for e in row["evidence"]
        )
        writer.writerow(
            [
                row["id"],
                row["meeting_id"],
                _csv_safe(row["meeting_title"]),
                row["meeting_starts_at"] or "",
                _csv_safe(row["title"]),
                _csv_safe(pending_label(row["owner_name"])),
                _csv_safe(_deadline(row)),
                row["status"],
                _csv_safe(quotes),
            ]
        )
    # BOM so Excel opens the Chinese CSV as UTF-8 instead of mojibake.
    return Response(
        "\ufeff" + buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}.csv"},
    )
