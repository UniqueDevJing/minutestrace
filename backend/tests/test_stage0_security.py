"""Stage 0 security stopgap: fail-closed config, SSRF allowlist, rate limits."""

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import main as main_module
from app.config import Settings, validate_runtime_settings
from app.database import SessionLocal
from app.models import User
from app.seed import seed
from app.url_policy import validate_provider_url

ALLOWED = "dashscope.aliyuncs.com,*.aliyuncs.com"


@pytest.mark.parametrize(
    "url",
    [
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "https://dashscope-result.oss-cn-beijing.aliyuncs.com/result.json",
    ],
)
def test_provider_url_allowlist_accepts_official_hosts(url):
    assert validate_provider_url(url, ALLOWED) == url


@pytest.mark.parametrize(
    "url",
    [
        "https://169.254.169.254/latest/meta-data",  # cloud metadata IP
        "https://127.0.0.1:8000/internal",
        "https://localhost/internal",
        "http://dashscope.aliyuncs.com/compatible-mode/v1",  # plain HTTP
        "https://dashscope.aliyuncs.com.evil.example/v1",  # suffix trick
        "https://evil-aliyuncs.com/v1",  # not a subdomain of aliyuncs.com
        "https://user:pass@dashscope.aliyuncs.com/v1",  # embedded credentials
        "https://dashscope.aliyuncs.com:8443/v1",  # non-443 port
        "https://aliyuncs.com/v1",  # wildcard does not cover the apex
    ],
)
def test_provider_url_allowlist_blocks_ssrf(url):
    with pytest.raises(ValueError):
        validate_provider_url(url, ALLOWED)


def test_provider_url_local_http_only_outside_production():
    url = "http://127.0.0.1:9999/v1"
    assert validate_provider_url(url, ALLOWED, allow_insecure_local=True) == url
    with pytest.raises(ValueError):
        validate_provider_url(url, ALLOWED, allow_insecure_local=False)


def _production_settings(**overrides) -> Settings:
    values = {
        "environment": "production",
        "database_url": "mysql+pymysql://user:pass@127.0.0.1:3306/minutestrace",
        "jwt_secret": "x" * 48,
        "public_base_url": "https://example.com/minutestrace/api",
        "demo_password": "not-the-default-password",
        "public_demo": False,
    }
    values.update(overrides)
    return Settings(**values)


def test_unknown_environment_fails_closed():
    with pytest.raises(RuntimeError, match="ENVIRONMENT"):
        validate_runtime_settings(Settings(environment="prodution"))


def test_public_demo_requires_separate_strong_admin_password():
    base = {"public_demo": True, "demo_password": "demo123456"}
    with pytest.raises(RuntimeError, match="ADMIN_PASSWORD"):
        validate_runtime_settings(_production_settings(**base, admin_password=""))
    with pytest.raises(RuntimeError, match="ADMIN_PASSWORD"):
        validate_runtime_settings(_production_settings(**base, admin_password="demo123456"))
    # A distinct strong admin password is accepted even though the demo
    # member password stays public by design.
    validate_runtime_settings(
        _production_settings(**base, admin_password="a-strong-unpublished-admin-secret")
    )


def test_production_requires_https_public_base_url():
    with pytest.raises(RuntimeError, match="HTTPS"):
        validate_runtime_settings(
            _production_settings(public_base_url="http://example.com/minutestrace/api")
        )


def test_production_provider_url_must_be_allowlisted():
    with pytest.raises(RuntimeError, match="供应商"):
        validate_runtime_settings(_production_settings(llm_base_url="https://127.0.0.1/v1"))


def test_admin_cannot_point_model_at_internal_service(client: TestClient, monkeypatch):
    # Loopback HTTP is only tolerated for local mocks outside production.
    monkeypatch.setattr(main_module.settings, "environment", "production")
    admin = client.post("/auth/login", json={"username": "admin", "password": "demo123456"}).json()
    headers = {"Authorization": f"Bearer {admin['token']}"}
    for bad_url in ("https://169.254.169.254/latest", "http://127.0.0.1:2375/v1"):
        response = client.put(
            "/admin/models/minutes_generation",
            headers=headers,
            json={"model": "qwen-plus", "base_url": bad_url, "provider": "dashscope", "enabled": True},
        )
        assert response.status_code == 422, bad_url
    ok = client.put(
        "/admin/models/minutes_generation",
        headers=headers,
        json={
            "model": "qwen-plus",
            "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "provider": "dashscope",
            "enabled": True,
        },
    )
    assert ok.status_code == 200


