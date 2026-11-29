from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response
from starlette.middleware.sessions import SessionMiddleware
from starlette.websockets import WebSocketState
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import get_current_user, get_current_user_ws
from app.auth.bootstrap import ensure_bootstrap_admin
from app.auth.routes import router as auth_router
from app.clients.arcane import ArcaneClient
from app.clients.containers import PortainerClient
from app.clients.npm import NpmClient
from app.clients.proxmox import ProxmoxClient
from app.config import settings
from app.containers_view import attach_containers
from app.dashboard_view import apply_dashboard_overrides
from app.db import admin_repository
from app.db import repository
from app.db.engine import get_db_session, get_sessionmaker, init_models
from app.db.models import User
from app.merge import build_dashboard
from app.routers.admin import router as admin_router
from app.spa_static import SPAStaticFiles
from app.version_check import fetch_latest_release, is_update_available

# Repo root in dev (this file is app/main.py); the same relative layout is preserved in the
# Docker image, where the Dockerfile COPYs CHANGELOG.md next to the app/ directory under /srv.
CHANGELOG_PATH = Path(__file__).resolve().parent.parent / "CHANGELOG.md"
VERSION_CHECK_INTERVAL_SECONDS = 6 * 3600
HOUSEKEEPING_INTERVAL_SECONDS = 3600

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("dashboard")

npm_client = (
    NpmClient(settings.npm_url, settings.npm_email, settings.npm_password, settings.npm_verify_ssl, settings.request_timeout_seconds)
    if settings.npm_enabled
    else None
)
proxmox_client = (
    ProxmoxClient(settings.proxmox_url, settings.proxmox_token_id, settings.proxmox_token_secret, settings.proxmox_verify_ssl, settings.request_timeout_seconds)
    if settings.proxmox_enabled
    else None
)

# Container managers - both optional, both usable side by side. Each is polled on its own and
# keeps its own error state, so one being down never hides the other's containers.
container_clients: dict[str, PortainerClient | ArcaneClient] = {}
if settings.portainer_enabled:
    container_clients["portainer"] = PortainerClient(
        settings.portainer_url, settings.portainer_api_key, settings.portainer_verify_ssl, settings.request_timeout_seconds
    )
if settings.arcane_enabled:
    container_clients["arcane"] = ArcaneClient(
        settings.arcane_url, settings.arcane_api_key, settings.arcane_verify_ssl, settings.request_timeout_seconds
    )
CONTAINER_SOURCE_URLS = {"portainer": settings.portainer_url, "arcane": settings.arcane_url}

# Purely diagnostic now - dashboard content itself lives in the DB (see app/db/repository.py),
# not here, so a process restart doesn't lose it.
state: dict = {
    "npm_error": "not polled yet" if npm_client else "NPM not configured",
    "proxmox_error": "not polled yet" if proxmox_client else "Proxmox not configured",
    # None for a source that isn't configured at all - unlike NPM/Proxmox these are optional
    # extras, so "not set up" is the normal case and nothing to report.
    "portainer_error": "not polled yet" if "portainer" in container_clients else None,
    "arcane_error": "not polled yet" if "arcane" in container_clients else None,
    "generated_at": None,
}

# Update-check result cache (see app/version_check.py) - refreshed on its own slow timer, never
# on-demand per request, so a page load never waits on (or triggers) a GitHub API call.
version_state: dict = {
    "latest": None,
    "latest_url": None,
    "update_available": None,
    "checked_at": None,
}


class DashboardConnectionManager:
    """Tracks live /api/ws/dashboard connections so a completed poll can push updates instead of
    every client having to keep re-polling on a timer.

    Different users can be resolved to different dashboards (own tile_size/categories/curation),
    so a push is never one shared payload - each connected socket's own view is recomputed and
    sent individually, same as a fresh GET /api/dashboard would for that user."""

    def __init__(self) -> None:
        self._connections: dict[WebSocket, int] = {}

    def connect(self, websocket: WebSocket, user_id: int) -> None:
        self._connections[websocket] = user_id

    def disconnect(self, websocket: WebSocket) -> None:
        self._connections.pop(websocket, None)

    async def broadcast(self) -> None:
        if not self._connections:
            return
        async with get_sessionmaker()() as session:
            for websocket, user_id in list(self._connections.items()):
                user = await session.get(User, user_id)
                if user is None or not user.is_active:
                    await self._drop(websocket)
                    continue
                try:
                    payload = await _build_dashboard_payload(session, user)
                    await websocket.send_json(payload)
                except Exception:  # noqa: BLE001 - a dead/misbehaving socket must never break the others
                    await self._drop(websocket)

    async def _drop(self, websocket: WebSocket) -> None:
        """Forget a socket AND close it. Merely forgetting it would leave the browser believing
        it's still connected - it would then wait forever for pushes that never come, without
        ever falling back to polling or reconnecting."""
        self.disconnect(websocket)
        try:
            await websocket.close(code=1011)
        except Exception:  # noqa: BLE001 - already gone is exactly what we wanted
            pass


