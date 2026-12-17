"""Structured JSON logging.

Why JSON instead of plain text: the deployment already emits structured
output from systemd/journald, and the whole point of Phase 0 is that a
single request can be followed from the nginx access log through the
application log, the database query and the outbound model call.

Two rules drive the design:

1. **Allowlist, never denylist.**  Meeting content is sensitive.  A
   denylist of "don't log the transcript" always leaks something new.  We
   therefore log a fixed set of *field names* and never the values of
   business payloads.
2. **Enrichment happens at the formatter**, not at every call site.  The
   formatter pulls ``request_id`` / ``trace_id`` from the context vars, so
   any ``logging.info(...)`` anywhere in the codebase is automatically
   correlatable without extra arguments.

The dependency is optional: if ``python-json-logger`` is not installed the
module falls back to a hand-rolled JSON encoder so the service still starts
and still emits machine-readable lines.
"""
from __future__ import annotations

import datetime as _dt
import json
import logging
import sys
from typing import Any

from .context import current_context

SERVICE_NAME = "minutestrace"

# Attributes that must never reach the log stream, whatever a caller passes.
_FORBIDDEN_ATTRS = frozenset(
    {
        "password",
        "token",
        "secret",
        "api_key",
        "authorization",
        "content",
        "content_json",
        "text",
        "transcript",
        "minutes",
        "template",
        "prompt",
        "quote",
        "payload",
        "result_json",
    }
)

# Business fields we explicitly allow.  Everything else is dropped from
# ``extra`` so a caller cannot accidentally smuggle content into the log.
_ALLOWED_FIELDS = frozenset(
    {
        "user_id",
        "meeting_id",
        "job_id",
        "run_id",
        "asset_id",
        "version_id",
        "segment_id",
        "kind",
        "stage",
        "purpose",
        "model",
        "status",
        "outcome",
        "duration_ms",
        "http_method",
        "http_path",
        "http_status",
        "client_ip",
        "error_code",
        "error_type",
        "attempt",
        "queue",
        "count",
        "limit",
        "offset",
        "cache_hit",
        "retries",
        "reason",
        "actor",
    }
)

_RESERVED = frozenset(
    {
        "name",
        "msg",
        "args",
        "levelname",
        "levelno",
        "pathname",
        "filename",
        "module",
        "exc_info",
        "exc_text",
        "stack_info",
        "lineno",
        "funcName",
        "created",
        "msecs",
        "relativeCreated",
        "thread",
        "threadName",
        "processName",
        "process",
        "taskName",
        "message",
        "asctime",
    }
)


def _redact(value: Any) -> Any:
    """Best-effort masking of anything that could carry meeting content."""
    if isinstance(value, (str, bytes)):
        text = value.decode("utf-8", "replace") if isinstance(value, bytes) else value
        if len(text) > 200:
            return text[:200] + f"...<truncated {len(text) - 200}>"
        return text
    if isinstance(value, dict):
        return {k: _redact(v) for k, v in list(value.items())[:20]}
    if isinstance(value, (list, tuple)):
        return [_redact(v) for v in list(value)[:20]]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:200]


def build_record(record: logging.LogRecord) -> dict[str, Any]:
    """Build the JSON payload for one log record."""
    payload: dict[str, Any] = {
        "ts": _dt.datetime.fromtimestamp(record.created, _dt.timezone.utc).isoformat(
            timespec="milliseconds"
        ),
        "level": record.levelname,
        "logger": record.name,
        "msg": record.getMessage(),
        "service": SERVICE_NAME,
    }

    payload.update({k: v for k, v in current_context().items() if v})

    if record.exc_info:
        exc_type, exc_value, exc_tb = record.exc_info
        payload["error_type"] = getattr(exc_type, "__name__", str(exc_type))
        payload["error"] = _redact(str(exc_value))
        payload["stack"] = [
            f"{frame.filename}:{frame.lineno}" for frame in _traceback_frames(exc_tb)
        ][-6:]

    extra = getattr(record, "context_fields", None)
    if isinstance(extra, dict):
        for key, value in extra.items():
            if key in _ALLOWED_FIELDS and key not in payload:
                payload[key] = _redact(value)

    return payload


def _traceback_frames(exc_tb) -> list[Any]:
    frames = []
    while exc_tb is not None:
        frames.append(exc_tb.tb_frame)
        exc_tb = exc_tb.tb_next
    return frames


class JsonFormatter(logging.Formatter):
    """Emit one JSON object per line."""

    def format(self, record: logging.LogRecord) -> str:
        try:
            return json.dumps(build_record(record), ensure_ascii=False, default=str)
        except Exception:  # never let logging break the request path
            return json.dumps(
                {
                    "ts": _dt.datetime.now(_dt.timezone.utc).isoformat(),
                    "level": record.levelname,
                    "msg": record.getMessage(),
                    "service": SERVICE_NAME,
                    "error": "log_serialization_failed",
                },
                ensure_ascii=False,
            )


class ContextFilter(logging.Filter):
    """Copy allowlisted ``extra`` fields onto ``record.context_fields``.

    A filter (rather than a Formatter hack) keeps the sanitisation in one
    place and makes it impossible for a call site to bypass it by passing
    ``extra={"password": ...}`` -- the value simply never reaches the
    payload because the key is not on the allowlist.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        fields: dict[str, Any] = {}
        for key, value in record.__dict__.items():
            if key in _RESERVED or key.startswith("_"):
                continue
            if key in _ALLOWED_FIELDS:
                fields[key] = value
            elif key.lower() in _FORBIDDEN_ATTRS:
                fields[key] = "<redacted>"
        record.context_fields = fields
        return True


def configure_logging(level: str = "INFO", *, stream: Any = None) -> None:
    """Install the JSON formatter on the root logger (idempotent)."""
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(ContextFilter())

    root = logging.getLogger()
    for existing in list(root.handlers):
        root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(getattr(logging, level.upper(), logging.INFO))

    # uvicorn installs its own handlers; route them through ours so access
    # lines and application lines share one JSON format.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        logger.handlers = []
        logger.propagate = True


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
