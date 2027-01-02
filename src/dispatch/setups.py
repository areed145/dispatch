"""Setups: what each site adds to this node, given over the API instead of the config file (areed145/relay#115).

A site is onboarded, not deployed: its processes, triggers, people and rotas change more often than the software that
runs them. ``PUT /api/setups/<site>`` takes them in the same shape as the config file, keeps them in the store, and
puts them to work without a restart. Sending a site's setup again replaces it whole, so what was left out is gone and
sending the same one twice changes nothing.

    processes: {house-alarm: {close_on: [cleared], steps: [...]}}
    triggers: [{name: hewie-alarms, open: "sigint.hewie.alert.opened", process: house-alarm}]
    routines: {smoke-alarms: {title: Test the smoke alarms, at: "10:00", every: 1mo, since: 2027-01-02, queue: on-call}}
    roles: {adam: [on-call]}
    on_call: {timezone: America/New_York, rotas: {on-call: [{people: [adam]}]}}
    paging: {escalation: {on-call: [{to: on-call}, {to: on-call, after: 5m}]}, events: [...]}

``namespace`` says which project the site is part of: the namespace in Lattice that has its things. Its triggers and page
rules hear only what is about a site in the same project, and so do the file's, whose project is ``lattice.namespace``. A
setup without one is in the node's own project, so two houses in one namespace hear each other (areed145/relay#451).

``exercise: true`` says that the project isn't real. Then it needs a namespace of its own, its cases and pages are marked, and
its pages make no sound for anyone but those in ``taking_part`` (areed145/relay#455).

The node's file comes first and a setup only adds to it: a name (a process, a trigger, a routine, a role's rota or escalation, a
page rule) belongs to the file or to one site, never to two. Roles add up, since one person may be on call at two sites.
How the node itself runs (its store, tokens, neighbors, and how pages are batched) stays in the file.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any

from pydantic import BaseModel, Field, field_validator

from .config import Config
from .db import Database, dumps, iso, loads, now
from .errors import WorkError
from .oncall import Shift, known_zone
from .paging import Level, PageRule
from .processes import BUILTIN, ProcessConfig, Processes, StepsProcess, astray_findings
from .routines import Routine
from .second_person import SecondPersonConfig
from .settings import Model
from .triggers import RuleTrigger, Trigger, build
from .visits import VisitsConfig

DDL = """
CREATE TABLE IF NOT EXISTS dispatch_setups (
  seq     {serial},
  site    TEXT NOT NULL UNIQUE,
  body    TEXT NOT NULL,
  at      TEXT NOT NULL,
  by      TEXT NOT NULL
)
"""


class SetupOnCall(Model):
    timezone: str | None = Field(None, description="The clock this site's shifts go by; the node's when left out")
    rotas: dict[str, list[Shift]] = Field(default_factory=dict)

    @field_validator("timezone")
    @classmethod
    def _zone(cls, v: str | None) -> str | None:
        return known_zone(v) if v is not None else None


class SetupPaging(Model):
    escalation: dict[str, Annotated[list[Level], Field(min_length=1)]] = Field(default_factory=dict)
    events: list[PageRule] = Field(default_factory=list)


class NotTheirs(Exception):
    """A setup that whoever sends it may not touch: they are for exercises, and it is another site's or names what is real."""


def words(body: Any) -> set[str]:
    """Every text and name in a setup, whole: whatever key a role or a person stands under, it is among them."""
    if isinstance(body, dict):
        return set(body).union(*map(words, body.values()))
    if isinstance(body, list):
        return set[str]().union(*map(words, body))
    return {body} if isinstance(body, str) else set()


class Setup(Model):
    """What one site adds, in the config file's own shape."""

    namespace: str | None = Field(
        None, min_length=1, description="The namespace in Lattice with the site's things; the node's when left out"
    )
    exercise: bool = Field(False, description="The project isn't real: its pages say so, and make no sound")
    taking_part: list[str] = Field(default_factory=list, description="Who hears an exercise's pages as they would real ones")
    processes: dict[str, ProcessConfig] = Field(default_factory=dict)
    triggers: list[dict[str, Any]] = Field(default_factory=list)
    routines: dict[str, Routine] = Field(default_factory=dict, description="What starts by the clock, by this site's own")
    roles: dict[str, list[str]] = Field(default_factory=dict)
    on_call: SetupOnCall = Field(default_factory=SetupOnCall)
    paging: SetupPaging = Field(default_factory=SetupPaging)
    second_person: SecondPersonConfig | None = Field(None, description="What it takes two people to put out of service there")
    visits: VisitsConfig | None = Field(None, description="Who works a missed check-in; nobody records where they are without it")

    def stored(self) -> dict[str, Any]:
        """As it was sent, without the defaults a later release may change."""
        return self.model_dump(mode="json", exclude_unset=True)

    def names(self) -> dict[str, list[str]]:
        """What it holds, by name: for its event, and for a person who wants to know what changed."""
        return {
            "processes": sorted(self.processes),
            "triggers": sorted(str(t.get("name")) for t in self.triggers),
            "routines": sorted(self.routines),
            "people": sorted(self.roles),
            "rotas": sorted(self.on_call.rotas),
            "escalation": sorted(self.paging.escalation),
            "page_rules": sorted(r.name for r in self.paging.events),
        }


