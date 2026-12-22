"""Dispatch's configuration: the node, its processes, its triggers and who is in which role."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import Field

from .lattice import LatticeLink
from .oncall import OnCallConfig
from .paging import PagingConfig
from .processes import ProcessConfig
from .settings import Model, NodeConfig, load


class SlaConfig(Model):
    sweep: str = "30s"


class Config(NodeConfig):
    processes: dict[str, ProcessConfig] = Field(default_factory=dict)
    triggers: list[dict[str, Any]] = Field(default_factory=list)
    # person -> roles, until the shared sign-in supplies them
    roles: dict[str, list[str]] = Field(default_factory=dict)
    # role -> who holds it now, by the clock
    on_call: OnCallConfig = Field(default_factory=OnCallConfig)
    # who is told work is waiting; without it Dispatch pages nobody
    paging: PagingConfig | None = None
    default_queue: str = "default"
    sla: SlaConfig = Field(default_factory=SlaConfig)
    lattice: LatticeLink = Field(default_factory=LatticeLink)


def load_config(path: str | Path | None = None, **overrides: Any) -> Config:
    return load(Config, path, **overrides)
