"""Docker containers, as reported by a container manager (Portainer, Arcane).

Neither tool is talked to as "Docker" directly - each groups containers into *environments* (one
per Docker host it manages), which is exactly the level HiveDash needs: an environment's address
is what ties its containers to the Proxmox guest that host runs as (see app/containers_view.py).

Both clients return the same plain dataclasses, independent of FastAPI and of each other, like
app/clients/npm.py and app/clients/proxmox.py.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx

logger = logging.getLogger("dashboard.containers")


@dataclass
class Container:
    source: str  # "portainer" | "arcane"
    environment_id: str
    environment_name: str
    # Address (IP or hostname) of the Docker host this environment runs on, None if unknown.
    host: str | None
    name: str
    image: str
    state: str  # running / exited / paused / ...
    status: str  # Docker's human-readable line, e.g. "Up 3 hours"
    ports: list[int] = field(default_factory=list)  # ports published on the host
    ip_addresses: list[str] = field(default_factory=list)  # addresses inside Docker networks


@dataclass
class ContainerListing:
    """One poll's result for one source. `incomplete_environments` are environments whose
    container list could not be read this time - their containers are missing from
    `containers`, which must not be mistaken for "removed" (same idea as
    app.clients.proxmox.GuestListing.incomplete_nodes)."""

    containers: list[Container]
    incomplete_environments: set[str] = field(default_factory=set)


def host_of(url: str | None) -> str | None:
    """The host part of a URL-ish string ("tcp://10.0.0.5:9001", "https://docker.lan",
    "10.0.0.5:2375"). None for anything without one - notably a local socket
    ("unix:///var/run/docker.sock"), where the caller falls back to the manager's own address."""
    if not url:
        return None
    value = url.strip()
    if value.startswith(("unix:", "npipe:")):
        return None
    if "://" not in value:
        value = "//" + value
    try:
        host = urlsplit(value).hostname
    except ValueError:
        return None
    if not host or host in ("localhost", "127.0.0.1", "::1"):
        return None
    return host


def _published_ports(raw_ports: list | None) -> list[int]:
    ports: set[int] = set()
    for port in raw_ports or []:
        if not isinstance(port, dict):
            continue
        public = port.get("PublicPort", port.get("publicPort"))
        if isinstance(public, int) and public > 0:
            ports.add(public)
    return sorted(ports)


def _network_ips(network_settings: dict | None) -> list[str]:
    networks = (network_settings or {}).get("Networks") or (network_settings or {}).get("networks") or {}
    ips = []
    for network in networks.values():
        if isinstance(network, dict):
            ip = network.get("IPAddress") or network.get("ipAddress") or ""
            if ip:
                ips.append(ip)
    return ips


def _clean_name(names) -> str:
    """Docker reports names with a leading slash ("/plex")."""
    if isinstance(names, str):
        return names.lstrip("/")
    for name in names or []:
        if name:
            return str(name).lstrip("/")
    return ""


def container_from_docker_json(
    item: dict, *, source: str, environment_id: str, environment_name: str, host: str | None
) -> Container | None:
    """Builds a Container from a Docker Engine API "container summary" object - the shape both
    managers pass through, in Docker's PascalCase or re-keyed to camelCase."""
    def pick(*keys, default=""):
        for key in keys:
            if item.get(key) not in (None, ""):
                return item[key]
        return default

    name = _clean_name(pick("Names", "names", "Name", "name", default=[]))
    if not name:
        return None
    return Container(
        source=source,
        environment_id=environment_id,
        environment_name=environment_name,
        host=host,
        name=name,
        image=str(pick("Image", "image")),
        state=str(pick("State", "state", default="unknown")).lower(),
        status=str(pick("Status", "status")),
        ports=_published_ports(pick("Ports", "ports", default=[])),
        ip_addresses=_network_ips(pick("NetworkSettings", "networkSettings", default={})),
    )


class PortainerClient:
    """Read-only client for the Portainer API.

    Auth: an access token (My account -> Access tokens) sent as `X-API-Key`.
    List:  GET /api/endpoints, then per endpoint the proxied Docker API:
           GET /api/endpoints/{id}/docker/containers/json?all=true
    """

    source = "portainer"
    # Portainer's endpoint types: 1 = Docker (socket/TCP), 2 = Docker via agent, 4 = Edge agent.
    # Everything else (Kubernetes, Azure ACI) has no Docker container list to proxy.
    _DOCKER_ENDPOINT_TYPES = {1, 2, 4}

    def __init__(self, base_url: str, api_key: str, verify_ssl: bool = True, timeout: float = 10.0):
        self.base_url = base_url
        self.api_key = api_key
        self.verify_ssl = verify_ssl
        self.timeout = timeout

    async def poll(self) -> ContainerListing:
        containers: list[Container] = []
        incomplete: set[str] = set()
        own_host = host_of(self.base_url)
        headers = {"X-API-Key": self.api_key}
        async with httpx.AsyncClient(verify=self.verify_ssl, timeout=self.timeout, headers=headers) as client:
            resp = await client.get(f"{self.base_url}/api/endpoints")
            resp.raise_for_status()
            for endpoint in resp.json():
                if endpoint.get("Type") not in self._DOCKER_ENDPOINT_TYPES:
                    continue
                env_id = str(endpoint["Id"])
                env_name = endpoint.get("Name") or env_id
                # PublicURL is what an admin sets precisely to say "this is where the published
                # ports are reachable"; the endpoint URL is the next best thing; a local socket
                # means Portainer runs on that very Docker host.
                host = host_of(endpoint.get("PublicURL")) or host_of(endpoint.get("URL")) or own_host
                try:
                    resp = await client.get(
                        f"{self.base_url}/api/endpoints/{env_id}/docker/containers/json",
                        params={"all": "true"},
                    )
                    resp.raise_for_status()
                    items = resp.json()
                except (httpx.HTTPError, ValueError) as exc:
                    logger.warning("Portainer: failed to list containers of %s: %s", env_name, exc)
                    incomplete.add(env_id)
                    continue
                for item in items:
                    container = container_from_docker_json(
                        item, source=self.source, environment_id=env_id, environment_name=env_name, host=host
                    )
                    if container is not None:
                        containers.append(container)
        return ContainerListing(containers=containers, incomplete_environments=incomplete)