ws_manager = DashboardConnectionManager()


async def _build_dashboard_payload(session: AsyncSession, user: User) -> dict:
    dashboard = await repository.resolve_dashboard_for_user(session, user)
    hosts = await repository.load_proxy_hosts(session)
    guests = await repository.load_guests(session)
    merged = build_dashboard(hosts, guests, state["npm_error"], state["proxmox_error"])
    merged = attach_containers(merged, guests, await repository.load_containers(session))

    items = await repository.load_resolved_dashboard_items(session, dashboard.id)
    categories = await repository.load_categories(session, dashboard.id)
    view = apply_dashboard_overrides(merged, items, categories)
    view["errors"] = {
        **view["errors"],
        "portainer": state["portainer_error"],
        "arcane": state["arcane_error"],
    }

    # Docker hosts that aren't a known Proxmox guest (bare metal, another hypervisor) have no
    # tile to hang their containers on, so they get their own section instead of being dropped.
    # Only on the default dashboard: that is the one that shows everything by definition, whereas
    # a custom dashboard is opt-in per item and these have no item to opt in.
    if dashboard.is_default and merged["docker_hosts"]:
        view["sections"].append(
            {
                "id": None,
                "name": "Docker",
                "readonly": True,
                "tiles": [
                    {
                        "type": "docker_host",
                        # negative: never collides with a real DashboardItem id, which the
                        # frontend uses as the tile's identity
                        "item_id": -(index + 1),
                        "category_id": None,
                        "name": host["name"],
                        "host": host["host"],
                        "source": host["source"],
                        "href": CONTAINER_SOURCE_URLS.get(host["source"]) or None,
                        "logo_url": None,
                        "containers": host["containers"],
                    }
                    for index, host in enumerate(merged["docker_hosts"])
                ],
            }
        )

    return {
        "generated_at": state["generated_at"],
        # the fallback HTTP-polling cadence a client falls back to if the websocket connection
        # can't be established/stays down - deliberately the faster (Proxmox) interval, since
        # that's what actually needs to feel live.
        "poll_interval_seconds": settings.proxmox_poll_interval_seconds,
        "dashboard": {"id": dashboard.id, "name": dashboard.name, "tile_size": dashboard.tile_size},
        **view,
    }


async def poll_npm_once() -> None:
    if not npm_client:
        state["npm_error"] = "NPM not configured"
        return
    try:
        hosts = await npm_client.list_proxy_hosts()
    except Exception as exc:  # noqa: BLE001
        # str(exc) can be "" for some httpx errors (e.g. ConnectTimeout) - falling back to the
        # exception's class name guarantees a non-empty message, since the frontend's error
        # banner only renders a truthy string and would otherwise silently show nothing at all.
        state["npm_error"] = str(exc) or type(exc).__name__
        logger.warning("NPM poll failed: %s", exc)
        return

    async with get_sessionmaker()() as session:
        await repository.upsert_proxy_hosts(session, hosts)
        await repository.ensure_default_dashboard_items(session)

    state["npm_error"] = None
    state["generated_at"] = datetime.now(timezone.utc).isoformat()
    logger.debug("NPM poll complete: %d hosts upserted", len(hosts))
    await ws_manager.broadcast()


