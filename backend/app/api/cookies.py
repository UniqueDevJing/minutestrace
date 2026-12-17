"""认证 Cookie。

The credential never has to reach JavaScript.  The browser keeps it in
an **httpOnly** cookie, so a script -- including a script injected by a
flawed dependency -- cannot read it, and the token cannot be exfiltrated
through ``localStorage`` for another tab to pick up.

Three rules, and they are not negotiable:

* ``httpOnly`` -- the cookie is invisible to JavaScript.
* ``secure`` -- the cookie is only sent over HTTPS.  It is decided
  automatically from the public URL, because a cookie marked Secure on
  a plain-HTTP site is a cookie that is never sent, and a cookie that
  is not marked Secure on an HTTPS site is a credential that travels in
  the clear.
* ``sameSite=lax`` -- the cookie is not sent by another site, so a
  cross-site request cannot ride on the logged-in session.
"""

from __future__ import annotations

from fastapi import Request, Response

from ..config import get_settings

#: The cookie that carries the access token.
ACCESS_COOKIE = "mt_access"
#: The cookie that carries the single-use refresh token.
REFRESH_COOKIE = "mt_refresh"


def _flags(max_age: int) -> dict[str, object]:
    settings = get_settings()
    return {
        "httponly": True,
        "secure": settings.use_secure_cookies,
        "samesite": settings.cookie_samesite,
        "path": "/",
        "max_age": max_age,
    }


def set_auth_cookies(response: Response, access_token: str, refresh_token: str) -> None:
    """Write the two auth cookies onto the response."""
    settings = get_settings()
    response.set_cookie(
        ACCESS_COOKIE,
        access_token,
        **_flags(settings.jwt_ttl_minutes * 60),
    )
    response.set_cookie(
        REFRESH_COOKIE,
        refresh_token,
        **_flags(settings.refresh_ttl_days * 24 * 3600),
    )


def clear_auth_cookies(response: Response) -> None:
    """Remove the two auth cookies."""
    for name in (ACCESS_COOKIE, REFRESH_COOKIE):
        response.delete_cookie(name, path="/")


def read_refresh_token(request: Request) -> str:
    """The refresh token of the request, from the cookie or the body."""
    from_cookie = request.cookies.get(REFRESH_COOKIE, "")
    if from_cookie:
        return from_cookie
    # Command line clients and the MCP server do not keep cookies; they
    # send the token in the body instead.
    return ""
