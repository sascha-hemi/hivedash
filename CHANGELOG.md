# Changelog

All notable changes to HiveDash are documented here. Format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

## [1.3.0] - 2026-11-29

### Added

- Docker containers via **Portainer** and **Arcane** (both optional, usable side by side): the
  containers of each Docker host appear on the tile of the Proxmox guest that host runs as, and
  a proxy host is tied to the exact container NPM forwards to. A Docker host that is no Proxmox
  guest gets its own tile in a "Docker" section on the default dashboard. Container names are
  included in the tile filter.

### Changed

- New look for the whole interface: a calmer, near-monochrome theme (light and dark), a floating
  top bar, and bundled Geist fonts (no font CDN, works offline).
- The dashboard opens with a summary - services online, guests running, average CPU and RAM in
  use, plus one status cell per tile - and jump links to each section.
- Tiles show CPU and RAM as bars, a written status next to the dot, and the domain under the
  name. In the "small" tile size they shrink to name, status dot and bars.

## [1.2.1] - 2026-11-29

### Fixed

- Signing in via OIDC (e.g. Authentik) worked up to the redirect back and then left you logged
  out: the cookie carrying the handshake state shared its name with the login cookie, and
  clearing the one deleted the other. The handshake state now lives in its own short-lived
  `oidc_state` cookie. Password login was not affected.

### Changed

- The reverse proxies whose `X-Forwarded-*` headers are trusted can be set with
  `FORWARDED_ALLOW_IPS` (Docker image; default `*`, as before).

## [1.2.0] - 2026-11-29

### Added

- Tile filter on the dashboard: type to narrow down the tiles, `/` to jump into the field,
  `Enter` to open the only match.
- Light/dark theme switch in the navbar (remembered per browser).
- Admins can set a new password for any user under Settings → Users.
- A failing NPM/Proxmox connection now stays visible as a badge next to the "updated" time for
  as long as it lasts, instead of only as a toast that disappears after a few seconds.
- Loading and empty states on the dashboard.
- Brute-force protection for the password login, a minimum password length of 8 characters, and
  a container health check.
- `COOKIE_SECURE=auto` (new default): login cookies are marked Secure exactly when the dashboard
  is reached over HTTPS, so signing in over plain `http://host:port` no longer fails silently.

### Changed

- Proxmox guest IP addresses are looked up in parallel and cached for a minute instead of one
  request per guest on every poll - a large cluster no longer makes each poll take seconds.
- Proxmox templates no longer show up as tiles.
- Newly discovered services are added at the end of the default dashboard instead of in between
  tiles that were arranged by hand.
- A link entered without a scheme (`nas.lan:5000`) is saved as `http://nas.lan:5000`.
- A service running with only one of NPM/Proxmox configured no longer shows a "not configured"
  error toast on every page load.
- Changing a password signs that account out on all other devices; locking or deleting a user
  ends their sessions immediately.

### Fixed

- **Data loss:** when one Proxmox cluster node was offline or failed to answer, all of its guests
  were deleted from the dashboard along with their names, logos, links and per-dashboard
  curation. They are now kept until the node can be read again.
- Migrating a guest to another node no longer resets its name, logo, link and placement.
- A stopped guest no longer splits off from its proxy host's tile (its last known IP addresses
  are kept for matching).
- Removing a proxy host or guest left its dashboard entries behind; because SQLite re-uses ids,
  a later, unrelated service could silently inherit that entry's hidden flag or category - or
  appear on a custom dashboard it was never added to.
- **Security:** deleting a user left their login sessions behind; for the same id-reuse reason,
  the deleted user's browser could end up signed in as the next account created.
- Without internet access (or with GitHub unreachable) every poll could stall for a long time
  retrying the icon catalog once per service, while holding the database locked.
- Login now ignores upper/lower case in the email address.
- A failed SSO login ends on the login page with a message instead of a bare server error.
- Editing a user's email to one that already exists returned a server error; an empty password
  sent to the admin API was stored as a valid empty password; unknown roles were accepted.
- A live-update connection that failed server-side was left half-open, so that browser stopped
  receiving updates without ever reconnecting.
- Uploaded SVG logos can no longer run scripts when opened directly; logo images are now cached
  by the browser instead of being re-downloaded on every page load.
- Occasional "database is locked" errors under concurrent writes (SQLite now runs in WAL mode).

## [1.1.0] - 2026-08-28

### Added

- Search bar on the dashboard for external search engines (Google, Bing, DuckDuckGo, Startpage,
  Brave, Ecosia, Kagi, Perplexity) - default configurable via `SEARCH_ENGINE`, per-user override
  saved to the account.
- Self-service account page (`/account`): language choice and password change, available to
  every user, not just admins.
- Multi-language UI (English, German, Dutch, Spanish, French) with automatic browser detection
  and a manual per-user override.
- Toast notifications (Tabler-styled) for every error/success message, replacing the old inline
  alert banners across the admin pages, login, and the dashboard's NPM/Proxmox connectivity
  status.
- Version number and update-check against GitHub Releases, shown on the account page.
- This changelog, rendered on its own page from the account page.
- CI: automated backend test suite + frontend production build on every push/PR, plus building
  and publishing the container image to `ghcr.io/sascha-hemi/hivedash`.

### Fixed

- The dashboard's NPM/Proxmox error banner could silently show nothing at all for certain
  connection failures (e.g. a timeout) whose error message stringifies to an empty string.

## [1.0.0] - 2026-08-24

### Added

- Initial release: auto-discovers services from Nginx Proxy Manager (proxy hosts) and Proxmox VE
  (VMs/LXCs), matching a guest to its proxy host by IP or hostname and merging them into one
  tile with live CPU/RAM stats.
- Multi-user, multi-dashboard support: an admin curates per-dashboard visibility, order,
  category, and display name for each service, and assigns users to a dashboard.
- Logo library with automatic matching against the
  [dashboard-icons](https://github.com/homarr-labs/dashboard-icons) catalog.
- Local email/password login and optional generic OIDC/SSO login.
- Live updates over WebSocket, with an HTTP polling fallback.
- Proxmox VE LXC installer, both as a community-scripts-style script and a standalone
  self-contained install script.
