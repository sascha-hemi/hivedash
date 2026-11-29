"""Login/session hardening, driven through the real FastAPI app over an in-process ASGI
transport (same setup as test_auth.py), plus the two pure helpers behind it
(app.urlutil.normalize_url, app.auth.rate_limit.FailureLimiter)."""
import asyncio
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

TMP_DB = tempfile.NamedTemporaryFile(suffix=".db", delete=False).name
os.environ["DATABASE_PATH"] = TMP_DB
os.environ["COOKIE_SECURE"] = "auto"
os.environ["PUBLIC_BASE_URL"] = ""

import httpx  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from app.auth.rate_limit import FailureLimiter  # noqa: E402
from app.db import admin_repository, repository  # noqa: E402
from app.db.engine import get_sessionmaker, init_models  # noqa: E402
from app.db.models import Session as SessionModel  # noqa: E402
from app.main import app  # noqa: E402
from app.urlutil import normalize_url  # noqa: E402


def test_normalize_url():
    assert normalize_url(None) is None
    assert normalize_url("   ") is None
    # no scheme: would otherwise resolve relative to the dashboard's own address
    assert normalize_url("nas.lan:5000") == "http://nas.lan:5000"
    assert normalize_url(" 192.168.1.1 ") == "http://192.168.1.1"
    assert normalize_url("localhost:8080/admin") == "http://localhost:8080/admin"
    # a real scheme is kept exactly as typed
    assert normalize_url("https://plex.example.com/web") == "https://plex.example.com/web"
    assert normalize_url("ssh://host") == "ssh://host"
    assert normalize_url("mailto:me@example.com") == "mailto:me@example.com"
    assert normalize_url("/relative/path") == "/relative/path"
    for bad in ("javascript:alert(1)", "JavaScript://%0aalert(1)", "data:text/html,x", "a b", "x" * 3000):
        try:
            normalize_url(bad)
        except ValueError:
            continue
        raise AssertionError(f"should have been rejected: {bad[:40]}")


def test_failure_limiter():
    now = [1000.0]
    limiter = FailureLimiter(max_failures=3, window_seconds=60, clock=lambda: now[0])
    assert limiter.retry_after("a") == 0
    for _ in range(3):
        limiter.record_failure("a")
    assert limiter.retry_after("a") > 0, "blocked once the limit is reached"
    assert limiter.retry_after("b") == 0, "other keys are unaffected"
    now[0] += 61
    assert limiter.retry_after("a") == 0, "failures age out of the window"
    limiter.record_failure("a")
    limiter.reset("a")
    assert limiter.retry_after("a") == 0


async def _login(client, email, password):
    return await client.post("/api/auth/login", json={"email": email, "password": password})


