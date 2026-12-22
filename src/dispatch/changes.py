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

from collections.abc import Callable
from datetime import timedelta
from enum import StrEnum
from typing import Any

from jsonschema import Draft202012Validator, SchemaError
from pydantic import BaseModel, Field, field_validator

from .db import Database, dumps, iso, loads, now
from .models import Step
from .processes import StepsProcess
from .settings import TOKEN, Model, parse_duration
from .triggers import RuleTrigger, Trigger

MOST_STEPS = 30
LONGEST_TITLE = 200
LONGEST = timedelta(days=366)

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
            if len(s.title) > LONGEST_TITLE:
                raise ValueError(f"the title of {s.name!r} is longer than {LONGEST_TITLE} characters")
            if sum(bool(x) for x in (s.role, s.person, s.agent)) > 1:
                raise ValueError(f"step {s.name!r} goes to one of a role, a person or an agent, not to more")
            if s.sla is not None and parse_duration(s.sla) > LONGEST:
                raise ValueError(f"step {s.name!r} has more than a year")
            if s.form is not None:
                try:
                    Draft202012Validator.check_schema(s.form)
                except SchemaError as e:
                    raise ValueError(f"the form of {s.name!r} isn't a JSON Schema: {e.message}") from e
        return steps

    def plain(self) -> list[dict[str, Any]]:
        return plain(self.steps)


def plain(steps: list[Step]) -> list[dict[str, Any]]:
    """Steps as they are kept and compared: what isn't said is left out."""
    return [{k: v for k, v in s.model_dump(mode="json", exclude_none=True).items() if v != ""} for s in steps]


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
    """The triggers that start a process, and what each expects of its steps: ``triage`` when its first step is where a
    person accepts the case, and ``timed``, the steps that get the alarm's own time to respond ([] for all of them, None when
    it gives none)."""
    return [
        {"trigger": t.name, "triage": t.cfg.triage, "timed": t.cfg.sla_from.steps if t.cfg.sla_from else None}
        for t in triggers
        if isinstance(t, RuleTrigger) and t.cfg.process == process
    ]


def problems(
    steps: list[Step],
    site: StepsProcess,
    starts: list[dict[str, Any]],
    held: Callable[[str], bool],
    stranger: Callable[[str], str | None],
) -> list[str]:
    """Why these steps can't be put to work: a case would wait for no one, or an alarm would lose what it counts on."""
    out: list[str] = []
    known, names = {s.name for s in site.steps}, {s.name for s in steps}
    for s in steps:
        said = s.title or s.name
        if s.name not in known and not TOKEN.match(s.name):
            out.append(f"the name of step {s.name!r} must be lowercase letters, digits, '-' or '_'")
        if s.sla is not None and not parse_duration(s.sla):
            out.append(f"{said!r} has no time at all: give it some, or no time limit")
        if s.role and not held(s.role):
            out.append(f"nobody holds {s.role!r}, so {said!r} would wait for no one")
        if s.escalate_to and not held(s.escalate_to):
            out.append(f"nobody holds {s.escalate_to!r}, who gets {said!r} when time runs out")
        if s.person and (why := stranger(s.person)):
            out.append(f"{said!r} would wait for no one: {why}")
    for t in starts:
        if t["triage"] and steps[0].agent:
            out.append(f"{t['trigger']} opens its cases for a person to accept, so the first step can't be an agent's")
        for name in t["timed"] or []:
            if name in known and name not in names:
                out.append(f"{t['trigger']} gives step {name!r} the alarm's own time to respond, so it has to stay")
    return list(dict.fromkeys(out))


def warnings(steps: list[Step], starts: list[dict[str, Any]], paged: set[str] | None) -> list[str]:
    """What works and may not be meant. ``paged`` are the queues with an escalation; None when this node pages nobody."""
    out: list[str] = []
    for s in steps:
        said = s.title or s.name
        timed = any(t["timed"] is not None and (not t["timed"] or s.name in t["timed"]) for t in starts)
        if s.escalate_to and not s.sla and not timed:
            out.append(f"{said!r} has no time limit, so it never goes to {s.escalate_to!r}")
        if paged is not None and s.role and s.role not in paged:
            out.append(f"work waiting for {s.role!r} pages nobody: it has no escalation")
    return list(dict.fromkeys(out))
