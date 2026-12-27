"""Cases, tasks and the steps processes are made of."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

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


class StepDecision(BaseModel):
    """A step that can't be done until a person says what they decided, and what they can choose from, if that was agreed."""

    model_config = ConfigDict(extra="forbid")

    options: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("options")
    @classmethod
    def _options(cls, v: list[str]) -> list[str]:
        v = [x.strip() for x in v]
        if not all(v) or len(v) != len(set(v)) or any(len(x) > 300 for x in v):
            raise ValueError("a step's options are different words of at most 300 characters")
        return v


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
    decision: StepDecision | None = None

    @model_validator(mode="after")
    def _decides(self) -> Step:
        if self.decision is not None and self.agent:
            raise ValueError(f"step {self.name!r} asks for a decision, and that is a person's to make, not an agent's")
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


class Copied(BaseModel):
    """On a case that another site's Dispatch works, and on its tasks: whose it is, and how old this copy may be."""

    site: str
    heard: datetime | None = None
    reachable: bool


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
    aside: Aside | None = None  # set while nobody is paged about its case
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
    copied: Copied | None = None
