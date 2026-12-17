"""OpenTelemetry wiring.

The OpenTelemetry SDKs are optional dependencies.  When they are present we
instrument the ASGI stack, httpx and SQLAlchemy so a single request
produces a trace that spans the HTTP handler, the outbound model call and
the SQL statements.  When they are absent the application still starts and
still logs request ids -- tracing is an enhancement, never a hard
dependency.

Ordering matters: the provider must be configured *before* the FastAPI
app is instantiated, and the ASGI instrumentation must be installed
*before* the app starts serving, otherwise the first requests are
untraced.
"""
from __future__ import annotations

import os
from typing import Any

from .context import set_trace_context

try:  # pragma: no cover - depends on the deployed environment
    from opentelemetry import trace
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

    OTEL_AVAILABLE = True
except Exception:  # pragma: no cover
    OTEL_AVAILABLE = False

_configured = False


def otel_enabled() -> bool:
    return OTEL_AVAILABLE


def setup_tracing(app: Any = None, *, service_name: str = "minutestrace") -> bool:
    """Configure the tracer provider and instrument the app.

    Returns ``True`` when tracing is active.  Safe to call more than once.
    """
    global _configured
    if not OTEL_AVAILABLE or _configured:
        return OTEL_AVAILABLE

    endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
    resource = Resource.create(
        {
            "service.name": service_name,
            "service.version": "1.0.0",
            "deployment.environment": os.getenv("MINUTESTRACE_ENVIRONMENT", "development"),
        }
    )
    provider = TracerProvider(resource=resource)
    if endpoint:
        provider.add_span_processor(
            BatchSpanProcessor(OTLPSpanExporter(endpoint=f"{endpoint.rstrip('/')}/v1/traces"))
        )
    trace.set_tracer_provider(provider)

    FastAPIInstrumentor.instrument_app(app, excluded_urls="health,health/ready,metrics")
    HTTPXClientInstrumentor().instrument()
    _configured = True
    return True


def instrument_sqlalchemy(engine: Any) -> bool:
    """Enable SQLAlchemy spans.  Called after the engine is created."""
    if not OTEL_AVAILABLE:
        return False
    try:
        SQLAlchemyInstrumentor().instrument(engine=engine)
        return True
    except Exception:  # pragma: no cover - instrumentation must never block boot
        return False


def current_trace_ids() -> tuple[str | None, str | None]:
    """Return ``(trace_id, span_id)`` of the active span, if any."""
    if not OTEL_AVAILABLE:
        return None, None
    try:
        span = trace.get_current_span()
        context = span.get_span_context()
        if not context.is_valid:
            return None, None
        return format(context.trace_id, "032x"), format(context.span_id, "016x")
    except Exception:  # pragma: no cover
        return None, None


def publish_trace_context() -> None:
    """Copy the active trace ids into the request context vars."""
    trace_id, span_id = current_trace_ids()
    set_trace_context(trace_id, span_id)
