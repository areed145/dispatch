"""What a failure reaches, asked of Lattice: the entities downstream of a case's, along its ontology's impact relations.

Lattice owns how things connect; Dispatch only asks, once, when a trigger opens a case, and keeps the answer on the
case. Lattice being slow or down never holds a case back: the case opens without an impact, and Lattice is left alone
for a minute, so a backlog of alarms doesn't wait on it one by one.
"""

from __future__ import annotations

import logging
import time
from typing import Any
from urllib.parse import quote

import httpx

from .settings import Model

log = logging.getLogger("dispatch.lattice")

PAUSE_S = 60.0


class LatticeLink(Model):
    """Where to ask what a case affects. Off unless ``url`` is set."""

    url: str | None = None
    namespace: str = "home"
    token: str | None = None
    timeout: float = 3.0


class Lattice:
    def __init__(self, link: LatticeLink, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.link = link
        self._transport = transport
        self._http: httpx.AsyncClient | None = None
        self._paused_until = 0.0

    async def downstream(self, entities: list[str], depth: int = 6) -> list[dict[str, Any]] | None:
        """``[{id, name, kind, depth}]``, nearest first, or None when Lattice isn't configured or doesn't answer."""
        if not self.link.url or not entities or time.monotonic() < self._paused_until:
            return None
        if self._http is None:
            headers = {"Authorization": f"Bearer {self.link.token}"} if self.link.token else {}
            self._http = httpx.AsyncClient(
                base_url=self.link.url.rstrip("/"), headers=headers, timeout=self.link.timeout, transport=self._transport
            )
        found: dict[str, dict[str, Any]] = {}
        try:
            for e in entities:
                r = await self._http.get(
                    f"/api/ns/{quote(self.link.namespace)}/entities/{quote(e)}/impact",
                    params={"direction": "downstream", "depth": depth},
                )
                if r.status_code == 404:  # an entity Lattice doesn't know affects nothing it knows of
                    continue
                r.raise_for_status()
                for x in r.json()["entities"]:
                    row = {"id": x["id"], "name": x.get("name"), "kind": x.get("kind"), "depth": x["depth"]}
                    if x["id"] not in entities and (x["id"] not in found or row["depth"] < found[x["id"]]["depth"]):
                        found[x["id"]] = row
        except (httpx.HTTPError, KeyError, ValueError) as err:
            log.warning("Lattice didn't say what %s affects; asking again in %.0f s: %s", ", ".join(entities), PAUSE_S, err)
            self._paused_until = time.monotonic() + PAUSE_S
            return None
        return sorted(found.values(), key=lambda x: x["depth"])

    async def close(self) -> None:
        if self._http is not None:
            await self._http.aclose()
