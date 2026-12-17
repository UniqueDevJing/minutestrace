"""Request-scoped context propagated through the whole request lifecycle.

Every log line, metric label and error response produced while handling a
request must be attributable to the same request.  ``contextvars`` is the
only mechanism that survives ``await`` boundaries and thread-pool hops
without threading an extra argument through every function signature.

The values are stored in a :class:`ContextVar` so concurrent requests never
see each other's identifiers.
"""
from __future__ import annotations

import contextvars
from typing import Any

_request_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "mt_request_id", default=None
)
_trace_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "mt_trace_id", default=None
)
_span_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "mt_span_id", default=None
)


def set_request_id(value: str | None) -> None:
    _request_id.set(value)


def get_request_id() -> str | None:
    return _request_id.get()


def set_trace_context(trace_id: str | None, span_id: str | None = None) -> None:
    _trace_id.set(trace_id)
    _span_id.set(span_id)


def get_trace_id() -> str | None:
    return _trace_id.get()


def get_span_id() -> str | None:
    return _span_id.get()


def clear_context() -> None:
    _request_id.set(None)
    _trace_id.set(None)
    _span_id.set(None)


def current_context() -> dict[str, Any]:
    """Snapshot of the current request context for log enrichment."""
    return {
        "request_id": _request_id.get(),
        "trace_id": _trace_id.get(),
        "span_id": _span_id.get(),
    }
