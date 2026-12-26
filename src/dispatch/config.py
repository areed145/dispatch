"""Dispatch's configuration: the node, its processes, its triggers and who is in which role."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import Field, field_validator

from .handover import HandoverConfig
from .helm import HelmLink
from .lattice import LatticeLink
from .oncall import OnCallConfig
from .paging import PagingConfig
from .processes import ProcessConfig
from .retrospectives import RetrospectiveRule
from .settings import HttpConfig, Model, NodeConfig, load
from .signin import Caller, SignInConfig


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
    # the OpenID Connect provider people sign in with; without it, names in requests are taken as given
    sign_in: SignInConfig | None = None
    processes: dict[str, ProcessConfig] = Field(default_factory=dict)
    triggers: list[dict[str, Any]] = Field(default_factory=list)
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
    # where the commands that wait on someone are; without it a handover holds none
    helm: HelmLink = Field(default_factory=HelmLink)
    # which cases ask whoever worked them to look back once they are over; none without it
    retrospectives: RetrospectiveRule = Field(default_factory=RetrospectiveRule)


def load_config(path: str | Path | None = None, **overrides: Any) -> Config:
    return load(Config, path, **overrides)
