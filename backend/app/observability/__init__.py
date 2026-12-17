"""Observability toolkit: structured logging, request context, metrics, tracing.

All sub-modules degrade gracefully when their optional third-party
dependency is not installed, so the service always starts and the test
suite never depends on telemetry packages being present.
"""
from __future__ import annotations

from .context import (
    clear_context,
    current_context,
    get_request_id,
    get_span_id,
    get_trace_id,
    set_request_id,
    set_trace_context,
)
from .logging import JsonFormatter, configure_logging, get_logger
from .metrics import (
    metrics_payload,
    observe_job_stage,
    observe_queue_age,
    observe_search,
    record_auth_refresh,
    record_export,
    record_http,
    record_job_outcome,
    record_llm_call,
    set_dlq_depth,
    set_queue_depth,
    snapshot,
)

__all__ = [
    "clear_context",
    "configure_logging",
    "current_context",
    "get_logger",
    "get_request_id",
    "get_span_id",
    "get_trace_id",
    "JsonFormatter",
    "metrics_payload",
    "observe_job_stage",
    "observe_queue_age",
    "observe_search",
    "record_auth_refresh",
    "record_export",
    "record_http",
    "record_job_outcome",
    "record_llm_call",
    "set_dlq_depth",
    "set_queue_depth",
    "set_request_id",
    "set_trace_context",
    "snapshot",
]
