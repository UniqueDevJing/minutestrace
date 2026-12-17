"""Security response headers.

nginx already sets ``X-Content-Type-Options``, ``Referrer-Policy`` and
``X-Frame-Options`` for the static site, but the API responses did not
carry a Content-Security-Policy, and the SPA itself pulls fonts from
Google -- which is unreachable from mainland China and blocks rendering
while it times out.

The CSP here is deliberately strict: no inline scripts, no external font or
script origins.  The frontend fonts are self-hosted (see the Phase 3
token/font work) so ``font-src 'self'`` is sufficient.
"""
from __future__ import annotations


from starlette.types import ASGIApp, Receive, Scope, Send

#: The API only ever returns JSON or file bytes; it never renders HTML.
API_CSP = (
    "default-src 'none'; "
    "frame-ancestors 'none'; "
    "base-uri 'none'; "
    "form-action 'none'"
)

#: The SPA entry document needs its own bundle, self-hosted fonts and
#: images (data: URIs are used by the icon set).
WEB_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "font-src 'self' data:; "
    "img-src 'self' data: blob:; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "object-src 'none'"
)

_SECURITY_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "X-Permitted-Cross-Domain-Policies": "none",
}


class SecurityHeadersMiddleware:
    """Attach hardened response headers to every API response."""

    def __init__(self, app: ASGIApp, *, hsts: bool = True) -> None:
        self.app = app
        self.hsts = hsts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_wrapper(message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                existing = {key.decode("latin-1").lower() for key, _ in headers}
                for name, value in _SECURITY_HEADERS.items():
                    if name.lower() not in existing:
                        headers.append((name.encode("latin-1"), value.encode("latin-1")))
                headers.append((b"content-security-policy", API_CSP.encode("latin-1")))
                if self.hsts:
                    headers.append(
                        (b"strict-transport-security", b"max-age=31536000; includeSubDomains")
                    )
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_wrapper)