class Stored(BaseModel):
    """A site's setup as it is kept."""

    site: str
    at: str
    by: str
    setup: Setup


class Plan(BaseModel):
    """What sending a setup did, or would do."""

    site: str
    changed: bool
    names: dict[str, list[str]]
    warnings: list[str] = Field(default_factory=list)


class Running:
    """Everything the node runs by: the file with every setup added."""

    def __init__(self, cfg: Config, changes: dict[str, list[dict[str, Any]]] | None = None) -> None:
        """``changes`` are the steps people gave a process on a screen (:mod:`dispatch.changes`), by its name."""
        self.cfg = cfg
        self.sites: dict[str, StepsProcess] = {}  # the processes a person may change, as the node's file or its site has them
        self.set_aside: dict[str, str] = {}  # a process whose changed steps don't load, and why
        try:
            self.processes = Processes(cfg.processes)
            self.triggers: list[Trigger] = [build(t) for t in cfg.triggers]
        except (LookupError, TypeError) as e:  # a plug-in that isn't installed, or an option it doesn't take
            raise ValueError(str(e.args[0] if e.args else e)) from e
        for name in cfg.processes:
            if type(p := self.processes.get(name)) is StepsProcess:
                self.sites[name] = p
        for name, steps in (changes or {}).items():
            if site := self.sites.get(name):
                try:
                    self.processes.replace(StepsProcess(name, steps, site.close_on, site.description, site.requires_decision))
                except ValueError as e:  # kept by another release, say: the site's own steps are better than not starting
                    self.set_aside[name] = str(e)


def _apart(file: Config, site: str, setup: Setup, real: dict[str | None, str]) -> None:
    """Refuse an exercise that shares a project with something real: nobody could tell their cases and pages apart."""
    if setup.namespace in (None, file.lattice.namespace):
        raise WorkError(f"{site}'s setup is an exercise, so it needs a namespace other than this node's own")
    if other := real.get(setup.namespace):
        raise WorkError(f"{site}'s setup is an exercise, and {other} in the same namespace ({setup.namespace}) is not")


def merge(file: Config, setups: dict[str, Setup]) -> Config:
    """The file's configuration with each site's setup added, or ``WorkError`` naming who already has a name."""
    owners: dict[tuple[str, str], str] = {}

    def take(what: str, name: str, who: str) -> None:
        if had := owners.get((what, name)):
            raise WorkError(f"{what} {name!r} of {who} is already in {had}")
        owners[(what, name)] = who

    own = "this node's config file"
    for name in file.processes:
        take("process", name, own)
    for t in {str(t.get("name")) for t in file.triggers}:
        take("trigger", t, own)
    for name in file.routines:
        take("routine", name, own)
    for role in file.on_call.rotas:
        take("the rota of", role, own)
    if file.paging:
        for role in file.paging.escalation:
            take("the escalation of", role, own)
        for rule in {r.name for r in file.paging.events}:
            take("page rule", rule, own)

    processes, triggers = dict(file.processes), list(file.triggers)
    routines = dict(file.routines)
    roles = {p: list(r) for p, r in file.roles.items()}
    rotas = dict(file.on_call.rotas)
    paging = file.paging.model_copy(deep=True) if file.paging else None
    real = {s.namespace: site for site, s in setups.items() if not s.exercise}
    for site, s in setups.items():
        who = f"{site}'s setup"
        if s.exercise:
            _apart(file, site, s, real)
        elif s.taking_part:
            raise WorkError(f"{who} says who is taking part, which is for an exercise: say exercise: true")
        for name, process in s.processes.items():
            if name in BUILTIN:
                raise WorkError(f"process {name!r} is built in: give {site}'s another name")
            take("process", name, who)
            processes[name] = process
        if s.visits:
            if site == file.site and file.visits:
                raise WorkError(f"visits at {site!r} are already in {own}")
        for raw in s.triggers:
            take("trigger", str(raw.get("name")), who)
            triggers.append(raw)
        for name, routine in s.routines.items():
            take("routine", name, who)
            if routine.site not in (None, site):
                raise WorkError(f"routine {name!r} of {who} is for {routine.site}: give it to that site's setup")
            routines[name] = routine.model_copy(update={"timezone": routine.timezone or s.on_call.timezone})
        for person, held in s.roles.items():
            roles[person] = list(dict.fromkeys([*roles.get(person, []), *held]))
        for role, shifts in s.on_call.rotas.items():
            take("the rota of", role, who)
            rotas[role] = [x if x.timezone else x.model_copy(update={"timezone": s.on_call.timezone}) for x in shifts]
        if s.paging.escalation or s.paging.events:
            if paging is None:
                raise WorkError("this node pages nobody: give its config file a paging section first (paging: {})")
            for role, levels in s.paging.escalation.items():
                take("the escalation of", role, who)
                paging.escalation[role] = levels
            for page in s.paging.events:
                take("page rule", page.name, who)
                paging.events.append(page)
    return file.model_copy(
        update={
            "processes": processes,
            "triggers": triggers,
            "routines": routines,
            "roles": roles,
            "on_call": file.on_call.model_copy(update={"rotas": rotas}),
            "paging": paging,
        }
    )


