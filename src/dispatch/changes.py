"""Process changes: the steps a person gave a process on a screen, kept beside the site's setup (areed145/relay#224).

A process comes with the node's file or a site's setup. A person who wants another step in it, or more time for one, says so
here instead of editing either::

    PUT /api/processes/alarm?version=0
    {"stage": "draft", "steps": [{"name": "triage", "role": "on-call", "sla": "15m", "escalate_to": "ops"}, ...]}

A **draft** is only kept. **On**, its steps are the ones new cases follow, in place of the site's. A case keeps the steps it
opened with, so a change never moves one that is open. What closes the process from outside stays the site's: a screen that
could take that away would leave cases open after their alarm cleared.

Changes are kept beside the setups, so sending a site's setup again leaves them, and says so when it brought other steps.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import Any

from jsonschema import Draft202012Validator, SchemaError
from pydantic import BaseModel, Field, field_validator

from .db import Database, dumps, iso, loads, now
from .models import Step
from .processes import StepsProcess, dead_ends, together
from .settings import TOKEN, Model, parse_duration
from .triggers import RuleTrigger, Trigger

MOST_STEPS = 30
LONGEST_TITLE = 200
LONGEST = timedelta(days=366)
CONTROL = re.compile(r"[\x00-\x1f\x7f]")

DDL = """
CREATE TABLE IF NOT EXISTS dispatch_process_changes (
  process  TEXT PRIMARY KEY,
  live     TEXT,
  draft    TEXT,
  version  INTEGER NOT NULL
)
"""


class ChangeStage(StrEnum):
    DRAFT = "draft"
    ON = "on"


class ProcessChange(Model):
    """The steps a process should have, all of them."""

    steps: list[Step] = Field(min_length=1, max_length=MOST_STEPS)
    stage: ChangeStage = Field(ChangeStage.DRAFT, description="`draft` only keeps them; `on` puts them to work")

    @field_validator("steps")
    @classmethod
    def _steps(cls, steps: list[Step]) -> list[Step]:
        names = [s.name for s in steps]
        if twice := sorted({n for n in names if names.count(n) > 1}):
            raise ValueError(f"two steps are named {twice[0]!r}")
        for s in steps:
            if not s.name.strip():
                raise ValueError(f"step {s.title!r} needs a name" if s.title else "a step needs a name")
            if CONTROL.search(s.name + s.title):
                raise ValueError(f"step {s.name!r} has a character that isn't text")
            if any((x or "").startswith("agent:") for x in (s.role, s.person, s.agent, s.escalate_to)):
                raise ValueError(f"step {s.name!r} has 'agent:' in a name: an agent goes under agent, by its own name")
            if len(s.title) > LONGEST_TITLE:
                raise ValueError(f"the title of {s.name!r} is longer than {LONGEST_TITLE} characters")
            if sum(bool(x) for x in (s.role, s.person, s.agent)) > 1:
                raise ValueError(f"step {s.name!r} goes to one of a role, a person or an agent, not to more")
            if s.sla is not None and parse_duration(s.sla) > LONGEST:
                raise ValueError(f"step {s.name!r} has more than a year")
            try:
                json.dumps(s.model_dump(mode="python"), ensure_ascii=False, allow_nan=False).encode()
            except ValueError as e:  # half an emoji, or a number JSON has no word for
                raise ValueError(f"step {s.name!a} can't be kept: {e.__class__.__name__}") from e
        return steps

    def plain(self) -> list[dict[str, Any]]:
        return plain(self.steps)


def misfits(steps: list[Step], site: StepsProcess, had: list[dict[str, Any]]) -> list[str]:
    """What is wrong with a step that isn't the site's own, so that it isn't even kept: a new name that others can't use, or a
    form that no result fits. ``had`` are the steps already in a change."""
    out, own = [], plain(site.steps) + had
    names, forms = {s["name"] for s in own}, [s["form"] for s in own if s.get("form")]
    for s in steps:
        if s.name not in names and not TOKEN.match(s.name):
            out.append(f"the name of step {s.name!r} must be lowercase letters, digits, '-' or '_'")
        if s.form is None or s.form in forms:
            continue
        try:
            Draft202012Validator.check_schema(s.form)
        except SchemaError as e:
            out.append(f"the form of {s.name!r} isn't a JSON Schema: {e.message}")
        if s.form.get("type", "object") != "object":
            out.append(f"the form of {s.name!r} must be of type object, or no result ever fits it")
        if '"$ref"' in dumps(s.form):
            out.append(f"the form of {s.name!r} refers to another schema with $ref: write it out")
    return out


def plain(steps: list[Step]) -> list[dict[str, Any]]:
    """Steps as they are kept and compared: what isn't said is left out."""
    return [{k: v for k, v in s.model_dump(mode="json", exclude_none=True).items() if k == "name" or v != ""} for s in steps]


