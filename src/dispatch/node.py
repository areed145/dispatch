"""Pieces every Dispatch node shares: the bus it publishes on, bearer-token auth, health and the console page."""

from __future__ import annotations

import hmac
from collections.abc import Callable
from importlib.resources import files
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.params import Depends as DependsParam
from fastapi.responses import HTMLResponse, Response

from .bus import Bus, MemoryBus, RelayBus
from .settings import NodeConfig

_STATIC = {"logo.svg": "image/svg+xml", "favicon.svg": "image/svg+xml"}


def make_bus(cfg: NodeConfig) -> Bus:
    if cfg.relay.enabled:
        return RelayBus(cfg.service, cfg.site, cfg.nats.servers, registry_paths=cfg.relay.kinds or None,
                        connect_options=cfg.nats.options())
    return MemoryBus(cfg.service, cfg.site)


def guard(token: str | None) -> list[DependsParam]:
    """Routes that need ``Authorization: Bearer <token>`` when a token is set."""

    def auth(request: Request) -> None:
        if not token:
            return
        got = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        if not hmac.compare_digest(got, token):
            raise HTTPException(401, "a valid bearer token is required")

    return [Depends(auth)]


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