async def main():
    await init_models()
    sessionmaker = get_sessionmaker()
    async with sessionmaker() as session:
        await repository.ensure_default_dashboard(session)  # normally done by the app's lifespan
        await admin_repository.create_user(
            session, email="admin@test.local", password="correct-horse",
            display_name=None, role="admin", dashboard_id=None,
        )

    transport = httpx.ASGITransport(app=app)

    # COOKIE_SECURE=auto: plain http -> the cookie must NOT be Secure (the browser would drop it
    # and login would silently never stick); https -> it must be.
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await _login(client, "admin@test.local", "correct-horse")
        assert resp.status_code == 200, resp.text
        assert "secure" not in resp.headers["set-cookie"].lower()
    async with httpx.AsyncClient(transport=transport, base_url="https://test") as client:
        resp = await _login(client, "admin@test.local", "correct-horse")
        assert resp.status_code == 200, resp.text
        assert "secure" in resp.headers["set-cookie"].lower()

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as admin:
        # email is matched case-insensitively
        resp = await _login(admin, "  Admin@Test.Local ", "correct-horse")
        assert resp.status_code == 200, resp.text
        csrf = {"X-CSRF-Token": admin.cookies["csrf_token"]}

        # security headers; API responses are never cacheable
        resp = await admin.get("/api/auth/me")
        assert resp.headers["x-content-type-options"] == "nosniff"
        assert resp.headers["cache-control"] == "no-store"

        # --- admin user management validation ---
        resp = await admin.post("/api/admin/users", json={"email": "not-an-email"}, headers=csrf)
        assert resp.status_code == 422, resp.text
        resp = await admin.post(
            "/api/admin/users", json={"email": "a@test.local", "password": "short"}, headers=csrf
        )
        assert resp.status_code == 422, resp.text
        resp = await admin.post(
            "/api/admin/users", json={"email": "a@test.local", "role": "superuser"}, headers=csrf
        )
        assert resp.status_code == 422, resp.text
        resp = await admin.post(
            "/api/admin/users", json={"email": "a@test.local", "dashboard_id": 9999}, headers=csrf
        )
        assert resp.status_code == 404, resp.text

        resp = await admin.post(
            "/api/admin/users",
            json={"email": "Member@Test.Local", "password": "member-pass-1", "display_name": " Mem "},
            headers=csrf,
        )
        assert resp.status_code == 201, resp.text
        member = resp.json()
        assert member["email"] == "member@test.local", "stored lowercased"
        assert member["display_name"] == "Mem"

        # same address in different case is still a duplicate
        resp = await admin.post("/api/admin/users", json={"email": "MEMBER@test.local"}, headers=csrf)
        assert resp.status_code == 409, resp.text
        # changing another account's email onto an existing one: a clean 409, not a 500
        resp = await admin.post("/api/admin/users", json={"email": "other@test.local"}, headers=csrf)
        other = resp.json()
        resp = await admin.patch(
            f"/api/admin/users/{other['id']}", json={"email": "member@test.local"}, headers=csrf
        )
        assert resp.status_code == 409, resp.text
        # an empty password must never be stored as a valid (empty) password
        resp = await admin.patch(f"/api/admin/users/{other['id']}", json={"password": ""}, headers=csrf)
        assert resp.status_code == 422, resp.text
        # display_name can be cleared again
        resp = await admin.patch(f"/api/admin/users/{member['id']}", json={"display_name": ""}, headers=csrf)
        assert resp.status_code == 200 and resp.json()["display_name"] is None, resp.text

        me = (await admin.get("/api/auth/me")).json()
        resp = await admin.delete(f"/api/admin/users/{me['id']}", headers=csrf)
        assert resp.status_code == 400, "an admin can't delete the account they're signed in with"

        # --- an admin password reset signs the user out everywhere ---
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as member_client:
            assert (await _login(member_client, "member@test.local", "member-pass-1")).status_code == 200
            assert (await member_client.get("/api/auth/me")).status_code == 200

            resp = await admin.patch(
                f"/api/admin/users/{member['id']}", json={"password": "member-pass-2"}, headers=csrf
            )
            assert resp.status_code == 200, resp.text
            assert (await member_client.get("/api/auth/me")).status_code == 401
            assert (await admin.get("/api/auth/me")).status_code == 200, "the admin's own session is untouched"

            # --- so does locking the account ---
            assert (await _login(member_client, "member@test.local", "member-pass-2")).status_code == 200
            resp = await admin.patch(f"/api/admin/users/{member['id']}", json={"is_active": False}, headers=csrf)
            assert resp.status_code == 200, resp.text
            assert (await member_client.get("/api/auth/me")).status_code == 401
            await admin.patch(f"/api/admin/users/{member['id']}", json={"is_active": True}, headers=csrf)

            # --- deleting a user removes their sessions. SQLite re-uses the freed id for the next
            # insert, so a session left behind would log the deleted person in as the NEW account.
            assert (await _login(member_client, "member@test.local", "member-pass-2")).status_code == 200
            await admin.delete(f"/api/admin/users/{other['id']}", headers=csrf)
            resp = await admin.delete(f"/api/admin/users/{member['id']}", headers=csrf)
            assert resp.status_code == 200, resp.text
            async with sessionmaker() as session:
                left = (
                    await session.execute(
                        select(func.count()).select_from(SessionModel).where(SessionModel.user_id == member["id"])
                    )
                ).scalar_one()
                assert left == 0, "sessions of a deleted user must be gone"
            resp = await admin.post(
                "/api/admin/users", json={"email": "successor@test.local", "role": "admin"}, headers=csrf
            )
            assert resp.status_code == 201, resp.text
            assert (await member_client.get("/api/auth/me")).status_code == 401

        # --- changing your own password ends your OTHER sessions, keeps this one ---
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as second_device:
            assert (await _login(second_device, "admin@test.local", "correct-horse")).status_code == 200
            resp = await admin.patch(
                "/api/auth/me",
                json={"current_password": "correct-horse", "new_password": "short"},
                headers=csrf,
            )
            assert resp.status_code == 422, resp.text
            resp = await admin.patch(
                "/api/auth/me",
                json={"current_password": "correct-horse", "new_password": "brand-new-pass"},
                headers=csrf,
            )
            assert resp.status_code == 200, resp.text
            assert (await admin.get("/api/auth/me")).status_code == 200
            assert (await second_device.get("/api/auth/me")).status_code == 401

        # --- links are normalized / script URLs rejected ---
        resp = await admin.post(
            "/api/admin/custom-services", json={"name": "Router", "url": "192.168.1.1"}, headers=csrf
        )
        assert resp.status_code == 201 and resp.json()["url"] == "http://192.168.1.1", resp.text
        service_id = resp.json()["id"]
        resp = await admin.patch(
            f"/api/admin/custom-services/{service_id}", json={"url": "javascript:alert(1)"}, headers=csrf
        )
        assert resp.status_code == 422, resp.text
        resp = await admin.post("/api/admin/custom-services", json={"name": "   "}, headers=csrf)
        assert resp.status_code == 422, "a blank name is rejected"

        # --- attaching something that doesn't exist is a 404, not a dangling row ---
        dashboards = (await admin.get("/api/admin/dashboards")).json()
        dash_id = dashboards[0]["id"]
        resp = await admin.post(
            f"/api/admin/dashboards/{dash_id}/items", json={"kind": "guest", "id": 4242}, headers=csrf
        )
        assert resp.status_code == 404, resp.text
        resp = await admin.post(
            "/api/admin/dashboards/4242/items", json={"kind": "custom_service", "id": service_id}, headers=csrf
        )
        assert resp.status_code == 404, resp.text
        # an item can only be edited through the dashboard it belongs to
        items = (await admin.get(f"/api/admin/dashboards/{dash_id}/items")).json()
        resp = await admin.post("/api/admin/dashboards", json={"name": "Second"}, headers=csrf)
        second_id = resp.json()["id"]
        resp = await admin.patch(
            f"/api/admin/dashboards/{second_id}/items",
            json=[{"item_id": items[0]["item_id"], "visible": False}],
            headers=csrf,
        )
        assert resp.status_code == 404, resp.text

    # --- brute-force brake: the 6th attempt within the window is refused outright, even with
    # the right password ---
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        for _ in range(5):
            assert (await _login(client, "admin@test.local", "nope")).status_code == 401
        resp = await _login(client, "admin@test.local", "brand-new-pass")
        assert resp.status_code == 429, resp.text
        assert int(resp.headers["retry-after"]) > 0

    os.remove(TMP_DB)
    print("All security tests passed.")


test_normalize_url()
test_failure_limiter()
asyncio.run(main())
