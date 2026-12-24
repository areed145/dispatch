"""Recipient rules: who hears about one alarm, set on its own instead of in a site's setup (areed145/relay#199).

A trigger opens a case for every alarm it hears, and its process says whose queue the case goes to. A recipient rule
says otherwise for one alarm, named by its record, such as one a person made on a screen::

    PUT /api/recipients/front-door-open
    {"trigger": "sigint-alarms", "to": "owner"}

It belongs to a trigger rather than being one, so an alarm never opens two cases: the trigger still reads the event,
opens the case, joins a knock-on to its root and clears it. Only the first step that people do changes
queue, and with it who is paged.
With ``quiet`` there is no case: whoever holds the role gets one page without a sound. The trigger's ``record`` says which
field names the alarm. An alarm with a rule is heard even when the trigger's own ``when`` would leave it out, since a
person said who should hear it.

A rule is checked when it is saved, but a later setup can take its role away, and a rota can have hours that nobody covers.
An alarm is never lost to that: it opens a case where the process says. The role is looked up again when the step opens,
which can be later than the alarm: after an agent's brief, or once a knock-on's root is declined. The health check
names a rule that reaches nobody.

Rules are kept beside the setups, so sending a site's setup again leaves them.
"""

from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

from .db import Database, dumps, iso, loads, now
from .settings import Model

DDL = """
CREATE TABLE IF NOT EXISTS dispatch_recipients (
  alarm    TEXT PRIMARY KEY,
  body     TEXT,
  version  INTEGER NOT NULL,
  at       TEXT NOT NULL,
  by       TEXT NOT NULL
)
"""


class RecipientRule(Model):
    """Who hears about one alarm that a trigger hears."""

    trigger: str = Field(description="The trigger that hears the alarm")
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

    alarm: str
    version: int
    at: str
    by: str
    rule: RecipientRule


class RecipientPlan(BaseModel):
    """What saving a rule did, or would do. ``version`` is the one to send back with the next change."""

    alarm: str
    changed: bool
    version: int | None = None
    warnings: list[str] = Field(default_factory=list)


class RecipientStore:
    """Every recipient rule, by its alarm. One that was taken away leaves its version, so a new one never takes a version
    someone may still hold."""

    def __init__(self, db: Database) -> None:
        self.db = db
        db.script(DDL)

    def all(self) -> list[StoredRecipient]:
        rows = self.db.query("SELECT * FROM dispatch_recipients WHERE body IS NOT NULL ORDER BY alarm")
        return [
            StoredRecipient(alarm=r["alarm"], version=r["version"], at=r["at"], by=r["by"], rule=loads(r["body"])) for r in rows
        ]

    def put(self, alarm: str, rule: RecipientRule | None, by: str) -> int:
        """Keep a rule, or None in place of it; the new version."""
        body, at = dumps(rule.model_dump(mode="json")) if rule else None, iso(now())
        if not self.db.execute(
            "UPDATE dispatch_recipients SET body = ?, version = version + 1, at = ?, by = ? WHERE alarm = ?",
            (body, at, by, alarm),
        ):
            self.db.execute(
                "INSERT INTO dispatch_recipients (alarm, body, version, at, by) VALUES (?, ?, 1, ?, ?)", (alarm, body, at, by)
            )
        row = self.db.one("SELECT version FROM dispatch_recipients WHERE alarm = ?", (alarm,))
        assert row is not None
        return int(row["version"])
