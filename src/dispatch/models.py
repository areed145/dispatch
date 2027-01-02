"""Cases, tasks and the steps processes are made of."""

from __future__ import annotations

from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)

from .settings import parse_duration


class ActorKind(StrEnum):
    """What an actor is. Only a person may triage a case or change who is on call."""

    PERSON = "person"
    AGENT = "agent"
    SERVICE = "service"

    @classmethod
    def of(cls, name: str) -> ActorKind:
        """The kind a name declares by its prefix, ``agent:seer`` or ``service:conn``; any other name is taken
        for a person's."""
        prefix = name.strip().lower().partition(":")[0].strip()
        return cls(prefix) if prefix in (cls.AGENT, cls.SERVICE) else cls.PERSON


class Priority(StrEnum):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"
    URGENT = "urgent"

    @property
    def rank(self) -> int:
        return ["urgent", "high", "normal", "low"].index(self.value)

    def raised(self) -> Priority:
        order = [Priority.LOW, Priority.NORMAL, Priority.HIGH, Priority.URGENT]
        return order[min(order.index(self) + 1, len(order) - 1)]


class CaseState(StrEnum):
    OPEN = "open"
    CLOSED = "closed"
    CANCELLED = "cancelled"


class Triage(StrEnum):
    """Where a case opened by an alert stands before anyone owns it (the triage incident.io popularized)."""

    PENDING = "pending"
    ACCEPTED = "accepted"
    DECLINED = "declined"
    MERGED = "merged"


class TaskState(StrEnum):
    READY = "ready"
    CLAIMED = "claimed"
    DONE = "done"
    CANCELLED = "cancelled"


MOST_MONEY = 1e12
LONGEST_TAKES = timedelta(days=366)


class Estimate(BaseModel):
    """What the site expects of one option: how long until nothing more is lost, what it costs, and how often it works. A person
    wrote it down beforehand. Seer works out the comparison; Dispatch only keeps the numbers."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    takes: str = Field(description="How long it most likely takes until nothing more is lost, such as 45m")
    at_least: str | None = Field(None, description="The shortest it takes; `takes` when left out")
    at_most: str | None = Field(None, description="The longest it takes; `takes` when left out")
    costs: float = Field(ge=0, le=MOST_MONEY, description="What doing it costs, beside what is lost meanwhile")
    works: float = Field(gt=0, le=1, description="How often it works, from 0 to 1")
    otherwise: str | None = Field(None, description="What follows when it doesn't work. Needed when `works` is below 1")
    needs: list[str] = Field(default_factory=list, max_length=10, description="What has to be there first, in words")
    risk: str = Field("", max_length=300, description="What could go wrong that the cost doesn't show")

    @model_validator(mode="after")
    def _makes_sense(self) -> Estimate:
        low, likely, high = (parse_duration(x or self.takes) for x in (self.at_least, self.takes, self.at_most))
        if not low <= likely <= high:
            raise ValueError("at_least, takes and at_most go from the shortest to the longest")
        if high > LONGEST_TAKES:
            raise ValueError("an option takes a year at most")
        if self.works < 1 and self.otherwise is None:
            raise ValueError("an option that doesn't always work says what follows, under otherwise")
        if self.works == 1 and self.otherwise is not None:
            raise ValueError("an option that always works has nothing under otherwise")
        return self


class Worth(BaseModel):
    """What losing one of the case's unit for some time is worth in money, such as 65 $ for one bbl/d every 1d."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    unit: str = Field(min_length=1, max_length=40, description="The unit of the case's loss, such as bbl/d")
    value: float = Field(gt=0, le=MOST_MONEY, description="What one of it is worth, for as long as `every`")
    money: str = Field(min_length=1, max_length=10, description="The currency, such as $ or EUR")
    every: str = Field(description="How long losing one of it takes to cost `value`, such as 1d")

    @field_validator("every")
    @classmethod
    def _every(cls, v: str) -> str:
        if not parse_duration(v):
            raise ValueError("every is a length of time above zero")
        return v


