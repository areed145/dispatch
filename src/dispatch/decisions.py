"""Decisions: what a person decided on a case, why, and what they had to go by (areed145/relay#52).

A case's outcome says how it ended. A decision says what someone chose, so that the next time the same thing goes wrong the last
answer is there to read::

    POST /cases/<id>/decisions
    {"by": "adam", "decided": "Drive out", "why": "It is 20 °F there and the power company gives no time"}

Two things ask for one. A step with ``decision`` can't be done without one, and may list the ``options`` to choose from. A
process with ``requires_decision`` can't be closed by anyone until its case has one. An alarm that clears still closes its case,
whoever is awake: then the case says who still has to say what they decided (``decision_owed_by``), and takes it closed.

Declining or merging a case in triage is a decision as well, and is kept as one without being asked for.

Decisions are only ever added. A person who changes their mind makes another one, and both stay.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, field_validator

from .db import Database, dumps, iso, loads, parse_time
from .models import Case, Step, Task
from .settings import Model

DDL = """
CREATE TABLE IF NOT EXISTS dispatch_decisions (
  id       TEXT PRIMARY KEY,
  case_id  TEXT NOT NULL REFERENCES dispatch_cases (id),
  task_id  TEXT,
  decided  TEXT NOT NULL,
  why      TEXT NOT NULL,
  options  TEXT NOT NULL,
  evidence TEXT NOT NULL,
  rule     TEXT,
  by       TEXT NOT NULL,
  at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS dispatch_decisions_case ON dispatch_decisions (case_id)
"""

MOST = 50  # pieces of evidence one decision keeps
LINE = 400  # characters of one of them


def tidy(text: str) -> str:
    """Text from another piece, as one line."""
    text = " ".join(text.split())
    return text if len(text) <= LINE else text[: LINE - 1] + "…"


class DecisionEvidence(Model):
    """One thing a decision rests on: what it said, and the record it is, by the piece that has it and its id there."""

    kind: str = Field(max_length=40, examples=["alert"])
    source: str = Field(max_length=40, examples=["sigint"])
    ref: str | None = Field(None, max_length=200)
    text: str

    @field_validator("text")
    @classmethod
    def _text(cls, v: str) -> str:
        return tidy(v)


class DecisionMade(Model):
    """What a person says they decided."""

    decided: str = Field(max_length=300, examples=["Drive out"])
    why: str = Field(
        "", max_length=4000, description="Needed, unless what was decided is one of the step's own options, and safe now"
    )
    options: list[str] = Field(default_factory=list, max_length=20, description="What else was considered")
    evidence: list[DecisionEvidence] = Field(
        default_factory=list, max_length=MOST, description="Beside the alerts, the reading and the answers the case has already"
    )

    @field_validator("decided", "why")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()


class DecisionRule(BaseModel):
    """The step of the process that offered the options, and whether what was decided is one of them."""

    process: str
    step: str
    title: str
    followed: bool


class Decision(BaseModel):
    id: str
    case_id: str
    title: str  # the case's
    process: str
    entities: list[str]
    task_id: str | None = None
    decided: str
    why: str
    options: list[str]
    evidence: list[DecisionEvidence]
    rule: DecisionRule | None = None
    by: str
    at: datetime


def followed(case: Case, task: Task | None, step: Step | None, decided: str) -> DecisionRule | None:
    """The rule a decision came under, if its step has options to choose from."""
    if task is None or step is None or step.decision is None or not step.decision.options:
        return None
    return DecisionRule(process=case.process, step=step.name, title=task.title, followed=decided in step.decision.options)


def known_evidence(case: Case, alerts: list[dict[str, Any]], tasks: list[Task]) -> list[DecisionEvidence]:
    """What the case itself has to go by: its alerts, the reading that set it off, and what agents answered on it."""
    data = case.data
    raised = data.get("_source")
    source = str((raised if isinstance(raised, dict) else {}).get("service") or "dispatch")[:40]
    out = [
        DecisionEvidence(kind="alert", source=source, ref=a["id"][:200], text=f"{a['title'] or a['id']} ({a['state']})")
        for a in alerts
    ]
    reading = data.get("reading")
    if isinstance(reading, dict) and reading.get("value") is not None:
        unit = f" {reading['unit']}" if reading.get("unit") else ""
        said = f"The reading was {reading['value']}{unit}"
        if reading.get("limit") is not None:
            said += f", {reading.get('side') or 'past'} the limit of {reading['limit']}{unit}"
        ref = case.entities[0][:200] if case.entities else None
        out.append(DecisionEvidence(kind="reading", source=source, ref=ref, text=said))
    for t in tasks:
        answer = (t.result or {}).get("answer")
        if isinstance(answer, str) and answer.strip() and str(t.assignee or t.queue).startswith("agent:"):
            ref = (t.result or {}).get("answer_id")
            agent = str(t.assignee or t.queue).removeprefix("agent:")
            out.append(DecisionEvidence(kind="answer", source=agent[:40], ref=str(ref)[:200] if ref else t.id, text=answer))
    return out


def _decision(r: dict[str, Any]) -> Decision:
    parsed = {k: loads(r[k]) if r[k] else None for k in ("options", "evidence", "rule", "entities")}
    return Decision.model_validate(r | parsed | {"at": parse_time(r["at"])})


class DecisionStore:
    """Every decision. Nothing changes or removes one."""

    def __init__(self, db: Database) -> None:
        self.db = db
        db.script(DDL)

    def add(self, d: Decision) -> None:
        self.db.execute(
            "INSERT INTO dispatch_decisions (id, case_id, task_id, decided, why, options, evidence, rule, by, at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                d.id,
                d.case_id,
                d.task_id,
                d.decided,
                d.why,
                dumps(d.options),
                dumps([e.model_dump() for e in d.evidence]),
                dumps(d.rule.model_dump()) if d.rule else None,
                d.by,
                iso(d.at),
            ),
        )

    def of(self, case_id: str) -> list[Decision]:
        """A case's decisions, in the order they were made."""
        return self.find(case_id=case_id, limit=1000)[::-1]

    def find(
        self, *, entity: str | None = None, case_id: str | None = None, process: str | None = None, limit: int = 100
    ) -> list[Decision]:
        """Decisions, newest first: all, or those on one case, by one process, or on cases about an entity or that hold an alert
        about it."""
        sql = (
            "SELECT d.*, c.title, c.process, c.entities FROM dispatch_decisions d JOIN dispatch_cases c ON c.id = d.case_id "
            "WHERE 1=1"
        )
        args: list[Any] = []
        if case_id:
            sql += " AND d.case_id = ?"
            args.append(case_id)
        if process:
            sql += " AND c.process = ?"
            args.append(process)
        if entity:
            sql += " AND (c.entities LIKE ? OR c.id IN (SELECT case_id FROM dispatch_alerts WHERE entities LIKE ?))"
            args += [f'%"{entity}"%'] * 2
        rows = self.db.query(sql + " ORDER BY d.at DESC, d.id DESC LIMIT ?", (*args, limit))
        return [_decision(r) for r in rows]
