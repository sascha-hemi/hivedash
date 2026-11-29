"""Configuration loaded from environment variables (see .env.example)."""
import os


def _bool(name: str, default: bool) -> bool:
    val = os.environ.get(name)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


class Settings:
    # Nginx Proxy Manager
    npm_url: str = os.environ.get("NPM_URL", "").rstrip("/")
    npm_email: str = os.environ.get("NPM_EMAIL", "")
    npm_password: str = os.environ.get("NPM_PASSWORD", "")
    npm_verify_ssl: bool = _bool("NPM_VERIFY_SSL", True)

    # Proxmox VE
    proxmox_url: str = os.environ.get("PROXMOX_URL", "").rstrip("/")
    proxmox_token_id: str = os.environ.get("PROXMOX_TOKEN_ID", "")  # e.g. root@pam!dashboard
    proxmox_token_secret: str = os.environ.get("PROXMOX_TOKEN_SECRET", "")
    proxmox_verify_ssl: bool = _bool("PROXMOX_VERIFY_SSL", False)

    # Container managers (both optional, both can be used at once). Each manages one or more
    # Docker hosts; their containers are shown on the Proxmox guest that host runs as.
    portainer_url: str = os.environ.get("PORTAINER_URL", "").rstrip("/")
    portainer_api_key: str = os.environ.get("PORTAINER_API_KEY", "")
    portainer_verify_ssl: bool = _bool("PORTAINER_VERIFY_SSL", True)
    arcane_url: str = os.environ.get("ARCANE_URL", "").rstrip("/")
    arcane_api_key: str = os.environ.get("ARCANE_API_KEY", "")
    arcane_verify_ssl: bool = _bool("ARCANE_VERIFY_SSL", True)
    docker_poll_interval_seconds: int = max(1, int(os.environ.get("DOCKER_POLL_INTERVAL_SECONDS", "15")))

    # General
    # Split so Proxmox (CPU/RAM/status - the stats that actually change second to second) can be
    # polled much more often than NPM (proxy host list/online-flag - rarely changes, and hitting
    # NPM's login+list endpoints every few seconds would be pointless load for no benefit).
    # Clamped to at least 1s - a 0 or negative value would turn the poll loop into a busy loop.
    npm_poll_interval_seconds: int = max(1, int(os.environ.get("NPM_POLL_INTERVAL_SECONDS", "60")))
    proxmox_poll_interval_seconds: int = max(1, int(os.environ.get("PROXMOX_POLL_INTERVAL_SECONDS", "5")))
    request_timeout_seconds: float = float(os.environ.get("REQUEST_TIMEOUT_SECONDS", "10"))

    # Database
    database_path: str = os.environ.get("DATABASE_PATH", "data/dashboard.db")

    # Auth / sessions
    # "change-me" is .env.example's placeholder - a secret everyone can read in the repo is no
    # secret, so it counts as unset (app.main then generates a random one per process start).
    cookie_secret: str = os.environ.get("COOKIE_SECRET", "").replace("change-me", "")
    # "auto" (default): mark the login cookies Secure exactly when the request arrived over HTTPS
    # (see cookie_secure_for()). A fixed "true" makes login silently impossible over plain
    # http://host:port - the browser just drops the cookie - which is the most common first-run
    # trap for a homelab install; "true"/"false" still force it either way.
    cookie_secure_mode: str = os.environ.get("COOKIE_SECURE", "auto").strip().lower()
    session_lifetime_days: int = int(os.environ.get("SESSION_LIFETIME_DAYS", "30"))
    public_base_url: str = os.environ.get("PUBLIC_BASE_URL", "").rstrip("/")
    bootstrap_admin_email: str = os.environ.get("BOOTSTRAP_ADMIN_EMAIL", "")
    bootstrap_admin_password: str = os.environ.get("BOOTSTRAP_ADMIN_PASSWORD", "")

    # OIDC (generic, e.g. Authentik)
    oidc_issuer: str = os.environ.get("OIDC_ISSUER", "").rstrip("/")
    oidc_client_id: str = os.environ.get("OIDC_CLIENT_ID", "")
    oidc_client_secret: str = os.environ.get("OIDC_CLIENT_SECRET", "")

    # Logo library: auto-download a matching icon from the dashboard-icons catalog for any
    # service with no local logo match yet. Set to false for fully offline polling.
    logo_catalog_auto_import: bool = _bool("LOGO_CATALOG_AUTO_IMPORT", True)

    # Instance-wide default for the dashboard search bar (see app/search_engines.py) - any user
    # without their own override (User.search_engine) gets this. Validated lazily via
    # resolve_search_engine() wherever it's read, not here, so an unknown/typo'd value never
    # crashes startup - it just falls back to the hardcoded default.
    default_search_engine: str = os.environ.get("SEARCH_ENGINE", "google")

    # Baked in at Docker build time (see Dockerfile's HIVEDASH_VERSION build-arg) - "dev" for a
    # local run with no build-arg given (e.g. `uvicorn app.main:app --reload`).
    version: str = os.environ.get("HIVEDASH_VERSION", "dev")

    def cookie_secure_for(self, request_scheme: str) -> bool:
        if self.cookie_secure_mode in ("1", "true", "yes", "on"):
            return True
        if self.cookie_secure_mode in ("0", "false", "no", "off"):
            return False
        return request_scheme in ("https", "wss") or self.public_base_url.startswith("https://")

    @property
    def npm_enabled(self) -> bool:
        return bool(self.npm_url and self.npm_email and self.npm_password)

    @property
    def proxmox_enabled(self) -> bool:
        return bool(self.proxmox_url and self.proxmox_token_id and self.proxmox_token_secret)

    @property
    def portainer_enabled(self) -> bool:
        return bool(self.portainer_url and self.portainer_api_key)

    @property
    def arcane_enabled(self) -> bool:
        return bool(self.arcane_url and self.arcane_api_key)

    @property
    def oidc_enabled(self) -> bool:
        return bool(self.oidc_issuer and self.oidc_client_id and self.oidc_client_secret and self.public_base_url)


settings = Settings()
