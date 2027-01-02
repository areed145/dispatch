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

from .db import Database, dumps, iso, loads, now, parse_time
from .errors import Unreachable, WorkError
from .models import Case, CaseState, Task, Triage
from .notes import ShiftNote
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
# the routes that change one case, one shelved alarm or one note on a case
PASSED = re.compile(r"^/(cases|tasks|shelved|notes|waiting-changes)/(\w+)(/[a-z]+|/retrospective/skip)?\Z", re.ASCII)

DDL = """
CREATE TABLE IF NOT EXISTS dispatch_copies (
  id      TEXT PRIMARY KEY,
  site    TEXT NOT NULL,
  state   TEXT NOT NULL,
  triage  TEXT,
  process TEXT NOT NULL,
  owed_by TEXT,
  asks    TEXT,
  learned INTEGER,
  opened  TEXT NOT NULL,
  about   TEXT NOT NULL,
  tasks   TEXT NOT NULL,
  decided INTEGER NOT NULL,
  body    TEXT NOT NULL,
  history TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS dispatch_copies_state ON dispatch_copies (state, opened);
CREATE TABLE IF NOT EXISTS dispatch_sites (
  site    TEXT PRIMARY KEY,
  store   TEXT NOT NULL,
  version INTEGER NOT NULL,
  heard   TEXT NOT NULL,
  roles   TEXT NOT NULL,
  aside   TEXT
);
CREATE TABLE IF NOT EXISTS dispatch_store (
  id    TEXT PRIMARY KEY,
  given INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS dispatch_changed (
  version {serial},
  case_id TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS dispatch_changed_case ON dispatch_changed (case_id)
"""

# Columns added after the first release, for stores made before them.
ADDED_COLUMNS = [
    ("dispatch_copies", "asks", "TEXT"),
    ("dispatch_copies", "learned", "INTEGER"),
    ("dispatch_sites", "aside", "TEXT"),
]

# What a case shows is in these tables, by the column that names it. The database itself notes each change to one, since not
# every change records an event about the case: an alert that clears after its case closed, or one page about several.
SHOWN = {
    "dispatch_cases": "id",
    "dispatch_tasks": "case_id",
    "dispatch_alerts": "case_id",
    "dispatch_decisions": "case_id",
    "dispatch_retrospectives": "case_id",
    "dispatch_pages": "case_id",
    "dispatch_notes": "case_id",
}
NOTE = "DELETE FROM dispatch_changed WHERE case_id = {c}; INSERT INTO dispatch_changed (case_id) VALUES ({c});"
FUNCTION = f"""CREATE OR REPLACE FUNCTION dispatch_note_change() RETURNS trigger AS $$
DECLARE c TEXT := to_jsonb(NEW) ->> TG_ARGV[0];
BEGIN IF c IS NOT NULL THEN {NOTE.format(c="c")} END IF; RETURN NULL; END $$ LANGUAGE plpgsql"""


def note_changes(db: Database, tables: list[str]) -> None:
    """Have the database keep the version at which each case last changed. A case from before that counts as changed now."""
    with db.transaction() as cur:
        if db.dialect == "postgres":
            cur.execute(FUNCTION)
        for table in tables:
            column = SHOWN[table]
            if db.dialect == "postgres":
                cur.execute(
                    f"CREATE OR REPLACE TRIGGER {table}_changed AFTER INSERT OR UPDATE ON {table} "
                    f"FOR EACH ROW EXECUTE FUNCTION dispatch_note_change('{column}')"
                )
                continue
            for on in ("INSERT", "UPDATE"):
                cur.execute(
                    f"CREATE TRIGGER IF NOT EXISTS {table}_changed_{on.lower()} AFTER {on} ON {table} "
                    f"WHEN NEW.{column} IS NOT NULL BEGIN {NOTE.format(c=f'NEW.{column}')} END"
                )
        cur.execute(
            "INSERT INTO dispatch_changed (case_id) SELECT id FROM dispatch_cases "
            "WHERE id NOT IN (SELECT case_id FROM dispatch_changed) ORDER BY opened"
        )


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


def _looked_back(case: dict[str, Any]) -> tuple[str | None, int]:
    """Who is asked to look back on a case, and whether anyone has. A site with an older release says neither."""
    return case.get("retrospective_owed_by"), int(bool(case.get("retrospective")))


