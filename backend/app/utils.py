import hashlib
import json
from datetime import datetime
from typing import Any

#: How an unassigned field is *shown*.
#:
#: The value itself is stored as an empty string plus a
#: ``needs_confirmation`` flag -- a magic word in the database forces
#: every later reader to match against it, and silently breaks the
#: moment somebody writes "待确认" in a transcript.
PENDING_LABEL = "待确认"


def pending_label(value: str | None) -> str:
    """The display form of a field that has not been assigned yet."""
    return value or PENDING_LABEL


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def json_loads(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return default


def digest_text(parts: list[str]) -> str:
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


def iso(value: datetime | None) -> str | None:
    return value.isoformat() + "Z" if value else None


def format_timestamp(start_ms: int) -> str:
    """Render a transcript offset as ``mm:ss`` (or ``hh:mm:ss`` past an hour)."""
    total_seconds = max(0, int(start_ms)) // 1000
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"
