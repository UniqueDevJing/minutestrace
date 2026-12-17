"""Prometheus metrics + the business metrics that actually matter here.

The generic HTTP metrics (request count, latency histogram) are a solved
problem; ``prometheus-fastapi-instrumentator`` handles them when it is
installed.  What this project lacks -- and what the "运行观测" page is
supposed to show -- are the *business* signals: how deep the job queue is,
how long a transcription stage takes, what the search leg costs, how much
the LLM bill is this month.

Every metric below degrades to an in-process registry when
``prometheus_client`` is unavailable, so tests can assert on the numbers
without the dependency installed and the service never fails to start.
"""
from __future__ import annotations

import threading
from collections import defaultdict
from typing import Any

from .context import current_context

try:  # pragma: no cover - exercised by whichever branch the env provides
    from prometheus_client import Counter, Gauge, Histogram, generate_latest
    from prometheus_client import CONTENT_TYPE_LATEST

    PROMETHEUS_AVAILABLE = True
except Exception:  # pragma: no cover
    PROMETHEUS_AVAILABLE = False


# --------------------------------------------------------------------------
# Fallback registry: a tiny in-process implementation with the same shape.
# --------------------------------------------------------------------------
class _Counter:
    def __init__(self, name: str, documentation: str, labelnames: tuple[str, ...]):
        self.name = name
        self.documentation = documentation
        self.labelnames = labelnames
        self._values: dict[tuple[str, ...], float] = defaultdict(float)
        self._lock = threading.Lock()

    def labels(self, *args: str, **kwargs: str) -> "_Counter":
        return self

    def inc(self, amount: float = 1) -> None:
        with self._lock:
            self._values[()] += amount

    def _child(self, **kwargs: str) -> "_Counter":
        child = _Counter(self.name, self.documentation, self.labelnames)
        key = tuple(str(kwargs.get(label, "")) for label in self.labelnames)
        with self._lock:
            child._values[key] = self._values[key]
        return child


class _Gauge:
    def __init__(self, name: str, documentation: str, labelnames: tuple[str, ...]):
        self.name = name
        self.documentation = documentation
        self.labelnames = labelnames
        self._values: dict[tuple[str, ...], float] = defaultdict(float)
        self._lock = threading.Lock()

    def labels(self, *args: str, **kwargs: str) -> "_Gauge":
        return self

    def set(self, value: float) -> None:
        with self._lock:
            self._values[()] = value

    def inc(self, amount: float = 1) -> None:
        with self._lock:
            self._values[()] += amount

    def dec(self, amount: float = 1) -> None:
        with self._lock:
            self._values[()] -= amount


class _Histogram:
    def __init__(self, name: str, documentation: str, labelnames: tuple[str, ...], buckets: tuple[float, ...]):
        self.name = name
        self.documentation = documentation
        self.labelnames = labelnames
        self.buckets = buckets
        self._counts: dict[tuple[str, ...], list[float]] = defaultdict(list)
        self._lock = threading.Lock()

    def labels(self, *args: str, **kwargs: str) -> "_Histogram":
        return self

    def observe(self, value: float) -> None:
        with self._lock:
            self._counts[()].append(value)


def _metric(factory: Any, name: str, documentation: str, labelnames: tuple[str, ...], buckets: tuple[float, ...] = ()):
    if PROMETHEUS_AVAILABLE:
        if buckets:
            return factory(name, documentation, labelnames, buckets=buckets)
        return factory(name, documentation, labelnames)
    if factory is _Histogram:
        return _Histogram(name, documentation, labelnames, buckets or (1, 5, 10, 30, 60, 120, 300, 600))
    return factory(name, documentation, labelnames)


# --------------------------------------------------------------------------
# Business metrics
# --------------------------------------------------------------------------
JOB_STAGE_SECONDS = _metric(
    Histogram,
    "minutes_job_stage_seconds",
    "Wall-clock seconds spent in each pipeline stage of a meeting job.",
    ("kind", "stage"),
    (1, 5, 10, 30, 60, 120, 300, 600, 1800),
)

JOB_TOTAL = _metric(
    Counter,
    "minutes_job_total",
    "Jobs finished, by kind and outcome.",
    ("kind", "outcome"),
)

QUEUE_DEPTH = _metric(
    Gauge,
    "minutes_queue_depth",
    "Number of jobs currently waiting to be picked up.",
    ("queue",),
)

QUEUE_AGE_SECONDS = _metric(
    Histogram,
    "minutes_queue_age_seconds",
    "How long a job waited before a worker claimed it.",
    ("queue",),
    (1, 10, 30, 60, 300, 900, 3600),
)

