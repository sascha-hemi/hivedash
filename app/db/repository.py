"""DB <-> dataclass bridging and dashboard-curation queries.

Keeps app.merge.build_dashboard() completely DB-agnostic: load_proxy_hosts()/load_guests() hand
back the exact ProxyHost/Guest dataclasses it already expects, and upsert_proxy_hosts()/
upsert_guests() are the only place that knows how to turn a fresh poll result into rows.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Collection, Hashable
from dataclasses import dataclass
from typing import Literal

import httpx
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients import dashboard_icons
from app.clients.containers import Container as ContainerDC
from app.clients.npm import ProxyHost as ProxyHostDC
from app.clients.proxmox import Guest as GuestDC
from app.config import settings
from app.db.models import (
    Category,
    Container,
    CustomService,
    Dashboard,
    DashboardItem,
    Guest,
    Logo,
    ProxyHost,
    Session,
    User,
)
from app.db.timeutil import utcnow as _utcnow
from app.logo_matching import LogoCandidate, match_logo

logger = logging.getLogger("dashboard.logos")


async def _load_logo_candidates(session: AsyncSession) -> list[LogoCandidate]:
    rows = (await session.execute(select(Logo.id, Logo.keywords))).all()
    return [LogoCandidate(id=row.id, keywords=row.keywords) for row in rows]


def _domain_match_candidates(domain_names: list[str]) -> list[str]:
    """Match only against a domain's leftmost label (e.g. "plex" from "plex.example.com"), not
    the full FQDN - otherwise an unrelated fragment of the base domain can coincidentally contain
    a keyword (a real case hit during development: "provider.example" contains "ide", matching a
    "code"/VS Code alias)."""
    return [d.split(".")[0] for d in domain_names if d]


# How long a "the catalog has nothing for this name" answer is trusted before asking again. Without
# this, every still-logo-less service would re-scan the whole catalog on every single poll (every
# few seconds for Proxmox guests).
_CATALOG_MISS_RETRY_SECONDS = 6 * 3600
_CATALOG_FETCH_RETRY_SECONDS = 600
_catalog_retry_at: dict[tuple[str, ...], float] = {}


async def _resolve_logo_ids(
    session: AsyncSession, wanted: dict[Hashable, list[str]]
) -> dict[Hashable, int | None]:
    """Pick a logo for each service in `wanted` (key -> match candidates).

    Local Logo library first (respects admin curation); only a service with no local match falls
    back to the dashboard-icons catalog. Best-effort: a catalog miss or a network failure never
    breaks the poll, it just leaves that service's logo unset for a later attempt.

    Must run BEFORE the caller's first write: every network request happens up here, while the
    session has only read so far. Awaiting the network with a SQLite write transaction open would
    block every other writer (a login, an admin save) for as long as the request takes."""
    logos = await _load_logo_candidates(session)
    result: dict[Hashable, int | None] = {}
    wanted_slug: dict[Hashable, str] = {}
    now = time.monotonic()

    catalog_reachable = settings.logo_catalog_auto_import
    for key, candidates in wanted.items():
        result[key] = match_logo(candidates, logos)
        if result[key] is not None or not catalog_reachable:
            continue
        cache_key = tuple(sorted(c.lower() for c in candidates if c))
        if not cache_key or _catalog_retry_at.get(cache_key, 0.0) > now:
            continue
        try:
            slug = await dashboard_icons.find_best_slug(candidates)
        except (httpx.HTTPError, ValueError) as exc:
            logger.debug("dashboard-icons catalog unavailable: %s", exc)
            catalog_reachable = False  # don't retry once per remaining service in this poll
            continue
        if slug is None:
            _catalog_retry_at[cache_key] = now + _CATALOG_MISS_RETRY_SECONDS
        else:
            wanted_slug[key] = slug

    if not wanted_slug:
        return result

    slugs = set(wanted_slug.values())
    slug_to_id: dict[str, int] = {}
    for name, logo_id in (
        await session.execute(select(Logo.name, Logo.id).where(Logo.name.in_(slugs)).order_by(Logo.id.desc()))
    ).all():
        slug_to_id[name] = logo_id  # ordered by id descending, so the lowest id is what remains

    fetched: dict[str, tuple[bytes, str, list[str]]] = {}
    for slug in sorted(slugs - slug_to_id.keys()):
        try:
            fetched[slug] = await dashboard_icons.fetch_icon(slug)
        except (httpx.HTTPError, ValueError) as exc:
            logger.debug("dashboard-icons download failed for %s: %s", slug, exc)

    # --- first write of this transaction: everything below is DB-only ---
    for slug, (data, content_type, aliases) in fetched.items():
        keywords = sorted({slug.lower(), *(a.lower() for a in aliases)})
        logo = Logo(name=slug, keywords=keywords, content_type=content_type, data=data)
        session.add(logo)
        await session.flush()
        slug_to_id[slug] = logo.id
        logger.info("Auto-imported logo %r from dashboard-icons", slug)

    for key, slug in wanted_slug.items():
        if slug in slug_to_id:
            result[key] = slug_to_id[slug]
        else:
            cache_key = tuple(sorted(c.lower() for c in wanted[key] if c))
            _catalog_retry_at[cache_key] = now + _CATALOG_FETCH_RETRY_SECONDS
    return result


# --- poll result persistence -------------------------------------------------------------


async def upsert_proxy_hosts(session: AsyncSession, hosts: list[ProxyHostDC]) -> None:
    """Upsert this poll's hosts by npm_host_id, then prune rows no longer present.

    Only call this when the NPM poll succeeded. On a failed poll, simply don't call it -
    existing rows (and thus the dashboard) are left untouched.
    """
    now = _utcnow()
    existing = {
        row.npm_host_id: row
        for row in (
            await session.execute(select(ProxyHost.id, ProxyHost.npm_host_id, ProxyHost.logo_locked))
        ).all()
    }
    # once the admin has explicitly touched logo_id (to a specific logo, or deliberately to
    # "kein Logo") it's locked - skip auto-matching entirely rather than risk silently
    # re-assigning a logo the admin just removed (see Guest/ProxyHost.logo_locked docstring).
    logo_ids = await _resolve_logo_ids(
        session,
        {
            h.id: _domain_match_candidates(h.domain_names)
            for h in hosts
            if not (h.id in existing and existing[h.id].logo_locked)
        },
    )

    for h in hosts:
        values = dict(
            npm_host_id=h.id,
            domain_names=h.domain_names,
            forward_scheme=h.forward_scheme,
            forward_host=h.forward_host,
            forward_port=h.forward_port,
            enabled=h.enabled,
            online=h.online,
            ssl=h.ssl,
        )
        stmt = sqlite_insert(ProxyHost).values(
            **values, logo_id=logo_ids.get(h.id), first_seen_at=now, last_seen_at=now
        )
        # logo_id is "sticky but self-healing" while unlocked: a manual assignment or a previous
        # auto-match is never overwritten (COALESCE keeps the existing value when non-null), but a
        # still-NULL logo_id gets re-evaluated every poll, so a logo uploaded after discovery still
        # gets picked up - unlike first_seen_at (frozen forever by simply never appearing in set_
        # at all), this column must stay writable while null, hence the COALESCE instead of
        # omission. Once locked, the offered logo_id is always None here, so COALESCE just
        # preserves whatever's already there (including a deliberately-NULL "kein Logo").
        stmt = stmt.on_conflict_do_update(
            index_elements=[ProxyHost.npm_host_id],
            set_={
                **values,
                "last_seen_at": now,
                "logo_id": func.coalesce(ProxyHost.logo_id, stmt.excluded.logo_id),
            },
        )
        await session.execute(stmt)

    seen_ids = {h.id for h in hosts}
    gone_row_ids = [row.id for npm_id, row in existing.items() if npm_id not in seen_ids]
    if gone_row_ids:
        # SQLite doesn't enforce the FK's ondelete=CASCADE here (see app.db.models) - and it
        # happily re-uses a deleted row's id for the next insert, so a dashboard item left
        # pointing at a pruned host would silently attach itself (hidden flag, category and all)
        # to whatever unrelated host is discovered next.
        await session.execute(delete(DashboardItem).where(DashboardItem.proxy_host_id.in_(gone_row_ids)))
        await session.execute(delete(ProxyHost).where(ProxyHost.id.in_(gone_row_ids)))
    await session.commit()


async def upsert_guests(
    session: AsyncSession,
    guests: list[GuestDC],
    incomplete_nodes: Collection[str] = (),
) -> None:
    """Upsert this poll's guests by (node, vmid), then prune rows no longer present.

    Only call this when the Proxmox poll succeeded - see upsert_proxy_hosts() docstring.

    `incomplete_nodes` are nodes whose guest list could not be read this poll (offline, or the
    request failed - see app.clients.proxmox.GuestListing). Their guests are simply absent from
    `guests`, which must not be mistaken for "deleted": pruning them would also throw away their
    name/link/logo and every dashboard's curation, for what is usually a short node outage.
    """
    now = _utcnow()
    existing = {
        (row.node, row.vmid): row
        for row in (
            await session.execute(
                select(Guest.id, Guest.node, Guest.vmid, Guest.logo_locked, Guest.ip_addresses)
            )
        ).all()
    }
    polled_keys = {(g.node, g.vmid) for g in guests}

    # A vmid is unique across the whole cluster, so a guest that shows up under a new node while
    # its old (node, vmid) row is no longer reported has been migrated, not replaced. Re-key the
    # existing row instead of letting it be pruned and re-created - that would lose its identity
    # overrides and dashboard curation on every migration.
    keys_by_vmid: dict[int, list[tuple[str, int]]] = {}
    for key in existing:
        keys_by_vmid.setdefault(key[1], []).append(key)
    migrated: dict[tuple[str, int], tuple[str, int]] = {}  # new key -> old key
    for g in guests:
        key = (g.node, g.vmid)
        if key in existing:
            continue
        candidates = [k for k in keys_by_vmid.get(g.vmid, []) if k not in polled_keys]
        if len(candidates) == 1:
            migrated[key] = candidates[0]
    for new_key, old_key in migrated.items():
        existing[new_key] = existing.pop(old_key)

    logo_ids = await _resolve_logo_ids(
        session,
        {
            (g.node, g.vmid): [g.name]
            for g in guests
            if not ((g.node, g.vmid) in existing and existing[(g.node, g.vmid)].logo_locked)
        },
    )

    for new_key, old_key in migrated.items():
        await session.execute(
            update(Guest).where(Guest.id == existing[new_key].id).values(node=new_key[0])
        )

    # IPs can only be looked up while a guest is running. Keeping the last known ones for a
    # stopped guest keeps it matched to its proxy host (one tile showing "stopped") instead of
    # the tile falling apart into an unmatched service plus a separate guest - unless another
    # guest reports that address live right now (DHCP handed it on).
    live_ips = {ip for g in guests for ip in g.ip_addresses}

    for g in guests:
        key = (g.node, g.vmid)
        ip_addresses = g.ip_addresses
        if not ip_addresses and key in existing:
            ip_addresses = [ip for ip in existing[key].ip_addresses or [] if ip not in live_ips]
        values = dict(
            node=g.node,
            vmid=g.vmid,
            kind=g.kind,
            name=g.name,
            status=g.status,
            cpu=g.cpu,
            mem=g.mem,
            maxmem=g.maxmem,
            ip_addresses=ip_addresses,
        )
        stmt = sqlite_insert(Guest).values(
            **values, logo_id=logo_ids.get(key), first_seen_at=now, last_seen_at=now
        )
        # see the matching comment in upsert_proxy_hosts() - same "sticky but self-healing while
        # unlocked" rule.
        stmt = stmt.on_conflict_do_update(
            index_elements=[Guest.node, Guest.vmid],
            set_={
                **values,
                "last_seen_at": now,
                "logo_id": func.coalesce(Guest.logo_id, stmt.excluded.logo_id),
            },
        )
        await session.execute(stmt)

    keep_nodes = set(incomplete_nodes)
    gone_row_ids = [
        row.id
        for key, row in existing.items()
        if key not in polled_keys and key[0] not in keep_nodes
    ]
    if gone_row_ids:
        # see the matching comment in upsert_proxy_hosts() on why items are deleted explicitly
        await session.execute(delete(DashboardItem).where(DashboardItem.guest_id.in_(gone_row_ids)))
        await session.execute(delete(Guest).where(Guest.id.in_(gone_row_ids)))
    await session.commit()


async def replace_containers(
    session: AsyncSession,
    source: str,
    containers: list[ContainerDC],
    incomplete_environments: Collection[str] = (),
) -> None:
    """Store one source's poll result. Only call this when that source's poll succeeded.

    Nothing refers to a container row (no curation, no overrides), so unlike hosts and guests
    there is no identity to preserve across polls: the source's rows are simply replaced. The one
    exception are environments that could not be read this time - their rows stay as they are,
    showing last-known data instead of vanishing for the length of the outage."""
    keep = set(incomplete_environments)
    stmt = delete(Container).where(Container.source == source)
    if keep:
        stmt = stmt.where(Container.environment_id.not_in(keep))
    await session.execute(stmt)

    now = _utcnow()
    seen: set[tuple[str, str]] = set()
    for c in containers:
        key = (c.environment_id, c.name)
        if c.source != source or c.environment_id in keep or key in seen:
            continue
        seen.add(key)
        session.add(
            Container(
                source=source,
                environment_id=c.environment_id,
                environment_name=c.environment_name,
                host=c.host,
                name=c.name,
                image=c.image,
                state=c.state,
                status=c.status,
                ports=c.ports,
                ip_addresses=c.ip_addresses,
                last_seen_at=now,
            )
        )
    await session.commit()


async def delete_containers_of_other_sources(session: AsyncSession, configured: Collection[str]) -> None:
    """Startup cleanup: a manager that was removed from the configuration is never polled again,
    so nothing would ever replace (or remove) the containers it once reported."""
    stmt = delete(Container)
    if configured:
        stmt = stmt.where(Container.source.not_in(set(configured)))
    await session.execute(stmt)
    await session.commit()


async def load_containers(session: AsyncSession) -> list[ContainerDC]:
    rows = (await session.execute(select(Container).order_by(Container.id))).scalars().all()
    return [
        ContainerDC(
            source=r.source,
            environment_id=r.environment_id,
            environment_name=r.environment_name,
            host=r.host,
            name=r.name,
            image=r.image,
            state=r.state,
            status=r.status,
            ports=r.ports or [],
            ip_addresses=r.ip_addresses or [],
        )
        for r in rows
    ]


async def delete_orphaned_rows(session: AsyncSession) -> None:
    """One-off housekeeping at startup for references SQLite never cleaned up itself (no FK
    enforcement, see app.db.models): dashboard items whose service is gone - left behind by
    versions that pruned a host/guest without its items - and sessions of deleted users."""
    await session.execute(
        delete(DashboardItem).where(
            or_(
                DashboardItem.proxy_host_id.is_not(None) & DashboardItem.proxy_host_id.not_in(select(ProxyHost.id)),
                DashboardItem.guest_id.is_not(None) & DashboardItem.guest_id.not_in(select(Guest.id)),
                DashboardItem.custom_service_id.is_not(None)
                & DashboardItem.custom_service_id.not_in(select(CustomService.id)),
                DashboardItem.dashboard_id.not_in(select(Dashboard.id)),
            )
        )
    )
    await session.execute(delete(Session).where(Session.user_id.not_in(select(User.id))))
    await session.execute(delete(Session).where(Session.expires_at < _utcnow()))
    await session.commit()


async def load_proxy_hosts(session: AsyncSession) -> list[ProxyHostDC]:
    rows = (await session.execute(select(ProxyHost))).scalars().all()
    return [
        ProxyHostDC(
            id=r.npm_host_id,
            domain_names=r.domain_names,
            forward_scheme=r.forward_scheme,
            forward_host=r.forward_host,
            forward_port=r.forward_port,
            enabled=r.enabled,
            online=r.online,
            ssl=r.ssl,
        )
        for r in rows
    ]


async def load_guests(session: AsyncSession) -> list[GuestDC]:
    rows = (await session.execute(select(Guest))).scalars().all()
    return [
        GuestDC(
            vmid=r.vmid,
            name=r.name,
            node=r.node,
            kind=r.kind,
            status=r.status,
            cpu=r.cpu,
            mem=r.mem,
            maxmem=r.maxmem,
            ip_addresses=r.ip_addresses,
        )
        for r in rows
    ]


# --- dashboards ---------------------------------------------------------------------------


async def ensure_default_dashboard(session: AsyncSession) -> Dashboard:
    result = await session.execute(select(Dashboard).where(Dashboard.is_default.is_(True)))
    dash = result.scalar_one_or_none()
    if dash is None:
        dash = Dashboard(name="Default Dashboard", is_default=True)
        session.add(dash)
        await session.commit()
        await session.refresh(dash)
    return dash


async def ensure_default_dashboard_items(session: AsyncSession) -> None:
    """Keep the default dashboard's items in sync with every known ProxyHost/Guest.

    Only the default dashboard auto-populates this way - custom dashboards are admin-curated
    and must have services attached explicitly (see attach_item_to_dashboard()).
    """
    dash = await ensure_default_dashboard(session)

    targets = (
        (DashboardItem.proxy_host_id, ProxyHost.id, "proxy_host_id"),
        (DashboardItem.guest_id, Guest.id, "guest_id"),
        (DashboardItem.custom_service_id, CustomService.id, "custom_service_id"),
    )
    missing: list[dict] = []
    for item_column, service_id_column, field_name in targets:
        attached = select(item_column).where(
            DashboardItem.dashboard_id == dash.id, item_column.is_not(None)
        )
        new_ids = (
            await session.execute(
                select(service_id_column).where(service_id_column.not_in(attached)).order_by(service_id_column)
            )
        ).scalars()
        missing += [{field_name: service_id} for service_id in new_ids]
    if not missing:
        return  # the common case on every poll - nothing new, so no write at all

    # append after everything already there, so a newly discovered service never jumps into the
    # middle of an order the admin arranged by hand
    next_sort_order = (
        await session.execute(
            select(func.coalesce(func.max(DashboardItem.sort_order), -1)).where(
                DashboardItem.dashboard_id == dash.id
            )
        )
    ).scalar_one() + 1
    for offset, target in enumerate(missing):
        session.add(DashboardItem(dashboard_id=dash.id, sort_order=next_sort_order + offset, **target))
    await session.commit()


async def resolve_dashboard_for_user(session: AsyncSession, user) -> Dashboard:
    if user.dashboard_id is not None:
        dash = await session.get(Dashboard, user.dashboard_id)
        if dash is not None:
            return dash
    return await ensure_default_dashboard(session)


@dataclass(frozen=True)
class ResolvedDashboardItem:
    """A DashboardItem row expressed via the natural key build_dashboard()'s output uses,
    so app.dashboard_view.apply_dashboard_overrides() can stay a pure function with no DB access.

    custom_name/custom_url/logo_url are resolved from the underlying service's own global columns
    (ProxyHost/Guest/CustomService - see app.db.models), not from the DashboardItem itself: those
    are per-dashboard curation only (visibility/order/category), while identity ("what this
    service is called/linked to/looks like") is global and edited on the "Dienste" admin page."""

    kind: Literal["proxy_host", "guest", "custom_service"]
    key: int | tuple[str, int]  # npm_host_id, (node, vmid), or the CustomService's own id
    item_id: int
    category_id: int | None
    visible: bool
    sort_order: int
    custom_name: str | None
    logo_url: str | None
    custom_url: str | None


async def load_resolved_dashboard_items(
    session: AsyncSession, dashboard_id: int
) -> list[ResolvedDashboardItem]:
    rows = (
        await session.execute(
            select(DashboardItem)
            .where(DashboardItem.dashboard_id == dashboard_id)
            .join(ProxyHost, DashboardItem.proxy_host_id == ProxyHost.id, isouter=True)
            .join(Guest, DashboardItem.guest_id == Guest.id, isouter=True)
            .join(CustomService, DashboardItem.custom_service_id == CustomService.id, isouter=True)
            .add_columns(
                ProxyHost.npm_host_id, ProxyHost.logo_id, ProxyHost.custom_name, ProxyHost.custom_url,
                Guest.node, Guest.vmid, Guest.logo_id, Guest.custom_name, Guest.custom_url,
                CustomService.id, CustomService.name, CustomService.url, CustomService.logo_id,
            )
        )
    ).all()

    resolved: list[ResolvedDashboardItem] = []
    for (
        item, npm_host_id, host_logo_id, host_custom_name, host_custom_url,
        guest_node, guest_vmid, guest_logo_id, guest_custom_name, guest_custom_url,
        cs_id, cs_name, cs_url, cs_logo_id,
    ) in rows:
        if item.proxy_host_id is not None and npm_host_id is not None:
            resolved.append(
                ResolvedDashboardItem(
                    kind="proxy_host",
                    key=npm_host_id,
                    item_id=item.id,
                    category_id=item.category_id,
                    visible=item.visible,
                    sort_order=item.sort_order,
                    custom_name=host_custom_name,
                    logo_url=f"/api/logos/{host_logo_id}/image" if host_logo_id else None,
                    custom_url=host_custom_url,
                )
            )
        elif item.guest_id is not None and guest_node is not None:
            resolved.append(
                ResolvedDashboardItem(
                    kind="guest",
                    key=(guest_node, guest_vmid),
                    item_id=item.id,
                    category_id=item.category_id,
                    visible=item.visible,
                    sort_order=item.sort_order,
                    custom_name=guest_custom_name,
                    logo_url=f"/api/logos/{guest_logo_id}/image" if guest_logo_id else None,
                    custom_url=guest_custom_url,
                )
            )
        elif item.custom_service_id is not None and cs_id is not None:
            resolved.append(
                ResolvedDashboardItem(
                    kind="custom_service",
                    key=cs_id,
                    item_id=item.id,
                    category_id=item.category_id,
                    visible=item.visible,
                    sort_order=item.sort_order,
                    custom_name=cs_name,
                    logo_url=f"/api/logos/{cs_logo_id}/image" if cs_logo_id else None,
                    custom_url=cs_url,
                )
            )
    return resolved


async def load_categories(session: AsyncSession, dashboard_id: int) -> list[dict]:
    rows = (
        await session.execute(
            select(Category)
            .where(Category.dashboard_id == dashboard_id)
            .order_by(Category.sort_order)
        )
    ).scalars()
    return [{"id": c.id, "name": c.name, "sort_order": c.sort_order} for c in rows]


async def attach_item_to_dashboard(
    session: AsyncSession,
    dashboard_id: int,
    *,
    proxy_host_id: int | None = None,
    guest_id: int | None = None,
    custom_service_id: int | None = None,
) -> DashboardItem:
    if sum(x is not None for x in (proxy_host_id, guest_id, custom_service_id)) != 1:
        raise ValueError("exactly one of proxy_host_id/guest_id/custom_service_id must be given")
    item = DashboardItem(
        dashboard_id=dashboard_id,
        proxy_host_id=proxy_host_id,
        guest_id=guest_id,
        custom_service_id=custom_service_id,
    )
    session.add(item)
    await session.commit()
    await session.refresh(item)
    return item
