import os
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

from .url_policy import validate_provider_url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MINUTESTRACE_", env_file=".env", extra="ignore")

    app_name: str = "MinutesTrace"
    api_prefix: str = "/minutestrace/api"
    database_url: str = "sqlite:///./data/minutestrace.db"
    jwt_secret: str = "dev-only-change-me-minutestrace"
    jwt_ttl_minutes: int = 720
    storage_dir: Path = Path("./data/uploads")
    public_base_url: str = "http://127.0.0.1:8000/minutestrace/api"
    upload_limit_mb: int = 512
    # Ceiling for non-upload request bodies (JSON).  Uploads are bounded by
    # ``upload_limit_mb`` and are exempted from this limit.
    max_json_body_bytes: int = 8 * 1024 * 1024
    llm_api_key: str = ""
    llm_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    llm_model: str = "qwen-plus"
    asr_base_url: str = "https://dashscope.aliyuncs.com/api/v1"
    asr_model: str = "paraformer-v2"
    demo_password: str = "demo123456"
    # Separate administrator credential. In production (including the public
    # demo) this must be set to a strong value that differs from the published
    # demo-member password; empty only falls back to demo_password locally.
    admin_password: str = ""
    public_demo: bool = False
    # SSRF allowlist for outbound LLM/ASR calls (comma separated, *.suffix ok).
    provider_allowed_hosts: str = "dashscope.aliyuncs.com,*.aliyuncs.com"
    login_failure_limit_per_minute: int = 10
    expensive_rate_limit_per_minute: int = 30
    upload_rate_limit_per_minute: int = 30
    max_total_upload_mb_per_owner: int = 2048
    max_active_jobs_per_owner: int = 10
    max_jobs_per_day_per_owner: int = 100
    worker_stale_seconds: int = 180
    worker_heartbeat_seconds: int = 30
    worker_recovery_interval_seconds: int = 30
    # /health/ready treats the worker as stale after this many seconds
    # without a heartbeat row update (worker touches it every heartbeat tick).
    worker_health_stale_seconds: int = 120
    job_max_attempts: int = 3
    asr_segment_minutes: int = 20
    # FRAME fact extraction chunk size (characters of transcript per call).
    minutes_chunk_chars: int = 12000
    # ASR provider: dashscope (default, verified path) | funasr | whisperx
    # (optional local adapters, not yet verified against real deployments).
    asr_provider: str = "dashscope"
    # Segments below this provider confidence enter the speaker review queue.
    speaker_review_confidence_threshold: float = 0.8
    ffmpeg_timeout_seconds: int = 120
    ffmpeg_path: str = "ffmpeg"
    environment: str = "development"
    # Root log level for the structured JSON logger.
    log_level: str = "INFO"

    @property
    def max_upload_bytes(self) -> int:
        return self.upload_limit_mb * 1024 * 1024


_ENVIRONMENTS = {"development", "test", "production", "prod"}


