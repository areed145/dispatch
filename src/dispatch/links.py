"""Where a person opens each piece's console: ``OPS_OS_LINKS``, one environment variable with the same value for every
piece on a host::

    OPS_OS_LINKS="conn=:8110,relay=:8096,dispatch=https://dispatch.example.net"

A bare port is on whatever host the reader already has open, so one value works by name, by address and over a VPN.

Nothing here knows which piece it is in, so every piece carries the same file (``tools/sync_devkit.py`` in Relay).
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from urllib.parse import urlsplit

LINKS = "OPS_OS_LINKS"
# What each piece is for, as its row says it. A link to anything else shows its name alone.
SAYS = {
    "conn": "one screen over all of it",
    "lattice": "what things are",
    "relay": "messages",
    "sigint": "behavior and alerts",
    "dispatch": "cases and work",
    "helm": "commands and approvals",
    "seer": "answers and lessons",
}
_PORT = re.compile(r":\d{1,5}(/\S*)?")


def links(value: str | None = None, wrong: Callable[[str], object] = lambda _: None) -> dict[str, str]:
    """The pieces and where each is, in the order given, from ``value`` or ``$OPS_OS_LINKS``. ``wrong`` is told about
    each entry that can't be a link; the rest still work."""
    out: dict[str, str] = {}
    for entry in re.split(r"[\s,]+", (os.environ.get(LINKS, "") if value is None else value).strip()):
        name, _, url = entry.partition("=")
        if name and (_PORT.fullmatch(url) or re.match(r"https?://[^/]", url)):
            out[name] = url
        elif entry:
            wrong(f"{LINKS}: {entry!r} is not NAME=:PORT or NAME=http(s)://...")
    return out


def absolute(url: str, base: str) -> str:
    """``url`` in full: a bare port is on ``base``'s host."""
    if not url.startswith(":"):
        return url
    at = urlsplit(base)
    host = at.hostname or "localhost"
    return f"{at.scheme or 'http'}://{f'[{host}]' if ':' in host else host}{url}"
