"""Outbound provider URL policy (SSRF guard).

Model/ASR base URLs are admin-configurable and the server sends a bearer API
key to them, so an arbitrary URL would let a compromised or careless admin
account point the server (with credentials) at internal services.  Every
outbound provider URL must therefore be HTTPS and match the configured host
allowlist.  Plain HTTP is only tolerated for loopback hosts outside
production so local provider mocks keep working in development/tests.
"""

from __future__ import annotations

import ipaddress
from urllib.parse import urlparse

_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


def _host_allowed(host: str, allowed_hosts: str) -> bool:
    for entry in (part.strip().lower() for part in allowed_hosts.split(",")):
        if not entry:
            continue
        if entry.startswith("*."):
            suffix = entry[1:]  # ".aliyuncs.com"
            if host.endswith(suffix) and host != suffix[1:]:
                return True
        elif host == entry:
            return True
    return False


def validate_provider_url(url: str, allowed_hosts: str, *, allow_insecure_local: bool = False) -> str:
    """Return ``url`` unchanged when it is safe to call, else raise ValueError."""
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError("供应商 URL 缺少主机名")
    if parsed.username or parsed.password:
        raise ValueError("供应商 URL 不得包含凭据")
    if parsed.fragment:
        raise ValueError("供应商 URL 不得包含 fragment")
    is_loopback = host in _LOOPBACK_HOSTS
    if parsed.scheme == "http" and is_loopback and allow_insecure_local:
        return url
    if parsed.scheme != "https":
        raise ValueError("供应商 URL 必须使用 HTTPS")
    if parsed.port not in (None, 443):
        raise ValueError("供应商 URL 只允许 443 端口")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ValueError("供应商 URL 不得使用 IP 字面量主机")
    if not _host_allowed(host, allowed_hosts):
        raise ValueError(f"供应商主机不在白名单内：{host}")
    return url
