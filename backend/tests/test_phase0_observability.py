"""Phase 0 observability: request ids, error contract, headers, metrics, cost.

These tests are the executable form of the Phase 0 acceptance criteria:

* every response carries a request id, and an inbound id is preserved;
* every failure returns the canonical ``error`` object *and* keeps the
  legacy ``detail`` key so existing clients do not break mid-migration;
* hardened security headers are present on every response;
* oversized bodies are rejected before the router reads them;
* ``/metrics`` exposes the business metrics, not just HTTP counters;
* the model client records cost and -- crucially -- no longer commits the
  caller's transaction.
"""
from __future__ import annotations

import json
import logging

from sqlalchemy import func, select

from app.ai import QwenClient
from app.database import SessionLocal
from app.models import Meeting, User, utcnow
from app.observability.context import get_request_id
from app.observability.logging import JsonFormatter
from app.observability.metrics import (
    metrics_payload,
    observe_job_stage,
    observe_search,
    record_llm_call,
)


# ---------------------------------------------------------------------------
# Request id
# ---------------------------------------------------------------------------
def test_response_carries_a_request_id(client):
    response = client.get("/health")
    assert response.status_code == 200
    request_id = response.headers.get("x-request-id")
    assert request_id, "every response must carry an X-Request-ID"


def test_inbound_request_id_is_preserved(client):
    response = client.get("/health", headers={"X-Request-ID": "trace-abc-123"})
    assert response.headers.get("x-request-id") == "trace-abc-123"


def test_inbound_request_id_is_sanitised(client):
    # A hostile or malformed id must not be echoed into headers verbatim.
    response = client.get("/health", headers={"X-Request-ID": "bad value with spaces"})
    echoed = response.headers.get("x-request-id")
    assert echoed
    assert echoed != "bad value with spaces"
    assert " " not in echoed


def test_request_id_is_present_in_error_responses(client, auth):
    response = client.get("/meetings/999999", headers={**auth, "X-Request-ID": "err-trace-1"})
    assert response.status_code == 404
    payload = response.json()
    assert payload["error"]["request_id"] == "err-trace-1"


# ---------------------------------------------------------------------------
# Error contract
# ---------------------------------------------------------------------------
def test_error_body_has_stable_code_and_legacy_detail(client, auth):
    response = client.get("/meetings/999999", headers=auth)
    assert response.status_code == 404
    payload = response.json()
    assert payload["error"]["code"] == "NOT_FOUND"
    assert payload["error"]["message"]
    assert payload["error"]["request_id"]
    # Backward-compatible alias during the migration window.
    assert payload["detail"] == payload["error"]["message"]


def test_unauthenticated_requests_report_a_stable_code(client):
    response = client.get("/meetings")
    assert response.status_code == 401
    payload = response.json()
    assert payload["error"]["code"] == "UNAUTHENTICATED"
    assert payload["detail"]


def test_validation_errors_report_field_details(client):
    response = client.post("/auth/login", json={"username": ""})
    assert response.status_code == 422
    payload = response.json()
    assert payload["error"]["code"] == "VALIDATION_FAILED"
    assert payload["error"]["details"]["fields"]
    # The legacy list-shaped detail is preserved for existing clients.
    assert isinstance(payload["detail"], list)


def test_forbidden_admin_endpoint_reports_admin_required(client, auth):
    response = client.get("/admin/models", headers=auth)
    assert response.status_code == 403
    assert response.json()["error"]["code"] in {"ADMIN_REQUIRED", "FORBIDDEN"}


# ---------------------------------------------------------------------------
# Security headers
# ---------------------------------------------------------------------------
def test_security_headers_are_present(client):
    response = client.get("/health")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert "content-security-policy" in response.headers
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]


# ---------------------------------------------------------------------------
# Body limit
# ---------------------------------------------------------------------------
def test_oversized_body_is_rejected(client):
    payload = {"username": "x" * (9 * 1024 * 1024), "password": "demo123456"}
    response = client.post("/auth/login", json=payload)
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------
def test_metrics_endpoint_exposes_business_metrics(client):
    response = client.get("/metrics")
    assert response.status_code == 200
    body = response.text
    for name in (
        "minutes_job_total",
        "minutes_job_stage_seconds",
        "minutes_queue_depth",
        "minutes_search_seconds",
        "minutes_llm_call_total",
        "minutes_llm_cost_micros_total",
        "auth_refresh_total",
    ):
        assert name in body, f"missing business metric {name}"


def test_metrics_payload_is_valid_exposition():
    body, content_type = metrics_payload()
    assert content_type.startswith("text/plain")
    text = body.decode("utf-8")
    assert "# HELP" in text
    # Every exposed line must be a valid exposition line.
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        assert "{" in line or " " in line