MOST_LOST = 1e15  # far more than any site has, and a sum of them is still a number


class Loss(BaseModel):
    """What is lost for as long as an alarm stands, in the unit its site chose."""

    model_config = ConfigDict(allow_inf_nan=False)

    value: float = Field(ge=0, le=MOST_LOST)
    unit: str = Field(min_length=1)


class StepDecision(BaseModel):
    """A step that can't be done until a person says what they decided, and what they can choose from, if that was agreed."""

    model_config = ConfigDict(extra="forbid")

    options: list[str] = Field(default_factory=list, max_length=20)
    estimates: dict[str, Estimate] | None = Field(None, description="What is expected of an option, by its words")
    worth: Worth | None = Field(None, description="What the loss is worth in money, for comparing the options")
    loses: Loss | None = Field(
        None, description="What such a case usually loses, until it says as much itself, in the unit of worth"
    )
    opens: dict[str, str] | None = Field(
        None,
        description="The later step that an option opens, by its words, or by `*` for anything else; the next one when left out",
    )

    unsafe_while: dict[str, dict[str, str]] | None = Field(
        None, description="By an option's words: the alarms that make it unsafe while they are on at the site, each with why"
    )

    @model_validator(mode="after")
    def _of_its_options(self) -> StepDecision:
        whys = [(a, why) for alarms in (self.unsafe_while or {}).values() for a, why in alarms.items()]
        if any(not a.strip() or not why.strip() or len(why) > 300 for a, why in whys):
            raise ValueError("unsafe_while names an alarm, and says why in at most 300 characters")
        for what in ("estimates", "opens", "unsafe_while"):
            names = getattr(self, what) or {}
            if unknown := [n for n in names if n not in self.options and (what, n) != ("opens", "*")]:
                raise ValueError(f"{what} names {unknown[0]!r}, which isn't one of the step's options")
        for name in self.estimates or {}:
            seen = [name]
            while (then := (self.estimates or {})[seen[-1]].otherwise) is not None:
                if then not in (self.estimates or {}):
                    raise ValueError(f"{seen[-1]!r} is followed by {then!r}, which has no estimate")
                if then in seen:
                    raise ValueError(f"the options after {name!r} go round in a circle, so one of them has to always work")
                seen.append(then)
        if self.estimates and self.worth is None:
            raise ValueError("estimates need worth: what the loss is worth in money")
        if self.loses is not None and (self.worth is None or self.loses.unit != self.worth.unit):
            raise ValueError("loses needs worth, in the same unit")
        return self

    @model_serializer(mode="wrap")
    def _only_what_is_said(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """Without what isn't said, so that a step kept before there were estimates is still the same step."""
        return {k: v for k, v in handler(self).items() if v is not None}

    @field_validator("options")
    @classmethod
    def _options(cls, v: list[str]) -> list[str]:
        v = [x.strip() for x in v]
        if not all(v) or len(v) != len(set(v)) or any(len(x) > 300 for x in v):
            raise ValueError("a step's options are different words of at most 300 characters")
        return v


class StepCommand(BaseModel):
    """A command the step asks Helm for. Helm decides whether it may run, and who has to approve it."""

    model_config = ConfigDict(extra="forbid")

    action: str = Field(min_length=1, max_length=200, description="What to do, as Helm calls it")
    target: str | None = Field(None, description="The Lattice id it acts on; the first thing the case is about when left out")
    params: dict[str, Any] = Field(default_factory=dict)
    reason: str = Field("", max_length=500, description="What whoever approves it reads; the step and the case when left out")
    otherwise: str | None = Field(None, description="The step that opens when it isn't done; without one a person has this step")
    close: str | None = Field(None, description="Close the case with this outcome once it is done")


class TaskCommand(StepCommand):
    """The command of a step that opened, and what became of it."""

    model_config = ConfigDict(extra="ignore")

    why: str = Field("", description="The reason given to Helm")
    id: str | None = Field(None, description="Helm's id for it, once Helm has it")
    state: str = Field(
        "new", description="`new` before Helm answers, then Helm's own state, `confirming`, `confirmed` or `unconfirmed`"
    )
    said: str | None = Field(None, description="Why it wasn't done")
    asked: datetime | None = None
    cause: str | None = None  # the event that opened the step


class Finding(BaseModel):
    """What a field of a step's form must not say, and the case that opens when it does. The limits are the site's, as the form
    is: nobody judges behavior here (areed145/relay#786)."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    low: float | None = Field(None, description="A number below it is bad")
    high: float | None = Field(None, description="A number above it is bad")
    bad: list[str | bool | int | float] | None = Field(None, min_length=1, description="The answers that are bad, such as [true]")
    title: str | None = Field(None, min_length=1, max_length=200, description="What the case is called; `{value}` is the answer")
    entities: list[str] | None = Field(None, description="Lattice ids or references; the case's own things when left out")
    process: str = "task"
    queue: str | None = Field(None, min_length=1, description="Who has a step that names nobody")
    priority: Priority = Priority.NORMAL

    @model_validator(mode="after")
    def _says_what(self) -> Finding:
        if self.low is None and self.high is None and self.bad is None:
            raise ValueError("a finding says what is bad: low, high or bad")
        if self.low is not None and self.high is not None and self.low > self.high:
            raise ValueError("low is above high, so every number would be bad")
        return self

    def found(self, value: Any) -> bool:
        if any(type(value) is type(b) and value == b for b in self.bad or []):
            return True
        if isinstance(value, bool) or not isinstance(value, int | float):
            return False
        return (self.low is not None and value < self.low) or (self.high is not None and value > self.high)


class Step(BaseModel):
    """One step of a process: who it goes to, how long they have, and the form they fill in.

    Exactly one of ``role`` (a queue anyone in the role can claim from), ``person`` or ``agent`` says who. With none,
    the task goes to the queue named by the case's ``queue``, or the ``default`` queue.
    """

    model_config = ConfigDict(extra="forbid")

    name: str
    title: str = ""
    role: str | None = None
    person: str | None = None
    agent: str | None = None
    sla: str | None = None
    escalate_to: str | None = None
    form: dict[str, Any] | None = None
    findings: dict[str, Finding] | None = Field(None, description="By a field of the form: what is bad, and the case that opens")
    decision: StepDecision | None = None
    command: StepCommand | None = None
    branch: str | None = Field(
        None,
        max_length=60,
        description="One team's part of the case. Branches that stand together open at the same time, each has its own steps in "
        "order, and the step after them waits for all of them",
    )

    @field_validator("branch")
    @classmethod
    def _branch(cls, v: str | None) -> str | None:
        if v is not None and (not v.strip() or not v.isprintable()):
            raise ValueError("a branch needs a name, or leave it out")
        return v.strip() if v is not None else None

    @model_validator(mode="after")
    def _of_its_form(self) -> Step:
        fields = (self.form or {}).get("properties")
        if strange := sorted(set(self.findings or {}) - set(fields if isinstance(fields, dict) else ())):
            raise ValueError(f"step {self.name!r} has a finding for {strange[0]!r}, which isn't a field of its form")
        return self

    @model_validator(mode="after")
    def _decides(self) -> Step:
        if self.decision is not None and self.agent:
            raise ValueError(f"step {self.name!r} asks for a decision, and that is a person's to make, not an agent's")
        if self.command is not None:
            if self.agent or str(self.escalate_to or "").startswith("agent:"):
                raise ValueError(f"step {self.name!r} asks Helm for a command, so it can't be an agent's")
            if self.form is not None or self.decision is not None:
                raise ValueError(f"step {self.name!r} asks Helm for a command, so nobody fills in a form or decides on it")
        return self

    @field_validator("sla")
    @classmethod
    def _sla(cls, v: str | None) -> str | None:
        if v is not None:
            parse_duration(v)
        return v


class Offer(BaseModel):
    """A task offered to someone who hasn't accepted it yet: it still belongs to whoever has it."""

    handover_id: str
    by: str
    person: str | None = None
    role: str | None = None


class Aside(BaseModel):
    """Why nobody is paged about a case for now: its alarms are shelved, or its repair is deferred."""

    kind: Literal["shelved", "deferred"]
    id: str
    since: datetime
    until: datetime
    by: str
    reason: str
    limits: list[str] = Field(default_factory=list)  # what holds while the repair is deferred
    case_id: str | None = None  # the case it was set aside from: none when a person shelved the alarm itself
    agreed_by: list[str] = Field(default_factory=list)  # who agreed, when it took two people: then only ``by`` ends it alone


class StillOnAlarm(BaseModel):
    id: str
    title: str
    alarm: str | None = None  # its name, to shelve it by


class StillOn(BaseModel):
    """The alarms that closing a case now would leave on, and what comes of them."""

    alarms: list[StillOnAlarm]
    again_after_s: float | None = None  # how long after the close they open a case again; None when they don't
    may_stay_closed: bool = True  # False when one of them is never left alone at this site


class Copied(BaseModel):
    """On a case that another site's Dispatch works, and on its tasks: whose it is, and how old this copy may be."""

    site: str
    heard: datetime | None = None
    reachable: bool


class Unsafe(BaseModel):
    """An alarm that is on, and why an option isn't safe while it is."""

    alarm: str
    title: str
    why: str


class Task(BaseModel):
    id: str
    case_id: str
    step: str
    title: str
    state: TaskState = TaskState.READY
    queue: str | None = None
    assignee: str | None = None
    priority: Priority = Priority.NORMAL
    form: dict[str, Any] | None = None
    result: dict[str, Any] | None = None
    due: datetime | None = None
    escalated: bool = False
    mark: str | None = None  # something its holder should know, such as a command that wasn't approved in time
    offer: Offer | None = None  # who it is offered to, while they haven't answered
    decision: StepDecision | None = None  # set while the task can't be done without a decision
    unsafe: dict[str, list[Unsafe]] | None = None  # the options that an alarm makes unsafe now, by their words
    aside: Aside | None = None  # set while nobody is paged about its case
    still_on: StillOn | None = None  # set while finishing it would close the case with alarms still on
    not_back: list[str] | None = None  # what isn't back yet, on a task whose end would close the case if it were
    command: TaskCommand | None = None
    beside: list[str] | None = None  # the other teams' steps that are open now, which the case waits for as well
    copied: Copied | None = None
    created: datetime
    updated: datetime

    @property
    def open(self) -> bool:
        return self.state in (TaskState.READY, TaskState.CLAIMED)


class Case(BaseModel):
    id: str
    process: str
    title: str
    state: CaseState = CaseState.OPEN
    priority: Priority = Priority.NORMAL
    site: str
    entities: list[str] = Field(default_factory=list)
    data: dict[str, Any] = Field(default_factory=dict)
    key: str | None = None
    correlation: str | None = None
    due: datetime | None = None
    outcome: str | None = None
    occurrences: int = 1
    triage: Triage | None = None
    accepted: datetime | None = None
    decision_owed_by: str | None = None  # it closed by itself before they said what they decided
    retrospective_owed_by: str | None = None  # it was big, and they haven't looked back on it yet
    retrospective_because: list[str] = Field(default_factory=list)  # why it was big
    opened: datetime
    closed: datetime | None = None
    aside: Aside | None = None
    exercise: bool = False  # it is about a project that isn't real
    loss: Loss | None = None  # what is being lost now, over its alerts that are still open
    copied: Copied | None = None