async def poll_proxmox_once() -> None:
    if not proxmox_client:
        state["proxmox_error"] = "Proxmox not configured"
        return
    try:
        listing = await proxmox_client.poll()
    except Exception as exc:  # noqa: BLE001
        # See the matching comment in poll_npm_once() - never let an empty str(exc) result in
        # a silently-missing error banner on the dashboard.
        state["proxmox_error"] = str(exc) or type(exc).__name__
        logger.warning("Proxmox poll failed: %s", exc)
        return

    guests = listing.guests
    async with get_sessionmaker()() as session:
        await repository.upsert_guests(session, guests, listing.incomplete_nodes)
        await repository.ensure_default_dashboard_items(session)

    # A node that couldn't be read isn't a failed poll - everything else is fresh - but its
    # guests are showing last-known data, which the dashboard should say rather than hide.
    state["proxmox_error"] = (
        "node unreachable: " + ", ".join(sorted(listing.incomplete_nodes))
        if listing.incomplete_nodes
        else None
    )
    state["generated_at"] = datetime.now(timezone.utc).isoformat()
    logger.debug("Proxmox poll complete: %d guests upserted", len(guests))
    await ws_manager.broadcast()


async def poll_containers_once(source: str) -> None:
    client = container_clients[source]
    try:
        listing = await client.poll()
    except Exception as exc:  # noqa: BLE001
        # see poll_npm_once() on why the class name is the fallback
        state[f"{source}_error"] = str(exc) or type(exc).__name__
        logger.warning("%s poll failed: %s", source.capitalize(), exc)
        return

    async with get_sessionmaker()() as session:
        await repository.replace_containers(
            session, source, listing.containers, listing.incomplete_environments
        )

    state[f"{source}_error"] = (
        "environment unreachable: " + ", ".join(sorted(listing.incomplete_environments))
        if listing.incomplete_environments
        else None
    )
    state["generated_at"] = datetime.now(timezone.utc).isoformat()
    await ws_manager.broadcast()


async def containers_poll_loop(source: str) -> None:
    while True:
        try:
            await poll_containers_once(source)
        except Exception:  # noqa: BLE001
            logger.exception("Unexpected error in %s poll loop", source)
        await asyncio.sleep(settings.docker_poll_interval_seconds)


async def npm_poll_loop() -> None:
    while True:
        try:
            await poll_npm_once()
        except Exception:  # noqa: BLE001
            logger.exception("Unexpected error in NPM poll loop")
        await asyncio.sleep(settings.npm_poll_interval_seconds)


async def proxmox_poll_loop() -> None:
    while True:
        try:
            await poll_proxmox_once()
        except Exception:  # noqa: BLE001
            logger.exception("Unexpected error in Proxmox poll loop")
        await asyncio.sleep(settings.proxmox_poll_interval_seconds)


async def version_check_once() -> None:
    release = await fetch_latest_release()
    if release is None:
        return  # best-effort - leave the previous result (if any) in place rather than clear it
    version_state["latest"] = release["tag_name"]
    version_state["latest_url"] = release["html_url"]
    version_state["update_available"] = is_update_available(settings.version, release["tag_name"])
    version_state["checked_at"] = datetime.now(timezone.utc).isoformat()


async def version_check_loop() -> None:
    while True:
        try:
            await version_check_once()
        except Exception:  # noqa: BLE001
            logger.exception("Unexpected error in version-check loop")
        await asyncio.sleep(VERSION_CHECK_INTERVAL_SECONDS)


async def housekeeping_loop() -> None:
    """Expired sessions are already rejected at login-check time; this only stops their rows
    from piling up in the table forever."""
    while True:
        await asyncio.sleep(HOUSEKEEPING_INTERVAL_SECONDS)
        try:
            async with get_sessionmaker()() as session:
                await repository.delete_orphaned_rows(session)
        except Exception:  # noqa: BLE001
            logger.exception("Unexpected error in housekeeping loop")


@asynccontextmanager
async def lifespan(_: FastAPI):
    await init_models()
    async with get_sessionmaker()() as session:
        await ensure_bootstrap_admin(session)
        await repository.ensure_default_dashboard(session)
        await repository.delete_orphaned_rows(session)
        await repository.delete_containers_of_other_sources(session, container_clients)

    if not settings.cookie_secret:
        logger.warning(
            "COOKIE_SECRET is not set - using a random one for this run. Logins keep working, "
            "but an SSO login that is in progress during a restart has to be started again."
        )
    if not npm_client and not proxmox_client:
        logger.warning("Neither NPM nor Proxmox is configured - the dashboard will only show custom services.")

    tasks = [
        asyncio.create_task(npm_poll_loop()),
        asyncio.create_task(proxmox_poll_loop()),
        asyncio.create_task(version_check_loop()),
        asyncio.create_task(housekeeping_loop()),
        *(asyncio.create_task(containers_poll_loop(source)) for source in container_clients),
    ]
    yield
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