class Sites:
    """The hub's side: copies of the cases that sites work, and the way back to them."""

    def __init__(self, svc: DispatchService) -> None:
        self.svc, self.db = svc, svc.db
        self.db.script(DDL)
        self._up: dict[str, bool] = {}  # whether each answered when last asked
        self._heard: dict[str, datetime] = {}
        self._roles: dict[str, dict[str, list[str]]] = {}
        self._aside: dict[str, dict[str, list[dict[str, Any]]]] = {}  # what is shelved or deferred at each
        self._asking: dict[str, asyncio.Lock] = {}
        self._problems: dict[str, list[str]] = {}  # what each site couldn't do with what it was told
        for r in self.db.query("SELECT * FROM dispatch_sites"):
            self._roles[r["site"]] = loads(r["roles"])
            self._aside[r["site"]] = loads(r.get("aside") or "{}")
            if heard := parse_time(r["heard"]):
                self._heard[r["site"]] = heard

    def fill(self) -> None:
        """Copies that an older release took have what the newer columns say only in their body, and a site sends a case again
        only when it changes."""
        with self.db.transaction():
            for r in self.db.query("SELECT id, body FROM dispatch_copies WHERE learned IS NULL"):
                sql = "UPDATE dispatch_copies SET asks = ?, learned = ? WHERE id = ?"
                self.db.execute(sql, (*_looked_back(loads(r["body"])), r["id"]))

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
        self._problems[site] = list(got.get("problems") or [])
        aside = got.get("aside") or {}  # an older one doesn't say
        if (got["store"], got["version"], got["roles"], aside) == (
            store,
            version,
            self._roles.get(site),
            self._aside.get(site, {}),
        ):
            return False
        with self.db.transaction():
            if got["store"] != store:  # its database was made anew, so nothing in the old one can change again
                self.db.execute("DELETE FROM dispatch_copies WHERE site = ?", (site,))
            for c in got["cases"]:
                about = dict.fromkeys([*c["entities"], *(e for a in c["alerts"] for e in a["entities"])])
                asks, learned = _looked_back(c)
                row = {
                    "id": c["id"],
                    "site": site,
                    "state": c["state"],
                    "triage": c["triage"],
                    "process": c["process"],
                    "owed_by": c["decision_owed_by"],
                    "asks": asks,
                    "learned": learned,
                    "opened": c["opened"],
                    "about": dumps(list(about)),
                    "tasks": dumps([t["id"] for t in c["tasks"]]),
                    "decided": int(bool(c["decisions"])),
                    "history": dumps(c.pop("history")),
                    "body": dumps(c),
                }
                new = ", ".join(f"{k} = excluded.{k}" for k in row if k != "id")
                self.db.execute(
                    f"INSERT INTO dispatch_copies ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)}) "
                    f"ON CONFLICT (id) DO UPDATE SET {new}",
                    list(row.values()),
                )
            self.db.execute(
                "INSERT INTO dispatch_sites (site, store, version, heard, roles, aside) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (site) DO UPDATE SET store = excluded.store, version = excluded.version, heard = excluded.heard, "
                "roles = excluded.roles, aside = excluded.aside",
                (site, got["store"], got["version"], iso(self._heard[site]), dumps(got["roles"]), dumps(aside)),
            )
        self._roles[site], self._aside[site] = got["roles"], aside
        return bool(got["more"])

    # -- reading them ----------------------------------------------------------------------------------------
    def status(self) -> list[dict[str, Any]]:
        """Each site with a Dispatch of its own: whether it answers, and when it last did."""
        return [self._mark(s) | {"problems": self._problems.get(s, [])} for s in self.names]

    def _mark(self, site: str) -> dict[str, Any]:
        return {"site": site, "heard": iso(self._heard.get(site)), "reachable": self._up.get(site, False)}

    def _bodies(self, limit: int = -1, **by: Any) -> list[dict[str, Any]]:
        """Copies, newest first, whose columns are what ``by`` says. ``about`` and ``tasks`` take an id among theirs."""
        if not (names := self.names):  # a site that is no longer listed has its cases left alone, and not shown
            return []
        marks = ",".join("?" for _ in names)
        sql, args = f"SELECT site, body FROM dispatch_copies WHERE site IN ({marks})", [*names]
        for column, value in by.items():
            if value is not None:
                sql += f" AND {column} LIKE ?" if column in ("about", "tasks") else f" AND {column} = ?"
                args.append(f'%"{value}"%' if column in ("about", "tasks") else value)
        sql += " ORDER BY opened DESC" + (f" LIMIT {int(limit)}" if limit >= 0 else "")
        return [loads(r["body"]) | {"copied": self._mark(r["site"])} for r in self.db.query(sql, args)]

    def detail(self, case_id: str) -> dict[str, Any] | None:
        for body in self._bodies(id=case_id):
            kept = self.db.one("SELECT history FROM dispatch_copies WHERE id = ?", (case_id,)) or {}
            return body | {"history": loads(kept.get("history") or "[]")}
        return None

    def aside(self, what: str) -> list[dict[str, Any]]:
        """What is ``shelved``, the ``deferrals`` or the ``changes`` that wait for somebody, at the sites, as each last said."""
        return [x | {"site": s} for s in self.names for x in self._aside.get(s, {}).get(what) or []]

    def owner(self, what: str, ref: str) -> str | None:
        """The site that works a case, or the case a task is in, or where an alarm is shelved."""
        if what == "shelved":
            return next((str(x["site"]) for x in self.aside("shelved") if x["id"] == ref), None)
        if what == "waiting-changes":
            return next((str(x["site"]) for x in self.aside("changes") if x["id"] == ref), None)
        if what == "notes":
            return next((s for n, s in self._noted() if n.id == ref), None)
        found = self._bodies(1, **{"id" if what == "cases" else "tasks": ref})
        return str(found[0]["copied"]["site"]) if found else None

    def _noted(self) -> list[tuple[ShiftNote, str]]:
        """The notes on the open cases at the sites, and the site each is at."""
        at = [(n, str(b["copied"]["site"])) for b in self._bodies(state="open") for n in b.get("notes") or []]
        return [(ShiftNote.model_validate(n), site) for n, site in at]

    def notes(self) -> list[ShiftNote]:
        return [n for n, _ in self._noted()]

    def step_of(self, correlation: str | None, by: str | None = None, command: str | None = None) -> dict[str, Any] | None:
        """The open case at a site that a chain of messages is about, with the ``step`` a person has or can take: of several
        teams' steps the one that asked for a ``command``, else ``by``'s own, else the newest."""
        if not self.names or not correlation:
            return None
        body = next((b for b in self._bodies(state="open") if b["correlation"] == correlation), None)
        if body is None:
            return None
        steps = [t for t in body["tasks"] if t["state"] in ("ready", "claimed")]
        mine = [t for t in steps if not str(t["assignee"] or t["queue"] or "").startswith("agent:")]
        mine.sort(key=lambda t: by is not None and t["assignee"] == by)
        mine.sort(key=lambda t: command is not None and (t.get("command") or {}).get("id") == command)
        return body | {"step": mine[-1] if mine else None}

    def cases(
        self,
        *,
        state: CaseState | None,
        process: str | None,
        entity: str | None,
        triage: Triage | None,
        decision_owed_by: str | None,
        retrospective_owed_by: str | None = None,
        site: str | None = None,
        limit: int = -1,
    ) -> list[Case]:
        by = {"state": state and state.value, "triage": triage and triage.value, "process": process, "site": site}
        found = self._bodies(limit, **by, about=entity, owed_by=decision_owed_by, asks=retrospective_owed_by)
        return [Case.model_validate(b) for b in found]

    def work_for(self, person: str, roles: list[str]) -> list[Task]:
        """What waits on someone at the sites, by the roles each site says they hold there and the ones their sign-in gives."""
        signed_in = roles if self.svc.cfg.sign_in is not None else []
        out = []
        for b in self._bodies(state="open"):
            queues = {person, *signed_in, *self._roles.get(b["copied"]["site"], {}).get(person, [])}
            for t in b["tasks"]:
                if t["state"] not in ("ready", "claimed"):
                    continue
                offered = (t.get("offer") or {}).get("person") == person
                if t["assignee"] == person or (t["assignee"] is None and t["queue"] in queues) or offered:
                    out.append(Task.model_validate(t | {"copied": b["copied"]}))
        return out

    def unclaimed(self) -> list[Task]:
        return [
            Task.model_validate(t | {"copied": b["copied"]})
            for b in self._bodies(state="open")
            for t in b["tasks"]
            if t["state"] == "ready" and t["assignee"] is None
        ]

    def queues(self) -> list[dict[str, Any]]:
        waiting = [(t.queue, t.escalated) for t in self.unclaimed()]
        return [
            {"queue": q, "waiting": len(late := [e for x, e in waiting if x == q]), "escalated": sum(late)}
            for q in dict.fromkeys(q for q, _ in waiting)
        ]

    def decisions(self, *, entity: str | None, case_id: str | None, process: str | None) -> list[dict[str, Any]]:
        return [d for b in self._bodies(id=case_id, process=process, about=entity, decided=1) for d in b["decisions"]]

    def retrospectives(self, *, entity: str | None, case_id: str | None, process: str | None) -> list[dict[str, Any]]:
        return [b["retrospective"] for b in self._bodies(id=case_id, process=process, about=entity, learned=1)]

    # -- answering -------------------------------------------------------------------------------------------
    async def pass_on(self, site: str, asked: dict[str, Any]) -> tuple[int, Any]:
        """Have a site do what someone asked for here, and return its answer as it gave it."""
        try:
            got = await self.svc.bus.ask(PASS, site, asked | {"at": iso(now())}, PASS_S)
        except Unreachable:
            self._up[site] = False
            raise
        except RuntimeError as e:  # it failed over there, maybe halfway
            log.error("%s", e)
            raise Unreachable(site, unsure=True) from e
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
            row = self.db.one("SELECT id, given FROM dispatch_store")
            self.store = str(row["id"]) if row else secrets.token_hex(8)
            if row is None:
                self.db.execute("INSERT INTO dispatch_store (id, given) VALUES (?, 0)", (self.store,))
            self.given = int(row["given"]) if row else 0  # the newest version the hub was told of
        note_changes(self.db, [t for t in SHOWN if t != "dispatch_pages" or svc.paging])
        self.heard = now()  # it gets its full patience after a start
        self.waiting: str | None = "it hasn't started yet"  # why the hub gets no answers
        self._problems: list[str] = []
        self._stuck: set[str] = set()  # agents' steps that can't be passed over
        self.do: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]] | None = None  # the HTTP API, once there is one

    @property
    def silent(self) -> timedelta:
        return now() - self.heard

    async def answer(self) -> None:
        """Start answering the hub. When that fails it is said by the health check, and tried again with each sweep."""
        try:
            await self.svc.bus.answer(COPIES, self.copies)
            await self.svc.bus.answer(PASS, self.passed)
            self.waiting = None
        except Exception as e:
            self.waiting = str(e) or type(e).__name__
            log.error("the hub gets no answers from here yet: %s", self.waiting)

    def _is_hub(self, site: str) -> None:
        link = self.svc.file.hub
        if link is None or site != link.site:
            raise PermissionError(f"{site} is not this site's hub")

    async def copies(self, asked: dict[str, Any], site: str) -> dict[str, Any]:
        """The cases that changed since the hub last asked, oldest change first, and who holds which role here now."""
        self._is_hub(site)
        self.heard = now()
        self._on_call(asked.get("overrides") or [])
        since = int(asked.get("since") or 0) if asked.get("store") == self.store else 0
        if since > self.given:  # an older database was put back, so the hub has cases from after it
            self.store, self.given, since = secrets.token_hex(8), 0, 0
            self.db.execute("UPDATE dispatch_store SET id = ?, given = 0", (self.store,))
        with self.db.transaction():
            if self.db.dialect == "postgres":  # wait for whoever is writing: their change may have a version before the last
                self.db.execute("LOCK TABLE dispatch_changed IN SHARE MODE")
            rows = self.db.query(
                "SELECT case_id, MAX(version) AS version FROM dispatch_changed WHERE version > ? GROUP BY case_id "
                "ORDER BY MAX(version) LIMIT ?",
                (since, MOST + 1),
            )
        cases: list[dict[str, Any]] = []
        room, version = ROOM, since
        for r in rows[:MOST]:
            body = self.svc.case_detail(r["case_id"])
            for e in body["history"]:  # whether this site's Relay has it yet is nothing the hub is told of when it changes
                e.pop("sent", None)
            size = len(dumps(body))
            for part in ("history", "pages", "alerts", "impact", "data"):  # the hub has every event on Relay as well
                if size > ROOM:
                    body[part] = type(body[part])()
                    size = len(dumps(body))
            if cases and size > room:
                break
            cases.append(body)
            room, version = room - size, int(r["version"])
        if version > self.given:  # before the hub has it, so what the hub has is never newer than this says
            self.given = version
            self.db.execute("UPDATE dispatch_store SET given = ?", (version,))
        people = {*self.svc.cfg.roles, *(p for x in self.svc.rota() for p in x.people)}
        return {
            "store": self.store,
            "version": version,
            "more": len(cases) < len(rows),
            "cases": cases,
            "roles": {p: self.svc.roles_of(p) for p in sorted(people)},
            "problems": self._problems,
            "aside": self.svc.shelf.own(),
        }

    def _on_call(self, given: list[dict[str, Any]]) -> None:
        """Put whoever the hub put on call on call here too, for the roles this site shares with it."""
        link = self.svc.file.hub
        assert link is not None
        want = {o.id: o for x in given if (o := Override.model_validate(x)).role in link.roles}
        # nobody here could page them, and in place of the rota they would keep everyone else from being paged
        unknown = [o for o in want.values() if o.person not in self.svc.people()]
        problems = [
            f"{o.role} still goes by the rota here: {o.person}, put on call at {link.site}, is in no role or rota"
            for o in unknown
        ]
        for o in unknown:
            del want[o.id]
        if problems != self._problems:
            self._problems = problems
            for p in problems:
                log.warning("%s", p)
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

    async def passed(self, asked: dict[str, Any], site: str) -> dict[str, Any]:
        """Do what someone at the hub asked for, by this site's own rules."""
        self._is_hub(site)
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
                if r["id"] not in self._stuck:
                    self._stuck.add(r["id"])
                    log.warning("the step %s waits for its agent: %s", r["id"], e)
        return done