class Kept(BaseModel):
    """Steps a person saved. ``base`` is what the site said then, so a later setup that says something else shows."""

    steps: list[dict[str, Any]]
    base: list[dict[str, Any]]
    at: str
    by: str


class StoredChange(BaseModel):
    process: str
    live: Kept | None = None
    draft: Kept | None = None
    version: int = 0


class ChangePlan(BaseModel):
    """What saving a change did, or would do. ``problems`` keep it from being turned on; ``warnings`` don't."""

    process: str
    changed: bool
    version: int
    problems: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ChangeStore:
    """Every process change. One that was taken back leaves its version, so a new one never takes one someone still holds."""

    def __init__(self, db: Database) -> None:
        self.db = db
        db.script(DDL)

    def all(self) -> dict[str, StoredChange]:
        rows = self.db.query("SELECT * FROM dispatch_process_changes ORDER BY process")
        return {
            r["process"]: StoredChange(process=r["process"], live=loads(r["live"]), draft=loads(r["draft"]), version=r["version"])
            for r in rows
        }

    def get(self, process: str) -> StoredChange:
        return self.all().get(process) or StoredChange(process=process)

    def live(self) -> dict[str, list[dict[str, Any]]]:
        return {name: c.live.steps for name, c in self.all().items() if c.live}

    def put(self, c: StoredChange) -> StoredChange:
        kept = [dumps(k.model_dump(mode="json")) if k else None for k in (c.live, c.draft)]
        if not self.db.execute(
            "UPDATE dispatch_process_changes SET live = ?, draft = ?, version = version + 1 WHERE process = ?", (*kept, c.process)
        ):
            self.db.execute(
                "INSERT INTO dispatch_process_changes (process, live, draft, version) VALUES (?, ?, ?, 1)", (c.process, *kept)
            )
        return self.get(c.process)


def keep(steps: list[dict[str, Any]], base: list[dict[str, Any]], by: str) -> Kept:
    return Kept(steps=steps, base=base, at=iso(now()) or "", by=by)


def started_by(process: str, triggers: list[Trigger]) -> list[dict[str, Any]]:
    """The triggers that start a process, and what each expects of its steps: the ``queue`` of a step that names nobody,
    ``triage`` when its first step is where a person accepts the case, and ``timed``, the steps that get the alarm's own time
    to respond ([] for all of them, None when it gives none). ``alarms`` names the only ones it starts the process for, or is
    None when it starts it for every alarm without a process of its own."""
    return [
        {
            "trigger": t.name,
            "queue": t.cfg.queue,
            "triage": t.cfg.triage,
            "timed": t.cfg.sla_from.steps if t.cfg.sla_from else None,
            "alarms": None if t.cfg.process == process else sorted(a for a, p in t.cfg.processes.items() if p == process),
        }
        for t in triggers
        if isinstance(t, RuleTrigger) and process in (t.cfg.process, *t.cfg.processes.values())
    ]


@dataclass
class Here:
    """Who there is to do a step on this node."""

    known: Callable[[str], bool]  # whether someone here holds a role, by the config
    signed_in: bool  # then people's own groups may give them a role the config doesn't have
    nobody_named: bool  # no roles and no rotas: the config can't say who there is
    stranger: Callable[[str], str | None]  # why a person's name reaches nobody
    default_queue: str
    paged: set[str] | None  # the queues with an escalation, or None when this node pages nobody
    helm: bool = True  # whether this node can ask Helm for a command

    def held(self, role: str) -> bool:
        return self.signed_in or self.nobody_named or self.known(role)


def lands(steps: list[Step], i: int, starts: list[dict[str, Any]], here: Here) -> list[str]:
    """The queues that a step naming nobody waits in, by what started the case. None when it goes to whoever accepted the
    case, or when nothing starts the process by itself: then whoever starts a case says who has it."""
    s = steps[i]
    if s.role or s.person or s.agent:
        return []
    return list(dict.fromkeys(t["queue"] or here.default_queue for t in starts if not (i and t["triage"])))


