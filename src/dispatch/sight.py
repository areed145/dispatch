"""What a caller with a limit sees and may do. One for exercises has its own sites' cases, steps, handovers and visits, and
nothing that is real. One with ``cases_of`` reads one project's cases and what was decided on them.

The first gets the routes in ``ROUTES`` and the second those in ``CASE_ROUTES``, and no other, so a new route is closed to
them until somebody has thought of what it would show. Everybody else sees everything, as before.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from .by_project import ByProject
from .models import Case
from .paging import site_of

if TYPE_CHECKING:
    from .service import DispatchService

log = logging.getLogger("dispatch.sight")

ROUTES = {
    "GET": {"/api/cards", "/api/me", "/api/setups/{site}", "/api/on-call", "/cases", "/cases/{case_id}",
            "/cases/{case_id}/visits", "/visits", "/visits/sites", "/routines", "/waiting-changes",
            "/handovers/draft", "/handovers/{handover_id}"},
    "PUT": {"/api/setups/{site}"},
    "DELETE": {"/api/setups/{site}", "/api/on-call/overrides/{override_id}"},
    "POST": {
        *(f"/cases/{{case_id}}/{does}" for does in ("accept", "decline", "merge", "decisions", "shelve", "defer", "resume",
                                                   "retrospective", "retrospective/skip")),
        *(f"/tasks/{{task_id}}/{does}" for does in ("claim", "release", "handoff", "complete")),
        "/handovers", *(f"/handovers/{{handover_id}}/{does}" for does in ("accept", "decline", "withdraw")),
        "/visits", *(f"/visits/{{visit_id}}/{does}" for does in ("check-in", "end")),
        *(f"/waiting-changes/{{change_id}}/{does}" for does in ("agree", "turn-down")),
    },
}  # fmt: skip
CASE_ROUTES = {"/api/cards", "/api/projects", "/cases", "/cases/{case_id}", "/decisions", "/work"}  # to read
ONLY_CASES = "{} may only read the cases of {}"
AT_ONCE = 500  # cases read at a time while looking for enough of theirs


class Sight:
    """What one caller may see. ``only`` has the sites of the exercises it is for, None for anybody else. ``project`` is the one
    whose cases it reads, for a caller that reads nothing else."""

    def __init__(self, svc: DispatchService, only: Iterable[str] | None, project: str | None = None) -> None:
        self.svc, self.project = svc, project
        self._processes: dict[str, bool] = {}  # whether each is the project's
        self.sites = None if only is None else {s for s in only if svc.exercise(s) is not None}

    def of(self, site: str | None) -> bool:
        if self.project is not None:
            return self.svc.project(site) == self.project
        return self.sites is None or site in self.sites

    def site(self, case_id: str) -> str | None:
        """The site a case is about, also one that the Dispatch there works."""
        return self.svc.sites.owner("cases", case_id) or site_of(self.svc.case(case_id))

    def shows(self, c: Case) -> bool:
        """Whether a case is theirs, by the site it is about. For a project so must its process be, since a case that somebody
        starts by hand may name no site."""
        if self.project is None:
            return self.of(site_of(c))
        if c.process not in self._processes:
            known = c.process in self.svc.file.processes or ByProject(self.svc).has_process(self.project, c.process)
            self._processes[c.process] = known
        return self._processes[c.process] and self.of(site_of(c))

    def case(self, case_id: str) -> None:
        """Nothing, or ``LookupError`` as for one that isn't there. So do the others here."""
        if self.project is not None:  # what a case is about counts here, not the site that works it
            copy = self.svc.sites.detail(case_id)
            if not self.shows(Case.model_validate(copy) if copy else self.svc.case(case_id)):
                raise LookupError(f"no case {case_id!r}")
        elif self.sites is not None and not self.of(self.site(case_id)):
            raise LookupError(f"no case {case_id!r}")

    def has(self, case_id: str) -> bool:
        try:
            self.case(case_id)
        except LookupError:
            return False
        return True

    def task(self, task_id: str) -> None:
        site = self.svc.sites.owner("tasks", task_id) or self.site(self.svc.task(task_id).case_id)
        if not self.of(site):
            raise LookupError(f"no task {task_id!r}")

    def handover(self, handover_id: str) -> None:
        h = self.svc.handovers.get(handover_id)
        sites = {self.site(i) for i in (*(c.id for c in h.cases), *(t.case_id for t in h.tasks))}
        if not all(map(self.of, sites or {self.svc.exercise_of(h.by)})):
            raise LookupError(f"no handover {handover_id!r}")

    def handed(self, h: dict[str, Any]) -> dict[str, Any]:
        """A handover, or a draft of one, with what is theirs in it. A real person's says what else they have put aside."""
        if self.sites is None:
            return h
        theirs = {"aside": [x for x in h["aside"] if self.of(x.get("site"))]}
        if "queued" in h:
            theirs["queued"] = [x for x in h["queued"] if self.of(self.site(x["case_id"]))]
        if not self.of(self.svc.exercise_of(h["by"])):
            theirs |= {"commands": [], "problems": [], "notes": []}
        return h | theirs

    def visit(self, visit_id: str) -> None:
        if not any(v.id == visit_id and self.of(v.site) for v in self.svc.visits.find(ended=True)):
            raise LookupError(f"no visit {visit_id!r}")

    def change(self, change_id: str) -> None:
        if not any(w.id == change_id and self.of(w.site) for w in self.svc.second.waiting()):
            raise LookupError(f"no change {change_id!r} is waiting")

    def override(self, override_id: str) -> None:
        if not any(o.id == override_id and self.role(o.role) for o in self.svc.overrides()):
            raise LookupError(f"no override {override_id!r}")

    def cases(self, limit: int, **which: Any) -> list[Case]:
        """The newest of their cases: however many newer ones there are elsewhere, they get ``limit`` of their own."""
        read = max(limit, AT_ONCE)
        while True:
            rows = self.svc.cases(limit=read, **which)
            found = [c for c in rows if self.shows(c)]
            if len(found) >= limit or len(rows) < read:
                return found[:limit]
            read *= 4

    def role(self, role: str | None) -> bool:
        """Whether a role is theirs: a setup of one of their sites' projects has it, and nothing else does."""
        if self.sites is None:
            return True
        return role is not None and any(self.svc.has_role(s, role) for s in self.sites) and (
            role not in self.svc.others_names(self.sites))