OIDC_STATE_COOKIE = "oidc_state"

app = FastAPI(title="HiveDash", lifespan=lifespan)

# Holds only the transient OIDC state/nonce during the login redirect round-trip - not the app's
# own login session, which is DB-backed (see app/auth/routes.py, app/db/models.Session).
# No hardcoded fallback secret: a value that's public in this repo would let anyone forge that cookie.
#
# session_cookie must NOT be the middleware's default "session": that is the login cookie's name
# (app/auth/routes.py). Authlib empties this middleware session in the OIDC callback, the
# middleware then appends a "delete my cookie" header after the login cookie was set, and with a
# shared name the browser throws away the login it was just given (tests/test_oidc_callback.py).
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.cookie_secret or secrets.token_urlsafe(32),
    session_cookie=OIDC_STATE_COOKIE,
    max_age=600,  # only has to outlive one trip to the identity provider and back
    same_site="lax",  # the way back from the provider is a cross-site top-level navigation
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    if request.url.path.startswith("/api/"):
        # API answers are per-user and change constantly - never let a browser or proxy reuse one
        response.headers.setdefault("Cache-Control", "no-store")
    return response


app.include_router(auth_router)
app.include_router(admin_router)


@app.get("/api/dashboard")
async def get_dashboard(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> JSONResponse:
    return JSONResponse(await _build_dashboard_payload(session, user))


@app.websocket("/api/ws/dashboard")
async def dashboard_ws(websocket: WebSocket) -> None:
    """Live push counterpart to GET /api/dashboard - same session cookie, same per-user resolved
    view. Sends one snapshot immediately on connect, then another every time a poll completes
    (see DashboardConnectionManager.broadcast(), called from poll_npm_once()/poll_proxmox_once()).
    Never expects an incoming message itself; receive_text() is only how Starlette surfaces the
    client disconnecting."""
    user = await get_current_user_ws(websocket)
    if user is None:
        await websocket.close(code=1008)  # policy violation - no valid session cookie
        return

    await websocket.accept()
    ws_manager.connect(websocket, user.id)
    try:
        async with get_sessionmaker()() as session:
            await websocket.send_json(await _build_dashboard_payload(session, user))
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        ws_manager.disconnect(websocket)
        if websocket.client_state != WebSocketState.DISCONNECTED:
            await websocket.close()


@app.get("/api/health")
async def health() -> dict:
    return {"status": "ok"}


@app.get("/api/version")
async def get_version() -> dict:
    """Unauthenticated like /api/health - version number isn't sensitive, and this is read by
    the account page for every logged-in user, not just admins."""
    return {"current": settings.version, **version_state}


@app.get("/api/changelog")
async def get_changelog() -> dict:
    try:
        markdown = CHANGELOG_PATH.read_text(encoding="utf-8")
    except OSError:
        markdown = ""
    return {"markdown": markdown}


@app.get("/api/logos/{logo_id}/image")
async def get_logo_image(
    logo_id: int,
    request: Request,
    _user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> Response:
    """Deliberately gated by get_current_user only (not require_admin) - any logged-in user
    needs to load tile images, not just admins. Never mounted on admin_router, which admin-gates
    every route registered on it, GETs included."""
    logo = await admin_repository.get_logo(session, logo_id)
    if logo is None:
        raise HTTPException(404, "no such logo")
    # A logo's bytes never change once stored (replacing one creates a new id), so the browser
    # may keep it - without this every tile image is fetched again on each page load.
    etag = '"' + hashlib.sha256(logo.data).hexdigest()[:32] + '"'
    headers = {
        "Cache-Control": "private, max-age=86400",
        "ETag": etag,
        # An SVG is a document that can carry script. Shown via <img> it's inert, but opened
        # directly as a page it would run with this site's login - the sandbox rules that out.
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
    }
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return Response(content=logo.data, media_type=logo.content_type, headers=headers)


app.mount("/", SPAStaticFiles(directory="app/static", html=True), name="static")
