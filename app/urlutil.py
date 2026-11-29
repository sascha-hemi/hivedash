"""Pure helper for admin-entered links (a service's custom URL) - no FastAPI/DB import, mirrors
app/merge.py's testability."""
from __future__ import annotations

import re

_SCHEME = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.\-]*):")
# Schemes a browser executes instead of navigating to. Angular already neutralizes these when it
# binds a tile's href, but a link that can never work shouldn't be accepted in the first place.
_BLOCKED_SCHEMES = {"javascript", "data", "vbscript"}
# Scheme-only links with no "//" that are still genuine links rather than a "host:port" shorthand.
_OPAQUE_SCHEMES = {"mailto", "tel", "sms"}

MAX_URL_LENGTH = 2000


def normalize_url(value: str | None) -> str | None:
    """Clean up a link typed into the "Dienste" page.

    - blank -> None (no link)
    - "nas.lan:5000" / "192.168.1.1" -> "http://..." - a link without a scheme would otherwise be
      resolved by the browser relative to the dashboard's own address and lead nowhere
    - anything with a real scheme ("https://", "ssh://", "mailto:") is kept as typed
    - raises ValueError for a script/data URL or an over-long value
    """
    if value is None:
        return None
    url = value.strip()
    if not url:
        return None
    if len(url) > MAX_URL_LENGTH:
        raise ValueError("URL is too long")
    if any(ch.isspace() or ord(ch) < 32 for ch in url):
        raise ValueError("URL must not contain whitespace")

    match = _SCHEME.match(url)
    scheme = match.group(1).lower() if match else None
    if scheme in _BLOCKED_SCHEMES:
        raise ValueError(f"unsupported URL scheme: {scheme}")
    if "://" in url and scheme is not None and url[match.end():].startswith("//"):
        return url
    if scheme in _OPAQUE_SCHEMES:
        return url
    if url.startswith("/"):
        return url  # a path on the dashboard's own host
    return f"http://{url}"