def warnings(run: Running, setup: Setup, held: Callable[[str], bool]) -> list[str]:
    """What would load but leave work with nobody: a role no one can hold, or a queue that pages no one."""
    out: list[str] = []
    cfg = run.cfg
    signed_in = cfg.sign_in is not None  # then people's own groups give them roles this node can't list
    queues: set[str] = set()
    for name in setup.processes:
        for s in run.processes.get(name).describe().get("steps", []):
            if role := s.get("role"):
                queues.add(role)
                if not held(role) and not signed_in:
                    out.append(f"nobody holds {role!r}, so {name}'s step {s['name']!r} waits for no one")
            if (late := s.get("escalate_to")) and not held(late) and not signed_in:
                out.append(f"nobody holds {late!r}, so {name}'s step {s['name']!r} escalates to no one")
    for name, routine in setup.routines.items():
        if (q := routine.queue) and not q.startswith("agent:"):
            queues.add(q)
            if not held(q) and not signed_in:
                out.append(f"nobody holds {q!r}, so what routine {name!r} opens waits for no one")
    theirs = {str(t.get("name")) for t in setup.triggers}
    for t in run.triggers:
        if t.name in theirs and isinstance(t, RuleTrigger) and t.cfg.areas:
            for place, role in t.cfg.areas.roles.items():
                if not held(role):
                    out.append(f"nobody holds {role!r}, so what is in {place!r} goes where {t.name}'s process says")
                elif cfg.paging and role not in cfg.paging.escalation:
                    out.append(f"{role!r} has the area {place!r} and no escalation, so nobody is paged after them")
    for queue, levels in setup.paging.escalation.items():
        out += [f"nobody holds {x.to!r}, whom {queue}'s escalation pages" for x in levels if not held(x.to)]
    if cfg.paging:
        paged = cfg.paging.escalation
        out += [f"work waiting for {q!r} pages nobody: it has no escalation" for q in sorted(queues) if q not in paged]
    return list(dict.fromkeys(out))


def check(run: Running, file: Config, setups: dict[str, Setup]) -> None:
    """Refuse setups that leave a trigger, a routine or a missed check-in starting a process the node doesn't have, or one
    that begins with several teams when a single person accepts its cases."""
    own = {str(t.get("name")) for t in file.triggers}
    known = {p.name for p in run.processes.all()}
    for site, s in setups.items():
        if s.visits and s.visits.process not in known:
            raise WorkError(f"visits at {site!r} start process {s.visits.process!r}, which isn't here (have: {sorted(known)})")
        for name, r in s.routines.items():
            if r.process not in known:
                raise WorkError(f"routine {name!r} starts process {r.process!r}, which isn't here (have: {sorted(known)})")
    if astray := astray_findings(run.processes):
        raise WorkError(astray[0])
    for t in run.triggers:
        if t.name in own or not isinstance(t, RuleTrigger):
            continue
        for name in (t.cfg.process, *t.cfg.processes.values()):
            if name not in known:
                raise WorkError(f"trigger {t.name!r} starts process {name!r}, which isn't here (have: {sorted(known)})")
            process = run.processes.get(name)
            if t.cfg.triage and isinstance(process, StepsProcess) and process.steps[0].branch:
                raise WorkError(f"trigger {t.name!r} has one person accept its cases, so {name!r} can't begin with a branch")


class SetupStore:
    """Every site's setup, in the order the sites first came."""

    def __init__(self, db: Database) -> None:
        self.db = db
        db.script(DDL)

    def rows(self) -> list[dict[str, Any]]:
        return [r | {"body": loads(r["body"])} for r in self.db.query("SELECT * FROM dispatch_setups ORDER BY seq")]

    def all(self) -> list[Stored]:
        return [Stored(site=r["site"], at=r["at"], by=r["by"], setup=r["body"]) for r in self.rows()]

    def put(self, site: str, setup: Setup, by: str) -> None:
        body, at = dumps(setup.stored()), iso(now())
        if not self.db.execute("UPDATE dispatch_setups SET body = ?, at = ?, by = ? WHERE site = ?", (body, at, by, site)):
            self.db.execute("INSERT INTO dispatch_setups (site, body, at, by) VALUES (?, ?, ?, ?)", (site, body, at, by))

    def remove(self, site: str) -> None:
        self.db.execute("DELETE FROM dispatch_setups WHERE site = ?", (site,))
