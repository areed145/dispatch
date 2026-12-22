"""Pieces every Dispatch node shares: the bus it publishes on, health and the console page."""

from __future__ import annotations

from collections.abc import Callable
from importlib.resources import files
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, Response

from .bus import Bus, MemoryBus, RelayBus
from .settings import NodeConfig

_STATIC = {"logo.svg": "image/svg+xml", "favicon.svg": "image/svg+xml"}


def make_bus(cfg: NodeConfig) -> Bus:
    if cfg.relay.enabled:
        return RelayBus(cfg.service, cfg.site, cfg.nats.servers, registry_paths=cfg.relay.kinds or None,
                        connect_options=cfg.nats.options())
    return MemoryBus(cfg.service, cfg.site)


def mount_basics(app: FastAPI, health: Callable[[], dict[str, Any]]) -> None:
    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, Any]:
        return health()

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    async def console() -> str:
        return files("dispatch").joinpath("static/console.html").read_text()

    @app.get("/static/{name}", include_in_schema=False)
    async def static(name: str) -> Response:
        if name not in _STATIC:
            raise HTTPException(404)
        return Response(files("dispatch").joinpath(f"static/{name}").read_bytes(), media_type=_STATIC[name])
