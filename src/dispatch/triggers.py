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
        member: data.alert_id                 # names one alert across its open and close (default: feedback)
        record: data.record                   # names the alarm, for a rule on who hears of it (dispatch.recipients)
        processes: {pump-down: pump-down}     # an alarm, by that name, that is worked by a process of its own
        hold: 15m                             # how long a close that arrives before its open waits for it
        sla_from:                             # the alarm's own time to respond sets the steps' time limit
          field: data.respond_within_s        # seconds, on the event that opens the case
          steps: [respond]                    # which steps it times (default: every step)
          scale: 1.0                          # for drills that compress time: a night in minutes
        group_by: data.root_entity            # an alert that names its root joins the root's open case
        window: 4h                            # when that case opened at most this long before the alert
        settle: 15m                           # a knock-on waits until this long after the root's case closed (default: not)
        apart: [gas-high]                     # alarms, by that name, that always open a case of their own
        back_for: 15m                         # a case closes once all it took down has been back this long (default: not asked)
        back_within: 4h                       # if not by then, and nobody has a step of it, a step opens to see why
        again: 1h                             # one still on this long after its case was closed opens a case again (null: never)
        same_as: data.same_as                 # an alert that is another one again, seen another way, joins that one's case
        areas:                                # who hears by where it is, asked of Lattice (needs ``lattice.url``)
          hierarchy: routes                   # which of its hierarchies says so (may be left out when there is one)
          roles:                              # a place, by its Lattice id or a reference, and the role that has it
            af_element=northfield/north: north-pumper
        impact:                               # ask Lattice what the case affects (needs ``lattice.url``)
          depth: 6                            # how many relations away to look
          priority: {service: high}           # affecting an entity of this kind makes the case at least this urgent

One case holds the set of its alerts: every alert counted against it (a repeat on its key, or a case merged into it)
is a member, and the case clears when its last member clears, never on the first close. A trigger's open and close
are read by one durable consumer, in the order Relay stored them, so after a backlog a close can't overtake its open;
a close that still arrives first (from another stream, say) is held for ``hold`` and applied when its case opens,
which then opens already cleared.

