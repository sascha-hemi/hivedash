"""Minimal async client for the Proxmox VE REST API.

Auth: header 'Authorization: PVEAPIToken=USER@REALM!TOKENID=SECRET' (no login step).
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field

import httpx

logger = logging.getLogger("dashboard.proxmox")


@dataclass
class Guest:
    vmid: int
    name: str
    node: str
    kind: str  # "qemu" or "lxc"
    status: str  # running / stopped / ...
    cpu: float | None
    mem: int | None
    maxmem: int | None
    ip_addresses: list[str]


@dataclass
class GuestListing:
    """One poll's result. `incomplete_nodes` names every node whose guest list could NOT be read
    this time (node offline, or its qemu/lxc list request failed) - the caller must not treat a
    guest on one of those nodes as "gone" just because it's missing from `guests` (see
    app.db.repository.upsert_guests, which skips pruning for them)."""

    guests: list[Guest]
    incomplete_nodes: set[str] = field(default_factory=set)


class ProxmoxClient:
    # IP addresses change rarely, but looking them up costs one extra request per running guest
    # (and a guest-agent round-trip for a VM) - far too much to repeat on every 5-second poll.
    # CPU/RAM/status still come fresh from the cheap per-node list calls every time.
    IP_CACHE_SECONDS = 60.0
    _IP_LOOKUP_CONCURRENCY = 8

    def __init__(self, base_url: str, token_id: str, token_secret: str, verify_ssl: bool = False, timeout: float = 10.0):
        self.base_url = base_url
        self.token_id = token_id
        self.token_secret = token_secret
        self.verify_ssl = verify_ssl
        self.timeout = timeout
        self._ip_cache: dict[tuple[str, int], tuple[float, list[str]]] = {}

    def _headers(self) -> dict:
        return {"Authorization": f"PVEAPIToken={self.token_id}={self.token_secret}"}

    async def _get(self, client: httpx.AsyncClient, path: str):
        resp = await client.get(f"{self.base_url}/api2/json{path}", headers=self._headers())
        resp.raise_for_status()
        return resp.json()["data"]

    async def _guest_ips(self, client: httpx.AsyncClient, node: str, vmid: int, kind: str) -> list[str]:
        """Best-effort IP lookup. Requires qemu-guest-agent for VMs; uses the
        interfaces endpoint for LXCs. Silently returns [] if unavailable."""
        try:
            if kind == "qemu":
                data = await self._get(client, f"/nodes/{node}/qemu/{vmid}/agent/network-get-interfaces")
                ips = []
                for iface in data.get("result", []):
                    for addr in iface.get("ip-addresses", []):
                        ip = addr.get("ip-address", "")
                        if addr.get("ip-address-type") == "ipv4" and not ip.startswith("127."):
                            ips.append(ip)
                return ips
            else:  # lxc
                data = await self._get(client, f"/nodes/{node}/lxc/{vmid}/interfaces")
                ips = []
                for iface in data:
                    inet = iface.get("inet", "")
                    ip = inet.split("/")[0] if inet else ""
                    if ip and not ip.startswith("127."):
                        ips.append(ip)
                return ips
        except Exception:  # noqa: BLE001 - best effort, never break the poll loop
            return []

    async def _cached_guest_ips(
        self, client: httpx.AsyncClient, limiter: asyncio.Semaphore, guest: Guest
    ) -> None:
        key = (guest.node, guest.vmid)
        cached = self._ip_cache.get(key)
        now = time.monotonic()
        if cached is not None and cached[0] > now:
            guest.ip_addresses = list(cached[1])
            return
        async with limiter:
            ips = await self._guest_ips(client, guest.node, guest.vmid, guest.kind)
        self._ip_cache[key] = (now + self.IP_CACHE_SECONDS, ips)
        guest.ip_addresses = list(ips)

    async def poll(self, fetch_ips: bool = True) -> GuestListing:
        guests: list[Guest] = []
        incomplete_nodes: set[str] = set()
        async with httpx.AsyncClient(verify=self.verify_ssl, timeout=self.timeout) as client:
            nodes = await self._get(client, "/nodes")
            for node in nodes:
                node_name = node["node"]
                # an offline cluster member is still listed here, but every request for its guests
                # fails - skip it up front instead of waiting for those requests to error out.
                if node.get("status", "online") != "online":
                    incomplete_nodes.add(node_name)
                    continue
                for kind, path in (("qemu", "qemu"), ("lxc", "lxc")):
                    try:
                        items = await self._get(client, f"/nodes/{node_name}/{path}")
                    except httpx.HTTPStatusError as exc:
                        logger.warning("Failed to list %s on node %s: %s", kind, node_name, exc)
                        incomplete_nodes.add(node_name)
                        continue
                    for item in items:
                        # a template is a blueprint for cloning, never a running thing worth a tile
                        if item.get("template"):
                            continue
                        guests.append(
                            Guest(
                                vmid=item["vmid"],
                                name=item.get("name") or str(item["vmid"]),
                                node=node_name,
                                kind=kind,
                                status=item.get("status", "unknown"),
                                cpu=item.get("cpu"),
                                mem=item.get("mem"),
                                maxmem=item.get("maxmem"),
                                ip_addresses=[],
                            )
                        )

            if fetch_ips:
                limiter = asyncio.Semaphore(self._IP_LOOKUP_CONCURRENCY)
                running = [g for g in guests if g.status == "running"]
                await asyncio.gather(*(self._cached_guest_ips(client, limiter, g) for g in running))

        # forget cache entries for guests that are gone or no longer running, so the dict can't
        # grow without bound and a restarted guest gets a fresh lookup right away
        running_keys = {(g.node, g.vmid) for g in guests if g.status == "running"}
        for key in [k for k in self._ip_cache if k not in running_keys]:
            del self._ip_cache[key]

        return GuestListing(guests=guests, incomplete_nodes=incomplete_nodes)

    async def list_guests(self, fetch_ips: bool = True) -> list[Guest]:
        return (await self.poll(fetch_ips=fetch_ips)).guests