DLQ_DEPTH = _metric(
    Gauge,
    "mt_dlq_depth",
    "Number of jobs parked in the dead-letter queue.",
    ("kind",),
)

SEARCH_SECONDS = _metric(
    Histogram,
    "minutes_search_seconds",
    "Latency of each retrieval leg.",
    ("leg",),
    (0.01, 0.05, 0.1, 0.25, 0.5, 1, 2, 5),
)

SEARCH_ZERO_RESULT = _metric(
    Counter,
    "minutes_search_zero_result",
    "Searches that returned no usable evidence.",
    ("leg",),
)

SEARCH_RECALL_HITS = _metric(
    Counter,
    "minutes_search_hits_total",
    "Search hits produced, by leg and rank bucket.",
    ("leg", "bucket"),
)

LLM_CALL_TOTAL = _metric(
    Counter,
    "minutes_llm_call_total",
    "Model calls, by purpose and outcome.",
    ("purpose", "outcome"),
)

LLM_TOKENS = _metric(
    Counter,
    "minutes_llm_tokens_total",
    "Tokens consumed, by purpose and direction.",
    ("purpose", "kind"),
)

LLM_COST_MICROS = _metric(
    Counter,
    "minutes_llm_cost_micros_total",
    "Model spend in micro-units of the reporting currency.",
    ("purpose", "model"),
)

LLM_RETRIES = _metric(
    Counter,
    "minutes_llm_retry_total",
    "Model call retries, by purpose and reason.",
    ("purpose", "reason"),
)

AUTH_REFRESH_TOTAL = _metric(
    Counter,
    "auth_refresh_total",
    "Refresh-token attempts, by result.",
    ("result",),
)

HTTP_REQUEST_TOTAL = _metric(
    Counter,
    "minutes_http_request_total",
    "HTTP requests handled, by method, path template and status.",
    ("method", "path", "status"),
)

HTTP_REQUEST_SECONDS = _metric(
    Histogram,
    "minutes_http_request_seconds",
    "HTTP request duration by method and path template.",
    ("method", "path"),
    (0.01, 0.05, 0.1, 0.25, 0.5, 1, 2, 5, 15, 60),
)

EXPORT_TOTAL = _metric(
    Counter,
    "minutes_export_total",
    "Document exports, by format and outcome.",
    ("format", "outcome"),
)

