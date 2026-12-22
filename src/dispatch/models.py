"""Cases, tasks and the steps processes are made of."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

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
    opened: datetime
    closed: datetime | None = None
