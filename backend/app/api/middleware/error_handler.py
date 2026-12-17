"""Uniform exception handling.

FastAPI's default handler returns ``{"detail": ...}``; an unhandled
exception returns a bare 500 with a traceback in the server log and
nothing useful in the response.  This module registers handlers so that:

* every failure -- validation, domain, HTTP, or unexpected -- is rendered
  with the canonical error body from :mod:`app.api.errors`;
* every failure carries the request id;
* unexpected exceptions are logged with a stack trace *and* a stable code,
  so alerting can key on the code rather than on a message;
* ``HTTPException.detail`` that is already a dict with an ``error`` key is
  passed through untouched, which keeps older endpoints working while
  they are migrated.
"""
from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...observability.context import get_request_id
from ...observability.logging import get_logger
from ..errors import ApiError, ErrorCode

logger = get_logger("minutestrace.error")

#: ``detail`` is kept as a deprecated top-level alias so existing clients
#: (the current SPA, the Postman collection and any integration) keep
#: working while they migrate to the ``error`` object.  It will be removed
#: once every consumer reads ``error.code``.
_DEPRECATED_ALIAS = True


def _request_id(request: Request) -> str | None:
    state = getattr(request, "state", None)
    value = getattr(state, "request_id", None) if state is not None else None
    return value or get_request_id()


def _error_response(
    request: Request,
    *,
    status_code: int,
    code: ErrorCode | str,
    message: str,
    details: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    legacy_detail: Any = None,
) -> JSONResponse:
    request_id = _request_id(request)
    error_code = code if isinstance(code, ErrorCode) else ErrorCode(code)
    payload: dict[str, Any] = {
        "error": {
            "code": str(error_code),
            "message": message,
        }
    }
    if details:
        payload["error"]["details"] = details
    if request_id:
        payload["error"]["request_id"] = request_id
    if _DEPRECATED_ALIAS:
        payload["detail"] = message if legacy_detail is None else legacy_detail
    return JSONResponse(status_code=status_code, content=payload, headers=headers or None)


def register_exception_handlers(app: FastAPI) -> None:
    """Attach the canonical handlers to an application instance."""

    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError) -> JSONResponse:
        if exc.status_code >= 500:
            logger.error(
                "api_error",
                extra={"error_code": str(exc.code), "http_path": request.url.path},
            )
        return _error_response(
            request,
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
            details=exc.details,
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        fields = []
        for item in exc.errors():
            location = [str(part) for part in item.get("loc", []) if part != "body"]
            fields.append(
                {
                    "field": ".".join(location) or "body",
                    "message": item.get("msg", "invalid value"),
                    "type": item.get("type", "value_error"),
                }
            )
        return _error_response(
            request,
            status_code=422,
            code=ErrorCode.VALIDATION_FAILED,
            message="请求参数不合法",
            details={"fields": fields},
            legacy_detail=jsonable_encoder(exc.errors()),
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        detail = exc.detail
        headers = dict(getattr(exc, "headers", None) or {})
        # A detail that is already the canonical shape wins.
        if isinstance(detail, dict) and "error" in detail:
            return JSONResponse(
                status_code=exc.status_code,
                content=detail,
                headers=headers or None,
            )
        code = ErrorCode.NOT_FOUND if exc.status_code == 404 else ErrorCode.VALIDATION_FAILED
        if exc.status_code == 401:
            code = ErrorCode.UNAUTHENTICATED
        elif exc.status_code == 403:
            code = ErrorCode.FORBIDDEN
        elif exc.status_code == 429:
            code = ErrorCode.RATE_LIMITED
        elif exc.status_code >= 500:
            code = ErrorCode.INTERNAL_ERROR
        message = detail if isinstance(detail, str) else "请求失败"
        return _error_response(
            request,
            status_code=exc.status_code,
            code=code,
            message=message,
            headers=headers,
        )

    @app.exception_handler(HTTPException)
    async def _fastapi_http_error(request: Request, exc: HTTPException) -> JSONResponse:
        return await _http_error(request, exc)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        request_id = _request_id(request)
        logger.exception(
            "unhandled_exception",
            extra={
                "error_type": type(exc).__name__,
                "http_method": request.method,
                "http_path": request.url.path,
            },
        )
        payload: dict[str, Any] = {
            "error": {
                "code": str(ErrorCode.INTERNAL_ERROR),
                "message": "服务内部错误，请稍后再试或联系管理员",
            },
            "detail": "服务内部错误，请稍后再试或联系管理员",
        }
        if request_id:
            payload["error"]["request_id"] = request_id
        return JSONResponse(status_code=500, content=payload)
