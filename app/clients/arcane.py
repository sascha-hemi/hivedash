"""Read-only client for the Arcane API (getarcane.app).

Auth: an API key (Settings -> API keys) sent as `X-Api-Key`; listing needs the key's
      `containers:list` permission.
List:  GET /api/agents?limit=-1, then per environment GET /api/agents/{id}/containers?limit=-1

Arcane 3.0 renamed the route prefix from /api/environments to /api/agents with no alias, so the
prefix is probed once (new first) and remembered - the JSON is the same either way. Stopped
containers are always part of the list; Arcane's own and explicitly hidden containers are left
out by Arcane itself.

Written against the published source/docs of Arcane 3.2 (and 2.17 for the old prefix), not
against a live instance.
"""
from __future__ import annotations

import logging

import httpx

from app.clients.containers import Container, ContainerListing, container_from_docker_json, host_of

logger = logging.getLogger("dashboard.containers")

# the built-in environment for the Docker host Arcane itself runs on
_LOCAL_ENVIRONMENT_ID = "0"


class ArcaneClient:
    source = "arcane"
    _PREFIXES = ("/api/agents", "/api/environments")

    def __init__(self, base_url: str, api_key: str, verify_ssl: bool = True, timeout: float = 10.0):
        self.base_url = base_url
        self.api_key = api_key
        self.verify_ssl = verify_ssl
        self.timeout = timeout
        self._prefix: str | None = None

    async def _list_environments(self, client: httpx.AsyncClient) -> list[dict]:
        prefixes = (self._prefix,) if self._prefix else self._PREFIXES
        resp = None
        for prefix in prefixes:
            resp = await client.get(f"{self.base_url}{prefix}", params={"limit": -1})
            if resp.status_code == 404 and self._prefix is None:
                continue  # the other generation's path - try the next one
            resp.raise_for_status()
            self._prefix = prefix
            return resp.json().get("data") or []
        assert resp is not None
        resp.raise_for_status()
        return []

    def _environment_host(self, env: dict) -> str | None:
        """Where this environment's Docker host is reachable. The local environment is the host
        Arcane runs on, i.e. the address Arcane itself was configured with here."""
        if str(env.get("id")) == _LOCAL_ENVIRONMENT_ID:
            return host_of(self.base_url)
        agent = env.get("agentHost") or {}
        return host_of(env.get("apiUrl")) or agent.get("publicIp") or agent.get("hostname") or None

    async def poll(self) -> ContainerListing:
        containers: list[Container] = []
        incomplete: set[str] = set()
        headers = {"X-Api-Key": self.api_key}
        async with httpx.AsyncClient(verify=self.verify_ssl, timeout=self.timeout, headers=headers) as client:
            for env in await self._list_environments(client):
                env_id = str(env.get("id", ""))
                if not env_id or env.get("enabled") is False:
                    continue
                env_name = env.get("name") or ("Local Docker" if env_id == _LOCAL_ENVIRONMENT_ID else env_id)
                # an agent that isn't connected can't answer - skip the request, keep its data
                if env.get("status") in ("offline", "error"):
                    incomplete.add(env_id)
                    continue
                try:
                    resp = await client.get(
                        f"{self.base_url}{self._prefix}/{env_id}/containers", params={"limit": -1}
                    )
                    resp.raise_for_status()
                    items = resp.json().get("data") or []
                except (httpx.HTTPError, ValueError) as exc:
                    logger.warning("Arcane: failed to list containers of %s: %s", env_name, exc)
                    incomplete.add(env_id)
                    continue
                host = self._environment_host(env)
                for item in items:
                    container = container_from_docker_json(
                        item, source=self.source, environment_id=env_id, environment_name=env_name, host=host
                    )
                    if container is not None:
                        containers.append(container)
        return ContainerListing(containers=containers, incomplete_environments=incomplete)
