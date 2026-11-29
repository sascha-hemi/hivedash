"""Hang Docker containers onto build_dashboard()'s output.

Pure function, no I/O - same testability idea as app/merge.py, which this deliberately leaves
untouched: it runs on merge's result afterwards.

The chain it resolves is Proxmox guest -> Docker host -> containers:

1. Every container belongs to an *environment* of its manager (Portainer/Arcane), and an
   environment knows the address of the Docker host it manages. That address is matched against
   the Proxmox guests exactly the way a proxy host's forward_host is in app.merge: by IP, else
   case-insensitively by the guest's name.
2. A proxy host is tied to one specific container when NPM forwards to a port that container
   publishes on that Docker host (or forwards straight to the container's name/IP, as NPM does
   when it shares a Docker network with it).

What each tile gets:
- service tile: `container` - the one container behind it, if step 2 found one (plus
  `container_siblings`, the number of other containers in the same environment). Otherwise, if
  its guest runs containers, the guest's whole list as `containers` (so a guest that is folded
  into a service tile doesn't take its containers out of sight with it).
- infrastructure tile (unmatched guest): `containers` - everything running on that guest.
- environments whose Docker host is no known guest (bare metal, another hypervisor) are returned
  as `docker_hosts`, so they are still shown rather than dropped.
"""
from __future__ import annotations

from typing import Any

from app.clients.containers import Container
from app.clients.proxmox import Guest


def _container_dict(c: Container) -> dict[str, Any]:
    return {
        "name": c.name,
        "image": c.image,
        "state": c.state,
        "status": c.status,
        "ports": c.ports,
        "source": c.source,
        "environment": c.environment_name,
    }


def _sorted(containers: list[Container]) -> list[dict[str, Any]]:
    # running first, then by name - the order a tile lists them in
    return [
        _container_dict(c)
        for c in sorted(containers, key=lambda c: (c.state != "running", c.name.lower()))
    ]


def attach_containers(
    merged: dict[str, Any], guests: list[Guest] | None, containers: list[Container] | None
) -> dict[str, Any]:
    """Returns a copy of `merged` with container info added (see module docstring). With no
    containers at all the result is `merged` plus an empty `docker_hosts` - nothing else changes."""
    guests = guests or []
    containers = containers or []
    out = {**merged, "docker_hosts": []}
    if not containers:
        return out

    ip_to_guest: dict[str, Guest] = {}
    name_to_guest: dict[str, Guest] = {}
    for g in guests:
        for ip in g.ip_addresses:
            ip_to_guest[ip] = g
        name_to_guest[g.name.lower()] = g

    def guest_for(host: str | None) -> Guest | None:
        if not host:
            return None
        # "docker01.lan" still means the guest called "docker01"
        return (
            ip_to_guest.get(host)
            or name_to_guest.get(host.lower())
            or name_to_guest.get(host.split(".")[0].lower())
        )

    environments: dict[tuple[str, str], list[Container]] = {}
    for c in containers:
        environments.setdefault((c.source, c.environment_id), []).append(c)

    by_guest: dict[tuple[str, int], list[Container]] = {}
    # every address under which a container's published ports are reachable
    addresses: dict[int, set[str]] = {}
    for env_key, env_containers in sorted(environments.items()):
        first = env_containers[0]
        guest = guest_for(first.host)
        reachable = {first.host.lower()} if first.host else set()
        if guest is not None:
            by_guest.setdefault((guest.node, guest.vmid), []).extend(env_containers)
            reachable |= {ip.lower() for ip in guest.ip_addresses} | {guest.name.lower()}
        else:
            out["docker_hosts"].append(
                {
                    "source": first.source,
                    "environment_id": first.environment_id,
                    "name": first.environment_name,
                    "host": first.host,
                    "containers": _sorted(env_containers),
                }
            )
        for c in env_containers:
            addresses[id(c)] = reachable

    def container_for(forward_host: str, forward_port: int) -> Container | None:
        target = forward_host.lower()
        if not target:
            return None
        direct = [c for c in containers if target == c.name.lower() or forward_host in c.ip_addresses]
        if direct:
            return direct[0]
        published = [c for c in containers if forward_port in c.ports and target in addresses[id(c)]]
        return published[0] if published else None

    services = []
    for svc in merged["services"]:
        svc = dict(svc)
        container = container_for(svc.get("forward_host") or "", svc.get("forward_port") or 0)
        if container is not None:
            svc["container"] = _container_dict(container)
            # how many more run next to it - they have no tile of their own, and a count keeps
            # them from disappearing without repeating the whole list on every such tile
            svc["container_siblings"] = (
                len(environments[(container.source, container.environment_id)]) - 1
            )
        elif svc.get("vm"):
            on_guest = by_guest.get((svc["vm"]["node"], svc["vm"]["vmid"]))
            if on_guest:
                svc["containers"] = _sorted(on_guest)
        services.append(svc)
    out["services"] = services

    infrastructure = []
    for guest_tile in merged["infrastructure"]:
        guest_tile = dict(guest_tile)
        on_guest = by_guest.get((guest_tile["node"], guest_tile["vmid"]))
        if on_guest:
            guest_tile["containers"] = _sorted(on_guest)
        infrastructure.append(guest_tile)
    out["infrastructure"] = infrastructure

    out["docker_hosts"].sort(key=lambda h: h["name"].lower())
    return out
