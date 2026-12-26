"""Several Dispatches in one deployment: each site's works that site's cases, and the hub's has copies of them.

A case belongs to the Dispatch at the site it is about, from its first alert to its end, whether or not the hub can be
reached. Nothing changes hands when a link drops, so nothing has to be merged when it returns. The hub asks each site,
over Relay's request and reply, for the cases that changed since it last asked, and passes on what a person answers there::

    sites:                          # at the hub: the sites with a Dispatch of their own
      hewie: {every: 2s}
    hub: {site: lake, roles: [on-call]}      # at a site: the hub that may ask

- The hub opens no case and pages nobody for what one of its ``sites`` says (:meth:`Sites.works`).
- A copy is the site's own ``case_detail``. It is replaced whole, and only the site's answer replaces it.
- An answer that can't reach the site is refused. It is never kept, because by the time it arrived someone at the site
  may have done something else.
- The request also carries who the hub put on call, for the roles the site lists. While cut off,
  the site goes by the last it heard.
"""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from pydantic import Field, field_validator

from .db import dumps, iso, loads, now, parse_time
from .errors import Unreachable, WorkError
from .models import Case, CaseState, Task, Triage
from .oncall import Override
from .settings import Model, parse_duration

if TYPE_CHECKING:
    from .service import DispatchService

log = logging.getLogger("dispatch.sites")

COPIES, PASS = "work.copy.read", "work.answer.pass"  # what the hub asks a site
ASK_S, PASS_S = 5.0, 10.0  # seconds to wait for each
MOST = 50  # cases in one answer
ROOM = 400_000  # bytes of cases in one answer: NATS carries a megabyte
LATE = timedelta(seconds=15)  # an answer that took longer than this to arrive waited out a dead link, so it isn't used
PASSED = re.compile(r"^/(cases|tasks)/([^/]+)(/[a-z]+)?$")  # the routes that change one case

DDL = """
CREATE TABLE IF NOT EXISTS dispatch_copies (
  id      TEXT PRIMARY KEY,
  site    TEXT NOT NULL,
  state   TEXT NOT NULL,
  opened  TEXT NOT NULL,
  body    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS dispatch_copies_state ON dispatch_copies (state, opened);
CREATE TABLE IF NOT EXISTS dispatch_sites (
  site    TEXT PRIMARY KEY,
  store   TEXT NOT NULL,
  version INTEGER NOT NULL,
  heard   TEXT NOT NULL,
  roles   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS dispatch_store (
  id TEXT PRIMARY KEY
)
"""


class SiteLink(Model):
    """At the hub: a site whose own Dispatch works its cases."""

    every: str = Field("2s", description="How often to ask it what changed")

    @field_validator("every")
    @classmethod
    def _every(cls, v: str) -> str:
        if parse_duration(v) <= timedelta(0):
            raise ValueError("every must be longer than zero")
        return v


class HubLink(Model):
    """At a site: the hub that keeps copies of its cases and passes answers on."""

    site: str
    roles: list[str] = Field(default_factory=list, description="The roles that the hub's on-call overrides count for here")
    agents: str = Field("2m", description="How long the hub is silent before a step for an agent is passed over")

    @field_validator("agents")
    @classmethod
    def _agents(cls, v: str) -> str:
        parse_duration(v)
        return v


