"""Lists of one project at a time (areed145/relay#552). A project is a namespace in Lattice and the sites whose things are in it.

A case is part of the project of the site it is about, and its steps, queues and handovers follow it. What no setup says is part
of another project is the node's own, so that nothing is ever in none.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from .handover import Handover
from .models import Case, CaseState, Priority, Task, Triage
from .paging import site_of

if TYPE_CHECKING:
    from .service import DispatchService

MOST = 100_000  # open cases to count
AT_ONCE = 500  # cases read at a time while looking for enough of one project's


class ByProject:
    """One project's rows of each list. Make one for each request: it remembers which project a case is in."""

    def __init__(self, svc: DispatchService) -> None:
        self.svc = svc
        self._of: dict[str, str] = {}

    def of_case(self, c: Case) -> str:
        return self.svc.project(site_of(c))

    def of_task(self, t: Task) -> str:
        if t.copied:
            return self.svc.project(t.copied.site)
        if t.case_id not in self._of:
            self._of[t.case_id] = self.of_case(self.svc.case(t.case_id))
        return self._of[t.case_id]

    def of_handover(self, h: Handover) -> set[str]:
        """Those of its cases and steps. One without any is part of what whoever offers it is part of."""
        ids = dict.fromkeys([*(c.id for c in h.cases), *(t.case_id for t in h.tasks)])
        return {self.of_case(self.svc.case(i)) for i in ids} or {self.svc.project(self.svc.exercise_of(h.by))}

    # -- lists -----------------------------------------------------------------------------------------------
    def cases(self, project: str, limit: int, **which: Any) -> list[Case]:
        """The newest of a project's cases: however many newer ones the others have, it gets ``limit`` of its own."""
        if len(self.names()) == 1 and project in self.names():
            return self.svc.cases(limit=limit, **which)
        read = max(limit, AT_ONCE)
        while True:
            rows = self.svc.cases(limit=read, **which)
            found = [c for c in rows if self.of_case(c) == project]
            if len(found) >= limit or len(rows) < read:
                return found[:limit]
            read *= 4

    def work(self, project: str, tasks: Iterable[Task]) -> list[Task]:
        return [t for t in tasks if self.of_task(t) == project]

    def handovers(self, project: str, rows: Iterable[Handover]) -> list[Handover]:
        return [h for h in rows if project in self.of_handover(h)]

    def queues(self, project: str) -> list[dict[str, Any]]:
        """Each queue with how many of the project's steps wait there for someone to claim them."""
        out: dict[str, dict[str, Any]] = {}
        for t in self.work(project, self.svc.unclaimed()):
            q = out.setdefault(str(t.queue), {"queue": t.queue, "waiting": 0, "escalated": 0})
            q["waiting"] += 1
            q["escalated"] += t.escalated
        return [out[q] for q in sorted(out)]

    def has_role(self, project: str, role: str) -> bool:
        """Whether a project has a role: its own setups name it, or it is the node's own and no other project's setup does."""
        mine = {self.svc.project(s) for s in self._sites() if self.svc.has_role(s, role)}
        return project in mine or (
            project == self.own and (not mine or role in self.svc.file_roles())
        )

    def has_process(self, project: str, name: str) -> bool:
        of = {self.svc.project(r["site"]) for r in self.svc.setups.rows() if name in (r["body"].get("processes") or {})}
        return project in of or (project == self.own and not of)

    # -- which there are -------------------------------------------------------------------------------------
    @property
    def own(self) -> str:
        return self.svc.project(None)

    def _sites(self) -> list[str]:
        return [str(r["site"]) for r in self.svc.setups.rows()]

    def names(self) -> list[str]:
        return list(dict.fromkeys([self.own, *map(self.svc.project, self._sites())]))

    def listed(self) -> list[dict[str, Any]]:
        """Each project with its sites and its open cases, the node's own first. What is put off or shelved isn't counted."""
        sites = dict.fromkeys([self.svc.cfg.site, *self._sites()])
        cases = [c for c in self.svc.cases(state=CaseState.OPEN, limit=MOST) if c.aside is None]
        out = []
        for name in self.names():
            its = [c for c in cases if self.of_case(c) == name]
            out.append(
                {
                    "name": name,
                    "sites": sorted(s for s in sites if self.svc.project(s) == name),
                    "exercise": any(self.svc.exercise(s) is not None for s in sites if self.svc.project(s) == name),
                    "own": name == self.own,
                    "open": len(its),
                    "urgent": sum(c.priority is Priority.URGENT or c.triage is Triage.PENDING for c in its),
                }
            )
        return out
