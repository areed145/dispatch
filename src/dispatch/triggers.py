"""Triggers: rules that subscribe to subjects on Relay and start or update cases.

A trigger type is a plug-in in the ``dispatch.triggers`` entry-point group. Dispatch ships ``rule``: open a case on one
pattern, send it a message on another, and deduplicate so ten alerts on one compressor become one case, not ten.
Every rule lives in configuration; nothing about Sigint, Lattice or Home Assistant is in code.

    triggers:
      - name: sigint-alerts
        open: "sigint.*.alert.opened"
        close: "sigint.*.alert.closed"        # sends the message "cleared" to the matching case
        process: queue_item
        title: "Triage {data[monitor]} ({data[severity]})"
        priority: {field: "data.severity", map: {critical: urgent, warning: high}}
        when: {data.class: alarm}             # only events whose fields match open cases (a list: any of them)
        triage: true                          # the case starts in triage: accept, decline or merge
        feedback: data.alert_id               # the source's own id for what started it, sent back with the triage

A triaged case publishes ``work.<site>.case.triaged`` with the decision, a label for the source (``true`` when
accepted, ``false`` when declined, ``consequential`` when merged into another case) and the ``source`` it came from:
the trigger, the event's kind and id, and the ``feedback`` ref. The source (Sigint) learns from it; Dispatch never
calls it.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Protocol

from pydantic import BaseModel, ConfigDict, Field
from relay import Envelope
from relay.subjects import check_pattern

from .models import Priority
from .plugins import load

if TYPE_CHECKING:
    from .service import DispatchService

log = logging.getLogger("dispatch.triggers")


class Trigger(Protocol):
    name: str

    def patterns(self) -> list[str]: ...
    async def handle(self, env: Envelope, svc: DispatchService) -> None: ...


class PriorityRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: str
    map: dict[str, Priority] = Field(default_factory=dict)
    default: Priority = Priority.NORMAL


class RuleConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    type: str = "rule"
    open: str
    close: str | None = None
    message: str = "cleared"
    process: str = "queue_item"
    title: str = "{kind} at {site}"
    queue: str | None = None
    key: list[str] = Field(default_factory=lambda: ["entities", "kind"])
    priority: PriorityRule | Priority = Priority.NORMAL
    when: dict[str, Any] = Field(default_factory=dict)
    triage: bool = False
    feedback: str | None = None


def lookup(env: Envelope, path: str) -> Any:
    """``kind``, ``site``, ``entities``, ``subject`` or ``data.a.b`` from an envelope."""
    root: Any = {
        "kind": env.kind,
        "site": env.source.site,
        "service": env.source.service,
        "entities": env.entities,
        "subject": str(env.subject),
        "data": env.data,
        "correlation": env.correlation,
    }
    for part in path.split("."):
        root = root.get(part) if isinstance(root, dict) else None
    return root


class _Safe(dict[str, Any]):
    def __missing__(self, key: str) -> str:
        return "?"


class RuleTrigger:
    type = "rule"

    def __init__(self, cfg: RuleConfig) -> None:
        check_pattern(cfg.open)
        if cfg.close:
            check_pattern(cfg.close)
        self.cfg = cfg
        self.name = cfg.name

    def patterns(self) -> list[str]:
        return [p for p in (self.cfg.open, self.cfg.close) if p]

    def key(self, env: Envelope, kind: str) -> str:
        parts = []
        for k in self.cfg.key:
            v = kind if k == "kind" else lookup(env, k)
            parts.append(",".join(sorted(v)) if isinstance(v, list) else str(v))
        return f"{self.name}:" + "|".join(parts)

    def title(self, env: Envelope) -> str:
        try:
            data = _Safe(env.data if isinstance(env.data, dict) else {})
            return self.cfg.title.format_map(
                _Safe(kind=env.kind, site=env.source.site, data=data, entities=", ".join(env.entities))
            )
        except (KeyError, IndexError, AttributeError, ValueError):
            return f"{env.kind} at {env.source.site}"

    def priority(self, env: Envelope) -> Priority:
        p = self.cfg.priority
        if isinstance(p, Priority):
            return p
        v = lookup(env, p.field)
        return p.map.get(str(v), p.default)

    def wanted(self, env: Envelope) -> bool:
        """Every ``when`` path equals the event's value (a list: any of them)."""
        for path, want in self.cfg.when.items():
            got = lookup(env, path)
            if (got not in want) if isinstance(want, list) else (got != want):
                return False
        return True

    def source(self, env: Envelope) -> dict[str, Any]:
        """What started the case, kept on it so a triage decision can be sent back to the source."""
        out: dict[str, Any] = {
            "trigger": self.name,
            "kind": env.kind,
            "id": env.id,
            "service": env.source.service,
            "site": env.source.site,
        }
        if self.cfg.feedback:
            out["ref"] = lookup(env, self.cfg.feedback)
        return out

    def _open_kind(self) -> str:
        parts = self.cfg.open.split(".")
        return f"{parts[0]}.{parts[2]}.{parts[3]}" if len(parts) == 4 else self.cfg.open

    async def handle(self, env: Envelope, svc: DispatchService) -> None:
        from relay import matches

        subject = str(env.subject)
        if matches(self.cfg.open, subject):
            if not self.wanted(env):
                return
            data = env.data if isinstance(env.data, dict) else {"value": env.data}
            await svc.start_case(
                self.cfg.process,
                self.title(env),
                entities=env.entities,
                data=data,
                priority=self.priority(env),
                key=self.key(env, env.kind),
                queue=self.cfg.queue,
                correlation=env.correlation or env.id,
                actor=f"trigger:{self.name}",
                triage=self.cfg.triage,
                source=self.source(env),
            )
        elif self.cfg.close and matches(self.cfg.close, subject):
            case = svc.open_case_by_key(self.key(env, self._open_kind()))
            if case is None:
                log.info("%s: %s matched no open case", self.name, subject)
                return
            data = env.data if isinstance(env.data, dict) else {"value": env.data}
            await svc.message(case.id, self.cfg.message, data, actor=f"trigger:{self.name}")


def build(raw: dict[str, Any]) -> Trigger:
    kind = raw.get("type", "rule")
    if kind == "rule":
        return RuleTrigger(RuleConfig.model_validate(raw))
    cls = load("dispatch.triggers", kind)
    trigger: Trigger = cls(raw)
    return trigger
