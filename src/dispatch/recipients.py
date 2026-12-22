"""Recipient rules: who hears about one alarm, set on its own instead of in a site's setup (areed145/relay#199).

A trigger opens a case for every alarm it hears, and its process says whose queue the case goes to. A recipient rule
says otherwise for the events that fit it, such as one alarm a person made on a screen::

    PUT /api/recipients/front-door-open
    {"trigger": "sigint-alarms", "when": {"data.record": "front-door-open"}, "to": "owner"}

It belongs to a trigger rather than being one, so an alarm never opens two cases: the trigger still reads the event,
opens the case, joins a knock-on to its root and clears it. Only the first step's queue changes, and with it who is paged.
With ``quiet`` there is no case: whoever holds the role gets one page without a sound. An event that fits a rule is
heard even when the trigger's own ``when`` would leave it out, since a person said who should hear it.

Rules are kept beside the setups, so sending a site's setup again leaves them.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, field_validator

from .db import Database, dumps, iso, loads, now
from .settings import Model

DDL = """
CREATE TABLE IF NOT EXISTS dispatch_recipients (
  seq      {serial},
  name     TEXT NOT NULL UNIQUE,
  body     TEXT NOT NULL,
  version  INTEGER NOT NULL,
  at       TEXT NOT NULL,
  by       TEXT NOT NULL
)
"""


class RecipientRule(Model):
    """Who hears about the events of one trigger that fit ``when``."""

    trigger: str = Field(description="The trigger that hears the event")
    when: dict[str, Any] = Field(min_length=1, description="Which of its events: every path equals the value (a list: any)")
    to: str = Field(min_length=1, description="The role whose queue it goes to, and so who is paged")
    quiet: bool = Field(False, description="One page without a sound, and no case")

    @field_validator("to")
    @classmethod
    def _people(cls, v: str) -> str:
        if v.startswith("agent:"):
            raise ValueError("to must be a role that people hold, not an agent")
        return v


class StoredRecipient(BaseModel):
    """A recipient rule as it is kept."""

    name: str
    version: int
    at: str
    by: str
    rule: RecipientRule


class RecipientPlan(BaseModel):
    """What saving a rule did, or would do. ``version`` is the one to send back with the next change."""

    name: str
    changed: bool
    version: int | None = None
    warnings: list[str] = Field(default_factory=list)


class RecipientStore:
    """Every recipient rule, oldest first."""

    def __init__(self, db: Database) -> None:
        self.db = db
        db.script(DDL)

    def all(self) -> list[StoredRecipient]:
        rows = self.db.query("SELECT * FROM dispatch_recipients ORDER BY seq")
        return [
            StoredRecipient(name=r["name"], version=r["version"], at=r["at"], by=r["by"], rule=loads(r["body"])) for r in rows
        ]

    def put(self, name: str, rule: RecipientRule, version: int, by: str) -> None:
        body, at = dumps(rule.model_dump(mode="json")), iso(now())
        if version > 1:
            self.db.execute(
                "UPDATE dispatch_recipients SET body = ?, version = ?, at = ?, by = ? WHERE name = ?",
                (body, version, at, by, name),
            )
        else:
            self.db.execute(
                "INSERT INTO dispatch_recipients (name, body, version, at, by) VALUES (?, ?, 1, ?, ?)", (name, body, at, by)
            )

    def remove(self, name: str) -> None:
        self.db.execute("DELETE FROM dispatch_recipients WHERE name = ?", (name,))
