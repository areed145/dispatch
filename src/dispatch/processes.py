"""Processes: what happens to a case, step by step.

A process type is a plug-in in the ``dispatch.processes`` entry-point group. Dispatch ships one type, ``steps``: an
ordered list of steps, some of them side by side in branches, where a step's result can close the case early, and named
messages (such as "alert cleared")
close it from outside. ``task`` (one step for a person or a queue) and ``queue_item`` (one triage step in a role's
queue) are built in. Deployments define their own processes in configuration, never in code. A BPMN process type,
designed from Fuzer's engine, is the planned second plug-in (see ``docs/project/roadmap.md``).
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict

from .models import Case, Step, Task
from .plugins import load


@dataclass
class NextSteps:
    """What a process wants next: new steps to open, and whether the case closes (with which outcome)."""

    steps: list[Step] = field(default_factory=list)
    close: str | None = None


# The old name, kept so process plug-ins written against it still load. A case's *outcome* is the word it closes
# with (see the Ops OS glossary), so new code says NextSteps.
Outcome = NextSteps


class Process(Protocol):
    name: str
    description: str

    def start(self, case: Case) -> NextSteps: ...
    def advance(self, case: Case, task: Task, result: dict[str, Any]) -> NextSteps: ...
    def message(self, case: Case, name: str, data: dict[str, Any]) -> NextSteps: ...
    def describe(self) -> dict[str, Any]: ...


class ProcessConfig(BaseModel):
    model_config = ConfigDict(extra="allow")

    type: str = "steps"
    description: str = ""

    @property
    def options(self) -> dict[str, Any]:
        return dict(self.model_extra or {})


def _waits_for_someone(s: Step) -> bool:
    return not (s.agent or s.command or str(s.escalate_to or "").startswith("agent:"))


def together(steps: Sequence[Step], i: int) -> range:
    """Where the branches that a step belongs to begin and end: the run of steps around it that all have one."""
    lo = hi = i
    while lo > 0 and steps[lo - 1].branch:
        lo -= 1
    while hi < len(steps) and steps[hi].branch:
        hi += 1
    return range(lo, hi)


def openers(steps: Sequence[Step], i: int) -> list[Step]:
    """What opens when a case gets to a step: that one, or the first step of each branch where branches begin."""
    if not steps[i].branch:
        return [steps[i]]
    first: dict[str | None, Step] = {}
    for k in together(steps, i):
        first.setdefault(steps[k].branch, steps[k])
    return list(first.values())


def _strays(steps: Sequence[Step], i: int, to: str) -> str | None:
    """Why a step can't send its case to another one, by their branches. A branch keeps to its own steps, or the others would be
    left behind, and what comes from outside opens all of them."""
    s, at = steps[i], next(k for k, x in enumerate(steps) if x.name == to)
    if s.branch:
        if at not in together(steps, i) or steps[at].branch != s.branch:
            return f"that one isn't in its branch, {s.branch!r}"
    elif steps[at].branch and at != together(steps, at).start:
        return f"branches open together, so name the first of them, {steps[together(steps, at).start].name!r}"
    return None


def dead_ends(steps: Sequence[Step]) -> list[tuple[str, str]]:
    """What is wrong with where steps go when their command isn't done or an option is chosen, each with the step's name. A
    refused command can go back only to a step that waits for someone, or it would be asked for again and again with nobody
    looking. An option goes only to a later step. A step in a branch goes only to its own branch's, and can't end the case."""
    names, out = [s.name for s in steps], []
    for i, s in enumerate(steps):
        for option, opened in ((s.decision.opens if s.decision else None) or {}).items():
            if opened not in names[i + 1 :]:
                out.append((s.name, f"step {s.name!r} opens {opened!r} for {option!r}, and no later step has that name"))
            elif why := _strays(steps, i, opened):
                out.append((s.name, f"step {s.name!r} can't open {opened!r} for {option!r}: {why}"))
        if s.branch and s.command and s.command.close:
            out.append((s.name, f"step {s.name!r} can't close the case when its command is done: other branches may be at work"))
        if s.command is None or (to := s.command.otherwise) is None:
            continue
        if to not in names:
            out.append((s.name, f"step {s.name!r} goes to {to!r} when its command isn't done, and there is no such step"))
        elif (at := names.index(to)) == i or (at < i and not _waits_for_someone(steps[at])):
            why = "that one can go by without a person"
            out.append((s.name, f"step {s.name!r} can't go back to {to!r} when its command isn't done: {why}"))
        elif why := "that one is only one team's part" if steps[at].branch and not s.branch else _strays(steps, i, to):
            out.append((s.name, f"step {s.name!r} can't go to {to!r} when its command isn't done: {why}"))
    return out


class StepsProcess:
    """An ordered list of steps. Those with a ``branch`` that stand together are worked at the same time, one branch by each
    team, and what comes after them opens when the last branch is done.

    A result with ``"close": "<outcome>"`` closes the case at that step. A message whose name is in ``close_on``
    closes the case whatever step it is at; any other message is recorded and changes nothing. With ``requires_decision``
    nobody closes a case of it before a person has said what was decided (:mod:`dispatch.decisions`).
    """

    type = "steps"

    def __init__(self, name: str, steps: Sequence[dict[str, Any] | Step], close_on: list[str] | None = None,
                 description: str = "", requires_decision: bool = False) -> None:
        self.name = name
        self.description = description
        self.steps = [s if isinstance(s, Step) else Step.model_validate(s) for s in steps]
        if not self.steps:
            raise ValueError(f"process {name!r} needs at least one step")
        names = [s.name for s in self.steps]
        if len(names) != len(set(names)):
            raise ValueError(f"process {name!r} has repeated step names")
        if wrong := dead_ends(self.steps):
            raise ValueError(f"process {name!r}: {wrong[0][1]}")
        self.close_on = list(close_on or [])
        self.requires_decision = requires_decision
        if requires_decision and self.steps[-1].agent:
            raise ValueError(f"process {name!r} needs a decision before it closes, so its last step can't be an agent's")
        if requires_decision and self.steps[-1].branch:
            raise ValueError(f"process {name!r} needs a decision before it closes, so its last step has to wait for every branch")

    def start(self, case: Case) -> NextSteps:
        return NextSteps(steps=openers(self.steps, 0))

    def advance(self, case: Case, task: Task, result: dict[str, Any], beside: Collection[str] = ()) -> NextSteps:
        """``beside`` are the names of the case's other open steps."""
        if isinstance(result.get("close"), str):
            return NextSteps(close=result["close"])
        names = [s.name for s in self.steps]
        i = names.index(task.step) if task.step in names else len(names) - 1
        after = i + 1
        if (branch := self.steps[i].branch) and task.step in names:
            block = together(self.steps, i)
            if own := next((s for s in self.steps[after : block.stop] if s.branch == branch), None):
                return NextSteps(steps=[own])
            if any(names[k] in beside for k in block):
                return NextSteps()  # another team is still at it
            after = block.stop
        if after < len(self.steps):
            return NextSteps(steps=openers(self.steps, after))
        return NextSteps(close=str(result.get("outcome", "done")))

    def chosen(self, step: str, decided: str) -> NextSteps | None:
        """What opens for the option a person chose at a step. None when that is simply the next step."""
        at = {s.name: i for i, s in enumerate(self.steps)}
        asked = self.steps[at[step]].decision if step in at else None
        opens = (asked.opens if asked else None) or {}
        to = opens.get(decided, opens.get("*"))
        if not to:
            return None
        inside = self.steps[at[step]].branch  # then it goes on in its own branch, and opens no others
        return NextSteps(steps=[self.steps[at[to]]] if inside else openers(self.steps, at[to]))

    def message(self, case: Case, name: str, data: dict[str, Any]) -> NextSteps:
        return NextSteps(close=name) if name in self.close_on else NextSteps()

    def describe(self) -> dict[str, Any]:
        return {"name": self.name, "type": self.type, "description": self.description, "close_on": self.close_on,
                "requires_decision": self.requires_decision,
                "steps": [s.model_dump(exclude_none=True) for s in self.steps]}


