"""Plug-ins at the edges: a package adds one by declaring an entry point, so a deployment never forks the core."""

from __future__ import annotations

from importlib.metadata import entry_points
from typing import Any


def available(group: str) -> dict[str, Any]:
    """Every plug-in registered under ``group``, by name, loaded."""
    return {ep.name: ep.load() for ep in entry_points(group=group)}


def load(group: str, name: str) -> Any:
    found = entry_points(group=group, name=name)
    if not found:
        known = ", ".join(sorted(ep.name for ep in entry_points(group=group))) or "none"
        raise LookupError(f"no {group} plug-in named {name!r} (installed: {known})")
    return next(iter(found)).load()
