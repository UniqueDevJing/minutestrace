"""Request id + access log middleware.

Implemented as **pure ASGI** rather than ``BaseHTTPMiddleware``: the latter
buffers the request body and the response body, which breaks the SSE
streaming endpoints and adds latency to every upload.  A raw ASGI wrapper
adds one dict lookup and one header write.

Responsibilities:
* accept an inbound ``X-Request-ID`` (so a caller can correlate across
  services) or mint a new one;
* publish it into the request context so every log line and metric carries
  it;
* return it in the response headers;
* emit one structured access-log line per request.
"""
from __future__ import annotations

import re
import time
import uuid
from typing import MutableMapping

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ...observability.context import clear_context, set_request_id
from ...observability.logging import get_logger
from ...observability.metrics import record_http

logger = get_logger("minutestrace.access")

REQUEST_ID_HEADER = "x-request-id"
_MAX_REQUEST_ID_LENGTH = 64
_VALID_REQUEST_ID = re.compile(r"^[A-Za-z0-9._\-]{1,64}$")

#: Health and metrics endpoints are excluded from tracing but still logged.
_QUIET_PATHS = {"/health", "/health/ready", "/metrics"}


def _normalise(value: str | None) -> str | None:
    if not value:
        return None
    candidate = value.strip()
    if not candidate or len(candidate) > _MAX_REQUEST_ID_LENGTH:
        return None
    if not _VALID_REQUEST_ID.match(candidate):
        return None
    return candidate


class RequestIDMiddleware:
    """Mint/propagate a request id and emit the access log line."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = scope.get("headers") or []
        inbound: str | None = None
        for key, value in headers:
            if key.decode("latin-1").lower() == REQUEST_ID_HEADER:
                inbound = value.decode("latin-1")
                break
        request_id = _normalise(inbound) or uuid.uuid4().hex
        set_request_id(request_id)

        scope.setdefault("state", {})
        scope["state"]["request_id"] = request_id

        started = time.perf_counter()
        status_holder = {"status": 500}

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                status_holder["status"] = message["status"]
                raw_headers: MutableMapping[str, str] = {
                    key.decode("latin-1").lower(): value.decode("latin-1")
                    for key, value in message.get("headers", [])
                }
                raw_headers.setdefault(REQUEST_ID_HEADER, request_id)
                message = {
                    **message,
                    "headers": [
                        (key.encode("latin-1"), value.encode("latin-1"))
                        for key, value in raw_headers.items()
                    ],
                }
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            duration = time.perf_counter() - started
            path = scope.get("route_path") or scope.get("path", "")
            method = scope.get("method", "GET")
            client = scope.get("client") or ("", 0)
            status = status_holder["status"]
            record_http(method, path, status, duration)
            if path not in _QUIET_PATHS:
                logger.info(
                    "request",
                    extra={
                        "http_method": method,
                        "http_path": path,
                        "http_status": status,
                        "duration_ms": int(duration * 1000),
                        "client_ip": client[0] if client else None,
                    },
                )
            clear_context()
