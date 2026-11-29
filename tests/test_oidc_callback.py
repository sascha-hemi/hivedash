"""Regression test for the OIDC callback: the login cookie it sets must survive the response.

Starlette's SessionMiddleware (which carries Authlib's state/nonce across the redirect to the
provider) used to share the cookie name "session" with the app's own login cookie. Authlib empties
that middleware session in the callback, the middleware then appends a "delete my cookie" header
*after* the login cookie was set - and the browser dropped the login it had just been given.

Only Authlib's two network-facing calls are replaced; the middleware, the callback route and the
session handling run for real over an in-process ASGI transport against a temp-file SQLite DB.
"""
import asyncio
import os
import sys
import tempfile
from http.cookies import SimpleCookie
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

TMP_DB = tempfile.NamedTemporaryFile(suffix=".db", delete=False).name
os.environ["DATABASE_PATH"] = TMP_DB
os.environ["COOKIE_SECURE"] = "auto"
os.environ["COOKIE_SECRET"] = "test-secret-for-the-oidc-state-cookie"
os.environ["OIDC_ISSUER"] = "https://idp.test.invalid/application/o/hivedash"
os.environ["OIDC_CLIENT_ID"] = "hivedash"
os.environ["OIDC_CLIENT_SECRET"] = "not-a-real-secret"
os.environ["PUBLIC_BASE_URL"] = "https://dash.test.invalid"

import httpx  # noqa: E402
from fastapi.responses import RedirectResponse  # noqa: E402

from app.auth.oidc import oauth  # noqa: E402
from app.db.engine import init_models  # noqa: E402
from app.main import app  # noqa: E402

STATE_KEY = "_state_oidc_abc123"


async def fake_authorize_redirect(request, redirect_uri, **kwargs):
    # What Authlib does here: park state/nonce in the middleware session, send the browser away.
    request.session[STATE_KEY] = {"data": {"nonce": "n", "redirect_uri": redirect_uri}}
    return RedirectResponse(url="https://idp.test.invalid/authorize?state=abc123")


async def fake_authorize_access_token(request, **kwargs):
    # What Authlib does here: take the state back out (leaving the middleware session empty),
    # exchange the code, return the validated ID token claims.
    assert request.session.pop(STATE_KEY, None) is not None, "state cookie did not come back"
    return {
        "access_token": "at",
        "userinfo": {"sub": "authentik-user-1", "email": "Sso.User@Test.Local", "name": "SSO User"},
    }


def set_cookies(response: httpx.Response) -> list[SimpleCookie]:
    return [SimpleCookie(raw) for raw in response.headers.get_list("set-cookie")]


def named(cookies: list[SimpleCookie], name: str) -> list:
    return [c[name] for c in cookies if name in c]


async def main():
    await init_models()
    oauth.oidc.authorize_redirect = fake_authorize_redirect
    oauth.oidc.authorize_access_token = fake_authorize_access_token

    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="https://test") as client:
        resp = await client.get("/api/auth/oidc/login")
        assert resp.status_code in (302, 307), resp.text
        # The handshake state must live in its own cookie, never in the login cookie's name.
        assert not named(set_cookies(resp), "session"), resp.headers.get_list("set-cookie")
        state_cookies = named(set_cookies(resp), "oidc_state")
        assert len(state_cookies) == 1, resp.headers.get_list("set-cookie")
        # The way back from the provider is a cross-site top-level navigation: Lax lets it through.
        assert state_cookies[0]["samesite"].lower() == "lax"
        assert state_cookies[0]["httponly"]

        resp = await client.get("/api/auth/oidc/callback?code=c&state=abc123")
        assert resp.status_code in (302, 307), resp.text
        assert resp.headers["location"] == "/", resp.headers["location"]

        cookies = set_cookies(resp)
        session_cookies = named(cookies, "session")
        # Exactly one "session" cookie, and it is the login - not a deletion that follows it.
        assert len(session_cookies) == 1, resp.headers.get_list("set-cookie")
        login_cookie = session_cookies[0]
        assert login_cookie.value and login_cookie.value != "null"
        assert "1970" not in login_cookie["expires"]
        assert int(login_cookie["max-age"]) > 0
        for raw in resp.headers.get_list("set-cookie"):
            assert not (raw.startswith("session=") and "1970" in raw), raw
        assert len(named(cookies, "csrf_token")) == 1
        # PUBLIC_BASE_URL is https here, so COOKIE_SECURE=auto marks the login cookie Secure.
        assert login_cookie["secure"]

        # The spent handshake cookie is cleared - under its own name.
        cleared = named(cookies, "oidc_state")
        assert len(cleared) == 1 and "1970" in cleared[0]["expires"], resp.headers.get_list("set-cookie")

        # The same client (cookie jar applied in header order, like a browser) is now logged in.
        resp = await client.get("/api/auth/me")
        assert resp.status_code == 200, resp.text
        assert resp.json()["email"] == "sso.user@test.local", resp.json()

    # And explicitly with nothing but that one cookie.
    async with httpx.AsyncClient(
        transport=transport, base_url="https://test", cookies={"session": login_cookie.value}
    ) as fresh:
        resp = await fresh.get("/api/auth/me")
        assert resp.status_code == 200, resp.text

    # A failed handshake ends on the login page and sets no login cookie.
    async def failing_access_token(request, **kwargs):
        raise RuntimeError("mismatching_state")

    oauth.oidc.authorize_access_token = failing_access_token
    async with httpx.AsyncClient(transport=transport, base_url="https://test") as client:
        resp = await client.get("/api/auth/oidc/callback?code=c&state=nope")
        assert resp.headers["location"] == "/login?error=sso", resp.headers["location"]
        assert not named(set_cookies(resp), "session")

    print("test_oidc_callback: OK")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    finally:
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(TMP_DB + suffix)
            except FileNotFoundError:
                pass
