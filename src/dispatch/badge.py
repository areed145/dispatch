"""What Dispatch asks Badge: who acts at a site, and who of them is switched on.

Badge owns who somebody is. Dispatch keeps a copy of its list for each site that ``badge.sites`` names, and goes by that, so
nothing waits on Badge: with it stopped, work is given and people are paged as before, and only changes to people wait. A site
that isn't named goes by its setup alone.

A list that would leave a role with nobody isn't taken: the last good one stays, and the health check says why.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from typing import Any

import httpx
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from .db import Database, dumps, iso, loads, now
from .settings import KEPT, Model, env, parse_duration

log = logging.getLogger("dispatch.badge")

DDL = """
CREATE TABLE IF NOT EXISTS dispatch_actors (
  site TEXT PRIMARY KEY,
  body TEXT NOT NULL,
  at   TEXT NOT NULL
)
"""


class BadgeLink(Model):
    """Where Badge is, and the sites whose people it has. Off unless ``url`` is set."""

    url: str | None = None
    token: str | None = Field(None, description="Dispatch's own token there, normally ${ENV_VAR}. It only reads")
    sites: list[str] = Field(default_factory=list, description="The sites that go by its list; the others by their setup alone")
    every: str = Field("30s", description="How often to ask who is there")
    timeout: float = Field(3.0, gt=0)

    @field_validator("token")
    @classmethod
    def _env(cls, v: str | None) -> str | None:
        return env(v) or None

    @field_validator("every")
    @classmethod
    def _duration(cls, v: str) -> str:
        if not parse_duration(v):
            raise ValueError("every is how long to wait between two questions, so it can't be nothing")
        return v

    @model_validator(mode="after")
    def _which(self) -> BadgeLink:
        if bool(self.url) != bool(self.sites):
            raise ValueError("badge needs both url and sites: where it is, and which sites go by it")
        return self


class BadgeDown(RuntimeError):
    """Badge can't say now. Worth asking again."""


class Actor(BaseModel):
    """What Dispatch keeps of a person, an agent or a service."""

    name: str
    kind: str
    made_up: bool
    site: str
    project: str
    active: bool


Listed = dict[str, Actor]


class Badge:
    def __init__(self, link: BadgeLink, db: Database, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.link, self.db = link, db
        self._transport = transport
        self._http: httpx.AsyncClient | None = None
        db.script(DDL)
        rows = db.query("SELECT site, body FROM dispatch_actors")
        # one that is no longer named counts for nothing, and is asked for anew once it is named again
        self.lists = {r["site"]: self._read(loads(r["body"]), r["site"]) for r in rows if r["site"] in link.sites}
        self.refused: dict[str, str] = {}  # a site whose newest list isn't taken, and why
        self.away: str | None = None  # why Badge didn't answer the last time

    @staticmethod
    def _read(items: Any, site: str) -> Listed:
        out = {a.name: a for a in map(Actor.model_validate, items)}
        if wrong := sorted(a.name for a in out.values() if a.site != site):
            raise ValueError(f"{', '.join(wrong)} isn't at {site}")
        return out

    async def ask(self, site: str) -> Listed:
        """Everyone Badge has at a site now."""
        if self._http is None:
            headers = {"Authorization": f"Bearer {self.link.token}"} if self.link.token else {}
            self._http = httpx.AsyncClient(
                base_url=(self.link.url or "").rstrip("/"),
                headers=headers,
                timeout=self.link.timeout,
                transport=self._transport,
                limits=KEPT,
            )
        try:
            r = await self._http.get("/api/actors", params={"site": site})
            r.raise_for_status()
            return self._read(r.json()["items"], site)
        except httpx.HTTPStatusError as e:
            raise BadgeDown(f"Badge answered {e.response.status_code}") from e
        except httpx.HTTPError as e:
            raise BadgeDown(f"Badge did not answer ({type(e).__name__})") from e
        except (ValidationError, ValueError, KeyError, TypeError) as e:
            raise BadgeDown("Badge's answer can't be read") from e

    def keep(self, site: str, listed: Listed) -> None:
        body = dumps([a.model_dump() for a in listed.values()])
        self.db.execute("DELETE FROM dispatch_actors WHERE site = ?", (site,))
        self.db.execute("INSERT INTO dispatch_actors (site, body, at) VALUES (?, ?, ?)", (site, body, iso(now())))
        self.lists[site] = listed

    def actor(self, name: str) -> Actor | None:
        return next((a for listed in self.lists.values() if (a := listed.get(name))), None)

    async def close(self) -> None:
        if self._http is not None:
            await self._http.aclose()


def roles_left_empty(roles: Mapping[str, Iterable[str]], rotas: Mapping[str, Iterable[str]], off: set[str]) -> list[str]:
    """The roles that somebody has, and nobody would with these people off. ``roles`` has each person's, and ``rotas`` the people
    of each role's shifts."""
    held: dict[str, set[str]] = {role: set(people) for role, people in rotas.items()}
    for person, theirs in roles.items():
        for role in theirs:
            held.setdefault(role, set()).add(person)
    return sorted(role for role, people in held.items() if people and people <= off)