def validate_runtime_settings(settings: Settings) -> None:
    """Fail closed instead of silently falling back to demo behaviour.

    An unrecognised environment name (e.g. a typo for "production") must not
    quietly enable demo seeding and interactive API docs, so it is rejected
    outright rather than treated as development.
    """
    known = {"MINUTESTRACE_" + name.upper() for name in Settings.model_fields}
    unknown = sorted(k for k in os.environ if k.startswith("MINUTESTRACE_") and k not in known)
    if unknown:
        raise RuntimeError(f"未知环境变量（疑似拼写错误）: {', '.join(unknown)}")
    environment = settings.environment.lower()
    if environment not in _ENVIRONMENTS:
        raise RuntimeError(
            f"MINUTESTRACE_ENVIRONMENT 无效：{settings.environment!r}，"
            "只允许 development/test/production"
        )
    if not 1 <= settings.upload_limit_mb <= 2048:
        raise RuntimeError("MINUTESTRACE_UPLOAD_LIMIT_MB 必须在 1..2048 之间")
    if not 1024 <= settings.max_json_body_bytes <= 64 * 1024 * 1024:
        raise RuntimeError("MINUTESTRACE_MAX_JSON_BODY_BYTES 必须在 1KB..64MB 之间")
    if not 5 <= settings.jwt_ttl_minutes <= 10080:
        raise RuntimeError("MINUTESTRACE_JWT_TTL_MINUTES 必须在 5..10080 之间")
    if settings.worker_stale_seconds < 30 or not 1 <= settings.job_max_attempts <= 10:
        raise RuntimeError("Worker 租约/重试配置超出安全范围")
    if not 1 <= settings.worker_heartbeat_seconds < settings.worker_stale_seconds:
        raise RuntimeError("Worker 心跳间隔必须小于租约时长，否则长任务会被误回收")
    if settings.worker_recovery_interval_seconds < 1:
        raise RuntimeError("Worker 周期恢复间隔至少 1 秒")
    if settings.worker_health_stale_seconds < 30:
        raise RuntimeError("MINUTESTRACE_WORKER_HEALTH_STALE_SECONDS 至少 30 秒，避免误报 Worker 失效")
    if not 1000 <= settings.minutes_chunk_chars <= 200000:
        raise RuntimeError("MINUTESTRACE_MINUTES_CHUNK_CHARS 必须在 1000..200000 之间")
    if settings.asr_provider.lower() not in {"dashscope", "funasr", "whisperx"}:
        raise RuntimeError("MINUTESTRACE_ASR_PROVIDER 只允许 dashscope/funasr/whisperx")
    if not 0 < settings.speaker_review_confidence_threshold <= 1:
        raise RuntimeError("MINUTESTRACE_SPEAKER_REVIEW_CONFIDENCE_THRESHOLD 必须在 (0, 1] 之间")
    for name in (
        "login_failure_limit_per_minute",
        "expensive_rate_limit_per_minute",
        "upload_rate_limit_per_minute",
        "max_active_jobs_per_owner",
        "max_jobs_per_day_per_owner",
    ):
        if getattr(settings, name) < 0:
            raise RuntimeError(f"限流/配额配置 {name} 不能为负数")
    # Outbound provider URLs are validated in every environment so a bad
    # value is caught at startup, not on the first billable call.
    for url in (settings.llm_base_url, settings.asr_base_url):
        try:
            validate_provider_url(
                url,
                settings.provider_allowed_hosts,
                allow_insecure_local=environment in {"development", "test"},
            )
        except ValueError as exc:
            raise RuntimeError(f"供应商 URL 不安全：{exc}") from exc
    if environment not in {"production", "prod"}:
        return
    if len(settings.jwt_secret) < 32 or settings.jwt_secret.startswith(("dev-only", "replace-with")):
        raise RuntimeError("生产环境必须配置随机且至少 32 字符的 MINUTESTRACE_JWT_SECRET")
    if settings.database_url.startswith("sqlite:"):
        raise RuntimeError("生产环境必须使用受支持的持久化数据库，不能使用 SQLite")
    if settings.demo_password in {"", "demo123456"} and not settings.public_demo:
        raise RuntimeError("生产环境不能使用默认演示密码")
    if settings.public_demo:
        if len(settings.demo_password) < 8:
            raise RuntimeError("公开演示的演示成员密码至少 8 字符")
        # The demo member password is published; the administrator must never
        # share it, otherwise anyone on the internet owns the deployment.
        if (
            len(settings.admin_password) < 16
            or settings.admin_password == settings.demo_password
            or settings.admin_password.startswith(("replace-with", "demo"))
        ):
            raise RuntimeError(
                "公开演示必须配置独立且至少 16 字符的 MINUTESTRACE_ADMIN_PASSWORD，"
                "不得与公开的演示成员密码相同"
            )
    elif not settings.public_base_url.startswith("https://"):
        # Signed asset URLs and bearer tokens must not travel over plain HTTP
        # outside the explicitly-labelled public demo.
        raise RuntimeError("生产环境 MINUTESTRACE_PUBLIC_BASE_URL 必须使用 HTTPS")


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    validate_runtime_settings(settings)
    settings.storage_dir.mkdir(parents=True, exist_ok=True)
    return settings
