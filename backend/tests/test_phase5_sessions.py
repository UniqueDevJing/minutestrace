"""Phase 5 · 会话：轮换、复用检测与即时失效。

Four claims, each of them testable:

* the **credential is not a JavaScript value** -- it travels in an
  httpOnly cookie, so a script cannot read it;
* a **logout is immediate** -- the access token of a revoked session is
  refused even though its signature is still valid;
* a **refresh token is single use** -- every refresh rotates it;
* a **replayed refresh token kills the whole login** -- the token was
  copied, and we cannot tell which copy is the thief's.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.database import SessionLocal
from app.models import AuditLog
from sqlalchemy import select


def _login(client: TestClient, username: str = "demo", password: str = "demo123456"):
    response = client.post("/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.json()
    return response


def _cookie(response, name: str) -> str:
    return response.headers["set-cookie"]


# ---------------------------------------------------------------------------
# the transport
# ---------------------------------------------------------------------------


def test_the_credential_travels_in_an_httponly_cookie(client: TestClient):
    response = _login(client)
    cookies = response.headers.get_list("set-cookie")
    assert cookies, "登录必须下发认证 Cookie"

    access = next(c for c in cookies if c.startswith("mt_access="))
    refresh = next(c for c in cookies if c.startswith("mt_refresh="))
    assert "HttpOnly" in access
    assert "HttpOnly" in refresh
    assert "SameSite=lax" in access
    assert "Path=/" in access
    # The body still carries the token for the clients that cannot keep
    # cookies (the MCP server, the command line tools).
    assert response.json()["token"]
    assert response.json()["refresh_token"]


def test_a_request_without_a_credential_is_refused(client: TestClient):
    assert client.get("/dashboard").status_code == 401


def test_the_cookie_authenticates_the_request(client: TestClient):
    _login(client)
    # No Authorization header: the cookie alone has to be enough.
    assert client.get("/dashboard").status_code == 200


# ---------------------------------------------------------------------------
# the immediate logout
# ---------------------------------------------------------------------------


def test_a_logout_invalidates_the_access_token_at_once(client: TestClient):
    _login(client)
    assert client.get("/dashboard").status_code == 200

    assert client.post("/auth/logout").status_code == 200
    # The cookie is gone and the server refuses the session.
    assert client.get("/dashboard").status_code == 401


def test_a_revoked_session_is_refused_even_with_a_valid_signature(client: TestClient):
    """The signature is still good; the session is not.

    This is the difference between a stateless token and a session: the
    server can take the credential back.
    """
    response = _login(client)
    token = response.json()["token"]

    assert client.get("/dashboard", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    client.post("/auth/logout")
    assert client.get("/dashboard", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_the_logout_is_written_to_the_audit_trail(client: TestClient):
    _login(client)
    client.post("/auth/logout")
    with SessionLocal() as db:
        entries = list(
            db.scalars(
                select(AuditLog)
                .where(AuditLog.action == "auth.logout")
                .order_by(AuditLog.id.desc())
            )
        )
    assert entries


# ---------------------------------------------------------------------------
# the rotation
# ---------------------------------------------------------------------------


def test_the_refresh_token_rotates(client: TestClient):
    login = _login(client)
    first = login.json()["refresh_token"]

    refreshed = client.post("/auth/refresh")
    assert refreshed.status_code == 200, refreshed.json()
    second = refreshed.json()["refresh_token"]
    assert second != first
    # The old one is retired.
    assert client.post("/auth/refresh", headers={"Cookie": f"mt_refresh={first}"}).status_code == 401


def test_the_replayed_refresh_token_revokes_the_whole_login(client: TestClient):
    """A refresh token that was already exchanged means it was copied."""
    login = _login(client)
    first = login.json()["refresh_token"]

    refreshed = client.post("/auth/refresh")
    assert refreshed.status_code == 200
    second = refreshed.json()["refresh_token"]

    # The thief presents the retired token.
    replay = client.post("/auth/refresh", headers={"Cookie": f"mt_refresh={first}"})
    assert replay.status_code == 401
    assert "注销" in replay.json()["detail"]

    # The honest client is logged out as well -- we cannot tell which
    # copy was the thief's, so the whole family goes.
    assert client.post("/auth/refresh", headers={"Cookie": f"mt_refresh={second}"}).status_code == 401
    assert client.get("/dashboard").status_code == 401


def test_the_reuse_is_written_to_the_audit_trail(client: TestClient):
    login = _login(client)
    first = login.json()["refresh_token"]
    client.post("/auth/refresh")
    client.post("/auth/refresh", headers={"Cookie": f"mt_refresh={first}"})
    with SessionLocal() as db:
        entries = list(
            db.scalars(
                select(AuditLog)
                .where(AuditLog.action == "auth.refresh", AuditLog.outcome == "denied")
                .order_by(AuditLog.id.desc())
            )
        )
    assert entries


def test_a_refresh_without_a_credential_is_refused(client: TestClient):
    assert client.post("/auth/refresh").status_code == 401


# ---------------------------------------------------------------------------
# the sessions
# ---------------------------------------------------------------------------


def test_the_caller_can_see_its_own_sessions(client: TestClient):
    _login(client)
    response = client.get("/auth/sessions")
    assert response.status_code == 200
    items = response.json()["items"]
    assert items
    assert any(item["current"] for item in items)


def test_one_session_can_be_revoked(client: TestClient):
    """A second login is a second session -- and it can be revoked on its own."""
    _login(client)
    _login(client)
    items = client.get("/auth/sessions").json()["items"]
    assert len(items) >= 2
    target = next(item for item in items if not item["current"])
    assert client.delete(f"/auth/sessions/{target['id']}").status_code == 200
    remaining = client.get("/auth/sessions").json()["items"]
    assert target["id"] not in {item["id"] for item in remaining}
    # The current session still works.
    assert client.get("/dashboard").status_code == 200


def test_a_session_of_another_user_cannot_be_revoked(client: TestClient):
    """The revocation is object level: another account's session is not found."""
    _login(client, "demo")
    items = client.get("/auth/sessions").json()["items"]
    target = items[0]["id"]
    # A different account may not revoke it.
    other = client.post("/auth/login", json={"username": "admin", "password": "demo123456"})
    assert other.status_code == 200
    assert client.delete(f"/auth/sessions/{target}").status_code == 404