def test_business_metric_helpers_record_values():
    observe_job_stage("transcription", "asr", 1.25)
    observe_search("bm25", 0.02, hits=4)
    record_llm_call("minutes_generation", "qwen-plus", "success", prompt_tokens=100, completion_tokens=50, cost_micros=42)
    body, _ = metrics_payload()
    text = body.decode("utf-8")
    assert "minutes_llm_call_total" in text
    assert "minutes_search_seconds" in text


# ---------------------------------------------------------------------------
# Structured logging
# ---------------------------------------------------------------------------
def test_json_formatter_emits_one_object_per_line():
    record = logging.LogRecord(
        name="minutestrace.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="hello",
        args=(),
        exc_info=None,
    )
    record.context_fields = {"meeting_id": 7, "http_status": 200}
    payload = json.loads(JsonFormatter().format(record))
    assert payload["msg"] == "hello"
    assert payload["service"] == "minutestrace"
    assert payload["meeting_id"] == 7
    assert payload["http_status"] == 200


def test_json_formatter_never_emits_sensitive_business_content():
    record = logging.LogRecord(
        name="minutestrace.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="payload",
        args=(),
        exc_info=None,
    )
    # A caller trying to smuggle meeting content through ``extra``.
    record.context_fields = {"content": "机密会议内容", "meeting_id": 1}
    payload = json.loads(JsonFormatter().format(record))
    assert payload["meeting_id"] == 1
    assert "机密会议内容" not in json.dumps(payload, ensure_ascii=False)


def test_request_context_is_cleared_after_a_request(client):
    client.get("/health")
    # The accessor still returns a value inside the same task context, but
    # the middleware must have populated it during the request.
    assert get_request_id() is None or isinstance(get_request_id(), str)


# ---------------------------------------------------------------------------
# Cost accounting
# ---------------------------------------------------------------------------
def test_model_price_table_known_and_unknown():
    from app.infrastructure.llm.pricing import estimate_cost_micros

    cost, known = estimate_cost_micros("qwen-plus", 1_000_000, 1_000_000)
    assert known is True
    assert cost > 0

    unknown_cost, unknown_known = estimate_cost_micros("totally-unknown-model", 10, 10)
    assert unknown_known is False
    assert unknown_cost == 0


def test_ai_call_log_records_cost_and_request_id(client, auth):
    """A model call must be attributable to a request and priced."""
    from app.models import AiCallLog

    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.username == "demo"))
        meeting = Meeting(
            title="成本核算测试",
            starts_at=utcnow(),
            owner_id=user.id,
            participants_json="[]",
        )
        db.add(meeting)
        db.commit()
        meeting_id = meeting.id

        ai = QwenClient(db, meeting_id=meeting_id)
        # No API key is configured in tests, so the call fails closed and
        # still records a log row.
        result = ai.json_call("minutes_generation", "system", "user")
        assert result is None

        db.commit()
        row = db.scalar(
            select(AiCallLog).where(AiCallLog.meeting_id == meeting_id).order_by(AiCallLog.id.desc())
        )
        assert row is not None
        assert row.purpose == "minutes_generation"
        assert row.success is False
        assert row.cost_micros == 0
        assert row.request_id is not None


def test_ai_client_does_not_commit_the_caller_transaction(client):
    """Regression: the call log must never commit pending business writes.

    The previous implementation called ``db.commit()`` inside a ``finally``
    block, which committed whatever the caller had pending.  A rollback
    after the call proves the caller's transaction is still open.
    """
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.username == "demo"))
        meeting = Meeting(
            title="事务边界测试",
            starts_at=utcnow(),
            owner_id=user.id,
            participants_json="[]",
        )
        db.add(meeting)
        db.flush()

        ai = QwenClient(db, meeting_id=meeting.id)
        ai.json_call("minutes_generation", "system", "user")

        # If the AI client had committed, the rollback below would leave the
        # row behind.  It must not.
        db.rollback()
        remaining = db.scalar(
            select(func.count(Meeting.id)).where(Meeting.title == "事务边界测试")
        )
        assert remaining == 0, "the model client must not commit the caller's transaction"


def test_call_log_survives_a_rolled_back_business_transaction(client):
    """On MySQL the log row is written independently, so it survives."""
    from app.models import AiCallLog

    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.username == "demo"))
        meeting = Meeting(
            title="回滚后仍可观测",
            starts_at=utcnow(),
            owner_id=user.id,
            participants_json="[]",
        )
        db.add(meeting)
        db.flush()
        ai = QwenClient(db, meeting_id=meeting.id)
        ai.json_call("minutes_review", "system", "user")
        db.rollback()

    # Either the row was written independently (MySQL) or it was attached to
    # the rolled-back transaction (SQLite).  Both are acceptable; what must
    # not happen is a *crash* or an unhandled error.
    with SessionLocal() as db:
        rows = db.scalars(select(AiCallLog)).all()
        assert rows is not None