def test_login_failures_are_rate_limited(client: TestClient, monkeypatch):
    monkeypatch.setattr(main_module.settings, "login_failure_limit_per_minute", 3)
    main_module._rate_buckets.clear()
    for _ in range(3):
        response = client.post(
            "/auth/login", json={"username": "demo", "password": "wrong-password"}
        )
        assert response.status_code == 401
    blocked = client.post("/auth/login", json={"username": "demo", "password": "wrong-password"})
    assert blocked.status_code == 429
    assert blocked.headers.get("retry-after")
    # Even the correct password is refused while locked out.
    assert (
        client.post("/auth/login", json={"username": "demo", "password": "demo123456"}).status_code
        == 429
    )
    main_module._rate_buckets.clear()


def test_expensive_endpoints_are_rate_limited(client: TestClient, auth, monkeypatch):
    monkeypatch.setattr(main_module.settings, "expensive_rate_limit_per_minute", 2)
    main_module._rate_buckets.clear()
    meeting_id = client.post(
        "/meetings",
        headers=auth,
        json={"title": "限流测试", "starts_at": datetime.now(timezone.utc).isoformat()},
    ).json()["id"]
    client.post(
        f"/meetings/{meeting_id}/assets",
        headers=auth,
        files={"file": ("m.txt", "[00:01] 林澄：确认限流。", "text/plain")},
    )
    assert client.post(f"/meetings/{meeting_id}/transcription", headers=auth).status_code == 202
    assert client.post(f"/meetings/{meeting_id}/transcription", headers=auth).status_code == 202
    assert client.post(f"/meetings/{meeting_id}/transcription", headers=auth).status_code == 429
    main_module._rate_buckets.clear()


def test_job_quota_blocks_new_work_but_not_idempotent_resubmit(client: TestClient, auth, monkeypatch):
    monkeypatch.setattr(main_module.settings, "max_active_jobs_per_owner", 1)
    main_module._rate_buckets.clear()
    meeting_id = client.post(
        "/meetings",
        headers=auth,
        json={"title": "配额测试", "starts_at": datetime.now(timezone.utc).isoformat()},
    ).json()["id"]
    client.post(
        f"/meetings/{meeting_id}/assets",
        headers=auth,
        files={"file": ("m.txt", "[00:01] 林澄：确认配额。", "text/plain")},
    )
    first = client.post(f"/meetings/{meeting_id}/transcription", headers=auth)
    assert first.status_code == 202
    # Same logical job: idempotent, not blocked by the quota it already holds.
    again = client.post(f"/meetings/{meeting_id}/transcription", headers=auth)
    assert again.status_code == 202
    assert again.json()["id"] == first.json()["id"]
    # A different meeting's new job exceeds the active quota.
    other_id = client.post(
        "/meetings",
        headers=auth,
        json={"title": "配额测试二", "starts_at": datetime.now(timezone.utc).isoformat()},
    ).json()["id"]
    client.post(
        f"/meetings/{other_id}/assets",
        headers=auth,
        files={"file": ("m.txt", "[00:01] 林澄：另一场。", "text/plain")},
    )
    assert client.post(f"/meetings/{other_id}/transcription", headers=auth).status_code == 429
    main_module._rate_buckets.clear()


def test_seed_rotates_admin_password_from_environment(client: TestClient, monkeypatch):
    # Existing admin was seeded with the demo password; rotating the env value
    # and re-running seed (as startup does) must change the stored credential.
    from app import seed as seed_module

    settings = seed_module.get_settings()
    monkeypatch.setattr(settings, "admin_password", "rotated-admin-secret-123")
    with SessionLocal() as db:
        seed(db)
        admin = db.scalar(select(User).where(User.username == "admin"))
        assert admin is not None
    assert (
        client.post("/auth/login", json={"username": "admin", "password": "demo123456"}).status_code
        == 401
    )
    assert (
        client.post(
            "/auth/login", json={"username": "admin", "password": "rotated-admin-secret-123"}
        ).status_code
        == 200
    )
