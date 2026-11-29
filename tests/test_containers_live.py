"""PortainerClient/ArcaneClient against tests/fake_backend.py's handler, plus the storage round
trip (app.db.repository.replace_containers) against a temp SQLite DB."""
import asyncio
import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

TMP_DB = tempfile.NamedTemporaryFile(suffix=".db", delete=False).name
os.environ["DATABASE_PATH"] = TMP_DB

from fake_backend import FakeHandler  # noqa: E402

from app.clients.arcane import ArcaneClient  # noqa: E402
from app.clients.containers import PortainerClient  # noqa: E402
from app.db import repository  # noqa: E402
from app.db.engine import get_sessionmaker, init_models  # noqa: E402

seen_headers: dict[str, str] = {}


class RecordingHandler(FakeHandler):
    def do_GET(self):
        seen_headers[self.path.split("?")[0]] = self.headers.get("X-Api-Key", "")
        super().do_GET()


class OldArcaneHandler(BaseHTTPRequestHandler):
    """An Arcane 2.x instance: only the /api/environments prefix exists, one agent is offline
    and one environment's container list errors out."""

    def log_message(self, *args):
        pass

    def _json(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/api/environments":
            self._json({"success": True, "data": [
                {"id": "0", "name": "Local Docker", "apiUrl": "", "status": "online", "enabled": True},
                {"id": "3", "name": "nas", "apiUrl": "http://10.0.0.99:3553", "status": "offline", "enabled": True},
                {"id": "4", "name": "broken", "apiUrl": "http://10.0.0.98:3553", "status": "online", "enabled": True},
                {"id": "5", "name": "disabled", "apiUrl": "http://10.0.0.97:3553", "status": "online", "enabled": False},
            ]})
        elif path == "/api/environments/0/containers":
            self._json({"success": True, "data": [{"names": ["whoami"], "image": "traefik/whoami", "state": "running", "status": "Up"}]})
        elif path == "/api/environments/4/containers":
            self._json({"detail": "boom"}, 500)
        else:
            self._json({"detail": "not found"}, 404)


def serve(handler):
    server = HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


async def main():
    server, base = serve(RecordingHandler)

    # --- Portainer ---
    listing = await PortainerClient(base, "ptr_secret", verify_ssl=False).poll()
    assert seen_headers["/api/endpoints"] == "ptr_secret", "API key sent as X-API-Key"
    assert [c.name for c in listing.containers] == ["karakeep-web", "karakeep-meilisearch", "karakeep-chrome"]
    web = listing.containers[0]
    assert (web.source, web.environment_name, web.host) == ("portainer", "karakeep-docker", "10.0.0.5")
    assert web.ports == [3000] and web.ip_addresses == ["172.20.0.2"]
    assert listing.containers[2].state == "exited", "stopped containers are included"
    assert listing.incomplete_environments == set()

    # --- Arcane 3.x (/api/agents) ---
    arcane = ArcaneClient(base, "arc_secret", verify_ssl=False)
    listing = await arcane.poll()
    assert seen_headers["/api/agents"] == "arc_secret"
    by_env = {}
    for c in listing.containers:
        by_env.setdefault(c.environment_name, []).append(c)
    assert [c.name for c in by_env["authentik-docker"]] == ["authentik_server", "authentik_worker", "authentik_postgres"]
    assert by_env["authentik-docker"][0].host == "authentik-vm", "remote agent: host from its apiUrl"
    assert by_env["authentik-docker"][0].ports == [9000]
    assert by_env["Local Docker"][0].host == "127.0.0.1" or by_env["Local Docker"][0].host is None, \
        "local environment: the address Arcane itself is configured with"
    server.shutdown()

    # --- Arcane 2.x (/api/environments), with an offline agent and a failing environment ---
    old_server, old_base = serve(OldArcaneHandler)
    old = ArcaneClient(old_base, "arc_secret", verify_ssl=False)
    listing = await old.poll()
    assert old._prefix == "/api/environments", "falls back to the pre-3.0 route prefix"
    assert [c.name for c in listing.containers] == ["whoami"]
    assert listing.incomplete_environments == {"3", "4"}, "offline agent + failed list; disabled one ignored"
    old_server.shutdown()

    # --- storage: replace per source, but keep what an unreadable environment last reported ---
    await init_models()
    sessionmaker = get_sessionmaker()
    from app.clients.containers import Container

    def c(name, env="1", source="portainer"):
        return Container(source=source, environment_id=env, environment_name=f"env{env}", host="10.0.0.5",
                         name=name, image="i", state="running", status="Up", ports=[80], ip_addresses=[])

    async with sessionmaker() as session:
        await repository.replace_containers(session, "portainer", [c("a"), c("b"), c("x", env="2")])
        await repository.replace_containers(session, "arcane", [c("z", source="arcane")])
        assert {x.name for x in await repository.load_containers(session)} == {"a", "b", "x", "z"}

        # next Portainer poll: "b" is gone, environment 2 could not be read
        await repository.replace_containers(session, "portainer", [c("a")], incomplete_environments={"2"})
        loaded = await repository.load_containers(session)
        assert {x.name for x in loaded} == {"a", "x", "z"}, "b removed; env 2 kept; arcane untouched"
        assert next(x for x in loaded if x.name == "a").ports == [80]

        # Portainer was removed from the configuration
        await repository.delete_containers_of_other_sources(session, {"arcane"})
        assert {x.name for x in await repository.load_containers(session)} == {"z"}

    os.remove(TMP_DB)
    print("All containers_live tests passed.")


asyncio.run(main())
