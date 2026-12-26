"""Retrospectives: what a person learned from a big case once it is over, so that the next one like it goes better
(areed145/relay#59).

Most cases end and that is all. A big one asks whoever worked it to look back, without blame: Dispatch writes down what happened,
and the person adds why, and the lesson, which is what to do or check first the next time::

    POST /cases/<id>/retrospective
    {"by": "adam", "why": "The breaker tripped", "lesson": "Check the garage breaker first", "follow_ups": ["Label the breakers"]}

Which cases are big is the retrospective rule's to say (:class:`RetrospectiveRule`), in the config file under ``retrospectives``.
A person can change it on a screen, which is kept here beside the file. Without one, no case asks.

The case closes when it is over, as any other. It keeps the name of who is asked in ``retrospective_owed_by`` until they have
written one or said that it isn't needed. A person can write one for any other case that has ended, too.

Dispatch keeps the retrospective, because it is work on a case. Seer reads it and remembers the lesson. Each follow-up is a
case of its own.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

from .db import Database, dumps, iso, loads, now, parse_time
from .models import Case, CaseState, Priority
from .settings import Model, parse_duration

log = logging.getLogger("dispatch.retrospectives")

DDL = """
CREATE TABLE IF NOT EXISTS dispatch_retrospectives (
  id      TEXT PRIMARY KEY,
  case_id TEXT NOT NULL REFERENCES dispatch_cases (id),
  body    TEXT,
  by      TEXT NOT NULL,
  at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS dispatch_retrospectives_case ON dispatch_retrospectives (case_id);
CREATE TABLE IF NOT EXISTS dispatch_retrospective_rule (
  one     INTEGER PRIMARY KEY,
  body    TEXT,
  version INTEGER NOT NULL,
  at      TEXT NOT NULL,
  by      TEXT NOT NULL
)
"""


def span(t: timedelta) -> str:
    """How long, in words: ``4 min``, ``5 h 10 min``, ``2 d 3 h``."""
    minutes = max(0, round(t.total_seconds() / 60))
    if minutes < 1:
        return "less than a minute"
    days, hours, minutes = minutes // 1440, minutes // 60 % 24, minutes % 60
    parts = [(days, "d"), (hours, "h"), (0 if days else minutes, "min")]
    return " ".join(f"{n} {unit}" for n, unit in parts if n)


class RetrospectiveRule(Model):
    """Which cases are big. Any one of the three makes one so. With none of them, no case is."""

    priority: Priority | None = Field(None, description="A case at this priority or above, that lasted at least `lasted`")
    lasted: str | None = Field(None, description="How long it had to be open, such as `1h`; however short when left out")
    alerts: int | None = Field(None, ge=2, le=1000, description="A case that held at least this many alerts")
    unconfirmed: bool = Field(False, description="A case with a command that Helm never saw take effect")

    @field_validator("lasted")
    @classmethod
    def _lasted(cls, v: str | None) -> str | None:
        if v is not None:
            parse_duration(v)
        return v

    @model_validator(mode="after")
    def _both(self) -> RetrospectiveRule:
        if self.lasted is not None and self.priority is None:
            raise ValueError("lasted is about the cases at a priority or above: say which priority")
        return self

    @property
    def on(self) -> bool:
        return self != RetrospectiveRule()

    def because(self, case: Case, alerts: int, unconfirmed: int, ended: datetime) -> list[str]:
        """Why a case is big, in words; empty when it isn't."""
        out = []
        if self.priority and case.priority.rank <= self.priority.rank:
            took = ended - case.opened
            if self.lasted is None:
                out.append(f"it was {case.priority.value} priority")
            elif took >= parse_duration(self.lasted):
                out.append(f"it was {case.priority.value} priority and lasted {span(took)}")
        if self.alerts and alerts >= self.alerts:
            out.append(f"it held {alerts} alerts")
        if self.unconfirmed and unconfirmed:
            out.append("a command wasn't seen to work")
        return out


class RuleSeen(BaseModel):
    """The retrospective rule as a person sees it."""

    rule: RetrospectiveRule
    own: RetrospectiveRule = Field(description="What the config file says")
    changed: bool = Field(description="Whether a person said otherwise on a screen")
    version: int = Field(description="The version to send back with a change; 0 when nobody ever changed it")
    at: str | None = None
    by: str | None = None


class RetrospectiveWritten(Model):
    """What a person adds to what Dispatch already knows about a case."""

    lesson: str = Field(min_length=1, max_length=2000, description="What to do or check first the next time")
    why: str = Field("", max_length=4000, description="What made it happen, as far as anyone knows")
    follow_ups: list[str] = Field(default_factory=list, max_length=10, description="What is left to do: each becomes a case")

    @field_validator("lesson", "why", mode="before")
    @classmethod
    def _strip(cls, v: Any) -> Any:
        return v.strip() if isinstance(v, str) else v

    @field_validator("follow_ups")
    @classmethod
    def _follow_ups(cls, v: list[str]) -> list[str]:
        v = list(dict.fromkeys(x for f in v if (x := " ".join(f.split()))))
        if any(len(x) > 200 for x in v):
            raise ValueError("a follow-up is a title of at most 200 characters")
        return v


class Fact(BaseModel):
    at: datetime | None = None
    text: str


class FollowUp(BaseModel):
    title: str
    case_id: str


class Retrospective(BaseModel):
    id: str
    case_id: str
    title: str  # the case's
    process: str
    alarm: str | None = Field(None, description="The alarm record that opened the case, which says what is the same kind of case")
    entities: list[str]
    because: list[str] = Field(description="Why the case was big; empty when a person wrote one anyway")
    facts: list[Fact]
    why: str
    lesson: str
    follow_ups: list[FollowUp]
    by: str
    at: datetime


def alarm_of(case: Case) -> str | None:
    record = case.data.get("record")
    return record if isinstance(record, str) and record else None


class RetrospectiveStore:
    """Every retrospective. One that is written again is kept beside the first, and the newest counts. A row without a body says
    that a person didn't think the case needed one."""

    def __init__(self, db: Database) -> None:
        self.db = db
        db.script(DDL)

    def add(self, r: Retrospective) -> None:
        self._put(r.id, r.case_id, dumps(r.model_dump(mode="json")), r.by, r.at)

    def skip(self, id: str, case_id: str, by: str) -> None:
        self._put(id, case_id, None, by, now())

    def _put(self, id: str, case_id: str, body: str | None, by: str, at: datetime) -> None:
        sql = "INSERT INTO dispatch_retrospectives (id, case_id, body, by, at) VALUES (?, ?, ?, ?, ?)"
        self.db.execute(sql, (id, case_id, body, by, iso(at)))

    def answered(self, case_id: str) -> bool:
        """Whether a person has written one for a case, or said that it needs none."""
        return self.db.one("SELECT id FROM dispatch_retrospectives WHERE case_id = ? LIMIT 1", (case_id,)) is not None

    def of(self, case_id: str) -> Retrospective | None:
        return next(iter(self.find(case_id=case_id)), None)

    def find(
        self, *, case_id: str | None = None, entity: str | None = None, process: str | None = None, limit: int = 100
    ) -> list[Retrospective]:
        """The newest of each case, newest first: all, or those on one case, by one process, or on cases about an entity or that
        hold an alert about it."""
        sql = (
            "SELECT r.body FROM dispatch_retrospectives r JOIN dispatch_cases c ON c.id = r.case_id WHERE r.body IS NOT NULL "
            "AND NOT EXISTS (SELECT 1 FROM dispatch_retrospectives n WHERE n.case_id = r.case_id AND n.body IS NOT NULL "
            "AND (n.at > r.at OR (n.at = r.at AND n.id > r.id)))"
        )
        args: list[Any] = []
        if case_id:
            sql += " AND r.case_id = ?"
            args.append(case_id)
        if process:
            sql += " AND c.process = ?"
            args.append(process)
        if entity:
            sql += " AND (c.entities LIKE ? OR c.id IN (SELECT case_id FROM dispatch_alerts WHERE entities LIKE ?))"
            args += [f'%"{entity}"%'] * 2
        rows = self.db.query(sql + " ORDER BY r.at DESC, r.id DESC LIMIT ?", (*args, limit))
        return [Retrospective.model_validate(loads(r["body"])) for r in rows]

    # -- the rule, as a person changed it --
    def rule(self, own: RetrospectiveRule) -> RuleSeen:
        r = self.db.one("SELECT * FROM dispatch_retrospective_rule WHERE one = 1")
        if r is None:
            return RuleSeen(rule=own, own=own, changed=False, version=0)
        said = None
        try:
            said = RetrospectiveRule.model_validate(loads(r["body"])) if r["body"] else None
        except ValueError as e:  # kept by another release, say: a case has to close all the same
            log.error("the changed retrospective rule doesn't load, so the config file's is used: %s", e)
        return RuleSeen(rule=said or own, own=own, changed=said is not None, version=r["version"], at=r["at"], by=r["by"])

    def set_rule(self, rule: RetrospectiveRule | None, by: str) -> None:
        """Keep a person's rule in place of the file's, or None to go back to that."""
        body, at = dumps(rule.model_dump(mode="json")) if rule else None, iso(now())
        sql = "UPDATE dispatch_retrospective_rule SET body = ?, version = version + 1, at = ?, by = ? WHERE one = 1"
        if not self.db.execute(sql, (body, at, by)):
            sql = "INSERT INTO dispatch_retrospective_rule (one, body, version, at, by) VALUES (1, ?, 1, ?, ?)"
            self.db.execute(sql, (body, at, by))


def facts(
    case: Case, alerts: list[dict[str, Any]], late: list[str], decisions: list[tuple[datetime, str]], accepted_by: str | None,
    unconfirmed: list[dict[str, Any]],
) -> list[Fact]:  # fmt: skip
    """What happened, from what the case itself holds, in order."""
    reading = case.data.get("reading")
    first = case.title
    if isinstance(reading, dict) and reading.get("value") is not None:
        first += f" ({reading['value']}{' ' + str(reading['unit']) if reading.get('unit') else ''})"
    out = [Fact(at=case.opened, text=first)]
    if case.accepted:
        out.append(
            Fact(at=case.accepted, text=f"{accepted_by or 'Someone'} accepted it after {span(case.accepted - case.opened)}")
        )
    joined = [a for a in alerts if a["joined"] not in (None, "opened")]
    if joined:
        names = list(dict.fromkeys(str(a["title"] or a["id"]) for a in joined))
        more = f" and {len(names) - 3} more" if len(names) > 3 else ""
        said = f"{len(joined)} more alert{'s' if len(joined) > 1 else ''} joined it: {', '.join(names[:3])}{more}"
        out.append(Fact(at=parse_time(joined[0]["at"]), text=said))
    out += [Fact(at=at, text=text) for at, text in decisions]
    out += [Fact(at=parse_time(c.get("at")), text=f"A command wasn't seen to work: {c.get('action') or c.get('id')}")
            for c in unconfirmed]  # fmt: skip
    out.sort(key=lambda f: f.at or case.opened)
    after = [f for f in out if case.closed and f.at and f.at > case.closed]
    out = out[: len(out) - len(after)]
    if case.triage and case.accepted is None:
        out.append(Fact(text="Nobody accepted it"))
    out += [Fact(text=f"This step ran late: {title}") for title in late]
    if case.closed:
        how = f": {case.outcome}" if case.outcome else ""
        ended = "It was over" if case.state is CaseState.CLOSED else "It was cancelled"
        out.append(Fact(at=case.closed, text=f"{ended} after {span(case.closed - case.opened)}{how}"))
    return out + after