BUILTIN: dict[str, dict[str, Any]] = {
    "task": {"description": "One step for a person or a queue; closes when it is done",
             "steps": [{"name": "do", "title": "Do it"}]},
    "queue_item": {"description": "One triage step in a role's queue; closes when it is handled or the source clears it",
                   "steps": [{"name": "triage", "title": "Triage", "sla": "1d"}], "close_on": ["cleared"]},
}


class Processes:
    """Every process this node can run, by name: the built-ins, then the ones in configuration."""

    def __init__(self, configured: dict[str, ProcessConfig] | None = None) -> None:
        self._by_name: dict[str, Process] = {}
        for name, opts in BUILTIN.items():
            self._by_name[name] = StepsProcess(name, **opts)
        for name, pc in (configured or {}).items():
            cls = StepsProcess if pc.type == "steps" else load("dispatch.processes", pc.type)
            self._by_name[name] = cls(name, description=pc.description, **pc.options)

    def get(self, name: str) -> Process:
        try:
            return self._by_name[name]
        except KeyError:
            raise LookupError(f"no process named {name!r} (have: {', '.join(sorted(self._by_name))})") from None

    def __contains__(self, name: object) -> bool:
        return name in self._by_name

    def replace(self, process: Process) -> None:
        self._by_name[process.name] = process

    def all(self) -> list[Process]:
        return [self._by_name[n] for n in sorted(self._by_name)]


def astray_findings(processes: Processes) -> list[str]:
    """The findings that start a process which isn't here."""
    return [
        f"process {p.name!r} starts process {f.process!r} for a bad {field!r}, which isn't here"
        for p in processes.all()
        if isinstance(p, StepsProcess)
        for s in p.steps
        for field, f in (s.findings or {}).items()
        if f.process not in processes
    ]