def open_to(route: str | None, method: str, name: str | None) -> None:
    """Refuse a caller for exercises a route that isn't for it."""
    if route not in ROUTES.get(method, ()):
        raise HTTPException(403, f"{name} is for exercises only, and this isn't part of one")


def fence(request: Request, name: str | None, sight: Sight) -> None:
    """Refuse a caller for exercises a route that isn't for it, and what isn't its own on one that is."""
    open_to(getattr(request.scope.get("route"), "path", None), request.method, name)
    ids = request.path_params
    looks = {"case_id": sight.case, "task_id": sight.task, "handover_id": sight.handover, "visit_id": sight.visit,
             "override_id": sight.override, "change_id": sight.change}  # fmt: skip
    try:
        for what, look in looks.items():
            if what in ids:
                look(ids[what])
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    if request.method == "GET" and "site" in ids and not sight.of(ids["site"]):
        raise HTTPException(404, f"no setup for site {ids['site']!r}")
    request.state.kept_apart = name


def reads_cases(request: Request, name: str | None, sight: Sight) -> None:
    """Refuse a caller that reads one project's cases everything else. Another project's case isn't there for it."""
    if request.method != "GET" or getattr(request.scope.get("route"), "path", None) not in CASE_ROUTES:
        raise HTTPException(403, ONLY_CASES.format(name, sight.project))
    if (case_id := request.path_params.get("case_id")) is not None and not sight.has(case_id):
        raise HTTPException(404, f"no case {case_id!r}")


def quietly(name: str, e: HTTPException) -> JSONResponse:
    """A refusal for a caller for exercises. Why can name what is real, such as everybody who has a role, so the log has it."""
    if e.status_code == 403:  # these name only what they sent
        return JSONResponse({"detail": e.detail}, e.status_code)
    log.warning("%s was refused (%s): %s", name, e.status_code, e.detail)
    return JSONResponse({"detail": "That can't be done as things are. Dispatch's log says why"}, e.status_code)
