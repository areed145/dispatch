"""``DispatchService``: every operation, shared by the HTTP API, the MCP server, triggers and the command line.

Every change writes its event to the outbox in the same transaction, so ``work.<site>.case.*`` and
``work.<site>.task.*`` on Relay always match what Dispatch stored.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from typing import Any

from jsonschema import Draft202012Validator
from pydantic import ValidationError
from relay import Envelope, matches, new_id

from .badge import Badge, BadgeDown, Listed, roles_left_empty
from .bus import Bus, Outbox, caused_by
from .changes import (
    ChangePlan,
    ChangeStage,
    ChangeStore,
    Here,
    ProcessChange,
    StoredChange,
    keep,
    left_to_agents,
    misfits,
    plain,
    problems,
    started_by,
)
from .changes import warnings as change_warnings
from .commands import Commands
from .config import Config
from .consumers import Consumers, Wanted, owner
from .db import Database, dumps, iso, loads, now, parse_time
from .decisions import MOST as MOST_EVIDENCE
from .decisions import Decision, DecisionEvidence, DecisionMade, DecisionStore, followed, known_evidence
from .errors import WorkError
from .handover import Handovers, HandoverState
from .helm import Helm
from .lattice import Lattice, Reach
from .measures import MOST_DAYS, Measures, measure
from .models import (
    MOST_LOST,
    ActorKind,
    Aside,
    Case,
    CaseState,
    Loss,
    Priority,
    Step,
    StepDecision,
    Task,
    TaskState,
    Triage,
    Unsafe,
)
from .notes import Notes
from .oncall import OnCall, Override, Shift, holders, on_call
from .paging import NEWS, Level, PageRule, Paging, site_of
from .processes import NextSteps, Process, Processes, StepsProcess, astray_findings, together
from .rebuilt import Rebuilt
from .recipients import RecipientPlan, RecipientRule, RecipientStore, StoredRecipient
from .recovery import Recoveries
from .retired import CONSUMER as RETIRED_CONSUMER
from .retired import PATTERN as RETIRED_PATTERN
from .retired import RETIRED, RetiredThings
from .retrospectives import (
    FollowUp,
    Retrospective,
    RetrospectiveRule,
    RetrospectiveStore,
    RetrospectiveWritten,
    RuleSeen,
    alarm_of,
    facts,
)
from .routines import Routines
from .rules import WORDS, KeptChange, RuleChange, RuleChanges, RulePlan, StandingRule, rule_id
from .second_person import SecondPeople, SecondPersonConfig, WaitingChange, loosens, not_theirs
from .settings import TOKEN, parse_duration
from .settling import Settling
from .setups import NotTheirs, Plan, Running, Setup, SetupStore, Stored, check, merge, warnings, words
from .shelf import Shelf
from .sigint import Sigint
from .sites import ADDED_COLUMNS as COPY_COLUMNS
from .sites import Hub, Sites
from .standing import StandingAlarms
from .still_on import StillOnAlarms
from .triggers import AreaRule, Group, RuleTrigger, Trigger, covering, fits, lookup, site_about
from .visits import Visits, VisitsConfig

log = logging.getLogger("dispatch.service")

DDL = """
CREATE TABLE IF NOT EXISTS dispatch_cases (
  id          TEXT PRIMARY KEY,
  process     TEXT NOT NULL,
  title       TEXT NOT NULL,
  state       TEXT NOT NULL,
  priority    TEXT NOT NULL,
  site        TEXT NOT NULL,
  entities    TEXT NOT NULL,
  data        TEXT NOT NULL,
  key         TEXT,
  correlation TEXT,
  due         TEXT,
  outcome     TEXT,
  occurrences INTEGER NOT NULL DEFAULT 1,
  opened      TEXT NOT NULL,
  closed      TEXT,
  triage      TEXT,
  accepted    TEXT,
  steps       TEXT,
  decision_owed_by TEXT,
  retrospective_owed_by TEXT,
  retrospective_because TEXT
);
CREATE INDEX IF NOT EXISTS dispatch_cases_key ON dispatch_cases (key, state);
CREATE TABLE IF NOT EXISTS dispatch_tasks (
  id        TEXT PRIMARY KEY,
  case_id   TEXT NOT NULL REFERENCES dispatch_cases (id),
  step      TEXT NOT NULL,
  title     TEXT NOT NULL,
  state     TEXT NOT NULL,
  queue     TEXT,
  assignee  TEXT,
  priority  TEXT NOT NULL,
  form      TEXT,
  result    TEXT,
  due       TEXT,
  escalated INTEGER NOT NULL DEFAULT 0,
  escalate_to TEXT,
  mark      TEXT,
  command   TEXT,
  asking    INTEGER NOT NULL DEFAULT 0,
  created   TEXT NOT NULL,
  updated   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS dispatch_tasks_open ON dispatch_tasks (state, queue, assignee);
CREATE TABLE IF NOT EXISTS dispatch_held (
  id      TEXT PRIMARY KEY,
  key     TEXT NOT NULL,
  member  TEXT NOT NULL,
  message TEXT NOT NULL,
  data    TEXT NOT NULL,
  actor   TEXT NOT NULL,
  until   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS dispatch_held_key ON dispatch_held (key, member);
CREATE TABLE IF NOT EXISTS dispatch_alerts (
  case_id  TEXT NOT NULL REFERENCES dispatch_cases (id),
  member   TEXT NOT NULL,
  key      TEXT,
  title    TEXT NOT NULL,
  entities TEXT NOT NULL,
  joined   TEXT NOT NULL,
  at       TEXT NOT NULL,
  start    TEXT,
  alarm    TEXT,
  site     TEXT,
  loss     TEXT,
  event    TEXT,
  PRIMARY KEY (case_id, member)
);
CREATE INDEX IF NOT EXISTS dispatch_alerts_key ON dispatch_alerts (key);
CREATE INDEX IF NOT EXISTS dispatch_alerts_member ON dispatch_alerts (member);
CREATE TABLE IF NOT EXISTS dispatch_overrides (
  id     TEXT PRIMARY KEY,
  role   TEXT NOT NULL,
  person TEXT NOT NULL,
  starts TEXT NOT NULL,
  ends   TEXT NOT NULL,
  by     TEXT NOT NULL,
  origin TEXT
)
"""

# A case's members: every alert counted against it, by the id its trigger gives it, open or cleared.
ALERTS = "_alerts"
RANG = "_rang"  # the alarms that rang since they joined a case that was set aside, by alert
UNSAFE = "safety"  # the evidence on a decision for what a step says isn't safe while an alarm is on
MERGED_INTO = "_merged_into"
ENDED_RETIRED = "_ended_retired"  # one of its alarms ended because what it watched is gone, so a person closes the case
# What a case may be joined on: the trigger that opened it and the entity its first alert is about, or is a knock-on of.
GROUP = "_group"
# What Lattice said is downstream of the case's entities when it opened: [{id, name, kind, depth}], nearest first.
IMPACT = "_impact"
IMPACT_TRUNCATED = "_impact_truncated"  # it affects more than Lattice counts
# The alarm's time to respond, when its trigger takes it: within_s, the time it is due by, and the steps it times.
RESPOND = "_respond"
# The role a recipient rule or an area sends the first step to, whoever the process names.
TO = "_to"
# The area the alarm was in when its case opened: the place's id and name, its role, and why it went elsewhere if it did.
AREA = "_area"
AREAS_S = 300.0  # how often Lattice is asked which things the areas are now
# The commands for the case that Helm never saw take effect: [{id, action, at}].
UNCONFIRMED = "_unconfirmed"
# Who had the case as it closed. Its open steps are cancelled then, and a command can turn out unconfirmed later.
HAD = "_had"

# The case an alarm of this one was closed as while it was still on (:mod:`dispatch.still_on`).
AGAIN_OF = "_again_of"
# Why a person closed the case for good though an alarm was still on: {by, reason}.
STAYS = "_stay_closed"
# Why a person closed the case though something it took down wasn't back: {by, reason, missing} (:mod:`dispatch.recovery`).
ANYWAY = "_close_anyway"

# The cases that bad readings on this one opened or were counted on: [{case_id, field, value}].
FOUND = "_found"

# Columns added after the first release, for stores made before them.
ADDED_COLUMNS = [
    ("dispatch_cases", "triage", "TEXT"),
    ("dispatch_cases", "accepted", "TEXT"),
    ("dispatch_cases", "steps", "TEXT"),
    ("dispatch_cases", "decision_owed_by", "TEXT"),
    ("dispatch_cases", "retrospective_owed_by", "TEXT"),
    ("dispatch_cases", "retrospective_because", "TEXT"),
    ("dispatch_tasks", "mark", "TEXT"),
    ("dispatch_alerts", "alarm", "TEXT"),
    ("dispatch_alerts", "site", "TEXT"),
    ("dispatch_alerts", "loss", "TEXT"),
    ("dispatch_alerts", "event", "TEXT"),
    ("dispatch_tasks", "command", "TEXT"),
    ("dispatch_tasks", "asking", "INTEGER NOT NULL DEFAULT 0"),
    ("dispatch_consumers", "lender", "TEXT"),
    ("dispatch_overrides", "origin", "TEXT"),
]
# Who agreed, for what takes two people: on tables that the shelf makes.
AGREED_COLUMNS = [("dispatch_shelved", "agreed", "TEXT"), ("dispatch_deferrals", "agreed", "TEXT")]

# What a check says of a change that two people have to want.
TWO = "it takes two people, so it waits until somebody else agrees"

# The label a triage decision gives the source that raised the case.
LABELS = {"accepted": "true", "declined": "false", "merged": "consequential"}


def migrate(db: Database, columns: list[tuple[str, str, str]] = ADDED_COLUMNS) -> None:
    """Add the columns newer releases need to a store made by an older one."""
    for table, column, kind in columns:
        if db.dialect == "postgres":
            db.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {kind}")
            continue
        have = {r["name"] for r in db.query(f"PRAGMA table_info({table})")}
        if column not in have:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")


def _mark(pattern: str) -> str:
    """Part of a consumer's name: a durable keeps the pattern it was made with, so a changed one needs another name."""
    return hashlib.sha256(pattern.encode()).hexdigest()[:8]


def _same_events(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Whether two triggers, or two page rules, take the same events, whatever they do with them. Only a trigger type
    itself knows what it goes by, so of any but ``rule`` the two must be the same throughout."""
    if a.get("type", "rule") != "rule":
        return a == b
    keys = ("open", "close", "match", "when")
    return bool(b) and b.get("type", "rule") == "rule" and all((a.get(k) or None) == (b.get(k) or None) for k in keys)


def follows(process: Process) -> str | None:
    """The steps a case of this process keeps. None for a plug-in's process, whose cases follow it by name."""
    if type(process) is not StepsProcess:
        return None
    kept = {"steps": plain(process.steps), "close_on": process.close_on}
    return dumps(kept | ({"requires_decision": True} if process.requires_decision else {}))


def stranger(cfg: Config, person: str) -> str | None:
    """Why a name reaches nobody here, or None when it may."""
    people = {*cfg.roles, *(p for shifts in cfg.on_call.rotas.values() for s in shifts for p in s.people)}
    if people and cfg.sign_in is None and person not in people:
        return f"no person {person!r} in roles or a rota (have: {', '.join(sorted(people))})"
    return None


def _people(body: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """The roles and the rotas in a setup as it is kept."""
    return body.get("roles") or {}, (body.get("on_call") or {}).get("rotas") or {}


def _everyone(roles: dict[str, Any], rotas: dict[str, Any]) -> set[str]:
    """Everyone that roles and rotas name."""
    shifts = [Shift.model_validate(s) for some in rotas.values() for s in some]
    return {*roles, *(p for s in shifts for p in s.people)}


def _aware(t: datetime) -> datetime:
    if t.tzinfo is None:
        raise WorkError("a time needs its offset, such as 2026-12-24T18:00:00-06:00")
    return t


def _case(r: dict[str, Any]) -> Case:
    return Case(
        id=r["id"],
        process=r["process"],
        title=r["title"],
        state=CaseState(r["state"]),
        priority=Priority(r["priority"]),
        site=r["site"],
        entities=loads(r["entities"]),
        data=loads(r["data"]),
        key=r["key"],
        correlation=r["correlation"],
        due=parse_time(r["due"]),
        outcome=r["outcome"],
        occurrences=int(r["occurrences"]),
        triage=Triage(r["triage"]) if r.get("triage") else None,
        accepted=parse_time(r.get("accepted")),
        decision_owed_by=r.get("decision_owed_by"),
        retrospective_owed_by=r.get("retrospective_owed_by"),
        retrospective_because=loads(r["retrospective_because"]) if r.get("retrospective_because") else [],
        opened=parse_time(r["opened"]) or now(),
        closed=parse_time(r["closed"]),
    )


def _task(r: dict[str, Any]) -> Task:
    return Task(
        id=r["id"],
        case_id=r["case_id"],
        step=r["step"],
        title=r["title"],
        state=TaskState(r["state"]),
        queue=r["queue"],
        assignee=r["assignee"],
        priority=Priority(r["priority"]),
        form=loads(r["form"]) if r["form"] else None,
        result=loads(r["result"]) if r["result"] else None,
        due=parse_time(r["due"]),
        escalated=bool(r["escalated"]),
        mark=r.get("mark"),
        command=loads(r["command"]) if r.get("command") else None,
        created=parse_time(r["created"]) or now(),
        updated=parse_time(r["updated"]) or now(),
    )


def _named(alert: dict[str, Any]) -> str | None:
    """The alert that one which joined a case names as the same alarm."""
    return (loads(alert["start"])["group"] or {}).get("same") if alert["start"] else None


def _root(group: Group | None) -> tuple[str, str | None] | None:
    return (group.trigger, group.root) if group else None


class DispatchService:
    def __init__(self, cfg: Config, db: Database, bus: Bus) -> None:
        self.file = self.cfg = cfg  # what the node's file says, and that with every site's setup added
        self.db = db
        self.bus = bus
        db.script(DDL)
        self.consumers = Consumers(db)
        migrate(db)
        self.outbox = Outbox(db, bus, domain="work")
        self.outbox.site = self._site_of_event
        self.lattice = Lattice(cfg.lattice)
        self.helm = Helm(cfg.helm)
        self.sigint = Sigint(cfg.sigint)
        self.badge = Badge(cfg.badge, db)
        self.off: set[str] = set()  # who counts for nobody: switched off in Badge, or not on its list for their site
        self.commands = Commands(self)
        self.handovers = Handovers(self, cfg.handover)
        self.shelf = Shelf(self)
        migrate(db, AGREED_COLUMNS)
        self.second = SecondPeople(self)
        self.notes = Notes(self)
        self.settling = Settling(self)
        self.standing = StandingAlarms(self)
        self.still_on = StillOnAlarms(self)
        self.recovery = Recoveries(self)
        self.retired = RetiredThings(self)
        self.visits = Visits(self)
        self.routines = Routines(self)
        self.setups = SetupStore(db)
        self.recipients = RecipientStore(db)
        self.decisions = DecisionStore(db)
        self.rebuilt = Rebuilt(db)
        self.retrospectives = RetrospectiveStore(db)
        self.changes = ChangeStore(db)
        self.rule_changes = RuleChanges(db)
        self.sites = Sites(self)
        migrate(db, COPY_COLUMNS)
        self.sites.fill()
        self.left_out: dict[str, str]  # a stored setup that no longer fits the file, and why
        self.unheard: dict[str, str] = {}  # a consumer that couldn't subscribe, and why
        self._deaf_to_lattice = False  # Relay carries nothing of Lattice's here, or not yet: tried again with each sweep
        # what Lattice last said is wrong with a trigger's areas, by its name, and the areas it said it of
        self._misplaced_now: dict[str, tuple[AreaRule, list[str]]] = {}
        self._areas_changed = asyncio.Event()
        self._heard: dict[str, str] = {}  # the consumers running now, and the pattern each reads
        self._setting_up, self._subscribing = asyncio.Lock(), asyncio.Lock()
        self.run: Running
        self.processes: Processes
        self.triggers: list[Trigger]
        self.paging = Paging(self, cfg.paging) if cfg.paging else None
        self.hub = Hub(self) if cfg.hub else None
        sound, self.left_out = self._sound(self.setups.rows())
        self._use(self._running(sound))
        self._keep_steps()
        self.standing.catch_up()
        self.standing.tidy()
        for site, why in self.left_out.items():
            log.error("%s's setup is left out: %s", site, why)
        self._tasks: list[asyncio.Task[None]] = []
        self._reading = asyncio.Event()  # set once every consumer is subscribed
        self._catching_up = False  # a started service pages nobody before that

    # -- lifecycle -------------------------------------------------------------------------------------------
    async def start(self) -> None:
        """Connect to Relay in the background, then subscribe the triggers and start the outbox and SLA sweep."""
        self._tasks.append(asyncio.create_task(self.connect(), name="dispatch-connect"))
        self._tasks.append(asyncio.create_task(self._sweeper(), name="dispatch-sla"))
        self._tasks.append(asyncio.create_task(self.commands.follow(), name="dispatch-commands"))
        self._tasks.append(asyncio.create_task(self._area_watch(), name="dispatch-areas"))
        self._tasks.append(asyncio.create_task(self._back_watch(), name="dispatch-recovery"))
        if self.badge.link.url:
            self._tasks.append(asyncio.create_task(self._badge_watch(), name="dispatch-badge"))
        if self.paging:
            self._catching_up = True
            self._tasks.append(asyncio.create_task(self._pager(), name="dispatch-pages"))

    async def connect(self) -> None:
        """Connect to Relay, subscribe every trigger, and start the outbox.

        Each trigger reads its open and close patterns through one durable consumer (``dispatch-<trigger>``), so its
        events are handled one at a time in the order Relay stored them: after a backlog a close can't overtake its
        open (relay#108). The name is stable, so a restart picks up where it left off."""
        await self.bus.start()
        await self._subscribe()
        self.outbox.retry(self.paging.resend if self.paging else lambda kind, data: True)
        self.outbox.start()
        if self.paging:
            self.paging.resume()
        if self.hub:
            await self.hub.answer()
        self._tasks += [asyncio.create_task(self.sites.follow(s), name=f"dispatch-site-{s}") for s in self.sites.names]
        self._reading.set()

    def _wanted(self) -> list[Wanted]:
        """Every consumer the node should have now: whose it is, the pattern it reads and a name for a new one."""
        out: dict[tuple[str, str], Wanted] = {}
        own = {str(t.get("name")): t for t in self.file.triggers}
        aside = [(r["site"], r["body"]) for r in self.setups.rows() if r["site"] in self.left_out]
        their_triggers = {str(t.get("name")): (site, t) for site, b in aside for t in b.get("triggers", [])}
        their_rules = {str(e.get("name")): (site, e) for site, b in aside for e in b.get("paging", {}).get("events", [])}
        sites = {(kind, of): site for kind, of, site in self._from_setups(aside=False)}
        for t in self.triggers:
            site, theirs = their_triggers.get(t.name, ("", {}))
            twin = owner("trigger", t.name, site) if t.name in own and _same_events(own[t.name], theirs) else ""
            for i, pattern in enumerate(covering(t.patterns())):
                name = f"dispatch-{t.name}" + (f"-{i}" if i else "")
                if t.name not in own:  # the file's keep the plain names they have always had
                    name += f"-{_mark(pattern)}"
                out[t.name, name] = Wanted("trigger", t.name, pattern, name, sites.get(("trigger", t.name), ""), twin)
        for rule in self.cfg.paging.events if self.cfg.paging else []:
            site, theirs = their_rules.get(rule.name, ("", {}))
            filed = ("page", rule.name) not in sites
            twin = owner("page", rule.name, site) if filed and _same_events(rule.model_dump(), theirs) else ""
            for i, pattern in enumerate(covering(rule.patterns())):
                name = f"dispatch-page-{rule.name}-{i}-{_mark(pattern)}"
                out[rule.name, name] = Wanted("page", rule.name, pattern, name, sites.get(("page", rule.name), ""), twin)
        if self.retrospective_rule().rule.unconfirmed:
            name = "dispatch-unconfirmed"
            out["", name] = Wanted("command", "unconfirmed", "control.*.command.unconfirmed", name)
        out["", RETIRED_CONSUMER] = Wanted("thing", "retired", RETIRED_PATTERN, RETIRED_CONSUMER)
        return list(out.values())

    def _from_setups(self, *, aside: bool) -> list[tuple[str, str, str]]:
        """The triggers and page rules of the setups left out for now, or of the rest: kind, name and site."""
        out: list[tuple[str, str, str]] = []
        for r in self.setups.rows():
            if (r["site"] in self.left_out) == aside:
                out += [("trigger", str(t.get("name")), r["site"]) for t in r["body"].get("triggers", [])]
                out += [("page", str(e.get("name")), r["site"]) for e in r["body"].get("paging", {}).get("events", [])]
        return out

    def _set_aside(self) -> set[str]:
        """Who owns the consumers of setups left out for now: those wait until that is put right."""
        return {owner(*x) for x in self._from_setups(aside=True)}

    async def _subscribe(self) -> None:
        """Bring the consumers in step with the triggers and page rules. One that can't subscribe doesn't stop the
        others: it is kept in ``unheard``, turns the health check red, and is tried again with each sweep."""
        async with self._subscribing:
            try:
                wanted = self.consumers.assign(self._wanted(), self._set_aside())
                stale = self.consumers.stale()
            except Exception as e:  # the store is busy or away: what is running goes on, and the sweep tries again
                self.unheard = {"": f"what the config asks for, since the store failed: {e or type(e).__name__}"}
                log.exception("the consumers could not be brought in step")
                return
            for name in (stale | set(self._heard)) - set(wanted):
                self._heard.pop(name, None)
                try:
                    await self.bus.forget(name)
                    self.consumers.drop(name)
                except Exception as e:
                    log.warning("the consumer %s could not be removed: %s", name, e)
            self.unheard = {}
            for name, w in wanted.items():
                try:
                    if self._heard.get(name) == w.pattern:
                        if name in stale:  # marked for removal and wanted again before it was removed
                            self.consumers.cleared(name)
                        continue
                    if name in stale:
                        await self.bus.forget(name)
                        self.consumers.cleared(name)
                    handler = (
                        self._handler(w.of)
                        if w.kind == "trigger"
                        else self._page_on(w.of, w.pattern)
                        if w.kind == "page"
                        else self.retired.heard
                        if w.kind == "thing"
                        else self._unconfirmed
                    )
                    self._heard.pop(name, None)  # changing it stops it first, so until it is back nothing reads there
                    await self.bus.consume(w.pattern, name, handler)
                    self.consumers.reads(name, w.pattern)
                    self._heard[name] = w.pattern
                    if w.kind == "thing":
                        self._deaf_to_lattice = False
                except Exception as e:
                    if w.kind == "thing":  # work goes on without it, and a site need not have a Lattice
                        if not self._deaf_to_lattice:
                            log.info("not hearing what is retired in Lattice, will try again: %s", e or type(e).__name__)
                        self._deaf_to_lattice = True
                        continue
                    self.unheard[name] = f"{w.pattern}: {e or type(e).__name__}"
                    log.error("can't listen to %s: %s", w.pattern, e or type(e).__name__)

    # -- what each site adds ---------------------------------------------------------------------------------
    def _sound(self, rows: list[dict[str, Any]]) -> tuple[dict[str, Setup], dict[str, str]]:
        """The stored setups that fit the file and each other, and why each of the rest doesn't."""
        out: dict[str, Setup] = {}
        left: dict[str, str] = {}
        for r in rows:
            try:
                setup = Setup.model_validate(r["body"])
                Running(merge(self.file, out | {r["site"]: setup}))
                out[r["site"]] = setup
            except ValueError as e:
                left[r["site"]] = str(e)
        return out, left

    def _running(self, setups: dict[str, Setup]) -> Running:
        """What the node runs by with these setups, and with what people changed on a screen."""
        return Running(merge(self.file, setups), self.changes.live())

    def _keep_steps(self) -> None:
        """Give the open cases that an older release opened the steps they are following, before those change."""
        for r in self.db.query("SELECT DISTINCT process FROM dispatch_cases WHERE state = 'open' AND steps IS NULL"):
            try:
                kept = follows(self.processes.get(r["process"]))
            except LookupError:
                continue
            if kept:
                self.db.execute(
                    "UPDATE dispatch_cases SET steps = ? WHERE process = ? AND state = 'open' AND steps IS NULL",
                    (kept, r["process"]),
                )

    def process_of(self, case: Case) -> Process:
        """The process a case follows: the steps it opened with, whatever became of them since. What closes it from outside is
        the process's own, as its trigger sends what the process says now."""
        row = self.db.one("SELECT steps FROM dispatch_cases WHERE id = ?", (case.id,))
        if row is None or not row["steps"]:
            return self.processes.get(case.process)
        kept = loads(row["steps"])
        try:
            live = self.processes.get(case.process)
        except LookupError:
            live = None
        close_on = live.close_on if isinstance(live, StepsProcess) else kept["close_on"]
        try:
            needs = kept.get("requires_decision", False)
            return StepsProcess(case.process, kept["steps"], close_on, requires_decision=needs)
        except ValueError as e:  # kept by another release, say
            if live is None:
                raise
            log.error("the steps that case %s opened with don't load, so it follows its process as it is now: %s", case.id, e)
            return live

    def _use(self, run: Running) -> None:
        self.run, self.cfg, self.processes, self.triggers = run, run.cfg, run.processes, run.triggers
        self._sites = {rule_id(kind, name): site for kind, name, site in self._from_setups(aside=False)}
        # also of a setup that is left out for now: its site's alarms must not become the node's own meanwhile
        rows = self.setups.rows()
        self._namespaces = {str(r["site"]): str(ns) for r in rows if (ns := r["body"].get("namespace"))}
        self._exercises: dict[str, set[str]] = {}  # the projects that aren't real, and who is taking part in each
        for r in rows:
            if r["body"].get("exercise"):
                self._exercises.setdefault(self.project(r["site"]), set()).update(r["body"].get("taking_part") or [])
        kept = {str(r["site"]): r["body"].get("visits") for r in rows if r["site"] not in self.left_out}
        rules = {s: VisitsConfig.model_validate(v) for s, v in kept.items() if v}
        self.visits.use(({self.file.site: self.file.visits} if self.file.visits else {}) | rules)
        self.routines.use(rows)
        if self.paging and run.cfg.paging:
            self.paging.use(run.cfg.paging)
        self.off = self._off(self.badge.lists)

    # -- which project ---------------------------------------------------------------------------------------
    def project(self, site: str | None) -> str:
        """The project a site is part of: the namespace its setup names, else the node's own, as for the config file."""
        return self._namespaces.get(site or "", self.cfg.lattice.namespace)

    def exercise(self, site: str | None) -> set[str] | None:
        """Who is taking part in the exercise that a site is part of. None when the site is real."""
        return self._exercises.get(self.project(site))

    def seated(self, site: str) -> set[str]:
        """Who put themselves on call for a role that only the exercise of a site has. They asked for its pages, and hear them
        for as long as that lasts (areed145/relay#745). Whoever somebody else put on call didn't ask, nor did whoever takes a
        shift of a role that real work has too."""
        t = now()
        own = {o.person: o.role for o in self.overrides() if o.by == o.person and o.starts <= t and self.has_role(site, o.role)}
        if not own:
            return set()
        real = self.others_names({r["site"] for r in self.setups.rows() if self.project(r["site"]) in self._exercises})
        return {person for person, role in own.items() if role not in real}

    def exercise_of(self, person: str) -> str | None:
        """A site of an exercise that someone is made up for. None for whoever the file or a real site names too."""
        if (only := self._only_at(person)) is not None:
            return next((s for s in only if self.exercise(s) is not None), only[0])
        if not self._exercises or person in _everyone(self.file.roles, self.file.on_call.rotas):
            return None
        sites = [r["site"] for r in self.setups.rows() if person in _everyone(*_people(r["body"]))]
        return sites[0] if sites and all(self.exercise(s) is not None for s in sites) else None

    def _only_at(self, name: str) -> list[str] | None:
        """The only sites a caller with its own token may do anything at, when it is for exercises."""
        return next((c.exercises for c in self.file.http.callers if c.name == name), None)

    def others_names(self, only: Iterable[str]) -> set[str]:
        """Every person, role and queue that something outside the exercises at ``only`` goes by: the file, a sign-in, another
        site's setup, and work that is open."""
        file, rows = self.file, [r for r in self.setups.rows() if r["site"] not in only]
        out = {*file.roles, file.default_queue}
        out |= {r for held in (file.sign_in.roles.values() if file.sign_in else ()) for r in held}
        out |= {c.name for c in file.http.callers if not set(c.exercises or ()) & set(only)}
        out |= {r for r in (file.handover.escalate_to, file.deferral.approve_by) if r}
        for r in rows:  # also one that is left out, as it may be back
            roles, rotas = _people(r["body"])
            out |= {*rotas, *(x for held in roles.values() for x in held), *_everyone(roles, rotas)}
        run = self._running(self._sound(rows)[0])
        cfg = run.cfg
        out |= {*cfg.on_call.rotas, *(r for held in cfg.roles.values() for r in held), *_everyone(cfg.roles, cfg.on_call.rotas)}
        for p in run.processes.all():
            out |= {str(s[k]) for s in p.describe().get("steps") or [] for k in ("role", "escalate_to") if s.get(k)}
        for t in cfg.triggers:
            areas = (t.get("areas") or {}).get("roles") or {}
            out |= {str(q) for q in (t.get("queue"), *areas.values()) if q}
            if t.get("type", "rule") != "rule":  # only the plug-in knows which of its options is a role
                out |= set[str]().union(*(words(v) for k, v in t.items() if k not in ("type", "name")))
        out |= {r.queue for r in cfg.routines.values() if r.queue}
        its = [s for p in run.processes.all() if isinstance(p, StepsProcess) for s in p.steps]
        out |= {f.queue for s in its for f in (s.findings or {}).values() if f.queue}
        if cfg.paging:
            levels = [x.to for rungs in cfg.paging.escalation.values() for x in rungs]
            out |= {*cfg.paging.escalation, *levels, *(r.to for r in cfg.paging.events if r.to)}
        told: list[tuple[str, str | None]] = [(rule_id("trigger", r.rule.trigger), r.rule.to) for r in self.recipients.all()]
        told += [(rule, k.change.to) for rule, k in self.rule_changes.all().items() if k.change]
        out |= {to for rule, to in told if to and self._sites.get(rule, file.site) not in only}
        for r in self.db.query("SELECT * FROM dispatch_cases WHERE state = 'open'"):  # by the steps it opened with
            if site_of(_case(r)) not in only:
                later = (loads(r["steps"]) or {}).get("steps") or [] if r["steps"] else []
                now_at = self.db.query("SELECT queue, escalate_to FROM dispatch_tasks WHERE case_id = ?", (r["id"],))
                out |= {s[k] for s in later for k in ("role", "escalate_to") if s.get(k)}
                out |= {t[k] for t in now_at for k in ("queue", "escalate_to") if t[k]}
        return out

    def _for_exercise(self, site: str, only: list[str] | None, wanted: Setup | None = None) -> None:
        """Refuse whoever is for exercises, ``only`` at some sites, anything but the setup of an exercise at one of those. It
        names nobody real, and no role that anybody real has."""
        if only is None:
            return
        if site not in only:
            raise NotTheirs(f"this token is for the exercises at {', '.join(only)}, not for {site}")
        is_now = next((r["body"] for r in self.setups.rows() if r["site"] == site), {"exercise": True})
        if not is_now.get("exercise") or not (wanted is None or wanted.exercise):
            raise NotTheirs(f"this token is for exercises, and this setup of {site} isn't one's")
        if wanted is None:
            return
        body = wanted.model_dump(mode="json")
        people = _everyone(*_people(body)) | set(wanted.taking_part)
        if strangers := sorted(p for p in people if site not in (self._only_at(p) or ())):
            raise NotTheirs(f"this token is for exercises, and {', '.join(strangers)} can be real: a caller made up for {site} "
                            "says exercises in http.callers")
        if taken := sorted(words(body) & self.others_names(only)):
            raise NotTheirs(f"this token is for the exercises at {', '.join(only)}, and {', '.join(taken)} is somebody else's")
        elsewhere = {r["body"].get("namespace") for r in self.setups.rows() if r["site"] not in only}
        if wanted.namespace is not None and wanted.namespace in elsewhere:
            raise NotTheirs(f"this token is for the exercises at {', '.join(only)}, and {wanted.namespace} is another site's")

    def keep_apart(self, by: str, site: str | None, what: str) -> None:
        """Refuse somebody who is made up for an exercise anything about a site that is real (areed145/relay#493). Whoever
        nothing here names is real, as when their roles come from their sign-in. Refuse whoever is switched off in Badge
        anything at all."""
        if (a := self.badge.actor(by)) is not None:
            if not a.active:
                raise WorkError(f"{by} is switched off in Badge, or whoever answers for them is")
            if a.made_up and self.project(site) != a.project:
                raise WorkError(f"{by} is made up for the exercise at {a.site}, and {what} isn't part of it")
        if (only := self._only_at(by)) is not None:  # whatever it is: a person, an agent or a service
            if site not in only or self.exercise(site) is None:
                raise WorkError(f"{by} is made up for the exercise at {' and '.join(only)}, and {what} isn't part of it")
            return
        if self.exercise(site) is not None or ActorKind.of(by) is not ActorKind.PERSON:
            return
        if (made_up := self.exercise_of(by)) is not None:
            raise WorkError(f"{by} is made up for the exercise at {made_up}, and {what} is real")

    def theirs_too(self, by: str, *cases: Case) -> None:
        """Refuse somebody who is made up for an exercise what a person does to a real case."""
        for case in cases:
            self.keep_apart(by, site_of(case), f"{case.title!r}")

    def has_role(self, site: str, role: str) -> bool:
        """Whether a site's project has a role of its own."""
        for r in self.setups.rows():
            if self.project(r["site"]) == self.project(site):
                roles, rotas = _people(r["body"])
                if role in rotas or any(role in held for held in roles.values()):
                    return True
        return False

    def file_roles(self) -> set[str]:
        """The roles that the node's own config file names."""
        return {*self.file.on_call.rotas, *(r for held in self.file.roles.values() for r in held)}

    def project_about(self, env: Envelope) -> str:
        """The project of the site an event is about."""
        if not self._namespaces:  # one project, so there is nothing to look up
            return self.cfg.lattice.namespace
        return self.project(self.site_about(env))

    def site_about(self, env: Envelope) -> str:
        """The site an event is about: the one it names, else the one its case is about, else the one that said it."""
        if (site := site_about(env)) is None and (case := self.case_by_correlation(env.correlation)):
            site = site_of(case)
        return site or env.source.site

    def astray(self, env: Envelope) -> bool:
        """Whether a site of an exercise speaks about something outside its project. Nothing is opened, cleared or paged by it."""
        return self.exercise(env.source.site) is not None and self.project(env.source.site) != self.project_about(env)

    def hears(self, rule: str, env: Envelope) -> bool:
        """Whether an event is about the project that a trigger or page rule is for: one project's alarm opens no case and
        pages nobody in another (areed145/relay#451)."""
        return self.project(self._sites.get(rule)) == self.project_about(env)

    def _held(self, cfg: Config, role: str) -> bool:
        return role in cfg.on_call.rotas or any(role in held for held in cfg.roles.values())

    def _open_at(self, site: str) -> int:
        """How many open cases are about a site."""
        return sum(site_of(_case(r)) == site for r in self.db.query("SELECT * FROM dispatch_cases WHERE state = 'open'"))

    def _spare(self, run: Running) -> None:
        """Refuse to take away a process that open cases are still running."""
        have = {p.name for p in run.processes.all()}
        rows = self.db.query("SELECT process, COUNT(*) AS n FROM dispatch_cases WHERE state = 'open' GROUP BY process")
        for r in rows:
            if r["process"] not in have and r["process"] in {p.name for p in self.processes.all()}:
                raise WorkError(f"{r['n']} open case(s) are running process {r['process']!r}: close them, or keep it")

    # -- who acts, as Badge has it ----------------------------------------------------------------------------
    def _here_at(self, site: str, body: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        """The roles and the rotas that go by a site's list: its setup's, and the file's too at the node's own site."""
        roles, rotas = _people(body)
        if site == self.file.site:
            own = self.file.model_dump(mode="json", include={"roles", "on_call"})
            roles, rotas = own["roles"] | roles, own["on_call"]["rotas"] | rotas
        return roles, rotas

    def _unlisted(self, site: str, body: dict[str, Any], listed: Listed) -> set[str]:
        """Whoever a site names and its list doesn't have. A real list has people only, so it says nothing of an agent."""
        named = _everyone(*self._here_at(site, body)) - set(listed) - self._others(site)
        return named if self.exercise(site) is not None else {n for n in named if ActorKind.of(n) is ActorKind.PERSON}

    def _others(self, site: str) -> set[str]:
        """Everyone that the file or the setup of a site outside ``site``'s project names, who take part as themselves."""
        rows = [r for r in self.setups.rows() if self.project(r["site"]) != self.project(site)]
        elsewhere = (_everyone(*_people(r["body"])) for r in rows if not r["body"].get("exercise"))
        own = set() if site == self.file.site else _everyone(self.file.roles, self.file.on_call.rotas)
        return own.union(*elsewhere)

    def _off(self, lists: dict[str, Listed]) -> set[str]:
        """Whoever counts for nobody by these lists: switched off, or named in a site's setup and not on its list."""
        out = {a.name for listed in lists.values() for a in listed.values() if not a.active}
        bodies = {str(r["site"]): r["body"] for r in self.setups.rows()}
        for site in {*bodies, self.file.site} & set(lists):
            out |= self._unlisted(site, bodies.get(site, {}), lists[site])
        return out

    def _emptied(self, site: str, body: dict[str, Any], listed: Listed) -> str | None:
        """Why a list can't be gone by: a role that somebody has there would have nobody."""
        roles, rotas = self._here_at(site, body)
        off = self._unlisted(site, body, listed) | {a.name for a in listed.values() if not a.active}
        on = {role: {p for s in some for p in Shift.model_validate(s).people} for role, some in rotas.items()}
        empty = roles_left_empty(roles, on, off)
        return f"Badge's list for {site} leaves nobody for {', '.join(empty)}" if empty else None

    async def _not_in_badge(self, site: str, body: dict[str, Any]) -> tuple[Listed | None, str | None]:
        """Badge's list for a site, asked for now, and what is wrong with its setup by that. Else the copy."""
        if site not in self.badge.link.sites:
            return None, None
        try:
            listed = await self.badge.ask(site)
        except BadgeDown as e:
            if (had := self.badge.lists.get(site)) is None:
                return None, f"{site} goes by Badge's list, and there is none yet: {e}"
            listed = had
        unknown = self._unlisted(site, body, listed) | set(body.get("taking_part") or []) - set(listed) - self._others(site)
        if unknown:
            return listed, f"Badge doesn't have {', '.join(sorted(unknown))} at {site}: send it the site's people first"
        return listed, self._emptied(site, body, listed)

    async def ask_badge(self) -> None:
        """Take Badge's list for each site that goes by it. Whoever is off from now has their steps put back in a queue."""
        for site in self.badge.link.sites:
            try:
                listed = await self.badge.ask(site)
            except BadgeDown as e:
                if self.badge.away is None:
                    log.warning("going by the last list of who is at %s: %s", site, e)
                self.badge.away = str(e)
                return  # the others would wait for as long
            self.badge.away = None
            async with self._setting_up:
                self._take_list(site, listed)
        self.page()

    def _take_list(self, site: str, listed: Listed) -> None:
        body: dict[str, Any] = next((r["body"] for r in self.setups.rows() if r["site"] == site), {})
        if why := self._emptied(site, body, listed):
            if self.badge.refused.get(site) != why:
                log.error("%s, so the last one stays", why)
            self.badge.refused[site] = why
            return
        self.badge.refused.pop(site, None)
        if listed == self.badge.lists.get(site):
            return
        before = self.off
        with self.db.transaction():
            self.badge.keep(site, listed)
            self.off = self._off(self.badge.lists)
            for name in sorted(self.off - before):
                rows = self.db.query(
                    "SELECT * FROM dispatch_tasks WHERE assignee = ? AND state IN ('ready', 'claimed') ORDER BY created", (name,)
                )
                for task in map(_task, rows):
                    self._put_back(task, self.case(task.case_id), "service:badge")
                log.warning("%s is off in Badge: %d step(s) of theirs wait in a queue again", name, len(rows))

    async def _badge_watch(self) -> None:
        while True:
            try:
                await self.ask_badge()
            except Exception:
                log.exception("taking Badge's list failed")
            await asyncio.sleep(parse_duration(self.badge.link.every).total_seconds())

    def setup(self, site: str) -> Stored:
        for s in self.setups.all():
            if s.site == site:
                return s
        raise LookupError(f"no setup for site {site!r}")

    async def set_up(
        self, site: str, setup: Setup, by: str, *, dry_run: bool = False, only: list[str] | None = None, why: str = "",
        agreed: WaitingChange | None = None, does: Sequence[str] = (),
    ) -> Plan:  # fmt: skip
        """Put a site's setup to work, in place of the one it had. The same one again changes nothing. ``dry_run``
        checks it against everything else here and says what it would do. ``only`` has the sites of a caller for exercises.
        One that loosens what the last one listed for two people waits for the second (:mod:`dispatch.second_person`)."""
        self._not_an_agent(by)
        if not setup.exercise and only is None:
            self.keep_apart(by, None, f"the setup of {site}")
        if not TOKEN.match(site):
            raise ValueError(f"site {site!r} must be lowercase letters, digits, '-' or '_'")
        async with self._setting_up:
            self._for_exercise(site, only, setup)
            rows = self.setups.rows()
            sound, left = self._sound([r for r in rows if r["site"] != site])
            had: dict[str, Any] = next((r["body"] for r in rows if r["site"] == site), {})
            order = [r["site"] for r in rows] + [site]
            wanted = sound | {site: setup}
            run = self._running({s: wanted[s] for s in dict.fromkeys(order) if s in wanted})
            check(run, self.file, wanted)
            self._spare(run)
            if setup.visits is None:
                self.visits.spare(site)
            body = loads(dumps(setup.stored()))
            changed = body != next((r["body"] for r in rows if r["site"] == site), None)
            plan = Plan(site=site, changed=changed, names=setup.names())
            listed, misfit = await self._not_in_badge(site, body)
            if misfit and changed and not dry_run:
                raise WorkError(misfit)
            plan.warnings = warnings(run, setup, lambda role: self._held(run.cfg, role)) + ([misfit] if misfit else [])
            theirs = {str(t.get("name")) for t in setup.triggers}
            for t in run.triggers:
                if t.name in theirs and isinstance(t, RuleTrigger) and (a := t.cfg.areas):
                    wrong, unasked = await self._misplaced(t, a, setup.namespace or run.cfg.lattice.namespace)
                    plan.warnings += wrong + ([unasked] if unasked else [])
            named = [e for r in setup.routines.values() for e in r.entities]
            its = (run.processes.get(p) for p in setup.processes)
            steps = [s for p in its if isinstance(p, StepsProcess) for s in p.steps]
            named += [e for s in steps for f in (s.findings or {}).values() for e in f.entities or []]
            _, lost = await self.lattice.ids(named, namespace=setup.namespace)
            plan.warnings += [f"Lattice knows no one thing by {e!r}, or can't be asked, so work opens without it" for e in lost]
            about = len(plan.warnings)  # those after these can name what is somebody else's
            plan.warnings += self._lost_rules(run) + self._changed_steps(run, setup) + self._lost_steps(run)
            plan.warnings += [
                f"the steps that {k.by} gave process {c.process!r} on a screen go with it"
                for c in self._lost_changes(had, run)
                if (k := c.live or c.draft)
            ]
            plan.warnings += [f"what a person changed about {r} goes with it" for r in self._lost_rule_changes(had, run)]
            plan.warnings += self._lost_words(run)
            if only is not None and (hidden := plan.warnings[about:]):
                log.warning("the setup of %s by %s: %s", site, by, "; ".join(hidden))
                del plan.warnings[about:]
            looser = loosens(had, body, self._file_lists(site, had)) if changed else []
            if agreed is not None:
                self.second.only_these(agreed, looser, does)
            if dry_run:
                plan.warnings += [f"{TWO}: {'; '.join(looser)}"] if looser else []
                return plan
            if looser and agreed is None:
                self._ask_setup(site, setup.stored(), looser, by, why, only)
            if changed:
                with self.db.transaction():
                    self._keep_steps()
                    self._forget_changes(had, run)
                    self._forget_rules(had, run, by)
                    self.setups.put(site, setup, by)
                    self.outbox.record("setup.changed", f"setup:{site}", {"site": site, "by": by, **plan.names}, actor=by)
            self.left_out = left
            await self._put_to_work(run)
            if listed is not None:
                self._take_list(site, listed)
            self._areas_changed.set()
            if only is None:
                plan.warnings += [f"can't listen to {why}" for why in self.unheard.values()]
            if not self._reading.is_set():
                plan.warnings.append("not connected to Relay yet: its triggers start listening when it is")
            return plan

    def _ask_setup(
        self, site: str, setup: dict[str, Any] | None, looser: list[str], by: str, why: str, only: list[str] | None
    ) -> None:
        said, lists = why.strip() or f"Sent by {by}", self.second.listed_at(site)
        more = f" and {len(looser) - 3} more" if len(looser) > 3 else ""
        title = f"{'Change' if setup is not None else 'Take away'} {site}'s setup: {'; '.join(looser[:3])}{more}"
        args = {"site": site, "setup": setup, "only": only, "does": looser}
        self.second.ask("setup", site, title, args, by, said, lists, site=site)

    def _file_lists(self, site: str, had: Any) -> SecondPersonConfig | None:
        """What the node's file lists, which a setup of a site that is here already may not loosen alone."""
        return self.file.second_person if (had or site == self.file.site) and self.exercise(site) is None else None

    async def agreed_setup(
        self, site: str, setup: dict[str, Any] | None, only: list[str] | None, does: list[str], by: str, agreed: WaitingChange
    ) -> None:
        if setup is None:
            await self.take_down(site, by, only=only, agreed=agreed, does=does)
        else:
            await self.set_up(site, Setup.model_validate(setup), by, only=only, agreed=agreed, does=does)

    async def take_down(
        self, site: str, by: str, *, only: list[str] | None = None, why: str = "", agreed: WaitingChange | None = None,
        does: Sequence[str] = (),
    ) -> Stored:  # fmt: skip
        """Take away everything a site added. Refused while open cases run its processes, or another site needs them."""
        self._not_an_agent(by)
        if only is None:
            self.keep_apart(by, site, f"the setup of {site}")
        async with self._setting_up:
            self._for_exercise(site, only)
            gone = self.setup(site)
            if gone.setup.exercise and (n := self._open_at(site)):
                raise WorkError(f"{n} open case(s) are part of the exercise at {site}, and would be taken for real: close them")
            sound, left = self._sound([r for r in self.setups.rows() if r["site"] != site])
            run = self._running(sound)
            check(run, self.file, sound)
            self._spare(run)
            self.visits.spare(site)
            looser = loosens(gone.setup.stored(), None, self._file_lists(site, True))
            if agreed is not None:
                self.second.only_these(agreed, looser, does)
            elif looser:
                self._ask_setup(site, None, looser, by, why, only)
            with self.db.transaction():
                self._keep_steps()
                self._forget_changes(gone.setup.stored(), run)
                self._forget_rules(gone.setup.stored(), run, by)
                self.setups.remove(site)
                self.outbox.record("setup.removed", f"setup:{site}", {"site": site, "by": by, **gone.setup.names()}, actor=by)
            self.left_out = left
            await self._put_to_work(run)
            return gone

    # -- who hears about one alarm ---------------------------------------------------------------------------
    def recipient(self, alarm: str) -> StoredRecipient:
        for r in self.recipients.all():
            if r.alarm == alarm:
                return r
        raise LookupError(f"no recipient rule for {alarm!r}")

    def recipient_for(self, trigger: str, alarm: Any) -> StoredRecipient | None:
        """What a person said about an alarm that a trigger hears."""
        return next((r for r in self.recipients.all() if (r.rule.trigger, r.alarm) == (trigger, alarm)), None)

    def unheard_rule(self, rule: RecipientRule, run: Running | None = None, *, at: datetime | None = None) -> str | None:
        """Why nobody would hear by a rule, or None when someone would: ever, or at the time ``at``. Pages go to who the
        config says holds a role, so one that people hold only by signing in pages nobody."""
        cfg, triggers = (run.cfg, run.triggers) if run else (self.cfg, self.triggers)
        if not isinstance(next((t for t in triggers if t.name == rule.trigger), None), RuleTrigger):
            return f"there is no trigger {rule.trigger!r} that opens cases by a rule"
        return self._unheard_role(cfg, rule.to, rule.quiet, at)

    def unheard_by(self, role: str, at: datetime | None = None) -> str | None:
        """Why nobody would hear by an area's role: ever, or at the time ``at``. Where Dispatch pages nobody, it is whether
        anyone could find the work in their queue, by the config or by signing in."""
        if self.cfg.paging is not None:
            return self._unheard_role(self.cfg, role, False, at)
        if (self.on_call(role, at).people if at else self._held(self.cfg, role)) or self._here(self.cfg).known(role):
            return None
        return f"nobody holds {role!r}"

    def _unheard_role(self, cfg: Config, role: str, quiet: bool, at: datetime | None = None) -> str | None:
        """Why a page to a role would reach nobody: ever, or at the time ``at``."""
        if cfg.paging is None:
            return "this node pages nobody: give its config file a paging section first" if quiet else None
        levels = cfg.paging.escalation.get(role) or [Level(to=role)]
        if quiet:
            levels = levels[:1]  # it isn't an escalation: only the first is told
            if parse_duration(levels[0].after) >= NEWS:
                return f"{role!r} is first paged after {levels[0].after}, and a quiet page isn't sent that late"
        if not any(self.on_call(x.to, at).people if at else self._held(cfg, x.to) for x in levels):
            return f"nobody {'now ' if at else ''}holds {' or '.join(dict.fromkeys(repr(x.to) for x in levels))}"
        return None

    def triggers_for(self, subject: str | None = None) -> list[dict[str, Any]]:
        """The triggers that a recipient rule can name, or those of them that open a case on ``subject``: what each starts,
        and ``to``, whose queue its first step goes to when no rule says otherwise, or ``person`` when it is one person's.
        ``alarms`` says the same of each alarm with a process of its own, and ``areas`` which role has which place. One whose
        process isn't there is left out: it can't open a case."""

        def starts(t: RuleTrigger, process: str) -> dict[str, Any]:
            steps = self.processes.get(process).describe().get("steps", [])
            first: dict[str, Any] = next((s for s in steps if not s.get("agent")), {})
            person = first.get("person")
            to = None if person else first.get("role") or t.cfg.queue or self.cfg.default_queue
            return {"process": process, "to": to, "person": person}

        parts = (subject or "").split(".")
        at = parts[1] if len(parts) > 1 and parts[1] not in ("*", ">") else None  # the site it would come from
        out = []
        for t in self.triggers:
            if not isinstance(t, RuleTrigger) or (subject and not matches(t.cfg.open, subject)):
                continue
            if at and self.project(self._sites.get(rule_id("trigger", t.name))) != self.project(at):
                continue
            try:
                usual = starts(t, t.cfg.process)
            except LookupError as e:
                log.warning("trigger %s can't open a case: %s", t.name, e)
                continue
            own = {alarm: starts(t, p) for alarm, p in t.cfg.processes.items() if p in self.processes}
            areas = [{"place": p, "to": to} for p, to in t.cfg.areas.roles.items()] if t.cfg.areas else []
            out.append({"name": t.name, "open": t.cfg.open, "when": t.cfg.when, **usual, "alarms": own, "areas": areas})
        return out

    def _lost_rules(self, run: Running | None = None) -> list[str]:
        """The rules that reach nobody now, and why: their alarms go where the trigger's process says."""
        whys = [(r.alarm, self.unheard_rule(r.rule, run)) for r in self.recipients.all()]
        return [f"nobody hears of {alarm!r} by its recipient rule: {why}" for alarm, why in whys if why]

    async def _misplaced(self, t: RuleTrigger, areas: AreaRule, ns: str) -> tuple[list[str], str | None]:
        """What Lattice says is wrong with a trigger's areas, or why it couldn't be asked."""
        wrong, unasked = await self.lattice.misplaced(list(areas.roles), areas.hierarchy, namespace=ns)
        said = f"trigger {t.name!r}: "
        return [said + why for why in wrong], f"{said}Lattice couldn't be asked about its areas: {unasked}" if unasked else None

    async def look_at_areas(self) -> None:
        """Ask Lattice which things the areas are now, and what is wrong with them, for the health check. Not answering says
        nothing new: the piece that stopped then is Lattice."""
        for t in self.triggers:
            if isinstance(t, RuleTrigger) and (a := t.cfg.areas):
                wrong, unasked = await self._misplaced(t, a, self.project(self._sites.get(rule_id("trigger", t.name))))
                if unasked is None:
                    self._misplaced_now[t.name] = (a, wrong)

    async def _area_watch(self) -> None:
        while True:
            self._areas_changed.clear()
            try:
                await self.look_at_areas()
            except Exception:
                log.exception("looking at the areas failed")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._areas_changed.wait(), AREAS_S)

    def _lost_areas(self) -> list[str]:
        """The areas that reach nobody now, and why: their alarms go where the trigger's process says."""
        out = []
        for t in self.triggers:
            if not isinstance(t, RuleTrigger) or (a := t.cfg.areas) is None:
                continue
            roles = list(dict.fromkeys(a.roles.values()))
            whys = [why for role in roles if (why := self.unheard_by(role))]
            out += [f"trigger {t.name!r} sends nothing by area where {why}" for why in whys]
            of, wrong = self._misplaced_now.get(t.name, (None, []))
            out += wrong if of == a else []  # else it was said of areas the trigger no longer has
        return out

    @staticmethod
    def _not_an_agent(by: str, what: str = "who hears about what") -> None:
        """An agent may suggest who hears about what, and never decides it, on a node that takes names as given too."""
        if ActorKind.of(by) is ActorKind.AGENT:
            raise WorkError(f"{by} is an agent, and {what} is a person's to decide")

    async def set_recipient(
        self, alarm: str, rule: RecipientRule, by: str, *, version: int | None = None, dry_run: bool = False, why: str = "",
        until: datetime | None = None, override: bool = False, agreed: WaitingChange | None = None,
    ) -> RecipientPlan:  # fmt: skip
        """Say who hears about an alarm: a new rule, or a change to ``version`` of it. The same one again changes nothing.
        ``dry_run`` only checks it. One that takes two people waits for the second before it is quiet or goes to others."""
        had = next((r.rule for r in self.recipients.all() if r.alarm == alarm), None)
        two = [x for at in {self._site_of_rule(r) for r in (had, rule) if r} for x in self.second.alarm(alarm, at)]
        if not two:
            self._not_an_agent(by)
        self.keep_apart(by, self._sites.get(rule_id("trigger", rule.trigger)), f"the trigger {rule.trigger!r}")
        if not TOKEN.match(alarm):
            raise ValueError(f"alarm {alarm!r} must be lowercase letters, digits, '-' or '_'")
        async with self._setting_up:
            old = next((r for r in self.recipients.all() if r.alarm == alarm), None)
            if old is not None:
                self.keep_apart(by, self._sites.get(rule_id("trigger", old.rule.trigger)), f"the trigger {old.rule.trigger!r}")
            changed = old is None or old.rule != rule
            if changed:
                self._current(alarm, old, version)
            unheard = self.unheard_rule(rule)
            if unheard is None and self.is_off("trigger", rule.trigger):
                unheard = f"the trigger {rule.trigger!r} is turned off"
            if unheard:
                raise ValueError(f"nobody would hear of it: {unheard}")
            plan = RecipientPlan(alarm=alarm, changed=changed, version=old.version if old else None)
            if not self._held(self.cfg, rule.to):
                signs_in = "is known to hold {!r}, so who can take the case is up to who signs in"
                plain_names = "holds {!r}, so the case waits in a queue that is nobody's"
                plan.warnings.append("no one here " + (signs_in if self.cfg.sign_in else plain_names).format(rule.to))
            if self.paging is None:
                plan.warnings.append("this node pages nobody: the case waits in the queue")
            ref, tag = f"recipient:{alarm}", self.second.tag(f"recipient:{alarm}")
            hushed = rule.quiet and not (old and old.rule.quiet)
            longer = bool(tag and until and rule.quiet and until > tag.until)
            moved = self._goes_elsewhere(alarm, old.rule if old else None, rule)
            asks = bool(two) and agreed is None and (hushed or moved or longer)
            if asks and dry_run:
                plan.warnings.append(TWO)
            if dry_run or not (changed or longer):
                return plan
            if asks:
                end = self.second.end(two, until) if hushed or longer else None
                title = f"Make {alarm} a quiet page to {rule.to}" if hushed or longer else f"Send {alarm} to {rule.to}"
                args = {"alarm": alarm, "rule": rule.model_dump(mode="json"), "version": version, "until": until}
                self.second.ask("recipient", alarm, title, args, by, why, two, until=end, site=self._site_of_rule(rule),
                                alarms=[{"id": alarm, "name": alarm}])  # fmt: skip
            if agreed is None:
                self._not_an_agent(by)
            louder = bool(tag) and not rule.quiet
            others = louder and agreed is None and tag is not None and not_theirs(tag.by, by, override, why)
            with self.db.transaction():
                if agreed and agreed.until:
                    was = self.second.was(ref) if tag else old.rule.model_dump(mode="json") if old else None
                    self.second.mark(ref, was, agreed)
                elif louder:
                    self.second.clear(ref)
                    if others and tag:
                        self.second.ended(tag.by, f"Rings again: {alarm}", by, why)
                elif tag and agreed:
                    self.second.lasting(ref, rule.model_dump(mode="json") | {"quiet": False})
                plan.version = self.recipients.put(alarm, rule, by)
                self._recipient_event("changed", alarm, rule, by)
            return plan

    def _goes_elsewhere(self, alarm: str, had: RecipientRule | None, new: RecipientRule | None) -> bool:
        """Whether an alarm would go to others than it does, or did before it was made quiet for a while. A quiet one that
        stays quiet goes by who has it now."""

        def who(r: RecipientRule | None) -> Any:
            trigger = (r or had or new).trigger  # type: ignore[union-attr]
            if r is not None:
                return r.to, trigger
            t = next((t for t in self.triggers_for() if t["name"] == trigger), None)
            if t is None or t["areas"]:
                return None, trigger  # by where it is, which no one role is the same as
            return (t["alarms"].get(alarm) or t)["to"], trigger

        ref = f"recipient:{alarm}"
        was = self.second.was(ref) if self.second.tag(ref) else None
        loud = (RecipientRule.model_validate(was) if was else None) if self.second.tag(ref) else had
        return who(new) != who(loud) and not (new and new.quiet and who(new) == who(had))

    def _site_of_rule(self, rule: RecipientRule) -> str:
        return self._sites.get(rule_id("trigger", rule.trigger)) or self.file.site

    async def agreed_recipient(
        self, alarm: str, rule: dict[str, Any] | None, version: int | None, until: datetime | None, by: str, agreed: WaitingChange
    ) -> None:
        if rule is None:
            await self.remove_recipient(alarm, by, version=version or 0, agreed=agreed)
        else:
            new = RecipientRule.model_validate(rule)
            await self.set_recipient(alarm, new, by, version=version, until=agreed.until, agreed=agreed)

    async def remove_recipient(
        self, alarm: str, by: str, *, version: int, why: str = "", override: bool = False, agreed: WaitingChange | None = None
    ) -> StoredRecipient:
        """Take ``version`` of a rule away: its trigger and process say who hears from then on."""
        had = next((r.rule for r in self.recipients.all() if r.alarm == alarm), None)
        two = self.second.alarm(alarm, self._site_of_rule(had)) if had else []
        if not two:
            self._not_an_agent(by)
        async with self._setting_up:
            old = self.recipient(alarm)
            self.keep_apart(by, self._sites.get(rule_id("trigger", old.rule.trigger)), f"the trigger {old.rule.trigger!r}")
            self._current(alarm, old, version)
            if two and agreed is None and self._goes_elsewhere(alarm, old.rule, None):
                args = {"alarm": alarm, "rule": None, "version": version, "until": None}
                title = f"Send {alarm} where its process says, not to {old.rule.to}"
                self.second.ask(
                    "recipient", alarm, title, args, by, why, two, site=self._site_of_rule(old.rule),
                    alarms=[{"id": alarm, "name": alarm}],
                )  # fmt: skip
            if agreed is None:
                self._not_an_agent(by)
            tag = self.second.tag(f"recipient:{alarm}")
            others = tag is not None and agreed is None and not_theirs(tag.by, by, override, why)
            with self.db.transaction():
                self.second.clear(f"recipient:{alarm}")
                if others and tag:
                    self.second.ended(tag.by, f"Rings again: {alarm}", by, why)
                self.recipients.put(alarm, None, by)
                self._recipient_event("removed", alarm, old.rule, by)
            return old

    # -- the rules that a file or a setup brings ----------------------------------------------------------------
    def _page_rules(self, name: str, run: Running | None = None) -> list[PageRule]:
        cfg = run.cfg if run else self.cfg
        return [r for r in cfg.paging.events if r.name == name] if cfg.paging else []

    def _change_to(self, rule: str) -> RuleChange | None:
        """What a person changed about a standing rule, unless it was another site's rule of that name."""
        kept = self.rule_changes.get(rule)
        return kept.change if kept and kept.site == self._sites.get(rule) else None

    def is_off(self, kind: str, name: str) -> bool:
        """Whether a person turned a standing rule off."""
        change = self._change_to(rule_id(kind, name))
        return change is not None and not change.on

    def _reworded(
        self, rule: PageRule, change: RuleChange, cfg: Config, at: datetime | None = None
    ) -> tuple[PageRule, str | None]:
        """A page rule with a person's change. What no longer fits is left out, with why: a rule that reaches the people it
        always did beats one that reaches nobody."""
        said = change.said()
        if not said:
            return rule, None
        try:
            new = PageRule.model_validate(rule.model_dump() | said)
        except ValidationError as e:
            return rule, e.errors()[0]["msg"].removeprefix("Value error, ")
        why = self._unheard_role(cfg, new.to, new.quiet) if {"to", "quiet"} & set(said) and new.to else None
        if why is None and at and "to" in said and new.to:  # who has it now: a quiet page goes to the next level someone holds
            why = self._unheard_role(cfg, new.to, False, at)
        if why is None:
            return new, None
        hushed = new.quiet and rule.to is not None and self._unheard_role(cfg, rule.to, True) is None
        back = {"to": rule.to, "quiet": hushed or rule.quiet}
        return new.model_copy(update=back), f"it goes where the site sends it: {why}"

    def standing_rules(self) -> list[StandingRule]:
        """Every page rule and trigger that runs here, with what a person changed about it."""
        kept = self.rule_changes.all()
        names = [("page", r.name) for r in (self.cfg.paging.events if self.cfg.paging else [])]
        names += [("trigger", t.name) for t in self.triggers]
        starts, two = {t["name"]: t for t in self.triggers_for()}, self._for_two()
        return [
            self._standing(kind, name, self._sites.get(rule_id(kind, name)), kept.get(rule_id(kind, name)), starts, two)
            for kind, name in dict.fromkeys(names)
        ]

    def standing_rule(self, rule: str) -> StandingRule:
        for r in self.standing_rules():
            if r.id == rule:
                return r
        raise LookupError(f"no standing rule {rule!r}")

    def _for_two(self) -> set[str]:
        """The standing rules that take two people."""
        names = [rule_id("page", r.name) for r in (self.cfg.paging.events if self.cfg.paging else [])]
        names += [rule_id("trigger", t.name) for t in self.triggers]
        return self.second.rules({n: self._sites.get(n) for n in names})

    def _standing(
        self, kind: str, name: str, site: str | None, kept: KeptChange | None, starts: dict[str, dict[str, Any]], two: set[str]
    ) -> StandingRule:
        theirs = kept is not None and kept.site == site
        change = kept.change if kept and theirs else None
        unread = None
        if kept and theirs and kept.unread:
            unread = "what a person changed about it was kept by another release and isn't used"
        now_ = {"on": change.on if change else True}
        row: dict[str, Any]
        if kind == "page":
            rules = self._page_rules(name)
            first = rules[0]
            new, note = self._reworded(first, change, self.cfg) if change else (first, None)
            own = {"on": True} | {k: getattr(first, k) for k in WORDS}
            can = ["on", "to"]
            if not any(r.quiet or r.answered_by or r.mark for r in rules):
                can.append("quiet")
            if len(rules) == 1:  # rules that share a name each have words of their own
                can += ["title", "message"]
            row = now_ | {k: getattr(new, k) for k in WORDS}
            row |= {"match": [r.match for r in rules], "when": [r.when for r in rules], "note": unread or note}
            row["named"] = first.person
        else:
            t = next(t for t in self.triggers if t.name == name)
            to = starts.get(name, {})
            own, can = {"on": True}, ["on"] if isinstance(t, RuleTrigger) else []  # only that still clears while off
            row = now_ | {"to": to.get("to"), "person": to.get("person"), "quiet": False, "title": "", "message": ""}
            row |= {"match": t.patterns(), "when": [{}], "note": unread}
            if isinstance(t, RuleTrigger):
                row |= {"match": [t.cfg.open], "when": [t.cfg.when], "title": t.cfg.title, "process": t.cfg.process}
                row |= {"alarms": to.get("alarms", {}), "areas": to.get("areas", [])}
        row |= {"id": rule_id(kind, name), "kind": kind, "name": name, "site": site, "own": own, "can": can, "change": change}
        row["unread"] = unread is not None
        row |= {"version": kept.version if kept else 0, "at": kept.at if kept else None, "by": kept.by if kept else None}
        row["longest"] = self.second.longest(row["id"], site) if row["id"] in two else None
        row |= {"second_person": row["id"] in two, "weakened": self.second.tag(f"rule:{row['id']}") if row["id"] in two else None}
        return StandingRule.model_validate(row)

    async def change_rule(
        self, rule: str, change: RuleChange, by: str, *, version: int, dry_run: bool = False, why: str = "",
        until: datetime | None = None, override: bool = False, agreed: WaitingChange | None = None,
    ) -> RulePlan:  # fmt: skip
        """Say otherwise for a standing rule, in place of what was said before. Saying what the site says takes the change
        away. The same change again changes nothing, and ``dry_run`` only checks it. One that takes two people waits for the
        second before it is off, quiet or goes to others; off or quiet, it comes back by itself."""
        two = self.second.rule(rule, self._sites.get(rule))
        if not two:
            self._not_an_agent(by, "what people are told about")
        async with self._setting_up:
            old = self.standing_rule(rule)
            self.keep_apart(by, self._sites.get(rule), f"the rule {old.name!r}")
            if not old.can:
                raise ValueError(f"{old.id} can't be changed: a plug-in decides what it hears")
            alone = len(old.match) == 1  # rules that share a name may not say the same, so there nothing is left out
            said = {k: v for k, v in change.said().items() if not alone or v != old.own.get(k)}
            if cant := sorted(set(said) - set(old.can)):
                raise ValueError(f"{old.id} can't take another {', '.join(cant)}: a change to it may say {', '.join(old.can)}")
            want = RuleChange(on=change.on, **said)
            new = None if want == RuleChange() else want
            if old.kind == "page" and new and said:
                for r in self._page_rules(old.name):
                    if unfit := self._reworded(r, new, self.cfg)[1]:
                        raise ValueError(f"the change can't be used: {unfit}")
            changed = new != old.change or old.unread
            if changed:
                self._rule_current(old, version)
            kept = KeptChange(rule=rule, version=old.version, at=old.at or "", by=old.by or "", change=new, site=old.site)
            starts = {t["name"]: t for t in self.triggers_for()}
            seen = self._standing(old.kind, old.name, old.site, kept, starts, {rule} if two else set())
            plan = RulePlan(changed=changed, rule=seen, warnings=self._unsaid(seen))
            ref, tag = f"rule:{rule}", self.second.tag(f"rule:{rule}")
            before_it = old  # as it was before it was off or quiet for a while
            if tag:
                was = self.second.was(ref)
                then = kept.model_copy(update={"change": RuleChange.model_validate(was) if was else None})
                before_it = self._standing(old.kind, old.name, old.site, then, starts, set())
            hushed = (old.on and not seen.on) or (seen.quiet and not old.quiet)
            moved = seen.to != before_it.to and (seen.on or seen.to != old.to)
            still = not seen.on or (seen.quiet and not old.own.get("quiet"))
            longer = bool(tag and until and still and until > tag.until)
            asks = bool(two) and agreed is None and (hushed or longer or moved)
            if asks and dry_run:
                plan.warnings.append(TWO)
            elif asks:
                end = self.second.end(two, until) if hushed or longer else None
                says = f"Make {rule} quiet" if hushed or longer else f"Send {rule} to {seen.to}"
                says = says if seen.on else f"Turn off {rule}"
                sent = change.model_dump(mode="json", exclude_none=True)
                args = {"rule": rule, "change": sent, "version": version, "until": until}
                self.second.ask("rule", rule, says, args, by, why, two, until=end, site=old.site or self.file.site)
            if agreed is None:
                self._not_an_agent(by, "what people are told about")
            louder = tag is not None and agreed is None and ((seen.on and not old.on) or (old.quiet and not seen.quiet))
            others = louder and tag is not None and not dry_run and not_theirs(tag.by, by, override, why)
            if agreed and agreed.until and not dry_run:
                before = old.change.model_dump(mode="json", exclude_none=True) if old.change else None
                self.second.mark(ref, self.second.was(ref) if tag else before, agreed)
            elif tag and not still and not dry_run:
                self.second.clear(ref)
            elif tag and agreed and not dry_run:
                then_to = {"to": new.to} if new and new.to else {}
                self.second.lasting(ref, {k: v for k, v in (self.second.was(ref) or {}).items() if k != "to"} | then_to)
            if others and tag:
                self.second.ended(tag.by, f"On again: {rule}", by, why, old.site)
            if changed and not dry_run:
                with self.db.transaction():
                    self.rule_changes.put(rule, new, by, old.site)
                    self._rule_event("changed" if new else "restored", seen, by)
            if not dry_run:
                plan.rule = self.standing_rule(rule)
            return plan

    async def agreed_rule(
        self, rule: str, change: dict[str, Any], version: int, until: datetime | None, by: str, agreed: WaitingChange
    ) -> None:
        await self.change_rule(rule, RuleChange.model_validate(change), by, version=version, until=agreed.until, agreed=agreed)

    def back_by_itself(self, ref: str, was: dict[str, Any] | None) -> None:
        """The time that two people agreed on is over: a rule, or who hears about an alarm, is as it was before. In the caller's
        transaction."""
        kind, _, name = ref.partition(":")
        if kind == "recipient":
            if any(r.alarm == name for r in self.recipients.all()):
                rule = RecipientRule.model_validate(was) if was else None
                old = self.recipient(name).rule
                self.recipients.put(name, rule, "sla")
                self._recipient_event("changed" if rule else "removed", name, rule or old, "sla")
            return
        kept = self.rule_changes.get(name)
        if kept is None or kept.change is None or all(r.id != name for r in self.standing_rules()):
            return
        change = RuleChange.model_validate(was) if was else None
        self.rule_changes.put(name, change, "sla", kept.site)
        self._rule_event("changed" if change else "restored", self.standing_rule(name), "sla")

    async def restore_rule(self, rule: str, by: str, *, version: int, why: str = "", override: bool = False) -> RulePlan:
        """Take what a person said about a standing rule away: it is as the site has it again."""
        return await self.change_rule(rule, RuleChange(), by, version=version, why=why, override=override)

    def _unsaid(self, rule: StandingRule) -> list[str]:
        """What a person should know before they turn a trigger off."""
        if rule.on or rule.kind != "trigger":
            return []
        theirs = [r.alarm for r in self.recipients.all() if r.rule.trigger == rule.name]
        out = [f"everything that {rule.name!r} hears opens no case and pages nobody"]
        return out + ([f"that takes in the alarms with a recipient rule: {', '.join(theirs)}"] if theirs else [])

    def _lost_words(self, run: Running | None = None) -> list[str]:
        """The rule changes that reach nobody any more: those rules page whom the site says."""
        if run is None:
            return [f"the change to {r.id} isn't used: {r.note}" for r in self.standing_rules() if r.note]
        out = []
        for name in dict.fromkeys(r.name for r in (run.cfg.paging.events if run.cfg.paging else [])):
            if change := self._change_to(rule_id("page", name)):
                whys = [self._reworded(r, change, run.cfg)[1] for r in self._page_rules(name, run)]
                out += [f"the change to {rule_id('page', name)} isn't used: {why}" for why in dict.fromkeys(whys) if why]
        return out

    def _forget_rules(self, had: dict[str, Any], run: Running, by: str) -> None:
        """Drop the changes to rules that a site no longer has, so another's of the same name starts as its site has it."""
        for rule in self._lost_rule_changes(had, run):
            self.rule_changes.put(rule, None, by, None)

    def _lost_rule_changes(self, had: dict[str, Any], run: Running) -> list[str]:
        were = [rule_id("trigger", str(t.get("name"))) for t in had.get("triggers", [])]
        were += [rule_id("page", str(e.get("name"))) for e in had.get("paging", {}).get("events", [])]
        have = {rule_id("trigger", t.name) for t in run.triggers}
        have |= {rule_id("page", r.name) for r in (run.cfg.paging.events if run.cfg.paging else [])}
        kept = self.rule_changes.all()
        return [r for r in dict.fromkeys(were) if r not in have and r in kept and kept[r].change]

    @staticmethod
    def _rule_current(old: StandingRule, version: int) -> None:
        if version != old.version:
            raise WorkError(f"{old.id} was changed since: it is at version {old.version}, not {version}")

    def _rule_event(self, what: str, rule: StandingRule, by: str) -> None:
        data = {"rule": rule.id, "by": by, "on": rule.on, "to": rule.to, "quiet": rule.quiet, "site": rule.site}
        self.outbox.record(f"rule.{what}", f"rule:{rule.id}", {k: v for k, v in data.items() if v is not None}, actor=by)

    # -- the steps a person gave a process ---------------------------------------------------------------------
    def _here(self, cfg: Config) -> Here:
        given = {r for held in cfg.sign_in.roles.values() for r in held} if cfg.sign_in else set()
        return Here(
            known=lambda role: self._held(cfg, role) or role in given,
            signed_in=cfg.sign_in is not None,
            nobody_named=not cfg.on_call.rotas and not any(cfg.roles.values()),
            stranger=lambda person: stranger(cfg, person),
            default_queue=cfg.default_queue,
            paged=set(cfg.paging.escalation) if cfg.paging else None,
            helm=cfg.helm.url is not None,
        )

    def _judged(self, run: Running, name: str, steps: list[Step]) -> tuple[list[str], list[str]]:
        """The problems and warnings of a change. What the site's own steps already do wrong is a warning, while everyone who had
        the case before that step still does."""
        site, starts, here = run.sites[name], started_by(name, run.triggers), self._here(run.cfg)
        own, found = problems(site.steps, site, starts, here), problems(steps, site, starts, here)
        was, now = [s.name for s in site.steps], [s.name for s in steps]
        excused = [
            (step, why)
            for step, why in found
            if (step, why) in own and (step not in now or set(was[: was.index(step)]) <= set(now[: now.index(step)]))
        ]
        already = [f"{why} (so it is in the site's setup too)" for _, why in excused]
        return [why for step, why in found if (step, why) not in excused], already + change_warnings(steps, starts, here)

    def _judged_change(self, name: str, steps: list[Step]) -> tuple[list[str], list[str]]:
        """The same for steps a person is about to turn on, who can put right what the site left to an agent alone. Going back to
        the site's own steps is always possible."""
        found, said = self._judged(self.run, name, steps)
        return found + (left_to_agents(steps) if plain(steps) != plain(self.run.sites[name].steps) else []), said

    def _lost_steps(self, run: Running | None = None) -> list[str]:
        """What has gone wrong since with the steps people turned on: a later setup took a role away, say. For
        a setup's answer (``run``) that includes what the site's own steps have wrong too; for the health check it doesn't."""
        check, run = run is None, run or self.run
        said = "has its site's steps, because the ones a person gave it don't load"
        out = [f"process {name!r} {said}: {why}" for name, why in run.set_aside.items()]
        for name in self.changes.live():
            live = run.processes.get(name) if name in run.sites and name not in run.set_aside else None
            if isinstance(live, StepsProcess):
                found = [w for _, w in problems(live.steps, run.sites[name], started_by(name, run.triggers), self._here(run.cfg))]
                whys = self._judged(run, name, live.steps)[0] if check else found
                out += [f"process {name!r}, as changed on a screen: {why}" for why in whys]
        return out

    def _lost_changes(self, had: dict[str, Any], run: Running) -> list[StoredChange]:
        """The changes to processes that a site's setup had and nothing here has any more."""
        gone = set(had.get("processes", {})) - set(run.sites)
        return [c for name, c in self.changes.all().items() if name in gone and (c.live or c.draft)]

    def _forget_changes(self, had: dict[str, Any], run: Running) -> None:
        """Drop the changes to processes that a site no longer has, so another's of the same name starts from its own steps."""
        for c in self._lost_changes(had, run):
            self.changes.put(c.model_copy(update={"live": None, "draft": None}))

    def _changed_steps(self, run: Running, setup: Setup) -> list[str]:
        """The processes in a setup that people changed on a screen, where it brings other steps than they started from."""
        return [
            f"process {name!r} was changed on a screen by {c.live.by}, and that goes before this setup's steps for it"
            for name, c in self.changes.all().items()
            if c.live and name in setup.processes and name in run.sites and c.live.base != plain(run.sites[name].steps)
        ]

    def process(self, name: str) -> dict[str, Any]:
        """One process: the steps new cases follow, what its site says when a person changed them, and any draft."""
        out, site, c = self.processes.get(name).describe(), self.run.sites.get(name), self.changes.get(name)
        starts = started_by(name, self.triggers)
        out |= {"can_change": site is not None, "version": c.version, "started_by": starts, "changed": None, "draft": None}
        out["second_person"] = bool(self._two_for_process(name))
        if site is None:
            return out
        base = plain(site.steps)
        if c.live:
            out["changed"] = {"at": c.live.at, "by": c.live.by, "site_steps": base, "site_moved_on": c.live.base != base}
        if c.draft:
            draft = c.draft.model_dump(mode="json", exclude={"base"}) | {"site_moved_on": c.draft.base != base, "warnings": []}
            try:
                steps = ProcessChange.model_validate({"steps": c.draft.steps}).steps
                draft["problems"], draft["warnings"] = self._judged_change(name, steps)
            except ValueError as e:  # kept by another release, say
                draft["problems"] = [f"it doesn't load, so drop it: {e}"]
            out["draft"] = draft
        return out

    def _to_change(self, name: str, version: int) -> tuple[StepsProcess, StoredChange]:
        self.processes.get(name)  # a name that isn't here
        site = self.run.sites.get(name)
        if site is None:
            raise WorkError(f"process {name!r} is built in or a plug-in's, so its steps can't be changed here")
        old = self.changes.get(name)
        if version != old.version:
            raise WorkError(f"process {name!r} was changed since: it is at version {old.version}, not {version}")
        return site, old

    async def change_process(
        self, name: str, change: ProcessChange, by: str, *, version: int, dry_run: bool = False, why: str = "",
        agreed: WaitingChange | None = None,
    ) -> ChangePlan:  # fmt: skip
        """Keep a draft of a process's steps, or turn steps on: the next case follows them, and open ones keep theirs.
        Steps that would leave a case waiting for no one stay a draft. ``dry_run`` only says what is wrong with them.
        An agent may only keep a draft, and not in place of one a person made."""
        if change.stage is not ChangeStage.DRAFT:
            self._not_an_agent(by, "how a case is worked")
        async with self._setting_up:
            self.keep_apart(by, self._site_of_process(name), f"the process {name!r}")
            site, old = self._to_change(name, version)
            if old.draft and ActorKind.of(old.draft.by) is not ActorKind.AGENT:
                self._not_an_agent(by, f"what becomes of the draft {old.draft.by} made")
            steps, base = change.plain(), plain(site.steps)
            before = old.draft or old.live
            if wrong := misfits(change.steps, site, [s for k in (old.draft, old.live) if k for s in k.steps]):
                raise ValueError("; ".join(wrong))
            plan = ChangePlan(process=name, changed=False, version=old.version)
            plan.problems, plan.warnings = self._judged_change(name, change.steps)
            if change.stage is ChangeStage.DRAFT:
                # what the site said when the change began, so that it moved on since still shows
                new = old.model_copy(update={"draft": keep(steps, before.base if before else base, by)})
                plan.changed = old.draft is None or old.draft.steps != steps
            else:
                live = keep(steps, base, by) if steps != base else None
                if live and old.live and (old.live.steps, old.live.base) == (steps, base):
                    live = old.live
                new = old.model_copy(update={"live": live, "draft": None})
                plan.changed = new != old
                if live and before and before.base != base:
                    plan.warnings.append("the site's setup has brought other steps since this began, and these go before them")
            two = self._two_for_process(name) if agreed is None and new.live != old.live else []
            if dry_run:
                plan.warnings += [TWO] if two else []
                return plan
            if plan.problems and change.stage is ChangeStage.ON:
                raise ValueError("; ".join(plan.problems))
            if two:
                args = {"name": name, "change": change.model_dump(mode="json"), "version": version}
                self.second.ask("process", name, f"Change the steps of {name}", args, by, why, two,
                                site=self._site_of_process(name) or self.file.site)  # fmt: skip
            if plan.changed:
                plan.version = self._change(old, new, by)
            return plan

    def _two_for_process(self, name: str) -> list[SecondPersonConfig]:
        return self.second.process(name, self._site_of_process(name))

    async def agreed_process(
        self, name: str, change: dict[str, Any] | None, version: int, by: str, agreed: WaitingChange
    ) -> None:
        if change is None:
            await self.restore_process(name, by, version=version, agreed=agreed)
        else:
            await self.change_process(name, ProcessChange.model_validate(change), by, version=version, agreed=agreed)

    async def restore_process(
        self, name: str, by: str, *, version: int, draft: bool = False, why: str = "", agreed: WaitingChange | None = None
    ) -> ChangePlan:
        """Put a process back to how its site has it, for the next case, and drop any draft. ``draft`` drops only that."""
        self._not_an_agent(by, "how a case is worked")
        async with self._setting_up:
            self.keep_apart(by, self._site_of_process(name), f"the process {name!r}")
            _, old = self._to_change(name, version)
            new = old.model_copy(update={"draft": None} if draft else {"draft": None, "live": None})
            plan = ChangePlan(process=name, changed=new != old, version=old.version)
            if agreed is None and new.live != old.live and (two := self._two_for_process(name)):
                args = {"name": name, "change": None, "version": version}
                self.second.ask("process", name, f"Put the steps of {name} back to the site's own", args, by, why, two,
                                site=self._site_of_process(name) or self.file.site)  # fmt: skip
            if plan.changed:
                plan.version = self._change(old, new, by)
            return plan

    def _site_of_event(self, data: dict[str, Any]) -> str | None:
        """The site of the case that an event is about, or of the first of its cases. None for one about no case."""
        case_id = data.get("case_id") or next(iter(data.get("cases") or []), None)
        r = self.db.one("SELECT * FROM dispatch_cases WHERE id = ?", (case_id,)) if isinstance(case_id, str) else None
        return site_of(_case(r)) if r else None

    def _site_of_process(self, name: str) -> str | None:
        """The site whose setup brings a process. None for the node's own."""
        return next((str(r["site"]) for r in self.setups.rows() if name in (r["body"].get("processes") or {})), None)

    def _change(self, old: StoredChange, new: StoredChange, by: str) -> int:
        """Keep it and put it to work; its new version. The next case follows it, so its triggers and pages stay as they are."""
        with self.db.transaction():
            self._keep_steps()
            version = self.changes.put(new).version
            if new.live != old.live:
                run = Running(self.cfg, self.changes.live())
                steps = [s["name"] for s in run.processes.get(new.process).describe()["steps"]]
                what = "changed" if new.live else "restored"
                data = {"process": new.process, "by": by, "steps": steps}
                self.outbox.record(f"process.{what}", f"process:{new.process}", data, actor=by)
        if new.live != old.live:
            self.run, self.processes = run, run.processes
        return version

    def _recipient_event(self, what: str, alarm: str, rule: RecipientRule, by: str) -> None:
        data = {"alarm": alarm, "by": by, "trigger": rule.trigger, "to": rule.to, "quiet": rule.quiet}
        self.outbox.record(f"recipient.{what}", f"recipient:{alarm}", data, actor=by)

    @staticmethod
    def _current(alarm: str, old: StoredRecipient | None, version: int | None) -> None:
        """Refuse a change to anything but the version that is there, so nobody's change is lost unseen."""
        what = f"the recipient rule for {alarm!r}"
        if old is None and version is not None:
            raise WorkError(f"{what} isn't there any more")
        if old is not None and version is None:
            raise WorkError(f"{what} is already there: to change it, say which version (it is at {old.version})")
        if old is not None and version != old.version:
            raise WorkError(f"{what} was changed since: it is at version {old.version}, not {version}")

    def tell_quietly(self, told: StoredRecipient, title: str, env: Envelope, *, waited: bool = False) -> None:
        """One page without a sound about an alarm that opens no case."""
        assert self.paging is not None
        words = title.replace("{", "{{").replace("}", "}}")  # already filled in
        page = PageRule(name=told.alarm, match=str(env.subject), to=told.rule.to, quiet=True, title=words)
        with self.db.transaction():
            self.paging.event(page, env, f"recipient:{told.alarm}", waited=waited)
        self.page()

    async def _put_to_work(self, run: Running) -> None:
        self._use(run)
        self.standing.tidy()
        if self._reading.is_set():  # else connect() subscribes what is there by then
            await self._subscribe()

    def _page_on(self, name: str, pattern: str) -> Any:
        async def on(env: Envelope) -> None:
            rules = self._page_rules(name)
            if self.paging is None or not rules or self.astray(env):
                return
            alarm = lookup(env, "data.record")
            # Rules may share a name: each hears its own consumer, and its pages go by a name of their own.
            named = [(r, f"{name}#{n}" if n > 1 else name) for n, r in enumerate(rules, 1)]
            mine = [x for x in named if pattern in covering(x[0].patterns())]
            change = self._change_to(rule_id("page", name))
            tells: list[tuple[PageRule, str]] = []
            for rule, key in mine or named:  # none reads this pattern: the config changed a moment ago
                if change:
                    rule, why = self._reworded(rule, change, self.cfg, now())
                    if why:
                        log.warning("the change to page rule %s isn't used: %s", name, why)
                tells.append((rule, key))
            off = (
                (change is not None and not change.on)
                or self.sites.works(env.source.site)
                or not self.hears(rule_id("page", name), env)
            )
            thing = None  # asked before anything is written, and only for a page that says it
            if env.entities and not off and any(r.names_the_thing() and r.pages_for(env) for r, _ in tells):
                thing = await self.lattice.name(env.entities[0], namespace=self.project_about(env))
            with caused_by(env.id):
                with self.db.transaction():
                    for rule, key in tells:
                        self.paging.event(rule, env, key, off=off or self._page_shelved(rule, key, alarm, env), thing=thing)
                self.page()

        return on

    def _page_shelved(self, rule: PageRule, key: str, alarm: Any, env: Envelope) -> bool:
        """Whether an event a page rule names is an alarm that a person shelved."""
        source, ref = f"page:{key}", str(lookup(env, rule.ref) or env.id)
        if matches(rule.match, str(env.subject)) and fits(env, rule.when):
            return self.shelf.keep(source, ref, alarm, env)
        self.shelf.cleared(source, ref)
        return False

    async def hear_again(self, source: str, env: Envelope, into: str | None = None, *, settled: bool = False) -> None:
        """An alarm that is back from the shelf and still on, for the trigger or the page rule that heard it. It joins the case it
        was shelved from (``into``) while that is open, as it is the same fault, and names that one when it ended with the alarm
        on. One that waited (``settled``) doesn't
        wait again."""
        if source.startswith("page:"):
            for rule in self._page_rules(source.removeprefix("page:").partition("#")[0]):
                if matches(rule.match, str(env.subject)) and fits(env, rule.when):
                    await self._page_on(rule.name, rule.match)(env)
                    return
        elif trigger := next((t for t in self.triggers if t.name == source), None):
            if isinstance(trigger, RuleTrigger):
                with caused_by(env.id):
                    await trigger.handle(env, self, into=into, settled=settled, again=True)
            else:
                await self._handler(source)(env)
            return
        log.warning("%s isn't here any more, so nothing opens for %s, which waited", source, env.id)

    def page(self, at: datetime | None = None) -> int:
        """Send every page that is due now; the number sent. Nothing without a ``paging`` section."""
        return self.paging.tick(at) if self.paging and not self._catching_up else 0

    async def _pager(self) -> None:
        assert self.cfg.paging
        every = parse_duration(self.cfg.paging.sweep).total_seconds()
        await self._reading.wait()
        self._catching_up = False
        while True:
            await asyncio.sleep(every)
            try:
                self.page()
            except Exception:
                log.exception("paging failed")

    def _handler(self, name: str) -> Any:
        async def on(env: Envelope) -> None:
            trigger = next((t for t in self.triggers if t.name == name), None)  # as it is now: a setup may change it
            if trigger is None or self.astray(env):
                return
            if not isinstance(trigger, RuleTrigger) and (
                self.sites.works(env.source.site) or not self.hears(rule_id("trigger", name), env)
            ):  # a rule trigger sees to this itself, since what it opened before still clears
                return
            with caused_by(env.id):  # what the trigger writes names this message as its cause
                await trigger.handle(env, self)

        return on

    async def _sweeper(self) -> None:
        every = parse_duration(self.cfg.sla.sweep).total_seconds()
        while True:
            await asyncio.sleep(every)
            try:
                self.sweep()
            except Exception:
                log.exception("SLA sweep failed")
            try:
                await self.visits.sweep()
            except Exception:
                log.exception("looking for missed check-ins failed")
            try:
                await self.routines.sweep()
            except Exception:
                log.exception("starting routines failed")
            try:
                if await self.shelf.give_back():
                    self.page()
            except Exception:
                log.exception("giving back shelved alarms failed")
            try:  # not before Relay is read: the close of one may have come while Dispatch was down
                if self._reading.is_set() and await self.settling.give_back():
                    self.page()
            except Exception:
                log.exception("opening cases for knock-ons that waited failed")
            try:
                if self._reading.is_set() and await self.still_on.give_back():
                    self.page()
            except Exception:
                log.exception("opening cases again for alarms that are still on failed")
            if self.hub:
                if self.hub.waiting and self._reading.is_set():
                    await self.hub.answer()
                try:
                    await self.hub.pass_over_agents()
                except Exception:
                    log.exception("passing over the hub's agents failed")
            if (self.unheard or self._deaf_to_lattice) and self._reading.is_set():
                await self._subscribe()
            try:
                await self.handovers.move_commands()
            except Exception:
                log.exception("moving handed over commands failed")

    async def _back_watch(self) -> None:
        """See what is back, apart from the sweep, since Sigint reads the historian and can be slow."""
        every = parse_duration(self.cfg.sla.sweep).total_seconds()
        await self._reading.wait()  # a close that came while Dispatch was down is heard first
        while True:
            await asyncio.sleep(every)
            try:
                await self.recovery.look()
            except Exception:
                log.exception("seeing what is back failed")

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        await self.outbox.stop()
        await self.lattice.close()
        await self.helm.close()
        await self.sigint.close()
        await self.badge.close()
        await self.bus.close()

    def health(self) -> dict[str, Any]:
        """Whether Dispatch is doing its job: not when Relay's checks refused an event, which may have been a page,
        nor when part of what it was set up to do isn't running."""
        n = self.outbox.refused()
        wrong = [f"{n} event{'s' if n > 1 else ''} refused before reaching Relay; see the log, fix it and restart"] if n else []
        wrong += [f"{site}'s setup is left out: {why}" for site, why in self.left_out.items()]
        wrong += [f"can't listen to {why}" for why in self.unheard.values()]
        wrong += [f"{why}, so the last one stays" for why in self.badge.refused.values()]
        wrong += [f"{s} goes by Badge's list, and there is none yet" for s in self.badge.link.sites if s not in self.badge.lists]
        wrong += self._lost_rules()
        wrong += self._lost_areas()
        wrong += self._lost_words()
        wrong += self._lost_steps()
        wrong += self.visits.wrong()
        wrong += self.routines.wrong()
        wrong += self.recovery.wrong()
        if not self.helm.configured:
            wrong += [
                f"process {p.name!r} asks Helm for {s.command.action} at step {s.name!r}, and helm.url isn't set"
                for p in self.processes.all()
                if isinstance(p, StepsProcess)
                for s in p.steps
                if s.command
            ]
        wrong += [f"{why}, so it starts 'task'" for why in astray_findings(self.processes)]
        if not self.sigint.configured:
            wrong += [
                f"{t.name} waits until things are back (back_for), and sigint.url isn't set, so its cases close when they clear"
                for t in self.triggers
                if isinstance(t, RuleTrigger) and t.cfg.back_for
            ]
        if self.hub and self.hub.waiting and self._reading.is_set():
            wrong.append(f"the hub gets no answers from here: {self.hub.waiting}")
        wrong += [
            f"{t.name} works {alarm!r} by process {p!r}, which isn't here, so it starts {t.cfg.process!r}"
            for t in self.triggers
            if isinstance(t, RuleTrigger)
            for alarm, p in t.cfg.processes.items()
            if p not in self.processes
        ]
        out: dict[str, Any] = {"ok": not wrong, "site": self.cfg.site, "relay": self.bus.connected}
        if wrong:
            out["detail"] = "; ".join(wrong)
        return out

    def info(self) -> dict[str, Any]:
        return {
            "site": self.cfg.site,
            "relay": self.cfg.relay.enabled,
            "connected": self.bus.connected,
            "unsent_events": self.outbox.unsent(),
            "refused_events": self.outbox.refused(),
            "processes": [p.name for p in self.processes.all()],
            "triggers": [t.name for t in self.triggers],
            "routines": sorted(self.cfg.routines),
            "setups": [r["site"] for r in self.setups.rows()],
            "sites": self.sites.status(),
            "badge": {"sites": self.badge.link.sites, "away": self.badge.away, "off": sorted(self.off)},
        }

    # -- reads -----------------------------------------------------------------------------------------------
    def case(self, case_id: str) -> Case:
        r = self.db.one("SELECT * FROM dispatch_cases WHERE id = ?", (case_id,))
        if r is None:
            self._elsewhere("cases", case_id)
            raise LookupError(f"no case {case_id!r}")
        return _case(r)

    def task(self, task_id: str) -> Task:
        r = self.db.one("SELECT * FROM dispatch_tasks WHERE id = ?", (task_id,))
        if r is None:
            self._elsewhere("tasks", task_id)
            raise LookupError(f"no task {task_id!r}")
        return self._as_they_are([_task(r)])[0]

    def _elsewhere(self, what: str, ref: str) -> None:
        if site := self.sites.owner(what, ref):
            raise WorkError(f"{ref} is worked by the Dispatch at {site}: use the HTTP API here, which passes it on, or ask there")

    def _as_they_are(self, tasks: list[Task]) -> list[Task]:
        """The same tasks, each saying who it is offered to while they haven't answered, and whether it needs a decision."""
        offers = self.handovers.offers() if tasks else {}
        cases: dict[str, Case] = {}
        quiet: dict[str, Aside | None] = {}
        for t in tasks:
            t.offer = offers.get(t.id)
            if t.open:
                case = cases.get(t.case_id) or cases.setdefault(t.case_id, self.case(t.case_id))
                t.decision = self._undecided(case, t)
                t.unsafe = self.standing.unsafe(case, t.decision) or None
                if t.case_id not in quiet:
                    quiet[t.case_id] = self.shelf.aside(case)
                t.aside = quiet[t.case_id]
                ends = self._ends(case, t)
                t.still_on = self.still_on.left(case) if ends else None
                back = self.recovery.of(case) if ends else None
                t.not_back = [m.name or m.id for m in back.missing] if back and back.missing else None
                t.beside = self._beside_it(case, t) or None
        return tasks

    def _ends(self, case: Case, task: Task) -> bool:
        """Whether finishing a task closes its case. A plug-in's process isn't asked: only it knows what asking does."""
        try:
            process = self.process_of(case)
        except LookupError:
            return False
        return type(process) is StepsProcess and self.advance(process, case, task, {}).close is not None

    def advance(self, process: Process, case: Case, task: Task, result: dict[str, Any]) -> NextSteps:
        """What a process wants once a task is done. Where teams work side by side, that goes by who else is still at it."""
        if type(process) is not StepsProcess:
            return process.advance(case, task, result)
        return process.advance(case, task, result, [t.step for t in self.open_tasks(case) if t.id != task.id])

    def open_tasks(self, case: Case) -> list[Task]:
        """Every open step of a case, an agent's too, the newest first."""
        rows = self.db.query(
            "SELECT * FROM dispatch_tasks WHERE case_id = ? AND state IN ('ready', 'claimed') ORDER BY created DESC, id DESC",
            (case.id,),
        )
        return [_task(r) for r in rows]

    def has_branch(self, case: Case, task: Task) -> bool:
        """Whether a step is one team's part of a case that others work at the same time."""
        step = self.step_named(case, task.step)
        return step is not None and step.branch is not None

    def _beside_it(self, case: Case, task: Task) -> list[str]:
        """The open steps of the other branches, in the order of the process. Nothing for a step that has no branch."""
        try:
            process = self.process_of(case)
        except LookupError:
            return []
        steps = process.steps if isinstance(process, StepsProcess) else []
        at = next((i for i, s in enumerate(steps) if s.name == task.step), None)
        if at is None or not steps[at].branch:
            return []
        now_open = {t.step: t.title for t in self.open_tasks(case) if t.id != task.id}
        return [now_open[steps[k].name] for k in together(steps, at) if steps[k].name in now_open]

    def case_detail(self, case_id: str) -> dict[str, Any]:
        if copy := self.sites.detail(case_id):
            about = [*(copy.get("entities") or []), *(e for a in copy.get("alerts") or [] for e in a.get("entities") or [])]
            gone = {r["id"]: r for r in copy.get("retired") or []}  # the site may not hear Lattice, or this node may not
            gone |= {r.id: r.model_dump(mode="json") for r in self.retired.among(about)}
            return copy | {"retired": list(gone.values())}
        c = self.case(case_id)
        c.aside = self.shelf.aside(c)
        self._add_up([c])
        rows = self.db.query("SELECT * FROM dispatch_tasks WHERE case_id = ? ORDER BY created", (c.id,))
        tasks = self._as_they_are([_task(r) for r in rows])
        kept = self.db.one("SELECT steps FROM dispatch_cases WHERE id = ?", (c.id,))
        put_off = self.shelf.deferral_of(c.id)
        alerts = self.alerts_of(c)
        about = [*c.entities, *(e for a in alerts for e in a["entities"])]
        return c.model_dump(mode="json") | {
            "deferral": put_off.model_dump(mode="json") if put_off else None,  # also when another alarm made the case loud
            "about": self.processes.get(c.process).description if c.process in self.processes else "",
            "steps": loads(kept["steps"])["steps"] if kept and kept["steps"] else [],  # those it opened with
            "tasks": [t.model_dump(mode="json") for t in tasks],
            "decisions": [d.model_dump(mode="json") for d in self.decisions.of(c.id)],
            "retrospective": found.model_dump(mode="json") if (found := self.retrospectives.of(c.id)) else None,
            # what one would start from, so that a person sees it before they write
            "facts": [f.model_dump(mode="json") for f in self._facts(c)] if c.state is not CaseState.OPEN else [],
            "alerts": alerts,
            "retired": [r.model_dump(mode="json") for r in self.retired.among(about)],  # what it is about that is gone
            "impact": c.data.get(IMPACT) or [],
            "impact_truncated": bool(c.data.get(IMPACT_TRUNCATED)),
            "area": c.data.get(AREA),
            # what closing it now would leave on; once it is closed, when that opens a case again, and which one did
            "still_on": left.model_dump(mode="json") if c.state is CaseState.OPEN and (left := self.still_on.left(c)) else None,
            "opens_again": iso(self.still_on.opens_again(c.id)),
            "stay_closed": c.data.get(STAYS),
            # how far what it took down is back, for a case that waits for that, and why a person didn't wait
            "recovery": back.model_dump(mode="json") if (back := self.recovery.of(c)) else None,
            "close_anyway": c.data.get(ANYWAY),
            "notes": [n.model_dump(mode="json") for n in self.notes.of(c)],
            "found": c.data.get(FOUND) or [],  # the cases that bad readings on it opened
            "again_of": c.data.get(AGAIN_OF),
            "again_as": self._again_as(c),
            "pages": self.paging.of(c) if self.paging else [],
            "history": self.outbox.history(c.id),
        }

    def _again_as(self, case: Case) -> str | None:
        """The latest case that opened for an alarm which was still on when this one was closed."""
        if case.state is CaseState.OPEN:
            return None
        rows = self.db.query(
            "SELECT id, data FROM dispatch_cases WHERE data LIKE ? ORDER BY opened DESC", (f'%"{AGAIN_OF}": "{case.id}"%',)
        )
        return next((str(r["id"]) for r in rows if loads(r["data"]).get(AGAIN_OF) == case.id), None)

    def touch(self, case_id: str) -> None:
        """Note a case as changed, so that a hub hears of it."""
        self.db.execute("UPDATE dispatch_cases SET state = state WHERE id = ?", (case_id,))

    def _add_up(self, cases: list[Case]) -> None:
        """Say on each case whether it is an exercise's, and what it is losing now: the sum over the things its open alerts are
        about (areed145/relay#350). Two alerts about one thing count once, as the larger, since a well can't lose its production
        twice. Units can't be added, so of several only that of the first alert counts."""
        for c in cases:
            c.exercise = self.exercise(site_of(c)) is not None
        by = {c.id: c for c in cases if c.state is CaseState.OPEN}
        ids, found = list(by), dict[str, dict[str, Loss]]()
        for i in range(0, len(ids), 500):
            some = ids[i : i + 500]
            rows = self.db.query(
                "SELECT case_id, member, entities, start, loss FROM dispatch_alerts WHERE loss IS NOT NULL "
                f"AND case_id IN ({', '.join('?' * len(some))}) ORDER BY at, member",
                some,
            )
            for r in rows:
                if (by[r["case_id"]].data.get(ALERTS) or {}).get(r["member"]) != "open":
                    continue
                things, loss = found.setdefault(r["case_id"], {}), Loss.model_validate(loads(r["loss"]))
                same = (loads(r["start"])["group"] or {}).get("same") if r["start"] else None
                about = r["entities"] if loads(r["entities"]) else same or r["member"]  # nobody says what it is about
                if things and next(iter(things.values())).unit != loss.unit:
                    continue
                if about not in things or loss.value > things[about].value:
                    things[about] = loss
        for case_id, things in found.items():
            of = list(things.values())
            by[case_id].loss = Loss(value=min(sum(x.value for x in of), MOST_LOST), unit=of[0].unit)

    def alerts_of(self, case: Case) -> list[dict[str, Any]]:
        """Every alert counted against a case, in the order they joined it: what it says, what it is about, whether it
        is still open, and how it joined (``opened`` the case, ``repeated`` on its key, ``grouped`` under its root,
        ``same`` when it is the same alarm as another of them, or ``merged`` with another case by a person)."""
        states = case.data.get(ALERTS) or {}
        rows = self.db.query("SELECT * FROM dispatch_alerts WHERE case_id = ? ORDER BY at, member", (case.id,))
        out = [
            {
                "id": r["member"],
                "title": r["title"],
                "entities": loads(r["entities"]),
                "state": states.get(r["member"], "cleared"),
                "joined": r["joined"],
                "at": r["at"],
            }
            for r in rows
        ]
        known = {a["id"] for a in out}  # a case from before the table has only its alerts' ids and states
        return out + [
            {"id": m, "title": None, "entities": [], "state": st, "joined": None, "at": None}
            for m, st in states.items()
            if m not in known
        ]

    def cases(
        self,
        *,
        state: CaseState | None = None,
        process: str | None = None,
        entity: str | None = None,
        limit: int = 100,
        triage: Triage | None = None,
        decision_owed_by: str | None = None,
        retrospective_owed_by: str | None = None,
        site: str | None = None,
    ) -> list[Case]:
        """Newest first, with the copies of what other sites work. ``site`` keeps one site's."""
        sql = "SELECT * FROM dispatch_cases WHERE 1=1"
        args: list[Any] = []
        if triage:
            sql += " AND triage = ?"
            args.append(triage.value)
        if decision_owed_by:
            sql += " AND decision_owed_by = ?"
            args.append(decision_owed_by)
        if retrospective_owed_by:
            sql += " AND retrospective_owed_by = ?"
            args.append(retrospective_owed_by)
        if state:
            sql += " AND state = ?"
            args.append(state.value)
        if process:
            sql += " AND process = ?"
            args.append(process)
        if entity:
            # about it, or holding an alert about it
            sql += " AND (entities LIKE ? OR id IN (SELECT case_id FROM dispatch_alerts WHERE entities LIKE ?))"
            args += [f'%"{entity}"%'] * 2
        sql += " ORDER BY opened DESC LIMIT ?"
        args.append(limit)
        own = [_case(r) for r in self.db.query(sql, args)] if site in (None, self.cfg.site) else []
        for c in own:
            c.aside = self.shelf.aside(c)
        self._add_up(own)
        copies = self.sites.cases(
            state=state,
            process=process,
            entity=entity,
            triage=triage,
            decision_owed_by=decision_owed_by,
            retrospective_owed_by=retrospective_owed_by,
            site=site,
            limit=limit,
        )
        if not copies:
            return own
        return sorted([*own, *copies], key=lambda c: c.opened, reverse=True)[:limit]

    def find_decisions(
        self, *, entity: str | None = None, case_id: str | None = None, process: str | None = None, limit: int = 100
    ) -> list[Decision]:
        """What people decided, newest first, here and at the sites this one has copies from."""
        own = self.decisions.find(entity=entity, case_id=case_id, process=process, limit=limit)
        copies = [Decision.model_validate(d) for d in self.sites.decisions(entity=entity, case_id=case_id, process=process)]
        return sorted([*own, *copies], key=lambda d: d.at, reverse=True)[:limit] if copies else own

    def find_retrospectives(
        self, *, entity: str | None = None, case_id: str | None = None, process: str | None = None, limit: int = 100
    ) -> list[Retrospective]:
        """What people learned, the newest of each case, newest first, here and at the sites this one has copies from."""
        own = self.retrospectives.find(entity=entity, case_id=case_id, process=process, limit=limit)
        found = self.sites.retrospectives(entity=entity, case_id=case_id, process=process)
        copies = [Retrospective.model_validate(r) for r in found]
        return sorted([*own, *copies], key=lambda r: r.at, reverse=True)[:limit] if copies else own

    def measures(self, days: int = 7) -> Measures:
        """How well the last ``days`` of alarms and cases were handled: the ones worked here, not the copies a hub has."""
        if not 1 <= days <= MOST_DAYS:
            raise WorkError(f"days is from 1 to {MOST_DAYS}")
        return measure(self.db, self.handovers, self.cfg.site, days)

    def open_case_by_key(self, key: str) -> Case | None:
        r = self.db.one("SELECT * FROM dispatch_cases WHERE key = ? AND state = ?", (key, CaseState.OPEN.value))
        return _case(r) if r else None

    def roles_of(self, person: str, given: list[str] | None = None) -> list[str]:
        """The roles someone holds now: ``given`` by their sign-in, or the config's. A role with a rota or an override
        is held by whoever is on call."""
        t, overrides = now(), self.overrides()
        timed = {*self.cfg.on_call.rotas, *(o.role for o in overrides)}
        if person in self.off:
            return []
        held = [r for r in (self.cfg.roles.get(person, []) if given is None else given) if r not in timed]
        cfg = self.cfg
        return held + sorted(r for r in timed if person in holders(r, t, cfg.on_call, cfg.roles, overrides, self.off)[0])

    def roles(self) -> list[str]:
        """Every role someone can hold here."""
        return sorted({*self.cfg.on_call.rotas, *(r for rs in self.cfg.roles.values() for r in rs)})

    def known(self, person: str, site: str | None = None) -> None:
        """Refuse a name nobody here has: work or pages sent to a misspelled one reach nobody. With sign-in, people come
        from the provider, so the config can't say who exists. Badge can, for a ``site`` that goes by its list, and for every
        real one when the node's own does. Without a ``site``, anybody that Badge has will do."""
        if person in self.off or ((a := self.badge.actor(person)) is not None and not a.active):
            raise LookupError(f"{person} is switched off in Badge")
        where = site if site in self.badge.lists or self.exercise(site) is not None else self.file.site
        listed = self.badge.lists.get(where or "")
        if listed is not None and (self.exercise(where) is not None or ActorKind.of(person) is ActorKind.PERSON):
            somewhere = site is None and (a is not None or self.exercise_of(person) is not None)
            if not somewhere and person not in {*listed, *self._others(str(where))}:
                raise LookupError(f"no person {person!r} at {where}: Badge doesn't have them")
            if person in listed:  # Badge has them, so the config needn't
                return
        if why := stranger(self.cfg, person):
            raise LookupError(why)

    def known_queue(self, queue: str, *also: str | None) -> None:
        """Refuse a queue nothing here names, for the same reason: no role, process, trigger or escalation has it."""
        roles = self.roles()
        if not roles or self.cfg.sign_in is not None or queue.startswith("agent:") or queue in {*roles, *also}:
            return
        steps = (s for p in self.processes.all() for s in p.describe().get("steps") or [] if isinstance(s, dict))
        named = {
            *roles, *also, self.cfg.default_queue, *(self.cfg.paging.escalation if self.cfg.paging else ()),
            *(t.get("queue") for t in self.cfg.triggers), *(s.get(k) for s in steps for k in ("role", "escalate_to")),
        }  # fmt: skip
        if queue not in named:
            raise LookupError(f"no queue {queue!r} here (have: {', '.join(sorted(q for q in named if q))})")

    def rota_roles(self, person: str) -> list[str]:
        """The roles someone holds at one time or another: in the config, on a rota, or put on for now."""
        on = [r for r, shifts in self.cfg.on_call.rotas.items() if any(person in s.people for s in shifts)]
        return list(
            dict.fromkeys([*self.cfg.roles.get(person, []), *on, *(o.role for o in self.overrides() if o.person == person)])
        )

    # -- on call ---------------------------------------------------------------------------------------------
    def overrides(self, at: datetime | None = None) -> list[Override]:
        """The overrides that haven't ended now (or by ``at``), soonest first."""
        rows = self.db.query("SELECT * FROM dispatch_overrides WHERE ends > ? ORDER BY starts, id", (iso(at or now()),))
        return [Override.model_validate(r) for r in rows]

    def on_call(self, role: str, at: datetime | None = None) -> OnCall:
        """Who holds a role now (or ``at``), and who is next."""
        return on_call(role, at or now(), self.cfg.on_call, self.cfg.roles, self.overrides(at), self.off)

    def rota(self, at: datetime | None = None) -> list[OnCall]:
        """:meth:`on_call` for every role anyone can hold."""
        held = (r for rs in self.cfg.roles.values() for r in rs)
        roles = {*self.cfg.on_call.rotas, *(o.role for o in self.overrides(at)), *held}
        return [self.on_call(r, at) for r in sorted(roles)]

    def people(self) -> set[str]:
        """Everyone the roles or a rota name: who a page can be sent to."""
        return {*self.cfg.roles, *(p for shifts in self.cfg.on_call.rotas.values() for s in shifts for p in s.people)}

    def _on_call_apart(self, person: str, role: str) -> None:
        """Refuse somebody who is made up for an exercise the on-call of a role that anything real has."""
        only = [str(r["site"]) for r in self.setups.rows() if self.has_role(r["site"], role)]
        file = self.file.roles, self.file.on_call.rotas
        real = role in file[1] or any(role in held for held in file[0].values())
        for site in [None] if real or not only else only:
            self.keep_apart(person, site, f"the role {role!r}")

    async def override(self, role: str, person: str, by: str, *, ends: datetime, starts: datetime | None = None) -> Override:
        """Put someone on call for a role until ``ends``, in place of whoever its rota says. Pages and the role's
        queue go to them from ``starts`` (now, unless given)."""
        if role not in (known := self.roles()):
            raise LookupError(f"no role {role!r} (have: {', '.join(known)})")
        if ActorKind.of(person) is not ActorKind.PERSON or ActorKind.of(by) is not ActorKind.PERSON:
            raise WorkError("who is on call is a person's to decide, and a person is who is on call")
        self._on_call_apart(by, role)
        self._on_call_apart(person, role)
        people = self.people()
        if person in self.off:
            raise LookupError(f"{person} is switched off in Badge")
        if person not in people:  # a misspelled name would send every page to nobody
            raise LookupError(f"no person {person!r} in roles or a rota (have: {', '.join(sorted(people))})")
        t = now()
        o = Override(
            id=f"override_{new_id()}", role=role, person=person, starts=_aware(starts) if starts else t, ends=_aware(ends), by=by
        )
        if o.ends <= max(o.starts, t):
            raise WorkError("an override ends after it starts, and in the future")
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO dispatch_overrides (id, role, person, starts, ends, by) VALUES (?, ?, ?, ?, ?, ?)",
                (o.id, role, person, iso(o.starts), iso(o.ends), by),
            )
            body = {"override_id": o.id, "role": role, "person": person, "starts": iso(o.starts), "ends": iso(o.ends), "by": by}
            self.outbox.record("rota.overridden", role, body, actor=by)
        return o

    async def restore(self, override_id: str, by: str) -> Override:
        """Take an override away: its role goes back to the rota."""
        if ActorKind.of(by) is not ActorKind.PERSON:
            raise WorkError("who is on call is a person's to decide")
        with self.db.transaction():
            r = self.db.one("SELECT * FROM dispatch_overrides WHERE id = ?", (override_id,))
            if r is None:
                raise LookupError(f"no override {override_id!r}")
            o = Override.model_validate(r)
            if o.origin:
                raise WorkError(f"this override was made at {o.origin}: take it away there, or put someone else on call here too")
            self._on_call_apart(by, o.role)
            self.db.execute("DELETE FROM dispatch_overrides WHERE id = ?", (override_id,))
            self.outbox.record(
                "rota.restored", o.role, {"override_id": o.id, "role": o.role, "person": o.person, "by": by}, actor=by
            )
        return o

    def work_for(self, person: str, roles: list[str] | None = None, *, copies: bool = True) -> list[Task]:
        """What's waiting on someone: their own tasks, unclaimed tasks in their roles' queues, and steps handed to them
        that they haven't accepted yet (``offer`` says by whom; claiming one accepts it).

        Escalated first, then by priority, then by due date, and what is shelved or deferred last. An agent is a person
        named ``agent:<name>``. With ``copies``, what waits on them at the sites this one has copies from too.
        """
        roles = roles if roles is not None else self.roles_of(person)
        queues = [person, *roles]
        marks = ",".join("?" for _ in queues)
        rows = self.db.query(
            f"SELECT * FROM dispatch_tasks WHERE (assignee = ? AND state IN ('ready', 'claimed')) "
            f"OR (assignee IS NULL AND state = 'ready' AND queue IN ({marks}))",
            (person, *queues),
        )
        tasks = self._as_they_are([_task(r) for r in rows])
        have = {t.id for t in tasks}
        steps = [h.task_id for h in self.handovers.find(person, HandoverState.OFFERED, roles=[]) if h.person == person]
        tasks += [t for i in steps if i and i not in have and (t := self.task(i)).open]
        if copies:
            tasks += self.sites.work_for(person, roles)
        far = datetime.max.replace(tzinfo=now().tzinfo)
        return sorted(tasks, key=lambda t: (t.aside is not None, not t.escalated, t.priority.rank, t.due or far, t.created))

    def unclaimed(self) -> list[Task]:
        """The steps that wait in a queue for someone to claim them, here and at the sites this one has copies from."""
        rows = self.db.query("SELECT * FROM dispatch_tasks WHERE state = 'ready' AND assignee IS NULL")
        return [*map(_task, rows), *self.sites.unclaimed()]

    def queues(self) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT queue, COUNT(*) AS n, SUM(escalated) AS escalated FROM dispatch_tasks "
            "WHERE state = 'ready' AND assignee IS NULL GROUP BY queue ORDER BY queue"
        )
        out = {r["queue"]: {"queue": r["queue"], "waiting": int(r["n"]), "escalated": int(r["escalated"] or 0)} for r in rows}
        for q in self.sites.queues():
            had = out.get(q["queue"], {"waiting": 0, "escalated": 0})
            out[q["queue"]] = q | {k: q[k] + had[k] for k in ("waiting", "escalated")}
        return [out[q] for q in sorted(out)]

    # -- changes ---------------------------------------------------------------------------------------------
    async def start_case(
        self,
        process: str,
        title: str,
        *,
        entities: list[str] | None = None,
        data: dict[str, Any] | None = None,
        priority: Priority = Priority.NORMAL,
        key: str | None = None,
        queue: str | None = None,
        assignee: str | None = None,
        correlation: str | None = None,
        actor: str = "api",
        triage: bool = False,
        source: dict[str, Any] | None = None,
        member: str | None = None,
        respond_within: timedelta | None = None,
        respond_steps: list[str] | None = None,
        group: Group | None = None,
        impact: Reach | None = None,
        to: str | None = None,
        area: dict[str, Any] | None = None,
        alarm: str | None = None,
        into: str | None = None,
        loss: Loss | None = None,
        event: Envelope | None = None,
    ) -> Case:
        """Start a case. With a ``key`` that matches an open case, that case is returned and counted again instead.

        ``triage`` starts it in triage, waiting for someone to accept, decline or merge it. ``source`` records what
        started it (a trigger's event), so a triage decision can be sent back. ``member`` names the alert it is about:
        the case holds the set of them and clears when the last one clears; a close for it that arrived first and is
        being held is applied now. ``respond_within`` is the alarm's time to respond: the steps in ``respond_steps``
        (every step when empty) are due that long after the case opens, instead of after their own SLA (relay#112).

        ``group`` lets a knock-on alert join the open case about its root instead of opening one (:meth:`joins`).
        ``impact`` is what Lattice says is downstream of the entities, kept on the case and sent when it opens.
        ``to`` is the role whose queue the first step goes to, whoever the process names (:mod:`dispatch.recipients`),
        and ``area`` the place that role has, or why no area says who hears. ``alarm`` is the name of the alarm it is
        about, which a person can shelve it by (:mod:`dispatch.shelf`), and ``into`` a case it joins if that is open.
        ``loss`` is what is lost while the alert is open (:meth:`_add_up`). ``event`` is what the source said, kept for when
        the case is closed with the alarm still on (:mod:`dispatch.still_on`)."""
        proc = self.processes.get(process)
        if source is None:  # a person asks for it, and it is the node's own
            self.keep_apart(actor, None, "a case started by hand")
            if assignee and ActorKind.of(assignee) is ActorKind.PERSON:
                self.known(assignee, self.file.site)
        root: Case | None = None
        with self.db.transaction():
            if key and member is not None and not self.open_case_by_key(key) and (
                # the case that has the same alarm goes before the one it was shelved from (dispatch#130)
                root := (self._same_case(group, member) if group else None)
                or self._if_open(into)
                or self.joins(key, group, member)
            ):
                # enough to open a case for it after all, if its root turns out to be a false alarm
                start = {
                    "process": process,
                    "title": title,
                    "entities": list(entities or []),
                    "data": dict(data or {}),
                    "priority": priority.value,
                    "queue": queue,
                    "correlation": correlation,
                    "triage": triage,
                    "source": source,
                    "respond_within_s": respond_within.total_seconds() if respond_within is not None else None,
                    "respond_steps": respond_steps,
                    "group": group.model_dump(mode="json") if group else None,
                    **({"to": to} if to else {}),
                    **({"alarm": alarm} if alarm else {}),
                    **({"loss": loss.model_dump()} if loss else {}),
                }
                self._group(root, key, member, priority, start, actor, event)
        if root:
            self.page()  # after what was held for it, as below: one more urgent than the case rings now
            return self.case(root.id)
        with self.db.transaction():
            if key and (existing := self.open_case_by_key(key)):
                if member is not None:
                    alerts = dict(existing.data.get(ALERTS) or {})
                    was, on = self.shelf.aside(existing), alerts.get(member) == "open"
                    apart = was is not None or self.shelf.due_in(existing.id) is not None
                    new = not on
                    if apart and self.shelf.another(existing, member, alarm, on=on):
                        new = True
                    if on and self.rebuilt.is_news(existing, (source or {}).get("time")):
                        new = True  # it was on in the backup, and tripped again since
                    alerts[member] = "open"
                    existing.data[ALERTS] = alerts
                    self.db.execute("UPDATE dispatch_cases SET data = ? WHERE id = ?", (dumps(existing.data), existing.id))
                    self._add_alert(existing.id, member, key, title, entities or [], "repeated", alarm=alarm, source=source,
                                    loss=loss, event=event)
                    known = not on and self.shelf.seen_again(existing, member, alarm, group.same if group else None)
                    if new and not known:
                        start = {"title": title, "to": to, "queue": queue, "source": source, "alarm": alarm}
                        self._no_longer_quiet(existing, was, member, start, entities or [])
                self.db.execute("UPDATE dispatch_cases SET occurrences = occurrences + 1 WHERE id = ?", (existing.id,))
                self.outbox.record(
                    "case.repeated",
                    existing.id,
                    {"case_id": existing.id, "occurrences": existing.occurrences + 1},
                    entities=existing.entities,
                    correlation=existing.correlation,
                    actor=actor,
                )
                if member is not None:
                    self._take_held(existing, key, member)
                return self.case(existing.id)
            t = now()
            # only an alarm that is given back is known to be the same one: an event says no more than that something went off
            before = self._case_of(key, member) if into and key and member is not None else None
            before = before if before and before.id == into and before.state is not CaseState.OPEN else None
            case = Case(
                id=f"case_{new_id()}",
                process=proc.name,
                title=title,
                priority=priority,
                site=self.cfg.site,
                entities=list(entities or []),
                data=dict(data or {}),
                key=key,
                correlation=correlation,
                opened=t,
                triage=Triage.PENDING if triage else None,
            )
            if source:
                case.data["_source"] = source
            if member is not None:
                case.data[ALERTS] = {member: "open"}
            if before:
                case.data[AGAIN_OF] = before.id
                self.touch(before.id)
            if group is not None:
                case.data[GROUP] = {
                    "trigger": group.trigger,
                    "about": [group.root] if group.root else case.entities,
                    "priority": priority.value,  # what the alert asked for, whatever a person makes of it (_group)
                }
                if group.same:  # who asked, so that the alert it names can find it if it opens again (_named_by)
                    case.data[GROUP] |= {"same": group.same, "member": member}
            if impact and impact.entities:
                case.data[IMPACT] = impact.entities
                if impact.truncated:
                    case.data[IMPACT_TRUNCATED] = True
            if respond_within is not None:
                case.data[RESPOND] = {
                    "within_s": round(respond_within.total_seconds(), 3),
                    "by": iso(t + respond_within),
                    "steps": list(respond_steps or []),
                }
            if queue:
                case.data.setdefault("queue", queue)
            if assignee:
                case.data.setdefault("assignee", assignee)
            if to:
                case.data[TO] = to
            if area:
                case.data[AREA] = area
            self.db.execute(
                "INSERT INTO dispatch_cases (id, process, title, state, priority, site, entities, data, key, correlation, "
                "opened, triage, steps) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    case.id,
                    case.process,
                    case.title,
                    case.state.value,
                    case.priority.value,
                    case.site,
                    dumps(case.entities),
                    dumps(case.data),
                    key,
                    case.correlation or case.id,
                    iso(t),
                    case.triage.value if case.triage else None,
                    follows(proc),
                ),
            )
            case.correlation = case.correlation or case.id
            opened: dict[str, Any] = {"case_id": case.id, "process": case.process, "title": title, "priority": priority.value}
            if case.triage:
                opened["triage"] = case.triage.value
            if impact and impact.entities:
                opened["impact"] = impact.entities
                if impact.truncated:
                    opened["impact_truncated"] = True
            if AGAIN_OF in case.data:
                opened["again_of"] = case.data[AGAIN_OF]
            if member is not None:
                self._add_alert(case.id, member, key, title, case.entities, "opened", alarm=alarm, source=source,
                                loss=loss, event=event)
            self.outbox.record("case.opened", case.id, opened, entities=case.entities, correlation=case.correlation, actor=actor)
            self._apply(case, proc.start(case), actor)
            if key and member is not None:
                self._take_held(self.case(case.id), key, member)
        self.page()  # after the step, so an alarm that opened already cleared isn't paged as if it were news
        return self.case(case.id)

    def _add_alert(
        self,
        case_id: str,
        member: str,
        key: str | None,
        title: str,
        entities: list[str],
        joined: str,
        start: dict[str, Any] | None = None,
        alarm: str | None = None,
        source: dict[str, Any] | None = None,
        loss: Loss | None = None,
        event: Envelope | None = None,
    ) -> None:
        self.db.execute(
            "INSERT INTO dispatch_alerts (case_id, member, key, title, entities, joined, at, start, alarm, site, loss, event) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (case_id, member) DO UPDATE SET loss = excluded.loss, event = excluded.event",
            (
                case_id,
                member,
                key,
                title,
                dumps(entities),
                joined,
                now().isoformat(timespec="microseconds"),  # a flood's alerts join within a millisecond, in order
                dumps(start) if start else None,
                alarm if isinstance(alarm, str) else None,
                (source or {}).get("site"),
                dumps(loss.model_dump()) if loss else None,
                event.model_dump_json() if event else None,
            ),
        )

    def _if_open(self, case_id: str | None) -> Case | None:
        return self._follow(self.case(case_id)) if case_id else None

    def joins(self, key: str, group: Group | None, member: str) -> Case | None:
        """The open case the alert ``member`` on ``key`` would join instead of opening one: the one on its key, the one that
        has the same alarm (:meth:`_same_case`), the one it is already grouped in, or the newest one of ``group``'s
        trigger about its root and opened in its window (followed into the case a person merged that one into)."""
        same = self._same_case(group, member) if group else None
        if found := self.open_case_by_key(key) or same or self._grouped_case(key, member):
            return found
        if group is not None and group.about and (waiting := self.recovery.waits_for(group)):
            return waiting
        if group is None or group.root is None:
            return None
        rows = self.db.query(
            "SELECT * FROM dispatch_cases WHERE (state = ? OR triage = ?) AND data LIKE ? ORDER BY opened DESC",
            (CaseState.OPEN.value, Triage.MERGED.value, f'%"{group.root}"%'),
        )
        for case in map(_case, rows):
            on = case.data.get(GROUP) or {}
            if on.get("trigger") != group.trigger or group.root not in on.get("about", []) or case.opened < group.since:
                continue
            root = self._follow(case)
            if root and self.shelf.due_in(root.id) is None:  # a repair that is put off mustn't take in what goes wrong next
                return root
        return None

    def settles(self, group: Group, settle: timedelta, priority: Priority) -> datetime | None:
        """Until when a knock-on that has no case to join waits: ``settle`` after its root's case closed. None when it opens its
        case now: the root never had one in the window, it isn't over (a person closed or cancelled it with an alarm still on),
        a person declined it as a false alarm, or this one is more urgent than it was, which would have rung in it too."""
        if group.root is None:
            return None
        rows = self.db.query("SELECT * FROM dispatch_cases WHERE data LIKE ? ORDER BY opened DESC", (f'%"{group.root}"%',))
        for case in map(_case, rows):
            on = case.data.get(GROUP) or {}
            if on.get("trigger") != group.trigger or group.root not in on.get("about", []) or case.opened < group.since:
                continue
            while into := case.data.get(MERGED_INTO):
                case = self.case(into)
            alerts = case.data.get(ALERTS) or {}
            if case.state is not CaseState.CLOSED or case.closed is None or case.triage is Triage.DECLINED:
                return None
            until = case.closed + settle
            return None if "open" in alerts.values() or priority.rank < case.priority.rank or until <= now() else until
        return None

    def has_a_case(self, trigger: str, env: Envelope) -> bool:
        """Whether an alert that a trigger heard would join an open case now."""
        found = next((t for t in self.triggers if t.name == trigger), None)
        if not isinstance(found, RuleTrigger):
            return False
        key = found.key(env, env.kind)
        return self.joins(key, found.group(env), found.member(env, key)) is not None

    def _same_case(self, group: Group, member: str) -> Case | None:
        """The open case that holds the alert this one names as the same alarm, or that an alert which names this one opened:
        either may be the first to open again. It has no window, since it is the same alarm however long it has stood."""
        if group.same:
            rows = self.db.query("SELECT case_id, key FROM dispatch_alerts WHERE member = ? ORDER BY at DESC", (group.same,))
            for r in rows:
                if (r["key"] or "").startswith(f"{group.trigger}:") and (found := self._follow(self.case(r["case_id"]))):
                    return found
        named = self._named_by(group.trigger, member)
        return named[0] if named else None

    def _named_by(self, trigger: str, member: str) -> tuple[Case, str] | None:
        """The open case of an alert that opened one and named ``member`` as the same alarm (followed into the case a person
        merged it into), and that alert."""
        rows = self.db.query(
            "SELECT * FROM dispatch_cases WHERE (state = ? OR triage = ?) AND data LIKE ? ORDER BY opened DESC",
            (CaseState.OPEN.value, Triage.MERGED.value, f'%"{member}"%'),
        )
        for case in map(_case, rows):
            on = case.data.get(GROUP) or {}
            if on.get("trigger") == trigger and on.get("same") == member and (found := self._follow(case)):
                return found, on["member"]
        return None

    def _grouped_case(self, key: str, member: str) -> Case | None:
        """The open case the alert ``member`` on ``key`` was grouped into. Of several, the one where it is still open, or else
        the latest: one that opens again can go back to an earlier case."""
        rows = self.db.query(
            "SELECT case_id FROM dispatch_alerts WHERE key = ? AND joined IN ('grouped', 'same') ORDER BY at DESC", (key,)
        )
        found = [c for r in rows if (c := self.case(r["case_id"])).state is CaseState.OPEN]
        return next((c for c in found if (c.data.get(ALERTS) or {}).get(member) == "open"), found[0] if found else None)

    def _group(
        self, case: Case, key: str, member: str, priority: Priority, start: dict[str, Any], actor: str, event: Envelope | None
    ) -> None:
        """Count a knock-on alert, or one that is the same alarm as another, against the case it joins: one of its alerts,
        with no triage, task or page of its own.
        A more urgent one raises the case and its open tasks, and rings (:meth:`Paging.raised`). The same alarm again only
        does if it is more urgent than the first one was: else it says nothing new, and a person may have lowered the case."""
        alerts = dict(case.data.get(ALERTS) or {})
        if alerts.get(member) == "open":
            if self.paging and self.rebuilt.is_news(case, (start.get("source") or {}).get("time")):
                self.paging.after_rebuild(case, member, start)  # it was on in the backup, and tripped again since
            return  # the same message again
        group = start["group"] or {}
        if group and group.get("same") not in alerts and (named := self._named_by(group["trigger"], member)):
            group["same"] = named[1]  # the other one named this one: kept here too, for when the case is declined
        same = group.get("same") in alerts
        was = self.shelf.aside(case)
        alerts[member] = "open"
        case.data[ALERTS] = alerts
        alarm, source = start.get("alarm"), start.get("source")
        joined = "same" if same else "grouped"
        loss = Loss.model_validate(start["loss"]) if start.get("loss") else None
        self._add_alert(case.id, member, key, start["title"], start["entities"], joined, start, alarm, source, loss, event)
        self.db.execute(
            "UPDATE dispatch_cases SET data = ?, occurrences = occurrences + 1 WHERE id = ?", (dumps(case.data), case.id)
        )
        self.outbox.record(
            "case.repeated",
            case.id,
            {
                "case_id": case.id,
                "occurrences": case.occurrences + 1,
                "alert": member,
                "title": start["title"],
                "joined": "grouped",
            },
            entities=list(dict.fromkeys([*case.entities, *start["entities"]])),
            correlation=case.correlation,
            actor=actor,
        )
        raised = priority.rank < case.priority.rank
        if raised and same:
            first = self.db.one("SELECT * FROM dispatch_alerts WHERE case_id = ? AND member = ?", (case.id, group["same"]))
            if first and (first["start"] or first["joined"] == "opened"):
                asked = loads(first["start"])["priority"] if first["start"] else (case.data.get(GROUP) or {}).get("priority")
                raised = not asked or priority.rank < Priority(asked).rank  # a case from before this was kept rings
        if raised:
            self._set_priority(case, priority, actor)
        known = not raised and self.shelf.seen_again(case, member, alarm, group.get("same"))
        if self.paging:
            self.paging.joined(case)
            if raised:
                self.paging.raised(case, member, priority, start)
            elif not known:
                self._no_longer_quiet(case, was, member, start, start["entities"])
        self._take_held(case, key, member)

    def _no_longer_quiet(self, case: Case, was: Aside | None, member: str, start: dict[str, Any], about: list[str]) -> None:
        """An alarm joined a case. When a person had set that aside and this alarm isn't part of it, somebody hears now: the
        case's page was answered long ago, and its steps may not be due for weeks. While a repair is put off, so does each one
        after it, once for as long as it is on. So it is with an old case after Dispatch was put back from a backup: its own page
        waits, and it may well have been closed since."""
        if not self.paging or self.shelf.aside(case) is not None:
            return
        if was is None and self.rebuilt.is_news(case, (start.get("source") or {}).get("time")):
            self.paging.after_rebuild(case, member, start)
            return
        alarm, site = start.get("alarm"), (start.get("source") or {}).get("site") or case.site
        if was is None:
            put_off = self.shelf.deferral_of(case.id)
            if put_off is None or self.shelf.covers(alarm, about, site):
                return
            by, until = put_off.by, put_off.due
        else:
            by, until = was.by, was.until
        rang = dict(case.data.get(RANG) or {})
        name = alarm if isinstance(alarm, str) else ""
        if name in rang.get(member, []):
            return
        case.data[RANG] = rang | {member: [*rang.get(member, []), name]}
        self.db.execute("UPDATE dispatch_cases SET data = ? WHERE id = ?", (dumps(case.data), case.id))
        self.paging.broke(case, member, start, by, until)

    def _set_priority(self, case: Case, priority: Priority, actor: str) -> None:
        self.db.execute("UPDATE dispatch_cases SET priority = ? WHERE id = ?", (priority.value, case.id))
        self.db.execute(
            "UPDATE dispatch_tasks SET priority = ? WHERE case_id = ? AND state IN ('ready', 'claimed')",
            (priority.value, case.id),
        )
        if self.paging:
            self.paging.reprioritized(case, priority)
        self.outbox.record(
            "case.updated",
            case.id,
            {"case_id": case.id, "priority": priority.value},
            entities=case.entities,
            correlation=case.correlation,
            actor=actor,
        )

    def _apply(self, case: Case, out: NextSteps, actor: str, stay: str | None = None, *, wait: bool = False) -> None:
        """Do what a process wants next. With ``wait``, a case it would close stays open while something isn't back."""
        for step in out.steps:
            self._open_task(case, step, actor)
        if out.close is not None and not (wait and self.recovery.done(case, out.close, actor)):
            self._close(case, out.close, CaseState.CLOSED, actor, stay)
        self.refresh_due(case.id)

    def _people_had_one(self, case: Case) -> bool:
        """Whether a step of a case has gone to people yet, by where each one opened: an agent's can move to people when it
        is late, and one of theirs can be handed to an agent."""
        opened = (h["data"].get("queue") for h in self.outbox.history(case.id) if h["kind"] == "work.task.created")
        return any(not str(queue).startswith("agent:") for queue in opened)

    def open_named(self, case: Case, step: Step, actor: str) -> Task:
        """Open a step out of its order: the one for when a command wasn't done. A person gets it, unless the step itself says
        an agent does."""
        task = self._open_task(case, step, actor, for_people=True)
        self.refresh_due(case.id)
        return task

    def _open_task(self, case: Case, step: Step, actor: str, *, for_people: bool = False) -> Task:
        t = now()
        assignee = step.person or (None if (step.role or step.agent) else case.data.get("assignee")) or None
        given = case.data.get("queue")
        if for_people or step.command or self._asks(case, step):  # whoever started the case can have named an agent
            assignee = None if str(assignee or "").startswith("agent:") else assignee
            given = None if str(given or "").startswith("agent:") else given
        assignee = None if assignee in self.off else assignee
        queue = step.role or (f"agent:{step.agent}" if step.agent else None) or given or self.cfg.default_queue
        to = case.data.get(TO)
        # the first step that is not an agent's
        # nor one team's part of a case, which nobody else can do
        if to and not step.branch and not str(queue).startswith("agent:") and not self._people_had_one(case):
            if (
                why := self.unheard_by(to, t) if AREA in case.data else self._unheard_role(self.cfg, to, False, t)
            ):  # someone held it when the alarm arrived
                log.warning("step %s of case %s goes where its process says, not to %r: %s", step.name, case.id, to, why)
            else:
                assignee, queue = None, to
        named = queue
        if assignee is None:
            queue = self.back_to(case, step.name, queue) or queue
        due = t + parse_duration(step.sla) if step.sla else None
        respond = case.data.get(RESPOND)
        if respond and (not respond.get("steps") or step.name in respond["steps"]):
            due = parse_time(respond["by"])  # the alarm's time to respond, counted from when the case opened
        due = self.shelf.due_in(case.id) or due
        task = Task(
            id=f"task_{new_id()}",
            case_id=case.id,
            step=step.name,
            title=step.title or step.name,
            queue=queue,
            assignee=assignee,
            priority=case.priority,
            form=step.form,
            due=due,
            created=t,
            updated=t,
        )
        self.db.execute(
            "INSERT INTO dispatch_tasks (id, case_id, step, title, state, queue, assignee, priority, form, due, escalate_to, "
            "created, updated) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                task.id,
                case.id,
                task.step,
                task.title,
                task.state.value,
                queue,
                assignee,
                task.priority.value,
                dumps(step.form) if step.form else None,
                iso(due),
                step.escalate_to,
                iso(t),
                iso(t),
            ),
        )
        opened = self.outbox.record(
            "task.created",
            case.id,
            {
                "case_id": case.id,
                "task_id": task.id,
                "step": step.name,
                "queue": queue,
                "assignee": assignee,
                "due": iso(due),
                "title": case.title,
                "priority": case.priority.value,
            },
            entities=case.entities,
            correlation=case.correlation,
            actor=actor,
        )
        self.commands.opened(task, case, step, opened)
        if self.paging:
            self.paging.given(task, case, actor)
            waits = case.triage is not None and not case.accepted  # a person has to accept it before Helm is asked
            if queue == named or step.command is None or waits:  # else Helm has it, and they hear if it isn't done
                self.paging.waiting(task, case, ring=queue != named)
        return task

    def case_by_correlation(self, correlation: str | None) -> Case | None:
        """The open case a chain of messages is about."""
        if not correlation:
            return None
        r = self.db.one(
            "SELECT * FROM dispatch_cases WHERE correlation = ? AND state = 'open' ORDER BY opened DESC LIMIT 1", (correlation,)
        )
        return _case(r) if r else None

    def peoples_steps(self, case: Case) -> list[Task]:
        """The open steps that a person has or can take, the newest first: several while teams work side by side."""
        return [t for t in self.open_tasks(case) if not (t.assignee or t.queue or "").startswith("agent:")]

    def open_step(self, case: Case, by: str | None = None, command: str | None = None) -> Task | None:
        """The open step that something about a case is about: the one that asked for a ``command``, else ``by``'s own, else one
        for a role of theirs, else one that asks for a decision, else the newest. An agent's doesn't count."""
        found = self.peoples_steps(case)
        if len(found) < 2:
            return next(iter(found), None)
        roles = self.roles_of(by) if by else []

        def far(t: Task) -> tuple[bool, ...]:
            asks = (step := self._step_of(case, t)) is not None and step.decision is not None
            asked = command is not None and t.command is not None and t.command.id == command
            return not asked, by is None or t.assignee != by, t.assignee is not None or t.queue not in roles, not asks

        return min(found, key=far)

    def mark_task(self, task: Task, case: Case, text: str, actor: str) -> None:
        """Put something its holder should know on an open task."""
        self.db.execute("UPDATE dispatch_tasks SET mark = ?, updated = ? WHERE id = ?", (text, iso(now()), task.id))
        self.event("marked", task, case, actor, step=task.step, mark=text)

    def refresh_due(self, case_id: str) -> None:
        r = self.db.one(
            "SELECT MIN(due) AS due FROM dispatch_tasks WHERE case_id = ? AND state IN ('ready', 'claimed')", (case_id,)
        )
        self.db.execute("UPDATE dispatch_cases SET due = ? WHERE id = ?", (r["due"] if r else None, case_id))

    # -- decisions -------------------------------------------------------------------------------------------
    def _step_of(self, case: Case, task: Task) -> Step | None:
        return self.step_named(case, task.step)

    def step_named(self, case: Case, name: str) -> Step | None:
        """A step as its case has it. None for a plug-in's process, which has its own idea of a step."""
        try:
            process = self.process_of(case)
        except LookupError:
            return None
        steps = process.steps if isinstance(process, StepsProcess) else []
        return next((s for s in steps if s.name == name), None)

    def lacks_decision(self, case: Case) -> bool:
        """Whether nobody has said yet what was decided on a case that needs it before it closes."""
        try:
            needs = bool(getattr(self.process_of(case), "requires_decision", False))
        except LookupError:
            return False
        return needs and not self.decisions.of(case.id)

    def _undecided(self, case: Case, task: Task) -> StepDecision | None:
        """What a person has to decide before a task can be done, or None when nothing is, or they have."""
        step = self.step_named(case, task.step)
        if step is None:
            return None
        if step.decision is not None:
            made = any(d.task_id == task.id for d in self.decisions.of(case.id))
            return None if made and not self._overtaken(case, task) else step.decision
        if self.commands.came_of(task) and self.lacks_decision(case):  # Dispatch left it for that
            return StepDecision()
        return StepDecision() if self._asks(case, step) else None

    def _overtaken(self, case: Case, task: Task) -> Unsafe | None:
        """What made the last decision on an open step unsafe since somebody took it."""
        step = self.step_named(case, task.step)
        if not (unsafe := self.standing.unsafe(case, step.decision if step else None)):
            return None
        for d in [d for d in self.decisions.of(case.id) if d.task_id == task.id][-1:]:
            known = {e.ref for e in d.evidence if e.kind == UNSAFE}
            return next((x for x in unsafe.get(d.decided, []) if x.alarm[:200] not in known), None)
        return None

    def _asks(self, case: Case, step: Step) -> bool:
        """Whether a person has to decide something on a step that opens now, so it can't go to an agent."""
        if step.decision is not None:
            return True
        try:
            process = self.process_of(case)
        except LookupError:
            return False
        last = isinstance(process, StepsProcess) and process.steps[-1].name == step.name
        return last and self.lacks_decision(case)

    def _decide(
        self, case: Case, task: Task | None, by: str, made: DecisionMade, alerts: list[dict[str, Any]] | None = None
    ) -> Decision:
        """Keep what a person decided, with what the case had to go by then, and say so on Relay."""
        if ActorKind.of(by) is not ActorKind.PERSON:
            raise WorkError(f"what is decided on a case is a person's to say, and {by} is not one")
        if not made.decided:
            raise WorkError("say what was decided")
        step = self.step_named(case, task.step) if task else None
        offered = step.decision.options if step and step.decision else []
        if not made.why and made.decided not in offered:
            raise WorkError("say why: " + ("it isn't one of the step's own options" if offered else "that is worth keeping"))
        against = self.standing.unsafe(case, step.decision if step else None).get(made.decided, [])
        if against and not made.why:
            raise WorkError(f"say why: it isn't safe now. {against[0].title}: {against[0].why}")
        known = [
            DecisionEvidence(kind=UNSAFE, source="dispatch", ref=x.alarm[:200], text=f"Not safe then. {x.title}: {x.why}")
            for x in against
        ]
        rows = self.db.query("SELECT * FROM dispatch_tasks WHERE case_id = ? ORDER BY created", (case.id,))
        evidence = known_evidence(case, self.alerts_of(case) if alerts is None else alerts, [_task(r) for r in rows])
        room = max(0, MOST_EVIDENCE - len(made.evidence))  # what they point at goes before what the case has anyway
        d = Decision(
            id=f"decision_{new_id()}",
            case_id=case.id,
            title=case.title,
            process=case.process,
            entities=case.entities,
            task_id=task.id if task else None,
            decided=made.decided,
            why=made.why,
            options=list(dict.fromkeys([*offered, *(x for o in made.options if (x := o.strip()))])),
            evidence=known + evidence[: max(0, room - len(known))] + made.evidence,
            rule=followed(case, task, step, made.decided),
            by=by,
            at=now(),
        )
        self.decisions.add(d)
        self.db.execute("UPDATE dispatch_cases SET decision_owed_by = NULL WHERE id = ?", (case.id,))
        body = d.model_dump(mode="json", exclude_none=True, exclude={"id", "entities", "at"}) | {"decision_id": d.id}
        self.outbox.record("decision.made", case.id, body, entities=case.entities, correlation=case.correlation, actor=by)
        return d

    async def decide(self, case_id: str, by: str, made: DecisionMade) -> dict[str, Any]:
        """Say what was decided on a case, open or ended. On an open one it counts for the step it is at."""
        with self.db.transaction():
            case = self.case(case_id)
            self.theirs_too(by, case)
            self._decide(case, self.open_step(case, by) if case.state is CaseState.OPEN else None, by, made)
        return self.case_detail(case_id)

    def _ready_to_close(self, case: Case) -> None:
        if self.lacks_decision(case):
            raise WorkError("say what was decided before the case closes")

    def _on_it(self, case: Case) -> str | None:
        """The person who was working a case: who has it, else the last one who took or did a step. None when nobody was."""
        rows = self.db.query(
            "SELECT assignee, state FROM dispatch_tasks WHERE case_id = ? AND state IN ('claimed', 'done') "
            "AND assignee IS NOT NULL ORDER BY updated DESC",
            (case.id,),
        )
        rows = [r for r in rows if ActorKind.of(r["assignee"]) is ActorKind.PERSON]
        if not rows:
            return None
        has_it = [r["assignee"] for r in rows if r["state"] == "claimed"]
        if case.data.get("assignee") in has_it[1:]:  # of several teams, whoever accepted the case answers for it
            return str(case.data["assignee"])
        return str(next(iter(has_it), None) or case.data.get("assignee") or rows[0]["assignee"])

    def _close(
        self, case: Case, outcome: str, state: CaseState, actor: str, stay: str | None = None, *, judged: bool = False
    ) -> None:
        """End a case. An alarm that is still on opens one again after a while, unless a person said why it is to ``stay``
        closed, or ``judged`` the alarm itself."""
        t = now()
        left = bool(self.still_on.left(case))
        again = self.still_on.closed(case, t) if left and not stay and not judged else None
        if left and stay:
            kept = self.case(case.id)
            kept.data[STAYS] = {"by": actor, "reason": stay}
            self.db.execute("UPDATE dispatch_cases SET data = ? WHERE id = ?", (dumps(kept.data), case.id))
            self.still_on.forget(case)  # an earlier case may have begun a wait for the same alarm
            self.shelf.declined(self._false(case))  # nor does one come back that was shelved, and is the same alarm
        self.recovery.closed(case.id)
        self.standing.ended(case)
        had = self._on_it(case) if state is CaseState.CLOSED else None  # before its open steps are cancelled
        owed = had if had and self.lacks_decision(case) else None
        rows = self.db.query(
            "UPDATE dispatch_tasks SET state = 'cancelled', updated = ? WHERE case_id = ? AND state IN ('ready', 'claimed') "
            "RETURNING *",
            (iso(t), case.id),
        )
        if judged:
            self.still_on.forget(case, set().union(*self._false(case).values()))
        self.db.execute(
            "UPDATE dispatch_cases SET state = ?, outcome = ?, closed = ?, due = NULL, decision_owed_by = ? WHERE id = ?",
            (state.value, outcome, iso(t), owed, case.id),
        )
        self.shelf.closed(case, actor)
        if self.paging:
            alerts = case.data.get(ALERTS) or {}
            cleared = state is CaseState.CLOSED and bool(alerts) and "open" not in alerts.values()
            self.paging.case_ended(case, actor, cleared=cleared)
        self.outbox.record(
            "case.closed" if state is CaseState.CLOSED else "case.cancelled",
            case.id,
            {
                "case_id": case.id,
                "outcome": outcome,
                **({"alerts": case.data[ALERTS]} if case.data.get(ALERTS) else {}),
                **({"opens_again": iso(again)} if again else {}),
                **({"stay_closed": stay} if left and stay else {}),
                **({"close_anyway": anyway["reason"]} if (anyway := case.data.get(ANYWAY)) else {}),
            },
            entities=case.entities,
            correlation=case.correlation,
            actor=actor,
        )
        for task in sorted(map(_task, rows), key=lambda x: (x.created, x.id)):  # after the case's own event
            self.event("cancelled", task, case, actor, step=task.step, assignee=task.assignee, queue=task.queue, reason=outcome)
        if state is CaseState.CLOSED:
            over = self.case(case.id)
            if had and over.data.get(ALERTS):
                over.data[HAD] = had
                self.db.execute("UPDATE dispatch_cases SET data = ? WHERE id = ?", (dumps(over.data), over.id))
            self._ask_to_look_back(over, actor)

    def end_recovered(self, case: Case, outcome: str, actor: str) -> None:
        """Close a case whose steps were done before everything was back, in the caller's transaction."""
        self._close(case, outcome, CaseState.CLOSED, actor)

    def _not_waited(self, case: Case, why: str | None, by: str) -> None:
        """A person ends a case. With something not back yet they say why, and that is kept on it."""
        if (kept := self.recovery.anyway(case, why, by)) is not None:
            case.data[ANYWAY] = kept
            self.db.execute("UPDATE dispatch_cases SET data = ? WHERE id = ?", (dumps(case.data), case.id))

    def has_open_step(self, case: Case) -> bool:
        rows = self.db.query("SELECT id FROM dispatch_tasks WHERE case_id = ? AND state IN ('ready', 'claimed')", (case.id,))
        return bool(rows)

    def last_queue(self, case: Case) -> str | None:
        """The queue of the last step of a case that was for people."""
        rows = self.db.query("SELECT queue FROM dispatch_tasks WHERE case_id = ? ORDER BY created DESC", (case.id,))
        return next((str(r["queue"]) for r in rows if r["queue"] and not str(r["queue"]).startswith("agent:")), None)

    # -- retrospectives --------------------------------------------------------------------------------------
    def retrospective_rule(self) -> RuleSeen:
        """Which cases are big: what a person said on a screen, else the config file."""
        return self.retrospectives.rule(self.file.retrospectives)

    async def set_retrospective_rule(
        self, rule: RetrospectiveRule | None, by: str, *, version: int, dry_run: bool = False
    ) -> RuleSeen:
        """Say which cases are big from now on, or None to go by the config file again. Cases that ended before keep what they
        ask. ``dry_run`` only checks it."""
        self._not_an_agent(by, "which cases are looked back on")
        self.keep_apart(by, None, "the rule for looking back")
        async with self._setting_up:
            old = self.retrospective_rule()
            if (rule is None and not old.changed) or (old.changed and rule == old.rule):
                return old
            if version != old.version:
                raise WorkError(f"the retrospective rule was changed since: it is at version {old.version}, not {version}")
            if dry_run:
                return old.model_copy(update={"rule": rule or old.own, "changed": rule is not None})
            with self.db.transaction():
                self.retrospectives.set_rule(rule, by)
                new = self.retrospective_rule()
                said = {"by": by, **new.rule.model_dump(mode="json", exclude_none=True)}
                self.outbox.record("retrospective.rule_changed", "retrospective_rule", said, actor=by)
            if self._reading.is_set():
                await self._subscribe()  # it may listen for commands now, or not any more
            return new

    def _ask_to_look_back(self, case: Case, actor: str) -> None:
        """Ask whoever worked a big case to look back on it, now that it is over. Only one that an alert opened: what a person
        started, such as a follow-up, is theirs to judge."""
        if (
            not case.data.get(ALERTS)
            or case.closed is None
            or case.retrospective_owed_by
            or self.retrospectives.answered(case.id)
        ):
            return
        lost = case.data.get(UNCONFIRMED) or []
        because = self.retrospective_rule().rule.because(case, len(case.data[ALERTS]), len(lost), case.closed)
        who = case.data.get(HAD) or self._on_it(case) or self._was_to_have_it(case) if because else None
        if who is None:
            return
        self.db.execute(
            "UPDATE dispatch_cases SET retrospective_owed_by = ?, retrospective_because = ? WHERE id = ?",
            (who, dumps(because), case.id),
        )
        body = {"case_id": case.id, "title": case.title, "person": who, "because": because}
        self.outbox.record(
            "retrospective.asked", case.id, body, entities=case.entities, correlation=case.correlation, actor=actor
        )

    def _was_to_have_it(self, case: Case) -> str | None:
        """Who holds the role a case last waited for, when nobody took it: a big one that nobody answered is worth a look too."""
        rows = self.db.query("SELECT queue FROM dispatch_tasks WHERE case_id = ? ORDER BY created DESC", (case.id,))
        queues = [r["queue"] for r in rows if r["queue"] and not r["queue"].startswith("agent:")]
        return next((p for q in dict.fromkeys(queues) for p in self.on_call(q).people), None)

    async def _unconfirmed(self, env: Envelope) -> None:
        """Helm never saw a command take effect: remember it on its case, which can have ended by now."""
        data = env.data if isinstance(env.data, dict) else {}
        command = str(data.get("command_id") or env.id)
        with caused_by(env.id), self.db.transaction():
            r = env.correlation and self.db.one(
                "SELECT * FROM dispatch_cases WHERE correlation = ? ORDER BY state = 'cancelled', opened DESC LIMIT 1",
                (env.correlation,),
            )
            if not r:
                return
            case = _case(r)
            for _ in range(16):  # a case merged into another handed its command over too
                if not (into := case.data.get(MERGED_INTO)):
                    break
                case = self.case(into)
            if case.state is CaseState.CANCELLED:
                return
            had = case.data.get(UNCONFIRMED) or []
            if any(c["id"] == command for c in had):
                return
            case.data[UNCONFIRMED] = [*had, {"id": command, "action": data.get("action"), "at": iso(env.time)}]
            self.db.execute("UPDATE dispatch_cases SET data = ? WHERE id = ?", (dumps(case.data), case.id))
            if case.state is CaseState.CLOSED:
                self._ask_to_look_back(case, "helm")

    def _facts(self, case: Case) -> list[Any]:
        rows = self.db.query("SELECT title FROM dispatch_tasks WHERE case_id = ? AND escalated = 1 ORDER BY created", (case.id,))
        made = [
            (d.at, f"{d.by} decided: {d.decided}" + (f", because {d.why}" if d.why else "")) for d in self.decisions.of(case.id)
        ]
        told = [h for h in self.outbox.history(case.id) if h["kind"] == "work.case.triaged"] if case.accepted else []
        by = next((h["data"].get("by") for h in told if h["data"].get("decision") == Triage.ACCEPTED.value), None)
        return facts(case, self.alerts_of(case), [r["title"] for r in rows], made, by, case.data.get(UNCONFIRMED) or [])

    def _over(self, case_id: str, by: str) -> Case:
        if ActorKind.of(by) is not ActorKind.PERSON:
            raise WorkError(f"looking back on a case is a person's to do, and {by} is not one")
        case = self.case(case_id)
        if case.state is CaseState.OPEN:
            raise WorkError("the case is still open: look back on it once it is over")
        self.theirs_too(by, case)
        return case

    async def look_back(self, case_id: str, by: str, said: RetrospectiveWritten) -> dict[str, Any]:
        """Write a case's retrospective, once it has ended. Written again, the new one counts. Each follow-up opens a case for who
        wrote it, except one that an earlier version opened already."""
        with self.db.transaction():
            case = self._over(case_id, by)
            old = self.retrospectives.of(case.id)
            follow_ups = list(old.follow_ups) if old else []
            for title in said.follow_ups:
                if title not in {f.title for f in follow_ups}:
                    about = {"follow_up_of": case.id}
                    site = site_of(case)  # one about an exercise is part of it too
                    made_up = {"about_site": site} if self.exercise(site) is not None else None
                    new = await self.start_case(
                        "task", title, entities=case.entities, data=about, assignee=by, actor=by, source=made_up
                    )
                    follow_ups.append(FollowUp(title=title, case_id=new.id))
            r = Retrospective(
                id=f"retrospective_{new_id()}",
                case_id=case.id,
                title=case.title,
                process=case.process,
                alarm=alarm_of(case),
                entities=case.entities,
                because=case.retrospective_because,
                facts=self._facts(case),
                why=said.why,
                lesson=said.lesson,
                follow_ups=follow_ups,
                by=by,
                at=now(),
            )
            self.retrospectives.add(r)
            self._no_longer_owed(case)
            body = r.model_dump(mode="json", exclude_none=True, exclude={"id", "entities", "at", "facts"})
            self.outbox.record(
                "retrospective.written",
                case.id,
                body | {"retrospective_id": r.id},
                entities=case.entities,
                correlation=case.correlation,
                actor=by,
            )
        return self.case_detail(case_id)

    async def skip_retrospective(self, case_id: str, by: str, reason: str = "") -> dict[str, Any]:
        """Say that a big case has nothing to teach. It isn't asked about again, and a person can still write one."""
        with self.db.transaction():
            case = self._over(case_id, by)
            if case.retrospective_owed_by is None:
                raise WorkError("nobody is asked to look back on this case")
            self.retrospectives.skip(f"retrospective_{new_id()}", case.id, by)
            self._no_longer_owed(case)
            body = {"case_id": case.id, "title": case.title, "by": by, "reason": reason}
            self.outbox.record(
                "retrospective.skipped", case.id, body, entities=case.entities, correlation=case.correlation, actor=by
            )
        return self.case_detail(case_id)

    def _no_longer_owed(self, case: Case) -> None:
        self.db.execute("UPDATE dispatch_cases SET retrospective_owed_by = NULL WHERE id = ?", (case.id,))

    def _open_task_or_fail(self, task_id: str) -> tuple[Task, Case]:
        task = self.task(task_id)
        case = self.case(task.case_id)
        if not task.open or case.state is not CaseState.OPEN:
            raise WorkError(f"task {task_id} is {task.state.value} and its case is {case.state.value}")
        return task, case

    def event(self, name: str, task: Task, case: Case, actor: str, **data: Any) -> None:
        self.outbox.record(
            f"task.{name}",
            case.id,
            {"case_id": case.id, "task_id": task.id, **data},
            entities=case.entities,
            correlation=case.correlation,
            actor=actor,
        )

    def answered(self, task: Task, by: str) -> None:
        if self.paging:
            self.paging.answer(task.id, by)
            self.paging.taken(task, by)

    async def claim(self, task_id: str, person: str) -> Task:
        """Take a step. One that waits for someone is theirs: another person can take it only once it is offered to
        them on its own, or back in a queue. What comes with a whole handover is taken by accepting that."""
        with self.db.transaction():
            task, case = self._open_task_or_fail(task_id)
            self.theirs_too(person, case)
            if ActorKind.of(person) is not ActorKind.PERSON and task.command:
                raise WorkError(f"{task.title!r} waits for Helm, and only a person can do it instead")
            if ActorKind.of(person) is not ActorKind.PERSON and self._undecided(case, task) is not None:
                raise WorkError(f"only a person decides, and {task.title!r} waits for a decision")
            if self.handovers.claimed(task_id, person):  # it was handed to them: claiming it accepts it
                return self.task(task_id)
            if task.state is TaskState.CLAIMED and task.assignee != person:
                raise WorkError(f"task {task_id} is claimed by {task.assignee}")
            if task.assignee not in (None, person):
                if task.offer and task.offer.person == person:  # with the rest of a shift, or claimed() had taken it
                    raise WorkError(f"task {task_id} is offered to {person} in a handover: accept that instead")
                raise WorkError(f"task {task_id} is assigned to {task.assignee}: it can be handed to {person} or to a queue")
            if not self.db.execute(  # only the first of two who claim it at once gets it
                "UPDATE dispatch_tasks SET state = 'claimed', assignee = ?, updated = ? "
                "WHERE id = ? AND state IN ('ready', 'claimed') AND (assignee = ? OR (assignee IS NULL AND state = 'ready'))",
                (person, iso(now()), task_id, person),
            ):
                raise WorkError(f"someone else has just claimed or finished task {task_id}")
            self.event("claimed", task, case, person, assignee=person)
            self.answered(task, person)
        return self.task(task_id)

    async def release(self, task_id: str, person: str) -> Task:
        with self.db.transaction():
            task, case = self._open_task_or_fail(task_id)
            self.theirs_too(person, case)
            if task.assignee not in (person, None):
                raise WorkError(f"task {task_id} is {task.assignee}'s to release")
            self._put_back(task, case, person)
        self.page()
        return self.task(task_id)

    def _put_back(self, task: Task, case: Case, by: str) -> None:
        """A step waits in its queue again, in the caller's transaction."""
        queue = self.back_to(case, task.step, task.queue)
        self.db.execute(
            "UPDATE dispatch_tasks SET state = 'ready', assignee = NULL, queue = ?, updated = ? WHERE id = ?",
            (queue, iso(now()), task.id),
        )
        self.event("released", task, case, by, **({"to_queue": queue} if queue != task.queue else {}))
        if self.paging and (task.assignee is not None or queue != task.queue):  # one nobody had is still being paged
            self.answered(task, by)  # a page that it is theirs may not have gone out yet
            back = self.task(task.id)
            self.paging.waiting(back, case, ring=self.chose(case, back))

    def chose(self, case: Case, task: Task) -> bool:
        """Whether a step waits for a role that neither it nor whoever started its case named, so Dispatch found it (``back_to``)
        and has to tell them, also when that role has no escalation."""
        step = self.step_named(case, task.step)
        given = (self.cfg.default_queue, case.data.get("queue"), case.data.get(TO))
        return step is not None and not step.role and not step.agent and task.queue not in given

    def back_to(self, case: Case, step: str, queue: str | None) -> str | None:
        """Where a step waits while nobody has it. One that names no role waits in ``default_queue``, and when a page there would
        reach nobody and nobody holds it, it goes to a role that somebody does: one who is on now, or whom its escalation
        reaches, or else one that is held at all. First come those of its own branch, then those the case's steps went to, then
        the rest of its process. Whoever the case says is missing counts for nobody."""
        here, t, missing = self._here(self.cfg), now(), str(case.data.get("_not_heard") or "")

        def on(q: str) -> bool:
            return any(p != missing for p in self.on_call(q, t).people)

        def reached(q: str) -> bool:
            return self.paging is not None and self.paging.reaches(q, missing, t)

        if queue != self.cfg.default_queue or here.known(queue) or on(queue) or reached(queue):
            return queue
        described = self.processes.get(case.process).describe().get("steps") or [] if case.process in self.processes else []
        steps = [x for x in described if isinstance(x, dict)]
        branch = next((x.get("branch") for x in steps if x.get("name") == step), None)
        team = [x for x in steps if branch and x.get("branch") == branch]
        went = [h["data"].get("queue") for h in self.outbox.history(case.id) if h["kind"] == "work.task.created"]
        roles = [x.get(k) for some in (team, steps) for k in ("role", "escalate_to") for x in some]
        named = dict.fromkeys([*roles[: 2 * len(team)], *went, *roles])
        some = [str(q) for q in named if q and q != queue and not q.startswith("agent:")]
        for test in (on, reached, here.known):
            if to := next((q for q in some if test(q)), None):
                return to
        if not here.nobody_named:
            log.warning("step %s of case %s waits in %r: nobody holds that or any role of its process", step, case.id, queue)
        return queue

    @staticmethod
    def _from_another(task: Task, by: str) -> dict[str, str]:
        """Who had a task, for the event of someone else finishing or moving it. Nothing when it was theirs or nobody's."""
        return {"assignee": task.assignee} if task.assignee not in (None, by) else {}

    def handed_off(self, task: Task, by: str, **data: Any) -> None:
        """A task went to someone else: say so on its case, and stop paging about it."""
        self.event("handed_off", task, self.case(task.case_id), by, **data, **self._from_another(task, by))
        self.answered(task, by)

    async def handoff(
        self,
        task_id: str,
        by: str,
        *,
        person: str | None = None,
        queue: str | None = None,
        agent: str | None = None,
        note: str = "",
    ) -> Task:
        """Give a task to a role's queue or an agent, at once, or offer it to a person (exactly one).

        A person has to accept it: until they do, whoever has it keeps it, and ``offer`` says who it is offered to."""
        person, queue, agent = ((x or "").strip() or None for x in (person, queue, agent))
        if sum(x is not None for x in (person, queue, agent)) != 1:
            raise WorkError("hand off to exactly one of person, queue or agent")
        with self.db.transaction():
            task, case = self._open_task_or_fail(task_id)
            self.theirs_too(by, case)
            if person is not None:
                self.handovers.offer_step(task, by, person, note)
            else:
                new_queue = queue or f"agent:{(agent or '').removeprefix('agent:')}"
                if new_queue.startswith("agent:") and task.command:
                    raise WorkError(f"{task.title!r} waits for Helm, and only a person can do it instead")
                if new_queue.startswith("agent:") and self._undecided(case, task) is not None:
                    raise WorkError(f"only a person decides, and {task.title!r} waits for a decision")
                self.known_queue(new_queue, task.queue, case.data.get("queue"))
                moved, new_queue = new_queue, self.back_to(case, task.step, new_queue) or new_queue
                self.db.execute(
                    "UPDATE dispatch_tasks SET state = 'ready', assignee = NULL, queue = ?, updated = ? WHERE id = ?",
                    (new_queue, iso(now()), task_id),
                )
                self.handed_off(task, by, to_person=None, to_queue=new_queue, **({"summary": note} if note else {}))
                if self.paging:
                    self.paging.waiting(self.task(task_id), case, ring=new_queue != moved)
        self.page()
        return self.task(task_id)

    async def complete(
        self,
        task_id: str,
        by: str,
        result: dict[str, Any] | None = None,
        decision: DecisionMade | None = None,
        stay_closed: str | None = None,
        close_anyway: str | None = None,
    ) -> dict[str, Any]:
        """Finish a task with its form's result, and the ``decision`` when its step asks for one. The process says what opens
        next, or closes the case. A person can finish a step that someone else has, and the event says whose it was. An agent
        or a service can't finish a person's. ``stay_closed`` is why the case this closes is to stay so, though an alarm of it
        is still on. When something the case took down isn't back, it waits for that (:mod:`dispatch.recovery`), unless
        ``close_anyway`` says why not."""
        result = result or {}
        things = await self._things_found(task_id, result)  # Lattice is asked before the store is held
        with self.db.transaction():
            task, case = self._open_task_or_fail(task_id)
            self.theirs_too(by, case)
            if task.command and ActorKind.of(by) is not ActorKind.PERSON:
                raise WorkError(f"{task.title!r} waits for Helm, and only a person can do it instead")
            a_persons = task.assignee is not None and ActorKind.of(task.assignee) is ActorKind.PERSON
            if a_persons and ActorKind.of(by) is not ActorKind.PERSON:
                raise WorkError(f"task {task_id} is {task.assignee}'s: only a person can finish it for them, and {by} is not one")
            if task.form:
                errors = sorted(e.message for e in Draft202012Validator(task.form).iter_errors(result))
                if errors:
                    raise WorkError("the result doesn't fit the task's form: " + "; ".join(errors))
            if decision is not None:
                self._decide(case, task, by, decision)
            elif new := self._overtaken(case, task):
                raise WorkError(f"decide again, and say why if it stays the same: it isn't safe now. {new.title}: {new.why}")
            elif (asked := self._undecided(case, task)) is not None:
                choose = f": {', '.join(asked.options)}, or something else and why" if asked.options else ", and why"
                raise WorkError(f"say what was decided on {task.title!r}{choose}")
            await self._look_at(task, case, by, result, things)
            self.finish(task, case, by, result, stay_closed, close_anyway)
        self.page()
        return self.case_detail(case.id)

    async def _things_found(self, task_id: str, result: dict[str, Any]) -> dict[str, list[str]]:
        """What the case about each bad reading is about, by field, where its finding says so."""
        task, case = self._open_task_or_fail(task_id)
        step, out = self._step_of(case, task), dict[str, list[str]]()
        for field, f in ((step.findings if step else None) or {}).items():
            if f.entities is not None and field in result and f.found(result[field]):
                out[field], lost = await self.lattice.ids(f.entities, namespace=self.project(site_of(case)))
                if lost:
                    log.warning("the case about %s opens without %s, which Lattice doesn't say", field, ", ".join(lost))
        return out

    async def _look_at(
        self, task: Task, case: Case, by: str, result: dict[str, Any], things: dict[str, list[str]]
    ) -> None:
        """Open a case for each bad reading on a step's form, or count it on the one that is still open for the same reading."""
        step, out = self._step_of(case, task), []
        for field, f in ((step.findings if step else None) or {}).items():
            if field not in result or not f.found(value := result[field]):
                continue
            label = str(((task.form or {}).get("properties") or {}).get(field, {}).get("title") or field)
            shown = {True: "yes", False: "no"}[value] if isinstance(value, bool) else str(value)
            site, process = site_of(case), f.process
            if process not in self.processes:
                log.warning("%s on %s starts process %r, which isn't here, so it starts 'task'", field, case.id, process)
                process = "task"
            key = f"finding:{site}:{case.process}:{task.step}:{field}"
            reading = {
                "field": field, "label": label, "value": value, "case_id": case.id, "case": case.title,
                "step": task.step, "by": by,
                **f.model_dump(include={"low", "high", "bad"}, exclude_none=True),
            }  # fmt: skip
            source = {"kind": "round.finding", "id": f"{task.id}:{field}", "service": "dispatch", "site": site}
            source["time"] = iso(now()) or ""
            was = self.open_case_by_key(key)
            found = await self.start_case(
                process,
                (f.title or f"{label}: {{value}}").replace("{value}", shown),
                entities=things.get(field, case.entities),
                data={"reading": reading},
                priority=f.priority,
                key=key,
                queue=f.queue,
                actor=by,
                source=source,
            )
            if was:
                self.note_on(found, "found again", reading, actor=by)
            out.append({"case_id": found.id, "field": field, "value": value})
        if out:
            kept = self.case(case.id)
            kept.data[FOUND] = [*(kept.data.get(FOUND) or []), *out]
            self.db.execute("UPDATE dispatch_cases SET data = ? WHERE id = ?", (dumps(kept.data), case.id))
            case.data[FOUND] = kept.data[FOUND]  # what follows can write the case as it has it

    def finish(
        self,
        task: Task,
        case: Case,
        by: str,
        result: dict[str, Any],
        stay_closed: str | None = None,
        close_anyway: str | None = None,
    ) -> None:
        """Put a task's result on it, and its case where the process says, in the caller's transaction."""
        result = self.commands.came_of(task) | result
        if not self.db.execute(
            "UPDATE dispatch_tasks SET state = 'done', assignee = COALESCE(assignee, ?), result = ?, updated = ? "
            "WHERE id = ? AND state IN ('ready', 'claimed')",
            (by, dumps(result), iso(now()), task.id),
        ):  # what comes next opened already, and mustn't open twice
            raise WorkError(f"someone else has just finished task {task.id}")
        self.event("completed", task, case, by, step=task.step, result=result, **self._from_another(task, by))
        self.answered(task, by)
        process = self.process_of(case)
        self.touch(case.id)  # one at a time: of two teams that finish together, the second has to see that the first has
        out = self.advance(process, case, task, result)
        if out.close is None and isinstance(process, StepsProcess):
            made = [d.decided for d in self.decisions.of(case.id) if d.task_id == task.id]
            out = (process.chosen(task.step, made[-1]) if made else None) or out  # the last thing they said counts
        if out.close is not None:
            self._ready_to_close(case)
        elif stay_closed is not None:
            raise WorkError(f"{task.title!r} doesn't close the case, so it can't say that it stays closed")
        elif close_anyway is not None:
            raise WorkError(f"{task.title!r} doesn't close the case, so it can't close it anyway")
        stay = self.still_on.may_stay(case, by, stay_closed) if stay_closed is not None else None
        if close_anyway is not None:
            self._not_waited(case, close_anyway, by)
        self._apply(case, out, by, stay, wait=stay is None and close_anyway is None)

    async def message(self, case_id: str, name: str, data: dict[str, Any] | None = None, actor: str = "api") -> dict[str, Any]:
        """Send a message into a running case, such as "cleared" when the alert that started it clears. One that ends a case
        needs its decision first, as closing it does. A trigger that hears the alarm clear uses :meth:`clear`, which doesn't."""
        data = data or {}
        with self.db.transaction():
            case = self.case(case_id)
            if case.state is not CaseState.OPEN:
                raise WorkError(f"case {case_id} is {case.state.value}")
            self.theirs_too(actor, case)
            if self.process_of(case).message(case, name, data).close is not None:
                self._ready_to_close(case)
                self._not_waited(case, None, actor)
            self._message(case, name, data, actor)
        self.page()
        return self.case_detail(case.id)

    def _message(self, case: Case, name: str, data: dict[str, Any], actor: str, *, deliver: bool = True) -> None:
        """Record a message on a case and, with ``deliver``, hand it to the case's process."""
        body: dict[str, Any] = {"case_id": case.id, "message": name, "data": data}
        if case.data.get(ALERTS):
            body["alerts"] = case.data[ALERTS]
        self.outbox.record("case.message", case.id, body, entities=case.entities, correlation=case.correlation, actor=actor)
        if deliver:
            self._apply(case, self.process_of(case).message(case, name, data), actor)

    def send_message(self, case: Case, name: str, data: dict[str, Any], actor: str) -> None:
        """Hand a case's process a message whose event was recorded before, in the caller's transaction."""
        self._apply(case, self.process_of(case).message(case, name, data), actor)

    def note_on(self, case: Case, name: str, data: dict[str, Any], *, actor: str) -> None:
        """Put something in a case's history, and on Relay, that its process has no say in."""
        self._message(case, name, data, actor, deliver=False)

    async def clear(
        self,
        key: str,
        member: str,
        name: str,
        data: dict[str, Any],
        *,
        actor: str,
        hold: timedelta | None,
        opening: bool = False,
    ) -> Case | None:
        """One of a case's alerts cleared. The case is the open one on ``key``, or the one a case on ``key`` was merged
        into; it gets ``name`` (its process's close message) only when this was its last open alert (relay#99). With
        no such case yet, the close is held for ``hold`` and applied when the case opens (relay#108); without ``hold``, none is
        coming. A close of an alert whose case a person already ended belongs there, and isn't kept for the next one (#78),
        unless that one is ``opening`` just now for the same alert (:mod:`dispatch.still_on`)."""
        with self.db.transaction():
            case = self.open_case_by_key(key) or self._grouped_case(key, member) or self._merged_root(key)
            case = case or self._case_of(key, member)
            if case and case.state is not CaseState.OPEN:  # nothing to clear, but it isn't the next one's close
                alerts = {**case.data[ALERTS], member: "cleared"}
                self.db.execute("UPDATE dispatch_cases SET data = ? WHERE id = ?", (dumps(case.data | {ALERTS: alerts}), case.id))
                if not opening:
                    return None
                case = None
            if case is None:
                if hold is None:
                    return None
                self.db.execute(
                    "INSERT INTO dispatch_held (id, key, member, message, data, actor, until) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (str(new_id()), key, member, name, dumps(data), actor, iso(now() + hold)),
                )
                log.info("%s: closed before it opened; held for %s", key, hold)
                return None
            self._clear_member(case, member, name, data, actor)
        self.page()
        return self.case(case.id)

    def has_open(self, key: str, member: str) -> bool:
        """Whether an alert is one of an open case's already, and still on."""
        case = self._case_of(key, member)
        return case is not None and case.state is CaseState.OPEN

    def close_waits(self, key: str, member: str) -> bool:
        """Whether an alert's close came before its open, and is held for it."""
        sql = "SELECT 1 AS x FROM dispatch_held WHERE key = ? AND member = ? AND until >= ?"
        return self.db.one(sql, (key, member, iso(now()))) is not None

    def drop_held(self, key: str, member: str) -> bool:
        """Forget a close that came before its open, if one is held."""
        return bool(self.db.execute("DELETE FROM dispatch_held WHERE key = ? AND member = ?", (key, member)))

    def _case_of(self, key: str, member: str) -> Case | None:
        """The latest case that an alert was in while it was open, open or ended, following merges. None when that case has
        its close already, or it never had one."""
        r = self.db.one(
            "SELECT case_id FROM dispatch_alerts WHERE key = ? AND member = ? ORDER BY at DESC LIMIT 1", (key, member)
        )
        case = self.case(r["case_id"]) if r else None
        while case and (into := case.data.get(MERGED_INTO)):
            case = self.case(into)
        return case if case and (case.data.get(ALERTS) or {}).get(member) == "open" else None

    def _clear_member(self, case: Case, member: str, name: str, data: dict[str, Any], actor: str) -> None:
        alerts = case.data.get(ALERTS)
        if not alerts:  # a case opened before cases held their alerts: the first close clears it, as it used to
            self._message(case, name, data, actor)
            return
        if alerts.get(member) == "cleared":
            return  # the same close again
        alerts = {**alerts, member: "cleared"}
        case.data[ALERTS] = alerts
        if rang := case.data.get(RANG):  # when it goes off again, that is news
            case.data[RANG] = {m: names for m, names in rang.items() if m != member}
        if data.get("reason") == RETIRED:
            case.data[ENDED_RETIRED] = True
        self.db.execute("UPDATE dispatch_cases SET data = ? WHERE id = ?", (dumps(case.data), case.id))
        self.shelf.forget(case.id, member)
        over = "open" not in alerts.values() and not self.kept_open(case)
        said = {**data, "member": member}
        if over and self.process_of(case).message(case, name, said).close is not None:
            over = not self.recovery.cleared(case, name, said, actor)
        self._message(case, name, said, actor, deliver=over)

    def kept_open(self, case: Case) -> bool:
        """Whether a case stays open when its last alarm clears: a repair that is put off is still to do then, as that of a sensor
        that comes and goes, and nobody looks any more at what is retired."""
        return self.shelf.due_in(case.id) is not None or self._about_a_retired_thing(case)

    def _about_a_retired_thing(self, case: Case) -> bool:
        """Whether a case is about something that Lattice no longer has. Then the end of its last alarm doesn't say that anything
        got better, only that nobody looks any more, and a person closes it (relay#381). The close of any of its alarms may
        have said so: a site needn't hear Lattice, and a sensor that is gone isn't the room that the case is about."""
        if case.data.get(ENDED_RETIRED):
            return True
        return bool(self.retired.among([*case.entities, *(e for a in self.alerts_of(case) for e in a["entities"])]))

    def _merged_root(self, key: str) -> Case | None:
        """The open case that the latest case on ``key`` was merged into, following merges into merged cases."""
        r = self.db.one(
            "SELECT * FROM dispatch_cases WHERE key = ? AND triage = ? ORDER BY opened DESC LIMIT 1", (key, Triage.MERGED.value)
        )
        return self._follow(_case(r)) if r else None

    def _follow(self, start: Case) -> Case | None:
        """A case, or the open one it was merged into, following merges into merged cases."""
        case: Case | None = start
        for _ in range(16):
            if case is None or case.state is CaseState.OPEN:
                return case
            into = case.data.get(MERGED_INTO)
            case = self.case(into) if into else None
        return None

    def _take_held(self, case: Case, key: str, member: str) -> None:
        """Apply a close for ``member`` that arrived before its case opened, if one is still held."""
        r = self.db.one(
            "SELECT * FROM dispatch_held WHERE key = ? AND member = ? AND until >= ? ORDER BY until LIMIT 1",
            (key, member, iso(now())),
        )
        if r is None:
            return
        self.db.execute("DELETE FROM dispatch_held WHERE id = ?", (r["id"],))
        if case.state is CaseState.OPEN:
            self._clear_member(case, member, r["message"], loads(r["data"]), r["actor"])

    async def update_case(
        self,
        case_id: str,
        actor: str,
        *,
        priority: Priority | None = None,
        close: str | None = None,
        cancel: str | None = None,
        decision: DecisionMade | None = None,
        stay_closed: str | None = None,
        close_anyway: str | None = None,
    ) -> dict[str, Any]:
        """Change a case's priority, or end it. ``stay_closed`` is why it is to stay so, though an alarm of it is still on, and
        ``close_anyway`` why it closes though something it took down isn't back."""
        with self.db.transaction():
            case = self.case(case_id)
            if case.state is not CaseState.OPEN:
                raise WorkError(f"case {case_id} is {case.state.value}")
            self.theirs_too(actor, case)
            if stay_closed is not None and close is None and cancel is None:
                raise WorkError("a case stays closed only when this closes it")
            if close_anyway is not None and close is None and cancel is None:
                raise WorkError("a case closes anyway only when this closes it")
            stay = self.still_on.may_stay(case, actor, stay_closed) if stay_closed is not None else None
            if priority is not None:
                self._set_priority(case, priority, actor)
            if decision is not None:
                self._decide(case, self.open_step(case, actor), actor, decision)
            if close is not None or cancel is not None:
                self._ready_to_close(case)
                self._not_waited(case, close_anyway, actor)
            if close is not None:
                self._close(case, close, CaseState.CLOSED, actor, stay)
            elif cancel is not None:
                self._close(case, cancel, CaseState.CANCELLED, actor, stay)
        return self.case_detail(case_id)

    # -- triage ----------------------------------------------------------------------------------------------
    def _in_triage(self, case_id: str, by: str) -> Case:
        # autonomy is earned per decision type (Release 2); until then a person triages
        if ActorKind.of(by) is not ActorKind.PERSON:
            raise WorkError("triage is a person's decision: an agent or a service can suggest it, not make it")
        case = self.case(case_id)
        self.theirs_too(by, case)
        if case.state is not CaseState.OPEN:
            raise WorkError(f"case {case_id} is {case.state.value}")
        if case.triage is not Triage.PENDING:
            raise WorkError(f"case {case_id} is not in triage" + (f" ({case.triage.value})" if case.triage else ""))
        return case

    def _triaged(self, case: Case, decision: Triage, by: str, **extra: Any) -> None:
        """Say so on Relay, with the label the source should learn from and what the source called it."""
        source = case.data.get("_source") or {}
        self.outbox.record(
            "case.triaged",
            case.id,
            {
                "case_id": case.id,
                "decision": decision.value,
                "by": by,
                "label": LABELS[decision.value],
                "source": source,
                **extra,
            },
            entities=case.entities,
            correlation=case.correlation,
            actor=by,
        )

    async def accept(self, case_id: str, by: str) -> dict[str, Any]:
        """Take a case out of triage: it goes live, the clock to respond starts now, and the triage task is done. One that
        waits for a decision stays open instead, with whoever accepted unless the process or the case names somebody: they
        finish it by saying what they decided. So does one that asks Helm for a command, which it does from now."""
        with self.db.transaction():
            case = self._in_triage(case_id, by)
            t = now()
            self.db.execute(
                "UPDATE dispatch_cases SET triage = ?, accepted = ? WHERE id = ?", (Triage.ACCEPTED.value, iso(t), case.id)
            )
            case.triage, case.accepted = Triage.ACCEPTED, t
            self._triaged(case, Triage.ACCEPTED, by, accepted=iso(t))
            rows = self.db.query(
                "SELECT * FROM dispatch_tasks WHERE case_id = ? AND state IN ('ready', 'claimed') ORDER BY created, id LIMIT 1",
                (case.id,),
            )
            task = _task(rows[0]) if rows else None
            if task and (task.command or self._undecided(case, task) is not None):
                if task.command:
                    self.commands.ask(task.id)
                step = self.step_named(case, task.step)
                named = (step.person if step else None) or case.data.get("assignee")
                # who only claimed the step to look at it no longer has it; who the process or the case names keeps it
                holder = task.assignee if task.assignee and task.assignee == named else by
                self._keep(case, by)
                self.db.execute(
                    "UPDATE dispatch_tasks SET state = 'claimed', assignee = ?, updated = ? WHERE id = ?",
                    (holder, iso(t), task.id),
                )
                self.event("claimed", task, case, by, assignee=holder)
                self.answered(task, by)
            elif task:  # the triage step is finished by accepting; the process opens what comes next
                self.db.execute(
                    "UPDATE dispatch_tasks SET state = 'done', assignee = COALESCE(assignee, ?), result = ?, "
                    "updated = ? WHERE id = ?",
                    (by, dumps({"triage": "accepted"}), iso(t), task.id),
                )
                done = {"step": task.step, "result": {"triage": "accepted"}}
                self.event("completed", task, case, by, **done, **self._from_another(task, by))
                self.answered(task, by)
                out = self.advance(self.process_of(case), case, task, {"triage": "accepted"})
                if out.close is None:
                    self._keep(case, by)
                else:
                    self._ready_to_close(case)
                self._apply(case, out, by, wait=True)
        self.page()
        return self.case_detail(case_id)

    def _keep(self, case: Case, by: str) -> None:
        """Every later step without a role, person or agent goes to whoever accepted the case, so keep them on it: a step
        after an agent's brief is opened from the stored case."""
        if "assignee" not in case.data:
            case.data["assignee"] = by
            self.db.execute("UPDATE dispatch_cases SET data = ? WHERE id = ?", (dumps(case.data), case.id))

    async def decline(self, case_id: str, by: str, reason: str = "") -> dict[str, Any]:
        """Not a real problem: the case closes as declined, leaves the metrics, and the source learns it was false."""
        areas = await self._areas_after(case_id)  # before anything is written, since Lattice may be slow
        with self.db.transaction():
            case = self._in_triage(case_id, by)
            self.db.execute("UPDATE dispatch_cases SET triage = ? WHERE id = ?", (Triage.DECLINED.value, case.id))
            self._triaged(case, Triage.DECLINED, by, reason=reason)
            self._decide(case, None, by, self._triage_decision("Not a real problem", reason or "Declined in triage"))
            self._close(case, "declined", CaseState.CANCELLED, by, judged=True)
            false = self._false(case)
            self.shelf.declined(false)
            for source, members in false.items():
                self.standing.went_off(source, *members)
            # the root was a false alarm, so these were not its consequences: they still need someone
            for r in self._left_after(case):
                s: dict[str, Any] = loads(r["start"])
                within = s.pop("respond_within_s")
                s["priority"] = Priority(s["priority"])
                s["loss"] = Loss.model_validate(loads(r["loss"])) if r["loss"] else None  # as it said last
                s["group"] = Group.model_validate(s["group"]) if s["group"] else None
                s["process"] = self._still_here(s["process"], s["group"], case)
                if not s.get("to"):  # else a person said who hears about that alarm
                    s["to"], s["area"] = areas.get(_root(s["group"]), (None, None))
                await self.start_case(
                    **s,
                    key=r["key"],
                    member=r["member"],
                    respond_within=timedelta(seconds=within) if within is not None else None,
                    actor=by,
                    event=Envelope.model_validate_json(r["event"]) if r["event"] else None,
                )
        return self.case_detail(case_id)

    def _judged_with(self, case: Case) -> tuple[list[dict[str, Any]], set[str]]:
        """A case's alerts, and which of them declining it is about: not its knock-ons, but one that is the alarm that was
        declined, seen another way, is."""
        rows = self.db.query("SELECT * FROM dispatch_alerts WHERE case_id = ? ORDER BY at, member", (case.id,))
        same = {r["member"]: _named(r) for r in rows if r["start"]}
        judged = {r["member"] for r in rows if r["joined"] not in ("grouped", "same")}
        while more := {m for m, other in same.items() if other in judged} - judged:  # one can name another that names it
            judged |= more
        return rows, judged

    def _left_after(self, case: Case) -> list[dict[str, Any]]:
        """The open alerts that declining a case says nothing about."""
        rows, judged = self._judged_with(case)
        alerts = case.data.get(ALERTS) or {}
        return [r for r in rows if r["start"] and r["member"] not in judged and alerts.get(r["member"]) == "open"]

    def _false(self, case: Case) -> dict[str, set[str]]:
        """The alerts of each trigger that a person said were no problem, with those they name as the same alarm."""
        rows, judged = self._judged_with(case)
        opened, out = case.data.get(GROUP) or {}, dict[str, set[str]]()
        for r in rows:
            trigger = next((t.name for t in self.triggers if (r["key"] or "").startswith(f"{t.name}:")), None)
            if trigger and r["member"] in judged:
                named = _named(r) or (opened.get("same") if opened.get("member") == r["member"] else None)
                out.setdefault(trigger, set()).update(m for m in (r["member"], named) if m)
        return out

    def same_as(self, trigger: str, env: Envelope) -> str | None:
        """The alert that an event a trigger heard says is the same alarm."""
        found = next((t for t in self.triggers if t.name == trigger), None)
        return found.same(env) if isinstance(found, RuleTrigger) else None

    async def _areas_after(self, case_id: str) -> dict[tuple[str, str | None] | None, tuple[str | None, dict[str, Any] | None]]:
        """Who has the area of the case that the open knock-ons of each root would get if this one is declined: that of the
        first, as the rest join it."""
        triggers = {t.name: t for t in self.triggers if isinstance(t, RuleTrigger)}
        out: dict[tuple[str, str | None] | None, tuple[str | None, dict[str, Any] | None]] = {}
        for r in self._left_after(self.case(case_id)):
            start = loads(r["start"])
            if not start.get("group") or start.get("to"):
                continue
            root = _root(group := Group.model_validate(start["group"]))
            if root not in out and (trigger := triggers.get(group.trigger)):
                out[root] = await trigger.area(start["entities"], self)
        return out

    @staticmethod
    def _triage_decision(decided: str, why: str) -> DecisionMade:
        return DecisionMade(decided=decided, why=why[:4000], options=["Accept it", "Not a real problem", "Part of another case"])

    def _still_here(self, process: str, group: Group | None, root: Case) -> str:
        """The process a knock-on would have started, or the nearest one left if that was taken away since."""
        trigger = next((t for t in self.triggers if group and t.name == group.trigger), None)
        usual = trigger.cfg.process if isinstance(trigger, RuleTrigger) else root.process
        return next((p for p in (process, usual, root.process) if p in self.processes), "queue_item")

    async def merge(self, case_id: str, into: str, by: str, *, roles: Iterable[str] | None = None) -> dict[str, Any]:
        """The same problem as an open case: this one closes into it, and the source learns it was consequential. When that
        one's repair is deferred, its alarms wait for the repair too if ``by`` may defer one."""
        if into == case_id:
            raise WorkError("a case can't be merged into itself")
        with self.db.transaction():
            case = self._in_triage(case_id, by)
            target = self.case(into)
            self.theirs_too(by, target)
            if target.state is not CaseState.OPEN:
                raise WorkError(f"case {into} is {target.state.value}")
            had = self.alerts_of(case)  # they move to the target, and the decision is about this case
            self.db.execute("UPDATE dispatch_cases SET triage = ? WHERE id = ?", (Triage.MERGED.value, case.id))
            self.db.execute("UPDATE dispatch_cases SET occurrences = occurrences + ? WHERE id = ?", (case.occurrences, target.id))
            # the root now holds the merged case's alerts, and their closes find it through the merged case (#99)
            if case.data.get(ALERTS):
                target.data[ALERTS] = {**(target.data.get(ALERTS) or {}), **case.data[ALERTS]}
                if case.data.get(ENDED_RETIRED):
                    target.data[ENDED_RETIRED] = True
                self.db.execute("UPDATE dispatch_cases SET data = ? WHERE id = ?", (dumps(target.data), target.id))
            self.db.execute(
                "UPDATE dispatch_alerts SET case_id = ?, joined = CASE WHEN joined = 'opened' THEN 'merged' ELSE joined END "
                "WHERE case_id = ? AND member NOT IN (SELECT member FROM dispatch_alerts WHERE case_id = ?)",
                (target.id, case.id, target.id),
            )
            self.shelf.merged(case, target, by, roles)
            self.notes.merged(case, target)
            case.data[MERGED_INTO] = target.id
            case.data.pop(ALERTS, None)
            self.db.execute("UPDATE dispatch_cases SET data = ? WHERE id = ?", (dumps(case.data), case.id))
            self._triaged(case, Triage.MERGED, by, into=target.id)
            why = f"The same problem as {target.title!r} ({target.id})"
            self._decide(case, None, by, self._triage_decision("Part of another case", why), had)
            self.outbox.record(
                "case.repeated",
                target.id,
                {"case_id": target.id, "occurrences": target.occurrences + case.occurrences, "merged": case.id},
                entities=target.entities,
                correlation=target.correlation,
                actor=by,
            )
            self._close(case, f"merged into {target.id}", CaseState.CANCELLED, by)
        return self.case_detail(case_id)

    def triage_queue(self) -> list[Case]:
        """Open cases waiting in triage, oldest first."""
        rows = self.db.query("SELECT * FROM dispatch_cases WHERE state = 'open' AND triage = 'pending' ORDER BY opened")
        copies = self.sites.cases(state=CaseState.OPEN, process=None, entity=None, triage=Triage.PENDING, decision_owed_by=None)
        own = [_case(r) for r in rows]
        self._add_up(own)
        return sorted([*own, *copies], key=lambda c: c.opened)

    def sweep(self, at: datetime | None = None) -> list[str]:
        """Escalate every open task past its due time, once: raise its priority, and move it if its step says where."""
        at = at or now()
        done: list[str] = []
        self.shelf.sweep(at)  # first: a deferral that is due makes its steps late now
        self.second.sweep(at)
        with self.db.transaction():
            self.db.execute("DELETE FROM dispatch_held WHERE until < ?", (iso(at),))
            rows = self.db.query(
                "SELECT * FROM dispatch_tasks WHERE state IN ('ready', 'claimed') AND escalated = 0 "
                "AND due IS NOT NULL AND due < ?",
                (iso(at),),
            )
            for r in rows:
                task, case = _task(r), self.case(r["case_id"])
                if self.shelf.aside(case) or self.rebuilt.quiet_step(case, task, at):
                    continue
                to = r["escalate_to"]
                if str(to or "").startswith("agent:") and self._undecided(case, task) is not None:
                    log.warning("late step %s of case %s stays where it is: %s can't decide", task.step, case.id, to)
                    to = None
                move, where = (", queue = ?, assignee = NULL, state = 'ready'", [to]) if to else ("", [])
                if not self.db.execute(  # another process may have finished or escalated it meanwhile
                    f"UPDATE dispatch_tasks SET escalated = 1, priority = ?, updated = ?{move} "
                    "WHERE id = ? AND escalated = 0 AND state IN ('ready', 'claimed')",
                    [task.priority.raised().value, iso(at), *where, task.id],
                ):
                    continue
                late = self.task(task.id)
                self.event(
                    "escalated",
                    late,
                    case,
                    "sla",
                    overdue_since=iso(task.due),
                    to_queue=to,
                    step=late.step,
                    title=case.title,
                    priority=late.priority.value,
                    queue=late.queue,
                    assignee=late.assignee,
                )
                if self.paging:
                    self.paging.overdue(late, case)
                done.append(task.id)
        late_offers = self.handovers.sweep(at)
        if self.notes.sweep(at) or done or late_offers:
            self.page(at)
        return done