CORPUS_BUILD_SECONDS = _metric(
    Histogram,
    "minutes_corpus_build_seconds",
    "Retrieval-corpus rebuild duration, by trigger.",
    ("trigger",),
    (0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
)

CORPUS_BUILD_TOTAL = _metric(
    Counter,
    "minutes_corpus_build_total",
    "Retrieval-corpus rebuilds, by trigger and outcome.",
    ("trigger", "outcome"),
)

CORPUS_CHUNKS = _metric(
    Gauge,
    "minutes_corpus_chunks",
    "Number of searchable chunks currently indexed.",
    (),
)

CORPUS_POSTINGS = _metric(
    Gauge,
    "minutes_corpus_postings",
    "Number of inverted-index postings currently indexed.",
    (),
)

CORPUS_VERSION = _metric(
    Gauge,
    "minutes_corpus_version",
    "Highest corpus version among indexed meetings.",
    (),
)


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def observe_job_stage(kind: str, stage: str, seconds: float) -> None:
    JOB_STAGE_SECONDS.labels(kind=kind, stage=stage).observe(max(0.0, seconds))


def record_job_outcome(kind: str, outcome: str) -> None:
    JOB_TOTAL.labels(kind=kind, outcome=outcome).inc()


def set_queue_depth(depth: int, queue: str = "default") -> None:
    QUEUE_DEPTH.labels(queue=queue).set(depth)


def observe_queue_age(seconds: float, queue: str = "default") -> None:
    QUEUE_AGE_SECONDS.labels(queue=queue).observe(max(0.0, seconds))


def set_dlq_depth(depth: int, kind: str = "all") -> None:
    DLQ_DEPTH.labels(kind=kind).set(depth)


def observe_search(leg: str, seconds: float, *, hits: int = 0) -> None:
    SEARCH_SECONDS.labels(leg=leg).observe(max(0.0, seconds))
    if hits == 0:
        SEARCH_ZERO_RESULT.labels(leg=leg).inc()
    else:
        bucket = "1-3" if hits <= 3 else "4-10" if hits <= 10 else "10+"
        SEARCH_RECALL_HITS.labels(leg=leg, bucket=bucket).inc()


def record_llm_call(
    purpose: str,
    model: str,
    outcome: str,
    *,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    cost_micros: int = 0,
    retries: int = 0,
) -> None:
    LLM_CALL_TOTAL.labels(purpose=purpose, outcome=outcome).inc()
    if prompt_tokens:
        LLM_TOKENS.labels(purpose=purpose, kind="prompt").inc(prompt_tokens)
    if completion_tokens:
        LLM_TOKENS.labels(purpose=purpose, kind="completion").inc(completion_tokens)
    if cost_micros:
        LLM_COST_MICROS.labels(purpose=purpose, model=model).inc(cost_micros)
    if retries:
        LLM_RETRIES.labels(purpose=purpose, reason="provider").inc(retries)


def record_auth_refresh(result: str) -> None:
    AUTH_REFRESH_TOTAL.labels(result=result).inc()


def record_export(fmt: str, outcome: str) -> None:
    EXPORT_TOTAL.labels(format=fmt, outcome=outcome).inc()


def record_corpus_build(
    trigger: str,
    outcome: str,
    seconds: float,
    *,
    chunks: int = 0,
    postings: int = 0,
    corpus_version: int = 0,
) -> None:
    """Record one corpus rebuild and republish the index-size gauges."""
    CORPUS_BUILD_TOTAL.labels(trigger=trigger, outcome=outcome).inc()
    CORPUS_BUILD_SECONDS.labels(trigger=trigger).observe(max(0.0, seconds))
    if chunks:
        CORPUS_CHUNKS.set(chunks)
    if postings:
        CORPUS_POSTINGS.set(postings)
    if corpus_version:
        CORPUS_VERSION.set(corpus_version)


def record_http(method: str, path: str, status: int, seconds: float) -> None:
    HTTP_REQUEST_TOTAL.labels(method=method, path=path, status=str(status)).inc()
    HTTP_REQUEST_SECONDS.labels(method=method, path=path).observe(max(0.0, seconds))


def metrics_payload() -> tuple[bytes, str]:
    """Render the Prometheus exposition format."""
    if PROMETHEUS_AVAILABLE:
        return generate_latest(), CONTENT_TYPE_LATEST
    return _render_fallback(), "text/plain; version=0.0.4; charset=utf-8"


def _render_fallback() -> bytes:
    """Minimal exposition output when prometheus_client is absent."""
    lines: list[str] = []
    for metric in (
        JOB_STAGE_SECONDS,
        JOB_TOTAL,
        QUEUE_DEPTH,
        QUEUE_AGE_SECONDS,
        DLQ_DEPTH,
        SEARCH_SECONDS,
        SEARCH_ZERO_RESULT,
        SEARCH_RECALL_HITS,
        LLM_CALL_TOTAL,
        LLM_TOKENS,
        LLM_COST_MICROS,
        LLM_RETRIES,
        AUTH_REFRESH_TOTAL,
        HTTP_REQUEST_TOTAL,
        HTTP_REQUEST_SECONDS,
        EXPORT_TOTAL,
    ):
        values = getattr(metric, "_values", None)
        counts = getattr(metric, "_counts", None)
        lines.append(f"# HELP {metric.name} {metric.documentation}")
        lines.append(f"# TYPE {metric.name} {'histogram' if counts is not None else 'gauge' if values is not None and metric.__class__.__name__ == '_Gauge' else 'counter'}")
        if counts is not None:
            for key, samples in counts.items():
                label = _labels(metric.labelnames, key)
                lines.append(f"{metric.name}_count{label} {len(samples)}")
                lines.append(f"{metric.name}_sum{label} {sum(samples):.6f}")
        elif values is not None:
            for key, value in values.items():
                label = _labels(metric.labelnames, key)
                lines.append(f"{metric.name}{label} {value:g}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def _labels(names: tuple[str, ...], values: tuple[str, ...]) -> str:
    if not names:
        return ""
    pairs = ",".join(f'{name}="{value}"' for name, value in zip(names, values))
    return "{" + pairs + "}"


def snapshot() -> dict[str, Any]:
    """In-process snapshot of the counters, used by tests and the debug API."""
    context = current_context()
    result: dict[str, Any] = {"context": context, "prometheus": PROMETHEUS_AVAILABLE}
    for metric in (JOB_TOTAL, LLM_CALL_TOTAL, LLM_TOKENS, LLM_COST_MICROS, AUTH_REFRESH_TOTAL):
        values = getattr(metric, "_values", None)
        if values:
            result[metric.name] = {str(k): v for k, v in values.items()}
    return result
