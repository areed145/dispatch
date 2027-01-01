"""What Dispatch asks Lattice: what a failure reaches (the entities downstream of a case's, along its ontology's impact
relations), which area a thing is in (the nearest place above it that a trigger's ``areas`` names), and what a thing is
called.

Lattice owns what things are and how they connect; Dispatch only asks, once, when a trigger opens a case or a rule pages,
and keeps the answer there. Lattice being slow or down never holds a case or a page back: the case opens without an impact,
and goes where its process says. Each question is then left alone for a minute, so a backlog of alarms doesn't wait on it
one by one.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any
from urllib.parse import quote

import httpx
from pydantic import BaseModel, field_validator

from .settings import KEPT, Model, env

log = logging.getLogger("dispatch.lattice")

PAUSE_S = 60.0


def _plain(err: Exception) -> str:
    """What went wrong, without the address, which may have a password in it."""
    return f"it answered {err.response.status_code}" if isinstance(err, httpx.HTTPStatusError) else type(err).__name__


class LatticeLink(Model):
    """Where to ask what a case affects, which area it is in and what a thing is called. Off unless ``url`` is set."""

    url: str | None = None
    namespace: str = "home"
    token: str | None = None
    timeout: float = 3.0

    @field_validator("token")
    @classmethod
    def _env(cls, v: str | None) -> str | None:
        return env(v) or None


class Reach(BaseModel):
    """What a failure reaches, nearest first."""

    entities: list[dict[str, Any]] = []  # each its id, name, kind and depth
    truncated: bool = False  # Lattice stopped counting, so there are more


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
        self._places: dict[tuple[str, str], str | None] = {}  # a namespace and a place in it as an area names it, and its id

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            headers = {"Authorization": f"Bearer {self.link.token}"} if self.link.token else {}
            self._http = httpx.AsyncClient(
                base_url=(self.link.url or "").rstrip("/"),
                headers=headers,
                timeout=self.link.timeout,
                transport=self._transport,
                limits=KEPT,
            )
        return self._http

    def _asks(self, question: str) -> bool:
        return bool(self.link.url) and time.monotonic() >= self._paused.get(question, 0.0)

    def _leave(self, question: str) -> None:
        self._paused[question] = time.monotonic() + PAUSE_S

    def _in(self, namespace: str | None) -> str:
        """The path of a namespace: the node's own when none is given."""
        return f"/api/ns/{quote(namespace or self.link.namespace, safe='')}"

    async def downstream(self, entities: list[str], depth: int = 6, *, namespace: str | None = None) -> Reach | None:
        """What is downstream of the entities, or None when Lattice isn't configured or doesn't answer."""
        if not entities or not self._asks("impact"):
            return None
        found: dict[str, dict[str, Any]] = {}
        truncated = False
        try:
            for e in entities:
                r = await self._client().get(
                    f"{self._in(namespace)}/entities/{quote(e)}/impact",
                    params={"direction": "downstream", "depth": depth},
                )
                if r.status_code == 404:  # an entity Lattice doesn't know affects nothing it knows of
                    continue
                r.raise_for_status()
                said = r.json()
                truncated = truncated or bool(said.get("truncated"))
                for x in said["entities"]:
                    row = {"id": x["id"], "name": x.get("name"), "kind": x.get("kind"), "depth": x["depth"]}
                    if x["id"] not in entities and (x["id"] not in found or row["depth"] < found[x["id"]]["depth"]):
                        found[x["id"]] = row
        except Exception as err:  # whatever it is, the case still has to open
            log.warning(
                "Lattice didn't say what %s affects; asking again in %.0f s: %s", ", ".join(entities), PAUSE_S, _plain(err)
            )
            self._leave("impact")
            return None
        return Reach(entities=sorted(found.values(), key=lambda x: x["depth"]), truncated=truncated)

    async def name(self, entity: str, *, namespace: str | None = None) -> str | None:
        """What Lattice calls a thing, for a page about it. None when it has no name for it, or can't be asked: whoever is
        paged is told all the same, so this never raises and never takes longer than ``timeout`` in all."""
        if not self._asks("name"):
            return None
        try:
            async with asyncio.timeout(self.link.timeout):
                r = await self._client().get(f"{self._in(namespace)}/entities/{quote(entity, safe='')}")
                if r.status_code == 404:
                    return None
                r.raise_for_status()
                said = r.json().get("name")
                return str(said) if said else None
        except Exception as err:
            log.warning("Lattice didn't say what %s is called; asking again in %.0f s: %s", entity, PAUSE_S, _plain(err))
            self._leave("name")
            return None

    async def _one(self, ns: str, place: str) -> None:
        """Learn the one thing a place names now, following merges. A GET, so a token that may only read is enough."""
        r = await self._client().get(f"{self._in(ns)}/lookup", params={"ref": place})
        got = []
        if r.status_code != 400:  # which is not a reference at all
            r.raise_for_status()
            got = r.json()["entities"]
        self._places[ns, place] = (
            str(got[0]) if len(got) == 1 else None
        )  # kept as it arrives: with many, some may not come in time

    async def _resolve(self, ns: str, places: list[str], *, again: bool = False) -> dict[str, str | None]:
        """Each place's id: None for one that names nothing, or more than one thing. One that was learned is kept, and only
        :meth:`misplaced` asks ``again``, so that an alarm doesn't wait for it."""
        await asyncio.gather(*(self._one(ns, p) for p in places if again or (ns, p) not in self._places))
        return {p: self._places[ns, p] for p in places}

    async def ids(self, things: list[str], *, namespace: str | None = None) -> tuple[list[str], list[str]]:
        """The ids of things that a setup names, each by its id or by a reference such as ``element=northfield/W-1``, and the
        references that name no one thing or can't be asked about now. Work about them opens all the same: this never raises,
        and never takes longer than ``timeout`` in all."""
        ns, refs = namespace or self.link.namespace, [t for t in things if "=" in t]
        found: dict[str, str | None] = {}
        if refs and self._asks("ids"):
            try:
                async with asyncio.timeout(self.link.timeout):  # one that named nothing may be there by now
                    found = await self._resolve(ns, refs, again=any(self._places.get((ns, r)) is None for r in refs))
            except Exception as err:
                log.warning("Lattice didn't say which things are %s: %s", ", ".join(refs), _plain(err))
                self._leave("ids")
                found = {r: self._places.get((ns, r)) for r in refs}  # what it said before
        ids = [found.get(t) if "=" in t else t for t in things]
        return list(dict.fromkeys(i for i in ids if i)), [r for r in refs if not found.get(r)]

    async def area(
        self, entities: list[str], places: list[str], hierarchy: str | None = None, *, namespace: str | None = None
    ) -> Found:
        """The nearest of ``places`` at or above the first of ``entities`` that is under one, in a hierarchy (the only
        one there is, when left out). Whatever goes wrong here, the alarm still has to reach someone: it never raises, and
        never takes longer than ``timeout`` in all."""
        if not self.link.url:
            return Found(why="this node isn't told where Lattice is")
        if not entities:
            return Found(why="the event names no thing")
        if self._asks("area"):
            try:
                async with asyncio.timeout(self.link.timeout):
                    return await self._area(namespace or self.link.namespace, entities, places, hierarchy)
            except Exception as err:
                log.warning(
                    "Lattice didn't say where %s is; asking again in %.0f s: %s", ", ".join(entities), PAUSE_S, _plain(err)
                )
                self._leave("area")
        return Found(why="Lattice didn't say where it is")

    async def _area(self, ns: str, entities: list[str], places: list[str], hierarchy: str | None) -> Found:
        ids = {x: p for p, x in reversed((await self._resolve(ns, places)).items()) if x}
        unplaced = None
        for e in entities:
            r = await self._client().get(f"{self._in(ns)}/hierarchies/{quote(hierarchy or '-', safe='')}/path", params={"ref": e})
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

    async def above(
        self, things: list[str], hierarchy: str | None = None, *, namespace: str | None = None
    ) -> tuple[dict[str, list[list[dict[str, Any]]]], str | None]:
        """What each thing is at: its paths from itself up to the top of a hierarchy, none for one Lattice doesn't know. And why
        some couldn't be asked about, if they couldn't. A person waits for this answer, so it is always asked again."""
        out: dict[str, list[list[dict[str, Any]]]] = {}
        if not self.link.url:
            return out, "this node isn't told where Lattice is"

        async def one(thing: str) -> None:
            r = await self._client().get(
                f"{self._in(namespace)}/hierarchies/{quote(hierarchy or '-', safe='')}/path", params={"ref": thing}
            )
            if r.status_code == 404:
                out[thing] = []
                return
            r.raise_for_status()
            out[thing] = [[{"id": x["id"], "name": x.get("name")} for x in reversed(p)] for p in r.json()["paths"]]

        try:
            async with asyncio.timeout(self.link.timeout):
                await asyncio.gather(*(one(t) for t in things))
        except Exception as err:
            log.warning("Lattice didn't say where %s is: %s", ", ".join(things), _plain(err))
            return out, "Lattice didn't say where everything is"
        return out, None

    async def misplaced(
        self, places: list[str], hierarchy: str | None = None, *, namespace: str | None = None
    ) -> tuple[list[str], str | None]:
        """What is wrong with these areas (a place it doesn't know, no such hierarchy, a token it refuses), and why it
        couldn't be asked, if it couldn't."""
        if not self.link.url:
            return ["this node isn't told where Lattice is (lattice.url), so nothing is in an area"], None
        try:
            found = await self._resolve(namespace or self.link.namespace, places, again=True)
            r = await self._client().get(f"{self._in(namespace)}/hierarchies")
            r.raise_for_status()
            names = [h["name"] for h in r.json()["hierarchies"]]
        except httpx.HTTPStatusError as err:
            refused = f"Lattice refuses to be asked about areas ({_plain(err)}), so nothing is in one"
            return ([refused], None) if err.response.status_code < 500 else ([], _plain(err))
        except httpx.InvalidURL:
            return ["lattice.url is no address, so nothing is in an area"], None
        except Exception as err:
            return [], _plain(err)
        out = [f"Lattice knows no one thing by {p!r}, so nothing is in that area" for p, x in found.items() if x is None]
        if hierarchy is not None and hierarchy not in names:
            out.append(f"Lattice has no hierarchy {hierarchy!r}, so nothing is in an area (have: {', '.join(names)})")
        elif hierarchy is None and len(names) != 1:
            out.append(f"areas must say which hierarchy, so nothing is in an area until then (have: {', '.join(names)})")
        return out, None

    async def close(self) -> None:
        if self._http is not None:
            await self._http.aclose()
