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

# --------------------------------------------------------------------------
# Fallback registry: a tiny in-process implementation with the same shape.
#
# It has to behave like the real client in the ways this module uses it:
# ``labels(...)`` returns a child that writes into its family under its own
# label values, so the exposition keeps the labels instead of collapsing
# every sample of a metric into one series.
# --------------------------------------------------------------------------
class _LabeledChild:
    """A view of one label combination of a metric family."""

    def __init__(self, parent: "_FallbackMetric", key: tuple[str, ...]):
        self._parent = parent
        self._key = key

    def labels(self, *args: str, **kwargs: str) -> "_LabeledChild":
        return self

    def inc(self, amount: float = 1) -> None:
        self._parent._add(self._key, amount)

    def dec(self, amount: float = 1) -> None:
        self._parent._add(self._key, -amount)

    def set(self, value: float) -> None:
        self._parent._assign(self._key, value)

    def observe(self, value: float) -> None:
        self._parent._observe(self._key, value)


class _FallbackMetric:
    """One metric family plus the label values of every child."""

    metric_type = "untyped"

    def __init__(self, name: str, documentation: str, labelnames: tuple[str, ...]):
        self.name = name
        self.documentation = documentation
        self.labelnames = labelnames
        self._values: dict[tuple[str, ...], float] = defaultdict(float)
        self._lock = threading.Lock()

    def _key(self, args: tuple[str, ...], kwargs: dict[str, str]) -> tuple[str, ...]:
        if not self.labelnames:
            return ()
        if args and not kwargs:
            return tuple(str(value) for value in args)
        return tuple(str(kwargs.get(label, "")) for label in self.labelnames)

    def labels(self, *args: str, **kwargs: str) -> _LabeledChild:
        return _LabeledChild(self, self._key(args, kwargs))

    def _add(self, key: tuple[str, ...], amount: float) -> None:
        with self._lock:
            self._values[key] += amount

    def _assign(self, key: tuple[str, ...], value: float) -> None:
        with self._lock:
            self._values[key] = value

    def _observe(self, key: tuple[str, ...], value: float) -> None:
        with self._lock:
            self._values[key] += value


class _Counter(_FallbackMetric):
    metric_type = "counter"


class _Gauge(_FallbackMetric):
    metric_type = "gauge"


class _Histogram(_FallbackMetric):
    metric_type = "histogram"

    def __init__(
        self,
        name: str,
        documentation: str,
        labelnames: tuple[str, ...],
        buckets: tuple[float, ...],
    ):
        super().__init__(name, documentation, labelnames)
        self.buckets = buckets
        self._counts: dict[tuple[str, ...], int] = defaultdict(int)
        self._sums: dict[tuple[str, ...], float] = defaultdict(float)
        self._bucket_counts: dict[tuple[str, ...], list[int]] = defaultdict(
            lambda: [0] * len(self.buckets)
        )

    def _observe(self, key: tuple[str, ...], value: float) -> None:
        with self._lock:
            self._counts[key] += 1
            self._sums[key] += value
            for index, bound in enumerate(self.buckets):
                if value <= bound:
                    self._bucket_counts[key][index] += 1


try:  # pragma: no cover - exercised by whichever branch the env provides
    from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

    PROMETHEUS_AVAILABLE = True
except Exception:  # pragma: no cover
    PROMETHEUS_AVAILABLE = False
    # The public names have to exist even without the optional dependency.
    # This module is imported while the application starts: a missing name
    # here would take the whole service down instead of degrading the
    # metrics, which is exactly how the first CI run failed.
    Counter = _Counter
    Gauge = _Gauge
    Histogram = _Histogram
    generate_latest = None  # type: ignore[assignment]
    CONTENT_TYPE_LATEST = "text/plain; version=0.0.4; charset=utf-8"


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
    """Minimal exposition output when prometheus_client is absent.

    The shape follows the real client: counters are exposed as
    ``<family>_total``, gauges as ``<family>`` and histograms as
    ``<family>_bucket`` / ``_count`` / ``_sum``, and every child keeps its
    own label values instead of collapsing into one series.
    """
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
        family = metric.name
        if metric.metric_type == "counter" and not family.endswith("_total"):
            # The real client appends "_total" to a counter family name.
            family = f"{family}_total"
        sample = family
        lines.append(f"# HELP {family} {metric.documentation}")
        lines.append(f"# TYPE {family} {metric.metric_type}")
        if metric.metric_type == "histogram":
            for key, count in metric._counts.items():
                for index, bound in enumerate(metric.buckets):
                    label = _labels(metric.labelnames, key, extra=("le", f"{float(bound)}"))
                    lines.append(f"{sample}_bucket{label} {metric._bucket_counts[key][index]}")
                label = _labels(metric.labelnames, key)
                # The real client closes a histogram with the +Inf bucket.
                lines.append(f"{sample}_bucket{_labels(metric.labelnames, key, extra=('le', '+Inf'))} {count}")
                lines.append(f"{sample}_count{label} {count}")
                lines.append(f"{sample}_sum{label} {metric._sums[key]:.6f}")
        else:
            for key, value in metric._values.items():
                label = _labels(metric.labelnames, key)
                lines.append(f"{sample}{label} {value:g}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def _labels(names: tuple[str, ...], values: tuple[str, ...], extra: tuple[str, str] | None = None) -> str:
    pairs = [(name, value) for name, value in zip(names, values)]
    if extra is not None:
        pairs.append(extra)
    if not pairs:
        return ""
    return "{" + ",".join(f'{name}="{value}"' for name, value in pairs) + "}"


def snapshot() -> dict[str, Any]:
    """In-process snapshot of the counters, used by tests and the debug API."""
    context = current_context()
    result: dict[str, Any] = {"context": context, "prometheus": PROMETHEUS_AVAILABLE}
    for metric in (JOB_TOTAL, LLM_CALL_TOTAL, LLM_TOKENS, LLM_COST_MICROS, AUTH_REFRESH_TOTAL):
        values = getattr(metric, "_values", None)
        if values:
            result[metric.name] = {str(k): v for k, v in values.items()}
    return result