class Sites:
    """The hub's side: copies of the cases that sites work, and the way back to them."""

    def __init__(self, svc: DispatchService) -> None:
        self.svc, self.db = svc, svc.db
        self.db.script(DDL)
        self._up: dict[str, bool] = {}  # whether each answered when last asked
        self._heard: dict[str, datetime] = {}
        self._roles: dict[str, dict[str, list[str]]] = {}
        self._asking: dict[str, asyncio.Lock] = {}
        for r in self.db.query("SELECT * FROM dispatch_sites"):
            self._roles[r["site"]] = loads(r["roles"])
            if heard := parse_time(r["heard"]):
                self._heard[r["site"]] = heard

    @property
    def names(self) -> list[str]:
        return sorted(self.svc.file.sites)

    def works(self, site: str) -> bool:
        """Whether a site's own Dispatch works what happens there."""
        return site in self.svc.file.sites

    # -- keeping copies --------------------------------------------------------------------------------------
    async def follow(self, site: str) -> None:
        """Keep up with one site until cancelled."""
        every = parse_duration(self.svc.file.sites[site].every).total_seconds()
        while True:
            try:
                await self.refresh(site)
            except Unreachable:
                pass
            except Exception:
                log.exception("the copies of %s's cases could not be brought up to date", site)
            await asyncio.sleep(every)

    async def refresh(self, site: str) -> None:
        """Ask a site for every case that changed since the last time, and who holds its roles."""
        async with self._asking.setdefault(site, asyncio.Lock()):
            more = True
            while more:
                had = self.db.one("SELECT store, version FROM dispatch_sites WHERE site = ?", (site,)) or {}
                ask = {
                    "store": had.get("store"),
                    "since": int(had.get("version") or 0),
                    "overrides": [o.model_dump(mode="json") for o in self.svc.overrides() if o.origin is None],
                }
                try:
                    got = await self.svc.bus.ask(COPIES, site, ask, ASK_S)
                except Exception:
                    if self._up.get(site, True):
                        log.warning("%s doesn't answer: its cases are shown as they last were", site)
                        self._said(site)
                    self._up[site] = False
                    raise
                more = self._take(site, had.get("store"), int(had.get("version") or 0), got)

    def _said(self, site: str) -> None:
        """Keep when a site was last heard, for after a restart. Not each time: that would be a write every two seconds."""
        if heard := self._heard.get(site):
            self.db.execute("UPDATE dispatch_sites SET heard = ? WHERE site = ?", (iso(heard), site))

    def _take(self, site: str, store: str | None, version: int, got: dict[str, Any]) -> bool:
        self._heard[site], self._up[site] = now(), True
        if (got["store"], got["version"], got["roles"]) == (store, version, self._roles.get(site)):
            return False
        with self.db.transaction():
            if got["store"] != store:  # its database was made anew, so nothing in the old one can change again
                self.db.execute("DELETE FROM dispatch_copies WHERE site = ?", (site,))
            for c in got["cases"]:
                self.db.execute(
                    "INSERT INTO dispatch_copies (id, site, state, opened, body) VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT (id) DO UPDATE SET state = excluded.state, body = excluded.body",
                    (c["id"], site, c["state"], c["opened"], dumps(c)),
                )
            self.db.execute(
                "INSERT INTO dispatch_sites (site, store, version, heard, roles) VALUES (?, ?, ?, ?, ?) ON CONFLICT (site) "
                "DO UPDATE SET store = excluded.store, version = excluded.version, heard = excluded.heard, "
                "roles = excluded.roles",
                (site, got["store"], got["version"], iso(self._heard[site]), dumps(got["roles"])),
            )
        self._roles[site] = got["roles"]
        return bool(got["more"])

    # -- reading them ----------------------------------------------------------------------------------------
    def status(self) -> list[dict[str, Any]]:
        """Each site with a Dispatch of its own: whether it answers, and when it last did."""
        return [{"site": s, "reachable": self._up.get(s, False), "heard": iso(self._heard.get(s))} for s in self.names]

    def _mark(self, site: str) -> dict[str, Any]:
        return {"site": site, "heard": iso(self._heard.get(site)), "reachable": self._up.get(site, False)}

    def _bodies(self, where: str = "1=1", args: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        if not (names := self.names):  # a site that is no longer listed has its cases left alone, and not shown
            return []
        marks = ",".join("?" for _ in names)
        rows = self.db.query(
            f"SELECT site, body FROM dispatch_copies WHERE site IN ({marks}) AND {where} ORDER BY opened DESC", (*names, *args)
        )
        return [loads(r["body"]) | {"copied": self._mark(r["site"])} for r in rows]

    def detail(self, case_id: str) -> dict[str, Any] | None:
        return next(iter(self._bodies("id = ?", (case_id,))), None)

    def owner(self, what: str, ref: str) -> str | None:
        """The site that works a case, or the case a task is in."""
        found = [d] if what == "cases" and (d := self.detail(ref)) else []
        if what == "tasks":
            found = [b for b in self._bodies("body LIKE ?", (f'%"{ref}"%',)) if any(t["id"] == ref for t in b["tasks"])]
        return str(found[0]["copied"]["site"]) if found else None

    def cases(
        self,
        *,
        state: CaseState | None,
        process: str | None,
        entity: str | None,
        triage: Triage | None,
        decision_owed_by: str | None,
    ) -> list[Case]:
        def fits(b: dict[str, Any]) -> bool:
            about = [*b["entities"], *(e for a in b["alerts"] for e in a["entities"])]
            return (
                (process is None or b["process"] == process)
                and (entity is None or entity in about)
                and (triage is None or b["triage"] == triage.value)
                and (decision_owed_by is None or b["decision_owed_by"] == decision_owed_by)
            )

        bodies = self._bodies("state = ?", (state.value,)) if state else self._bodies()
        return [Case.model_validate(b) for b in bodies if fits(b)]

    def work_for(self, person: str, roles: list[str]) -> list[Task]:
        """What waits on someone at the sites, by the roles each site says they hold there and the ones their sign-in gives."""
        signed_in = roles if self.svc.cfg.sign_in is not None else []
        out = []
        for b in self._bodies("state = 'open'"):
            queues = {person, *signed_in, *self._roles.get(b["copied"]["site"], {}).get(person, [])}
            for t in b["tasks"]:
                if t["state"] not in ("ready", "claimed"):
                    continue
                offered = (t.get("offer") or {}).get("person") == person
                if t["assignee"] == person or (t["assignee"] is None and t["queue"] in queues) or offered:
                    out.append(Task.model_validate(t | {"copied": b["copied"]}))
        return out

    def queues(self) -> list[dict[str, Any]]:
        waiting = [
            (t["queue"], bool(t["escalated"]))
            for b in self._bodies("state = 'open'")
            for t in b["tasks"]
            if t["state"] == "ready" and t["assignee"] is None
        ]
        return [
            {"queue": q, "waiting": len(late := [e for x, e in waiting if x == q]), "escalated": sum(late)}
            for q in dict.fromkeys(q for q, _ in waiting)
        ]

    def decisions(self, *, entity: str | None, case_id: str | None, process: str | None) -> list[dict[str, Any]]:
        out = []
        for b in self._bodies("id = ?", (case_id,)) if case_id else self._bodies("body LIKE ?", ('%"decided"%',)):
            about = [*b["entities"], *(e for a in b["alerts"] for e in a["entities"])]
            if (process is None or b["process"] == process) and (entity is None or entity in about):
                out += b["decisions"]
        return out

    # -- answering -------------------------------------------------------------------------------------------
    async def pass_on(self, site: str, asked: dict[str, Any]) -> tuple[int, Any]:
        """Have a site do what someone asked for here, and return its answer as it gave it."""
        try:
            got = await self.svc.bus.ask(PASS, site, asked | {"at": iso(now())}, PASS_S)
        except Unreachable:
            self._up[site] = False
            raise
        try:  # the answer is there: a copy that is a moment old is no reason to say it failed
            await self.refresh(site)
        except Exception as e:
            log.warning("%s took an answer, and its copy isn't up to date yet: %s", site, e)
        return int(got["status"]), got["body"]


class Hub:
    """A site's side: what it tells the hub, and what it takes from it."""

    def __init__(self, svc: DispatchService) -> None:
        self.svc, self.db = svc, svc.db
        self.db.script(DDL)
        with self.db.transaction():
            row = self.db.one("SELECT id FROM dispatch_store")
            self.store = str(row["id"]) if row else secrets.token_hex(8)
            if row is None:
                self.db.execute("INSERT INTO dispatch_store (id) VALUES (?)", (self.store,))
        self.heard = now()  # it gets its full patience after a start
        self.do: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]] | None = None  # the HTTP API, once there is one

    @property
    def silent(self) -> timedelta:
        return now() - self.heard

    async def answer(self) -> None:
        """Start answering the hub."""
        await self.svc.bus.answer(COPIES, self.copies)
        await self.svc.bus.answer(PASS, self.passed)

    async def copies(self, asked: dict[str, Any]) -> dict[str, Any]:
        """The cases that changed since the hub last asked, oldest change first, and who holds which role here now."""
        self.heard = now()
        self._on_call(asked.get("overrides") or [])
        since = int(asked.get("since") or 0) if asked.get("store") == self.store else 0
        rows = self.db.query(
            "SELECT ref, MAX(seq) AS version FROM dispatch_events WHERE seq > ? AND ref LIKE ? GROUP BY ref "
            "ORDER BY MAX(seq) LIMIT ?",
            (since, "case_%", MOST + 1),
        )
        cases: list[dict[str, Any]] = []
        room, version = ROOM, since
        for r in rows[:MOST]:
            body = self.svc.case_detail(r["ref"])
            size = len(dumps(body))
            if size > ROOM:  # the hub has every event on Relay as well
                body["history"] = []
                size = len(dumps(body))
            if cases and size > room:
                break
            cases.append(body)
            room, version = room - size, int(r["version"])
        people = {*self.svc.cfg.roles, *(p for x in self.svc.rota() for p in x.people)}
        return {
            "store": self.store,
            "version": version,
            "more": len(cases) < len(rows),
            "cases": cases,
            "roles": {p: self.svc.roles_of(p) for p in sorted(people)},
        }

    def _on_call(self, given: list[dict[str, Any]]) -> None:
        """Put whoever the hub put on call on call here too, for the roles this site shares with it."""
        link = self.svc.file.hub
        assert link is not None
        want = {o.id: o for x in given if (o := Override.model_validate(x)).role in link.roles}
        have = {o.id for o in self.svc.overrides() if o.origin == link.site}
        if set(want) == have:  # an override is never changed, only made and taken away
            return
        with self.db.transaction():
            for gone in have - set(want):
                self.db.execute("DELETE FROM dispatch_overrides WHERE id = ?", (gone,))
            for o in (want[i] for i in sorted(set(want) - have)):
                self.db.execute(
                    "INSERT INTO dispatch_overrides (id, role, person, starts, ends, by, origin) VALUES (?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT (id) DO NOTHING",
                    (o.id, o.role, o.person, iso(o.starts), iso(o.ends), o.by, link.site),
                )

    async def passed(self, asked: dict[str, Any]) -> dict[str, Any]:
        """Do what someone at the hub asked for, by this site's own rules."""
        at = parse_time(asked.get("at"))
        if at is None or abs(now() - at) > LATE:
            return {"status": 409, "body": {"detail": "this took too long to arrive, or the two sites' clocks differ"}}
        if not PASSED.match(str(asked.get("path"))) or asked.get("method") not in ("POST", "PATCH"):
            return {"status": 403, "body": {"detail": "the hub passes on answers to a case, and nothing else"}}
        if self.do is None:
            return {"status": 503, "body": {"detail": "this Dispatch has no API running"}}
        return await self.do(asked)

    async def pass_over_agents(self) -> list[str]:
        """While the hub is silent, a step for an agent that works there would hold its case up for good: go on without it."""
        link = self.svc.file.hub
        if link is None or self.silent <= parse_duration(link.agents):
            return []
        rows = self.db.query(
            "SELECT id FROM dispatch_tasks WHERE state IN ('ready', 'claimed') AND COALESCE(assignee, queue) LIKE ?", ("agent:%",)
        )
        done = []
        for r in rows:
            try:
                await self.svc.complete(r["id"], "service:dispatch", {"passed_over": f"{link.site} can't be reached"})
                done.append(r["id"])
            except WorkError as e:  # its form asks for more than that, so it stays for a person to take over
                log.warning("the step %s waits for its agent: %s", r["id"], e)
        return done