With ``group_by``, one failure is one case. An alert that carries the field (Sigint's ``root_entity``, on an alert that
is a knock-on of another) joins the open case of the same trigger about that entity: it becomes one of the case's alerts,
with no triage, task or page of its own. With no such case, it opens its own, and the next knock-on of the same root
joins that one. With ``settle``, one whose root's case closed a moment ago waits first, and opens a case only if it is still
on by then (:mod:`dispatch.settling`). An alarm listed under ``apart`` never joins another's case.
One that names another alert as the same alarm
(``same_as``: a limit and the control system's own alarm, say) joins the case that one is in, however old that is, also when it
is listed under ``apart``. If the root's case is declined as a false
alarm, the alerts grouped under it that are still open get a case again.

With ``back_for``, a case whose alarms cleared or whose steps are done stays open until what it took down is back
(:mod:`dispatch.recovery`), and an alert of the same trigger about something it waits for joins it. It needs ``sigint.url``.

With ``areas``, the first step that people do goes to the role that has the nearest place above the thing the alarm is
about, so one added there later is covered. An alarm in no area, one Lattice doesn't answer for, and one whose role
nobody holds at that hour go where the process says. A recipient rule for the alarm goes before its area.

A triaged case publishes ``work.<site>.case.triaged`` with the decision, a label for the source (``true`` when
accepted, ``false`` when declined, ``consequential`` when merged into another case) and the ``source`` it came from:
the trigger, the event's kind and id, and the ``feedback`` ref. The source (Sigint) learns from it; Dispatch never
calls it.
"""

from __future__ import annotations

import logging
from collections.abc import Container
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from relay import Envelope
from relay.subjects import check_pattern

from .db import now
from .models import Loss, Priority
from .plugins import load
from .rules import rule_id
from .settings import parse_duration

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


class SlaFrom(BaseModel):
    """The alarm's time to respond, read from the event that opens a case, as the due time of its steps (relay#112)."""

    model_config = ConfigDict(extra="forbid")

    field: str
    steps: list[str] = Field(default_factory=list)
    scale: float = Field(default=1.0, gt=0)


class Group(BaseModel):
    """What an alert may share a case with: the open case of ``trigger`` that holds the alert ``same``, which is this same
    alarm, or else the one about ``root``, opened since ``since``."""

    trigger: str
    root: str | None = None
    since: datetime
    same: str | None = None
    about: list[str] = Field(default_factory=list)  # what the alert is about, to join a case that waits for one of these


class AreaRule(BaseModel):
    """Which role hears about what is under which place in Lattice (areed145/relay#343)."""

    model_config = ConfigDict(extra="forbid")

    hierarchy: str | None = None
    roles: dict[str, str] = Field(min_length=1)

    @field_validator("roles")
    @classmethod
    def _people(cls, v: dict[str, str]) -> dict[str, str]:
        for place, role in v.items():
            if not role or role.startswith("agent:"):
                raise ValueError(f"the area {place!r} must go to a role that people hold, not {role!r}")
        return v


class ImpactRule(BaseModel):
    """Ask Lattice what is downstream of a case's entities, and let what it is raise the priority (relay#72)."""

    model_config = ConfigDict(extra="forbid")

    depth: int = Field(default=6, ge=1, le=12)
    priority: dict[str, Priority] = Field(default_factory=dict)

    def raised(self, priority: Priority, impact: list[dict[str, Any]]) -> Priority:
        """``priority``, or the most urgent one an affected entity's kind asks for."""
        return min([priority, *(self.priority[x["kind"]] for x in impact if x.get("kind") in self.priority)],
                   key=lambda p: p.rank)


class RuleConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    type: str = "rule"
    open: str
    close: str | None = None
    message: str = "cleared"
    process: str = "queue_item"
    processes: dict[str, str] = Field(default_factory=dict)
    title: str = "{kind} at {site}"
    queue: str | None = None
    key: list[str] = Field(default_factory=lambda: ["entities", "kind"])
    priority: PriorityRule | Priority = Priority.NORMAL
    when: dict[str, Any] = Field(default_factory=dict)
    triage: bool = False
    feedback: str | None = None
    member: str | None = None
    hold: str = "15m"
    record: str = "data.record"
    sla_from: SlaFrom | None = None
    group_by: str | None = None
    window: str = "4h"
    settle: str | None = None
    apart: list[str] = Field(default_factory=list)
    back_for: str | None = None
    back_within: str | None = "4h"
    again: str | None = "1h"
    same_as: str = "data.same_as"
    loss: str = "data.loss"
    areas: AreaRule | None = None
    impact: ImpactRule | None = None

    @model_validator(mode="after")
    def _apart_from_what(self) -> RuleConfig:
        if self.apart and not self.group_by:
            raise ValueError(f"trigger {self.name!r} has `apart` without `group_by`: every alarm already has its own case")
        if self.settle and not self.group_by:
            raise ValueError(f"trigger {self.name!r} has `settle` without `group_by`: without it no alarm is a knock-on")
        return self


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


def site_about(env: Envelope) -> str | None:
    """The site an event says it is about when that isn't the one that published it: a hub's Relay says that another went
    quiet, and a hub's Sigint watches several (areed145/relay#453)."""
    about = lookup(env, "data.site")
    return about if isinstance(about, str) and about else None


def fits(env: Envelope, when: dict[str, Any]) -> bool:
    """Every ``when`` path equals the event's value (a list: any of them)."""
    for path, want in when.items():
        got = lookup(env, path)
        if (got not in want) if isinstance(want, list) else (got != want):
            return False
    return True


class _Safe(dict[str, Any]):
    def __missing__(self, key: str) -> str:
        return "?"


class RuleTrigger:
    type = "rule"

    def __init__(self, cfg: RuleConfig) -> None:
        check_pattern(cfg.open)
        if cfg.close:
            check_pattern(cfg.close)
        parse_duration(cfg.window)
        if cfg.settle:
            parse_duration(cfg.settle)
        if cfg.again is not None and parse_duration(cfg.again) <= timedelta(0):
            raise ValueError(f"trigger {cfg.name!r}: `again` must be longer than zero, or null for never")
        for v in (cfg.back_for, cfg.back_within):
            if v is not None and parse_duration(v) <= timedelta(0):
                raise ValueError(f"trigger {cfg.name!r}: `back_for` and `back_within` must be longer than zero, or left out")
        if cfg.back_for and not cfg.close:
            raise ValueError(f"trigger {cfg.name!r} has `back_for` without `close`: nothing says that its alarms cleared")
        self.cfg = cfg
        self.name = cfg.name

    def patterns(self) -> list[str]:
        return [p for p in (self.cfg.open, self.cfg.close) if p]

    def respond_within(self, env: Envelope) -> timedelta | None:
        """The alarm's time to respond, scaled, or None when the trigger doesn't take it or the event doesn't carry it."""
        sf = self.cfg.sla_from
        if sf is None:
            return None
        v = lookup(env, sf.field)
        try:
            seconds = float(v)
        except (TypeError, ValueError):
            return None
        return timedelta(seconds=seconds * sf.scale) if seconds > 0 else None

    def loss(self, env: Envelope) -> Loss | None:
        """What is lost while the alarm stands, or None when the event doesn't say. A wrong one never holds the case back."""
        if (said := lookup(env, self.cfg.loss)) is None:
            return None
        try:
            return Loss.model_validate(said)
        except ValidationError:
            log.warning("%s: %s of %s isn't a value and a unit, so its case goes without", self.name, self.cfg.loss, env.id)
            return None

    def member(self, env: Envelope, key: str) -> str:
        """The one alert this event is about, the same in its open and its close. Without ``member`` or ``feedback``,
        the key: every event on a key is then the same alert, and the first close clears the case."""
        path = self.cfg.member or self.cfg.feedback
        v = lookup(env, path) if path else None
        return key if v is None else str(v)

    def same(self, env: Envelope) -> str | None:
        """The alert that this one says is the same alarm, seen another way."""
        named = lookup(env, self.cfg.same_as) if self.cfg.group_by else None
        return str(named) if named else None

    def group(self, env: Envelope) -> Group | None:
        """What the alert may share a case with, or None when the trigger groups nothing."""
        if not self.cfg.group_by and not self.cfg.back_for:
            return None
        # an alarm that must never be somebody else's knock-on, whatever is failing upstream (relay#340)
        apart = lookup(env, self.cfg.record) in self.cfg.apart
        root = lookup(env, self.cfg.group_by) if self.cfg.group_by and not apart else None
        return Group(
            trigger=self.name,
            same=self.same(env),
            root=str(root) if root else None,
            since=env.time - parse_duration(self.cfg.window),
            about=env.entities if self.cfg.back_for and not apart else [],
        )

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
        return fits(env, self.cfg.when)

    def source(self, env: Envelope) -> dict[str, Any]:
        """What started the case, kept on it so a triage decision can be sent back to the source."""
        out: dict[str, Any] = {
            "trigger": self.name,
            "kind": env.kind,
            "id": env.id,
            "service": env.source.service,
            "site": env.source.site,
            "time": env.time.isoformat(),
            "sent": env.sent.isoformat() if env.sent else None,
        }
        if self.cfg.feedback:
            out["ref"] = lookup(env, self.cfg.feedback)
        if (about := site_about(env)) and about != env.source.site:
            out["about_site"] = about
        return out

    def process(self, env: Envelope, known: Container[str]) -> str:
        """The process of the alarm this event is about, or the trigger's for one without its own. One that isn't here is
        passed over, since an alarm with the wrong steps is better than an alarm nobody hears of."""
        record = lookup(env, self.cfg.record)
        own = self.cfg.processes.get(record) if isinstance(record, str) else None
        if own is not None and own not in known:
            log.warning("%s works %r by process %r, which isn't here, so it starts %r", self.name, record, own, self.cfg.process)
            own = None
        return own or self.cfg.process

    async def area(
        self, entities: list[str], svc: DispatchService, namespace: str | None = None
    ) -> tuple[str | None, dict[str, Any] | None]:
        """The role that has the area these are in, if somebody holds it now, and what to keep on the case about it."""
        if self.cfg.areas is None:
            return None, None
        roles = self.cfg.areas.roles
        found = await svc.lattice.area(entities, list(roles), self.cfg.areas.hierarchy, namespace=namespace)
        to = roles[found.place] if found.place else None
        why = svc.unheard_by(to, at=now()) if to else found.why
        if why:
            log.info("%s goes where %s's process says, not by its area: %s", ", ".join(entities), self.name, why)
        kept = {"id": found.id, "name": found.name, "role": to, "why": why}
        return None if why else to, {k: v for k, v in kept.items() if v is not None}

    def _open_kind(self) -> str:
        parts = self.cfg.open.split(".")
        return f"{parts[0]}.{parts[2]}.{parts[3]}" if len(parts) == 4 else self.cfg.open

    def _shelved(self, env: Envelope, key: str, svc: DispatchService, into: str | None) -> bool:
        """Whether a person shelved this alarm, which then waits on the shelf. One that is in a case already is that case's."""
        member = self.member(env, key)
        if svc.has_open(key, member) or not svc.shelf.keep(
            self.name, member, lookup(env, self.cfg.record), env, into
        ):
            return False
        if svc.drop_held(key, member):  # its close came first
            svc.shelf.cleared(self.name, member)
        return True

    def stands(self, env: Envelope, svc: DispatchService) -> None:
        """Keep that an alarm is on, also when nobody is to hear of it, for what isn't safe meanwhile. Not when another Dispatch
        works its site, when it is about another project, or when its close came first."""
        record = lookup(env, self.cfg.record)
        if svc.sites.works(env.source.site) or not svc.hears(rule_id("trigger", self.name), env):
            return
        if not self.wanted(env) and svc.recipient_for(self.name, record) is None:
            return
        if not self.cfg.close and (not self.takes(env, svc) or self._quietly(svc, record)):
            return  # nobody hears that it is over, and no case ends either
        key = self.key(env, env.kind)
        if not svc.close_waits(key, member := self.member(env, key)):
            svc.standing.went_on(self.name, member, record, site_about(env) or env.source.site, self.title(env))

    def _quietly(self, svc: DispatchService, alarm: object) -> bool:
        """Whether an alarm only sends a quiet page now, and opens no case."""
        told = svc.recipient_for(self.name, alarm)
        return told is not None and told.rule.quiet and not svc.unheard_rule(told.rule, at=now())

    def takes(self, env: Envelope, svc: DispatchService) -> bool:
        """Whether it opens cases for this event now. Not when a person turned it off, when the Dispatch at that site opens the
        case, or when it is about another project."""
        return not (
            svc.is_off("trigger", self.name)
            or svc.sites.works(env.source.site)
            or not svc.hears(rule_id("trigger", self.name), env)
        )

    async def handle(
        self, env: Envelope, svc: DispatchService, into: str | None = None, *, settled: bool = False, again: bool = False
    ) -> None:
        """Open, join or clear a case for an event. ``into`` is the case that an alarm back from the shelf was shelved from, and
        ``settled`` says that a knock-on waited already. ``again``: Dispatch kept it, and it isn't news that it is on."""
        from relay import matches

        subject = str(env.subject)
        untaken = not self.takes(env, svc)
        if matches(self.cfg.open, subject):
            if not again:
                self.stands(env, svc)
            elif not self.cfg.close and (untaken or self._quietly(svc, lookup(env, self.cfg.record))):
                svc.standing.went_off(self.name, self.member(env, self.key(env, env.kind)))  # nobody would hear its end
            if untaken:  # what it opened before still clears below
                return
            told = svc.recipient_for(self.name, lookup(env, self.cfg.record))  # a person said who hears about this one
            if told is None and not self.wanted(env):
                return
            if told is not None and (why := svc.unheard_rule(told.rule, at=now())):  # not any more, or not at this hour
                log.warning("nobody hears of %r by its recipient rule, so it goes where %s says: %s", told.alarm, self.name, why)
                told = None
            if told is not None and told.rule.quiet:
                if self._shelved(env, self.key(env, env.kind), svc, into):
                    return
                svc.tell_quietly(told, self.title(env), env, waited=settled)
                return
            data = env.data if isinstance(env.data, dict) else {"value": env.data}
            key = self.key(env, env.kind)
            if self._shelved(env, key, svc, into):
                return
            group = self.group(env)
            to, area = told.rule.to if told else None, None
            priority, impact = self.priority(env), None
            opens = svc.joins(key, group, self.member(env, key)) is None  # only a case about to open is worth asking Lattice for
            if opens and group and self.cfg.settle and not settled:
                if until := svc.settles(group, parse_duration(self.cfg.settle), priority):
                    if svc.drop_held(key, self.member(env, key)):  # its close came first
                        return
                    svc.settling.keep(self.name, self.member(env, key), until, env)
                    return
            if opens and told is None:
                to, area = await self.area(env.entities, svc, svc.project_about(env))
            if opens and self.cfg.impact:
                impact = await svc.lattice.downstream(env.entities, self.cfg.impact.depth, namespace=svc.project_about(env))
                priority = self.cfg.impact.raised(priority, impact.entities if impact else [])
            await svc.start_case(
                self.process(env, svc.processes),
                self.title(env),
                entities=env.entities,
                data=data,
                priority=priority,
                key=key,
                member=self.member(env, key),
                respond_within=self.respond_within(env),
                respond_steps=self.cfg.sla_from.steps if self.cfg.sla_from else None,
                queue=self.cfg.queue,
                correlation=env.correlation or env.id,
                actor=f"trigger:{self.name}",
                triage=self.cfg.triage,
                source=self.source(env),
                group=group,
                impact=impact,
                to=to,
                area=area,
                alarm=lookup(env, self.cfg.record),
                into=into,
                loss=self.loss(env),
                event=env,
            )
        elif self.cfg.close and matches(self.cfg.close, subject):
            key = self.key(env, self._open_kind())
            data = env.data if isinstance(env.data, dict) else {"value": env.data}
            member = self.member(env, key)
            over = svc.standing.went_off(self.name, member, alarm=lookup(env, self.cfg.record))
            if over and all(self._quietly(svc, a) for a in over):
                untaken = True  # its open came, and no case waits for this close
            if svc.shelf.cleared(self.name, member):
                untaken = True  # its open came, and is on the shelf: this close is not waiting for one
            if svc.settling.cleared(self.name, member):
                untaken = True  # it cleared while it waited to see whether it would
            opening = svc.still_on.cleared(self.name, member)
            await svc.clear(
                key,
                member,
                self.cfg.message,
                data,
                actor=f"trigger:{self.name}",
                hold=parse_duration(self.cfg.hold) if opening or not untaken else None,
                opening=opening,
            )


def covering(patterns: list[str]) -> list[str]:
    """The fewest patterns that cover ``patterns`` from one stream, so one consumer reads them all in stream order:
    ``sigint.*.alert.opened`` and ``sigint.*.alert.closed`` are ``sigint.*.alert.*``. Patterns in different domains
    (so different streams) can't share a consumer and are returned as they are."""
    if len(patterns) < 2 or len({p.split(".", 1)[0] for p in patterns}) > 1:
        return list(patterns)
    split = [p.split(".") for p in patterns]
    if len({len(t) for t in split}) == 1 and not any(">" in t for t in split):
        return [".".join(tok[0] if len(set(tok)) == 1 else "*" for tok in zip(*split, strict=True))]
    prefix: list[str] = []
    for tok in zip(*split, strict=False):
        if len(set(tok)) > 1 or ">" in tok:
            break
        prefix.append(tok[0])
    return [".".join([*prefix, ">"])]


def build(raw: dict[str, Any]) -> Trigger:
    kind = raw.get("type", "rule")
    if kind == "rule":
        return RuleTrigger(RuleConfig.model_validate(raw))
    cls = load("dispatch.triggers", kind)
    trigger: Trigger = cls(raw)
    return trigger
