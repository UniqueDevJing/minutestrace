"""Canonical API error codes and the single error response shape.

Before this module every failure was a bare ``{"detail": "..."}`` string
whose meaning the frontend could only guess at.  The contract is now:

    {
      "error": {
        "code": "MEETING_FORBIDDEN",
        "message": "该会议不存在或无权访问",
        "details": {...},
        "request_id": "..."
      }
    }

``code`` is the stable part: the frontend branches on it, never on the
human-readable ``message``.  ``request_id`` is echoed from the
``X-Request-ID`` header so a user-reported failure can be traced to exact
log lines without asking them to describe what they clicked.
"""
from __future__ import annotations

from enum import StrEnum


class ErrorCode(StrEnum):
    """Stable, machine-readable error identifiers."""

    # --- 400 ---
    VALIDATION_FAILED = "VALIDATION_FAILED"
    INVALID_CREDENTIALS = "INVALID_CREDENTIALS"
    UNSUPPORTED_MEDIA_TYPE = "UNSUPPORTED_MEDIA_TYPE"
    PAYLOAD_TOO_LARGE = "PAYLOAD_TOO_LARGE"
    INVALID_STATE = "INVALID_STATE"

    # --- 401 / 403 ---
    UNAUTHENTICATED = "UNAUTHENTICATED"
    TOKEN_EXPIRED = "TOKEN_EXPIRED"
    TOKEN_REVOKED = "TOKEN_REVOKED"
    REFRESH_REUSE_DETECTED = "REFRESH_REUSE_DETECTED"
    FORBIDDEN = "FORBIDDEN"
    ADMIN_REQUIRED = "ADMIN_REQUIRED"

    # --- 404 ---
    NOT_FOUND = "NOT_FOUND"
    MEETING_NOT_FOUND = "MEETING_NOT_FOUND"
    JOB_NOT_FOUND = "JOB_NOT_FOUND"
    RUN_NOT_FOUND = "RUN_NOT_FOUND"
    ASSET_NOT_FOUND = "ASSET_NOT_FOUND"

    # --- 409 / 422 ---
    CONFLICT = "CONFLICT"
    DUPLICATE_ASSET = "DUPLICATE_ASSET"
    IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"
    UNPROCESSABLE = "UNPROCESSABLE"

    # --- 429 ---
    RATE_LIMITED = "RATE_LIMITED"
    QUOTA_EXCEEDED = "QUOTA_EXCEEDED"

    # --- 5xx ---
    INTERNAL_ERROR = "INTERNAL_ERROR"
    PROVIDER_UNAVAILABLE = "PROVIDER_UNAVAILABLE"
    MODEL_OUTPUT_INVALID = "MODEL_OUTPUT_INVALID"
    STORAGE_ERROR = "STORAGE_ERROR"
    JOB_FAILED = "JOB_FAILED"


#: Default HTTP status for each error code.
STATUS_BY_CODE: dict[ErrorCode, int] = {
    ErrorCode.VALIDATION_FAILED: 400,
    ErrorCode.INVALID_CREDENTIALS: 401,
    ErrorCode.UNSUPPORTED_MEDIA_TYPE: 415,
    ErrorCode.PAYLOAD_TOO_LARGE: 413,
    ErrorCode.INVALID_STATE: 409,
    ErrorCode.UNAUTHENTICATED: 401,
    ErrorCode.TOKEN_EXPIRED: 401,
    ErrorCode.TOKEN_REVOKED: 401,
    ErrorCode.REFRESH_REUSE_DETECTED: 401,
    ErrorCode.FORBIDDEN: 403,
    ErrorCode.ADMIN_REQUIRED: 403,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.MEETING_NOT_FOUND: 404,
    ErrorCode.JOB_NOT_FOUND: 404,
    ErrorCode.RUN_NOT_FOUND: 404,
    ErrorCode.ASSET_NOT_FOUND: 404,
    ErrorCode.CONFLICT: 409,
    ErrorCode.DUPLICATE_ASSET: 409,
    ErrorCode.IDEMPOTENCY_CONFLICT: 409,
    ErrorCode.UNPROCESSABLE: 422,
    ErrorCode.RATE_LIMITED: 429,
    ErrorCode.QUOTA_EXCEEDED: 429,
    ErrorCode.INTERNAL_ERROR: 500,
    ErrorCode.PROVIDER_UNAVAILABLE: 502,
    ErrorCode.MODEL_OUTPUT_INVALID: 502,
    ErrorCode.STORAGE_ERROR: 500,
    ErrorCode.JOB_FAILED: 500,
}


