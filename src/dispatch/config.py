"""Dispatch's configuration: the node, its processes, its triggers and who is in which role."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import Field, field_validator, model_validator

from .badge import BadgeLink
from .handover import HandoverConfig
from .helm import HelmLink
from .lattice import LatticeLink
from .notes import NotesConfig
from .oncall import OnCallConfig
from .paging import PagingConfig
from .processes import BUILTIN, ProcessConfig
from .retrospectives import RetrospectiveRule
from .routines import Routine
from .second_person import SecondPersonConfig
from .settings import HttpConfig, Model, NodeConfig, load
from .shelf import DeferralConfig, ShelvingConfig
from .sigint import SigintLink
from .signin import Caller, SignInConfig
from .sites import HubLink, SiteLink
from .visits import VisitsConfig


class SlaConfig(Model):
    sweep: str = "30s"


class Http(HttpConfig):
    # services and agents, and any person without a sign-in, each with a token of its own
    callers: list[Caller] = Field(default_factory=list)

    @field_validator("callers")
    @classmethod
    def _one_each(cls, v: list[Caller]) -> list[Caller]:
        for what, seen in (("names", [c.name for c in v]), ("tokens", [c.token for c in v if c.token])):
            if len(seen) != len(set(seen)):
                raise ValueError(f"two callers have the same {what[:-1]}")
        return v


class Config(NodeConfig):
    http: Http = Field(default_factory=Http)

    @model_validator(mode="after")
    def _practice(self) -> Config:
        real = {*self.roles, *(p for shifts in self.on_call.rotas.values() for s in shifts for p in s.people)}
        for c in self.http.callers:
            if c.exercises and (self.site in c.exercises or c.name in real):
                what = f"{self.site} is this node's own site" if self.site in c.exercises else "this file gives them a role"
                raise ValueError(f"{c.name} is for exercises, and {what}, which is real")
        return self
    # the OpenID Connect provider people sign in with; without it, names in requests are taken as given
    sign_in: SignInConfig | None = None
    processes: dict[str, ProcessConfig] = Field(default_factory=dict)
    triggers: list[dict[str, Any]] = Field(default_factory=list)
    # what starts by the clock; nothing without it
    routines: dict[str, Routine] = Field(default_factory=dict)
    # person -> roles: who is paged, and what waits for people who don't come through sign_in
    roles: dict[str, list[str]] = Field(default_factory=dict)
    # role -> who holds it now, by the clock
    on_call: OnCallConfig = Field(default_factory=OnCallConfig)
    # who is told work is waiting; without it Dispatch pages nobody
    paging: PagingConfig | None = None
    default_queue: str = "default"
    sla: SlaConfig = Field(default_factory=SlaConfig)
    lattice: LatticeLink = Field(default_factory=LatticeLink)
    # how long an offered handover may wait, and who hears when it waited too long
    handover: HandoverConfig = Field(default_factory=HandoverConfig)
    # when its reminders wait for the morning
    notes: NotesConfig = Field(default_factory=NotesConfig)
    # what it takes two people to put out of service; nothing without it
    second_person: SecondPersonConfig = Field(default_factory=SecondPersonConfig)
    # how long an alarm may be shelved, and which never are
    shelving: ShelvingConfig = Field(default_factory=ShelvingConfig)
    # how long a repair may be deferred, and who may
    deferral: DeferralConfig = Field(default_factory=DeferralConfig)
    # who works a check-in that somebody out at a place missed; without it nobody records where they are
    visits: VisitsConfig | None = None
    # where the commands that wait on someone are; without it a handover holds none
    helm: HelmLink = Field(default_factory=HelmLink)
    # who says whether what a case took down is back; without it a case closes when its alarm clears
    sigint: SigintLink = Field(default_factory=SigintLink)
    # who acts at the sites it names, and who is switched off; without it a setup's names are taken as given
    badge: BadgeLink = Field(default_factory=BadgeLink)
    # which cases ask whoever worked them to look back once they are over; none without it
    retrospectives: RetrospectiveRule = Field(default_factory=RetrospectiveRule)
    # at a hub: the sites whose own Dispatch works their cases; this one keeps copies
    sites: dict[str, SiteLink] = Field(default_factory=dict)
    # at a site: the hub that keeps those copies
    hub: HubLink | None = None

    @model_validator(mode="after")
    def _other_sites(self) -> Config:
        if self.site in self.sites or (self.hub and self.hub.site == self.site):
            raise ValueError(f"sites and hub name other sites than this node's own, {self.site!r}")
        if self.hub and self.hub.site in self.sites:
            raise ValueError(f"{self.hub.site!r} can't be this node's hub and one of its sites")
        return self

    @model_validator(mode="after")
    def _one_accepts(self) -> Config:
        """A site's setup is checked the same way (setups.check)."""
        for t in (t for t in self.triggers if t.get("triage")):
            for name in (t.get("process"), *(t.get("processes") or {}).values()):
                steps = self.processes[name].options.get("steps") if name in self.processes else None
                if steps and isinstance(steps[0], dict) and steps[0].get("branch"):
                    who = f"trigger {t.get('name')!r} has one person accept its cases"
                    raise ValueError(f"{who}, so {name!r} can't begin with a branch")
        return self

    @model_validator(mode="after")
    def _missed(self) -> Config:
        if self.visits and self.visits.process not in {*self.processes, *BUILTIN}:
            raise ValueError(f"visits start process {self.visits.process!r}, which isn't here")
        for name, r in self.routines.items():
            if r.process not in {*self.processes, *BUILTIN}:
                raise ValueError(f"routine {name!r} starts process {r.process!r}, which isn't here")
        return self


def load_config(path: str | Path | None = None, **overrides: Any) -> Config:
    return load(Config, path, **overrides)
