"""Rule changes: what a person changed about the standing rules, the page rules and triggers that the config file or a
site's setup brings (areed145/dispatch#68).

A standing rule tells people something, or opens a case, about an event. It was only in a file, so whoever it paged could
neither see it nor stop it. ``GET /api/standing-rules`` lists them all, and a rule change says otherwise for one::

    PUT /api/standing-rules/page:door-opened?version=0
    {"on": false}

A page rule can be turned off, sent to another role, made quiet or given other words. A trigger can only be turned off or
on: whose queue its case goes to is its process's to say, or a recipient rule's (:mod:`dispatch.recipients`).

A rule that is off still reads its events. What it opened before is still answered or cleared, and turning it on again
starts from now rather than from everything it missed.

Changes are kept beside the setups, so sending a site's setup again leaves them. One goes with its rule: a rule of the same
name that another site brings later starts as that site has it. The rule as the site has it is never
written over, and taking the change away goes back to it.
"""

from __future__ import annotations

import logging
import re
from string import Formatter
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from .db import Database, dumps, iso, loads, now
from .second_person import Weakened
from .settings import Model

log = logging.getLogger("dispatch.rules")

DDL = """
CREATE TABLE IF NOT EXISTS dispatch_rule_changes (
  rule     TEXT PRIMARY KEY,
  site     TEXT,
  body     TEXT,
  version  INTEGER NOT NULL,
  at       TEXT NOT NULL,
  by       TEXT NOT NULL
)
"""

Kind = Literal["page", "trigger"]
WORDS = ("to", "quiet", "title", "message")  # what a change may say about a page rule, besides whether it is on

FIELD = re.compile(r"^(title|thing|site|kind|time|data(\[[^\[\]{}]+\])+)$")


def rule_id(kind: str, name: str) -> str:
    """Page rules and triggers are named apart, so one of each may share a name."""
    return f"{kind}:{name}"


def _plain(template: str) -> None:
    """Refuse words that would fail on a page, or that reach further than the event: only ``{title}``, ``{thing}`` and such, or
    ``{data[a][b]}``."""
    try:
        parts = list(Formatter().parse(template))
    except ValueError as e:
        raise ValueError(f"the words don't read as a template ({e}): write {{{{ or }}}} for a brace") from e
    for _, field, spec, conversion in parts:
        if field is not None and (spec or conversion or not FIELD.match(field)):
            can = "{title}, {thing}, {site}, {kind}, {time} or {data[...]}"
            raise ValueError(f"a page can't say {{{field}}}, only {can}")


class RuleChange(Model):
    """What a person says about a standing rule. What is left out stays as the site has it."""

    on: bool = Field(True, description="Whether it tells anyone or opens anything")
    to: str | None = Field(None, min_length=1, description="The role to page, for a page rule")
    quiet: bool | None = Field(None, description="One page without a sound, for a page rule")
    title: str | None = Field(None, min_length=1, description="What the page says, for a page rule")
    message: str | None = Field(None, description="The line under the title, for a page rule")

    @field_validator("to")
    @classmethod
    def _people(cls, v: str | None) -> str | None:
        if v and v.startswith("agent:"):
            raise ValueError("to must be a role that people hold, not an agent")
        return v

    @field_validator("title", "message")
    @classmethod
    def _template(cls, v: str | None) -> str | None:
        if v is not None:
            _plain(v)
        return v

    def said(self) -> dict[str, Any]:
        """What it changes about a page rule."""
        return {k: v for k in WORDS if (v := getattr(self, k)) is not None}


class KeptChange(BaseModel):
    """A rule change as it is kept: ``change`` is None once it was taken away, or when it doesn't load (``unread``)."""

    rule: str
    site: str | None = None  # whose rule it was, None for the config file's
    unread: bool = False
    version: int
    at: str
    by: str
    change: RuleChange | None


class StandingRule(BaseModel):
    """A page rule or a trigger as a person sees it."""

    id: str
    kind: Kind
    name: str
    site: str | None = Field(description="The site whose setup brings it; null when it is the config file's")
    match: list[str] = Field(description="The subjects that start it")
    when: list[dict[str, Any]] = Field(description="The fields an event must have, for each of match")
    on: bool
    to: str | None = Field(description="The role that hears; null when it is whoever has the case")
    person: str | None = Field(None, description="The one person that hears, when a process names one")
    named: str | None = Field(None, description="The event's field that names who hears; `to` hears when it names nobody here")
    quiet: bool
    title: str
    message: str
    process: str | None = Field(None, description="The process a trigger starts")
    alarms: dict[str, dict[str, Any]] = Field(
        default_factory=dict, description="The alarms with a process of their own: which, and whose queue its first step goes to"
    )
    areas: list[dict[str, str]] = Field(
        default_factory=list, description="The places whose alarms go to a role of their own: which, and the role"
    )
    own: dict[str, Any] = Field(description="What it says without the change")
    can: list[str] = Field(description="What a change may say about it")
    change: RuleChange | None
    unread: bool = Field(False, description="A change is kept that this release can't read, so it isn't used")
    version: int = Field(description="The version to send back with a change; 0 when nobody ever changed it")
    at: str | None
    by: str | None
    note: str | None = Field(None, description="Why part of the change isn't used")
    second_person: bool = Field(False, description="Whether it takes two people to turn off, hush or send elsewhere")
    longest: str | None = Field(None, description="How long two people may turn it off or hush it for")
    weakened: Weakened | None = Field(None, description="Who turned it off or made it quiet, why and until when")


class RulePlan(BaseModel):
    """What a change did, or would do."""

    changed: bool
    rule: StandingRule
    warnings: list[str] = Field(default_factory=list)


class RuleChanges:
    """Every rule change, by its rule. One that was taken away leaves its version, so a new one never takes a version
    someone may still hold."""

    def __init__(self, db: Database) -> None:
        self.db = db
        db.script(DDL)

    @staticmethod
    def _kept(r: dict[str, Any]) -> KeptChange:
        change, unread = None, False
        try:
            change = RuleChange.model_validate(loads(r["body"])) if r["body"] else None
        except ValueError as e:  # kept by another release, say: the rule as the site has it is better than none
            log.error("the change to %s doesn't load, so it isn't used: %s", r["rule"], e)
            unread = True
        return KeptChange(
            rule=r["rule"], site=r["site"], version=r["version"], at=r["at"], by=r["by"], change=change, unread=unread
        )

    def all(self) -> dict[str, KeptChange]:
        return {r["rule"]: self._kept(r) for r in self.db.query("SELECT * FROM dispatch_rule_changes ORDER BY rule")}

    def get(self, rule: str) -> KeptChange | None:
        r = self.db.one("SELECT * FROM dispatch_rule_changes WHERE rule = ?", (rule,))
        return self._kept(r) if r else None

    def put(self, rule: str, change: RuleChange | None, by: str, site: str | None) -> None:
        """Keep a change to ``site``'s rule, or None in place of it."""
        body, at = dumps(change.model_dump(mode="json", exclude_none=True)) if change else None, iso(now())
        if not self.db.execute(
            "UPDATE dispatch_rule_changes SET site = ?, body = ?, version = version + 1, at = ?, by = ? WHERE rule = ?",
            (site, body, at, by, rule),
        ):
            self.db.execute(
                "INSERT INTO dispatch_rule_changes (rule, site, body, version, at, by) VALUES (?, ?, ?, 1, ?, ?)",
                (rule, site, body, at, by),
            )