#: Human-readable default messages (Chinese, matching the product voice).
MESSAGE_BY_CODE: dict[ErrorCode, str] = {
    ErrorCode.VALIDATION_FAILED: "请求参数不合法",
    ErrorCode.INVALID_CREDENTIALS: "账号或密码不正确",
    ErrorCode.UNSUPPORTED_MEDIA_TYPE: "不支持的文件类型",
    ErrorCode.PAYLOAD_TOO_LARGE: "上传内容超过限制",
    ErrorCode.INVALID_STATE: "当前状态不允许该操作",
    ErrorCode.UNAUTHENTICATED: "请先登录",
    ErrorCode.TOKEN_EXPIRED: "登录已过期，请重新登录",
    ErrorCode.TOKEN_REVOKED: "登录状态已失效，请重新登录",
    ErrorCode.REFRESH_REUSE_DETECTED: "登录状态异常，已强制下线，请重新登录",
    ErrorCode.FORBIDDEN: "无权访问该资源",
    ErrorCode.ADMIN_REQUIRED: "需要管理员权限",
    ErrorCode.NOT_FOUND: "资源不存在",
    ErrorCode.MEETING_NOT_FOUND: "该会议不存在或无权访问",
    ErrorCode.JOB_NOT_FOUND: "任务不存在",
    ErrorCode.RUN_NOT_FOUND: "运行记录不存在",
    ErrorCode.ASSET_NOT_FOUND: "资料不存在",
    ErrorCode.CONFLICT: "资源状态冲突",
    ErrorCode.DUPLICATE_ASSET: "该文件已存在于本会议",
    ErrorCode.IDEMPOTENCY_CONFLICT: "相同请求正在处理中",
    ErrorCode.UNPROCESSABLE: "内容无法处理",
    ErrorCode.RATE_LIMITED: "请求过于频繁，请稍后再试",
    ErrorCode.QUOTA_EXCEEDED: "配额已用完，请稍后再试",
    ErrorCode.INTERNAL_ERROR: "服务内部错误",
    ErrorCode.PROVIDER_UNAVAILABLE: "模型服务暂时不可用",
    ErrorCode.MODEL_OUTPUT_INVALID: "模型输出无法解析",
    ErrorCode.STORAGE_ERROR: "文件存取失败",
    ErrorCode.JOB_FAILED: "任务执行失败",
}


class ApiError(Exception):
    """Domain-level failure carrying a stable code.

    Raising this from anywhere in the stack lets the error-handler
    middleware produce the canonical response body without any endpoint
    having to know about HTTP.
    """

    def __init__(
        self,
        code: ErrorCode | str,
        message: str | None = None,
        *,
        status_code: int | None = None,
        details: dict[str, object] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.code = ErrorCode(code) if not isinstance(code, ErrorCode) else code
        self.message = message or MESSAGE_BY_CODE.get(self.code, "请求失败")
        self.status_code = status_code or STATUS_BY_CODE.get(self.code, 400)
        self.details = details or {}
        self.headers = headers or {}
        super().__init__(self.message)

    def to_payload(self, request_id: str | None = None) -> dict[str, object]:
        payload: dict[str, object] = {
            "error": {
                "code": str(self.code),
                "message": self.message,
            },
            # Deprecated alias kept for backward compatibility during the
            # error-contract migration.
            "detail": self.message,
        }
        if self.details:
            payload["error"]["details"] = self.details  # type: ignore[index]
        if request_id:
            payload["error"]["request_id"] = request_id  # type: ignore[index]
        return payload