def left_to_agents(steps: list[Step]) -> list[str]:
    """The agents' steps that no person would get if the agent never did them. An alarm's own time to respond doesn't count: an
    alarm needn't have one. Asked when a person changes a process, not of steps that already run."""
    return [
        f"if {s.agent} never does {s.title or s.name!r}, no person gets it: give it a time limit and someone to go to"
        for s in steps
        if s.agent and not (s.escalate_to and s.sla)
    ]


def problems(steps: list[Step], site: StepsProcess, starts: list[dict[str, Any]], here: Here) -> list[tuple[str, str]]:
    """Why these steps can't be put to work, each with its step's name: a case would wait for no one, or an alarm would lose
    what it counts on."""
    out: list[tuple[str, str]] = []
    known, names = {s.name for s in site.steps}, {s.name for s in steps}
    out += dead_ends(steps)
    for i, s in enumerate(steps):
        said = s.title or s.name
        if s.command and not here.helm:
            out.append((s.name, f"{said!r} asks Helm for a command, and Helm isn't set up on this node"))
        if s.sla is not None and not parse_duration(s.sla):
            out.append((s.name, f"{said!r} has no time at all: give it some, or no time limit"))
        if s.role and not here.held(s.role):
            out.append((s.name, f"nobody holds {s.role!r}, so {said!r} would wait for no one"))
        for queue in lands(steps, i, starts, here):
            if not here.nobody_named and not here.known(queue) and (queue == here.default_queue or not here.signed_in):
                out.append((s.name, f"{said!r} names no one, and nobody holds {queue!r}, where it would wait: say who does it"))
        if s.escalate_to and not here.held(s.escalate_to):
            out.append((s.name, f"nobody holds {s.escalate_to!r}, who gets {said!r} when time runs out"))
        if s.person and (why := here.stranger(s.person)):
            out.append((s.name, f"{said!r} would wait for no one: {why}"))
    if site.requires_decision and steps[-1].agent:
        said = steps[-1].title or steps[-1].name
        out.append((steps[-1].name, f"a person has to say what was decided before the case closes, so {said!r} can't be last"))
    if site.requires_decision and steps[-1].branch:
        why = "one person has to say what was decided before the case closes, so the last step has to wait for every branch"
        out.append((steps[-1].name, why))
    for t in starts:
        if t["triage"] and steps[0].branch:
            out.append(
                (steps[0].name, f"{t['trigger']} opens its cases for one person to accept, so the first step has no branch")
            )
        if t["triage"] and steps[0].agent:
            out.append(
                (steps[0].name, f"{t['trigger']} opens its cases for a person to accept, so the first step can't be an agent's")
            )
        for name in t["timed"] or []:
            if name in known and name not in names:
                out.append((name, f"{t['trigger']} gives step {name!r} the alarm's own time to respond, so it has to stay"))
    return list(dict.fromkeys(out))


def warnings(steps: list[Step], starts: list[dict[str, Any]], here: Here) -> list[str]:
    """What works and may not be meant."""
    out: list[str] = []
    for i, s in enumerate(steps):
        said = s.title or s.name
        if s.branch and len({steps[k].branch for k in together(steps, i)}) == 1 and i == together(steps, i).start:
            out.append(f"{s.branch!r} is the only branch where {said!r} stands, so nothing opens at the same time as it")
        timed = any(t["timed"] is not None and (not t["timed"] or s.name in t["timed"]) for t in starts)
        if s.escalate_to and not s.sla and not timed:
            out.append(f"{said!r} has no time limit, so it never goes to {s.escalate_to!r}")
        queues = [s.role] if s.role else lands(steps, i, starts, here)
        for role in [*queues, *([s.escalate_to] if s.escalate_to else [])]:
            if here.signed_in and not here.known(role):
                out.append(f"no one here is known to hold {role!r}, so who gets {said!r} is up to who signs in")
        if here.paged is None:
            continue
        until = " until it is late" if s.sla or timed else ""
        out += [f"work waiting for {q!r} pages nobody{until}: it has no escalation" for q in queues if q not in here.paged]
        if s.person:
            out.append(f"{s.person} isn't paged for {said!r}{until}: it only shows in their work")
    return list(dict.fromkeys(out))
