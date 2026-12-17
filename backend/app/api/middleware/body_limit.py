"""Request body size limit.

The upload endpoint enforces its own per-file limit, but every other
endpoint was reachable with an arbitrarily large body -- a 2 GB JSON POST
to ``/auth/login`` would be buffered by Starlette before any validation
ran.  This middleware rejects oversized bodies *before* they are read.

It inspects ``Content-Length`` when present (the common case) and also
counts bytes as they stream in, so a chunked request without the header is
still bounded.
"""
from __future__ import annotations


from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ...observability.context import get_request_id
from ..errors import ErrorCode

DEFAULT_MAX_BODY_BYTES = 8 * 1024 * 1024  # 8 MiB for non-upload endpoints


class BodyLimitMiddleware:
    """Reject request bodies larger than ``max_bytes``.

    Endpoints whose path ends with one of ``exempt_suffixes`` are skipped:
    the file-upload endpoint legitimately carries bodies up to the
    configured upload limit, which is governed by its own check.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        max_bytes: int = DEFAULT_MAX_BODY_BYTES,
        exempt_suffixes: tuple[str, ...] = (),
    ) -> None:
        self.app = app
        self.max_bytes = max_bytes
        self.exempt_suffixes = exempt_suffixes

    def _exempt(self, path: str) -> bool:
        return any(path.endswith(suffix) for suffix in self.exempt_suffixes)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if self._exempt(path):
            await self.app(scope, receive, send)
            return

        content_length = 0
        for key, value in scope.get("headers") or []:
            if key.decode("latin-1").lower() == "content-length":
                try:
                    content_length = int(value.decode("latin-1"))
                except ValueError:
                    content_length = 0
                break

        if content_length > self.max_bytes:
            response = JSONResponse(
                status_code=413,
                content={
                    "error": {
                        "code": str(ErrorCode.PAYLOAD_TOO_LARGE),
                        "message": "请求体过大",
                        "request_id": get_request_id(),
                    }
                },
            )
            await response(scope, receive, send)
            return

        received = 0
        response_started = False

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    raise _BodyTooLarge()
            return message

        async def send_wrapper(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, send_wrapper)
        except _BodyTooLarge:
            if response_started:
                # The response is already on the wire; the only honest thing
                # left is to close the connection rather than emit a second
                # response body.
                raise
            response = JSONResponse(
                status_code=413,
                content={
                    "error": {
                        "code": str(ErrorCode.PAYLOAD_TOO_LARGE),
                        "message": "请求体过大",
                        "request_id": get_request_id(),
                    }
                },
            )
            await response(scope, receive, send)


class _BodyTooLarge(Exception):
    """Internal signal raised when the streamed body exceeds the limit."""
