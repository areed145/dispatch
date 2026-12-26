"""What Dispatch asks Lattice: what a failure reaches (the entities downstream of a case's, along its ontology's impact
relations), and which area a thing is in (the nearest place above it that a trigger's ``areas`` names).

Lattice owns how things connect; Dispatch only asks, once, when a trigger opens a case, and keeps the answer on the
case. Lattice being slow or down never holds a case back: the case opens without an impact, and goes where its process
says. Each question is then left alone for a minute, so a backlog of alarms doesn't wait on it one by one.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable
from typing import Any
from urllib.parse import quote

import httpx
from pydantic import BaseModel

from .settings import Model

log = logging.getLogger("dispatch.lattice")

PAUSE_S = 60.0
PLACES_S = 300.0  # how long the places that areas name are taken to be the same things


class LatticeLink(Model):
    """Where to ask what a case affects and which area it is in. Off unless ``url`` is set."""

    url: str | None = None
    namespace: str = "home"
    token: str | None = None
    timeout: float = 3.0


class Found(BaseModel):
    """The place whose area a thing is in, or why there is none."""

    place: str | None = None  # as the trigger names it
    id: str | None = None
    name: str | None = None
    why: str | None = None


class Lattice:
    def __init__(self, link: LatticeLink, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.link = link
        self._transport = transport
        self._http: httpx.AsyncClient | None = None
        self._paused: dict[str, float] = {}  # a question, and until when it isn't asked
        self._places: dict[str, tuple[float, str | None]] = {}  # a place as an area names it: when asked, and its id

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            headers = {"Authorization": f"Bearer {self.link.token}"} if self.link.token else {}
            self._http = httpx.AsyncClient(
                base_url=(self.link.url or "").rstrip("/"),
                headers=headers,
                timeout=self.link.timeout,
                transport=self._transport,
            )
        return self._http

    def _asks(self, question: str) -> bool:
        return bool(self.link.url) and time.monotonic() >= self._paused.get(question, 0.0)

    def _leave(self, question: str) -> None:
        self._paused[question] = time.monotonic() + PAUSE_S

    @property
    def _ns(self) -> str:
        return f"/api/ns/{quote(self.link.namespace)}"

    async def downstream(self, entities: list[str], depth: int = 6) -> list[dict[str, Any]] | None:
        """``[{id, name, kind, depth}]``, nearest first, or None when Lattice isn't configured or doesn't answer."""
        if not entities or not self._asks("impact"):
            return None
        found: dict[str, dict[str, Any]] = {}
        try:
            for e in entities:
                r = await self._client().get(
                    f"{self._ns}/entities/{quote(e)}/impact",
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
            self._leave("impact")
            return None
        return sorted(found.values(), key=lambda x: x["depth"])

    async def resolve(self, places: Iterable[str]) -> dict[str, str | None]:
        """Each place's id now, following merges: None for one that names nothing, or more than one thing."""
        t, places = time.monotonic(), list(places)
        old = [p for p in places if p not in self._places or t - self._places[p][0] > PLACES_S]
        if old:
            r = await self._client().post(f"{self._ns}/lookup", json={"refs": old})
            r.raise_for_status()
            got = r.json()["entities"]
            self._places |= {p: (t, x if isinstance(x := got.get(p), str) else None) for p in old}
        return {p: self._places[p][1] for p in places}

    def unknown(self, places: Iterable[str]) -> list[str]:
        """The places that Lattice knew no one thing by when it was last asked."""
        return [p for p in places if p in self._places and self._places[p][1] is None]

    async def area(self, entities: list[str], places: list[str], hierarchy: str | None = None) -> Found:
        """The nearest of ``places`` at or above the first of ``entities`` that is under one, in a hierarchy (the only
        one there is, when left out)."""
        if not self.link.url:
            return Found(why="this node isn't told where Lattice is")
        if not entities:
            return Found(why="the event names no thing")
        silent = Found(why="Lattice didn't say where it is")
        if not self._asks("area"):
            return silent
        try:
            ids = {x: p for p, x in reversed((await self.resolve(places)).items()) if x}
            unplaced = None
            for e in entities:
                r = await self._client().get(f"{self._ns}/hierarchies/{quote(hierarchy or '-', safe='')}/path", params={"ref": e})
                if r.status_code == 404:  # it knows no such thing, or no such hierarchy
                    unplaced = r.json().get("error")
                    continue
                r.raise_for_status()
                above = [list(reversed(p)) for p in r.json()["paths"]]  # from the thing up; two when it has two parents
                near = [(n, x) for p in above for n, x in enumerate(p) if x["id"] in ids]
                if near:
                    _, x = min(near, key=lambda at: at[0])
                    return Found(place=ids[x["id"]], id=x["id"], name=x.get("name"))
            return Found(why=f"Lattice says: {unplaced}" if unplaced else "it is in no area")
        except (httpx.HTTPError, KeyError, TypeError, ValueError, AttributeError) as err:
            log.warning("Lattice didn't say where %s is; asking again in %.0f s: %s", ", ".join(entities), PAUSE_S, err)
            self._leave("area")
            return silent

    async def misplaced(self, places: list[str], hierarchy: str | None = None) -> list[str]:
        """What is wrong with these areas, for whoever sends them: places it doesn't know, or no such hierarchy."""
        if not self.link.url:
            return ["this node isn't told where Lattice is (lattice.url), so nothing is in an area"]
        try:
            for p in places:
                self._places.pop(p, None)
            found = await self.resolve(places)
            r = await self._client().get(f"{self._ns}/hierarchies")
            r.raise_for_status()
            names = [h["name"] for h in r.json()["hierarchies"]]
        except (httpx.HTTPError, KeyError, TypeError, ValueError, AttributeError) as err:
            return [f"Lattice couldn't be asked about the areas: {err or type(err).__name__}"]
        out = [f"Lattice knows no one thing by {p!r}, so nothing is in that area" for p, x in found.items() if x is None]
        if hierarchy is not None and hierarchy not in names:
            out.append(f"Lattice has no hierarchy {hierarchy!r}, so nothing is in an area (have: {', '.join(names)})")
        elif hierarchy is None and len(names) != 1:
            out.append(f"areas must say which hierarchy, so nothing is in an area until then (have: {', '.join(names)})")
        return out

    async def close(self) -> None:
        if self._http is not None:
            await self._http.aclose()
