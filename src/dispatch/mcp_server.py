"""MCP server, so agents can start cases and work tasks with the same operations as the HTTP API.

    dispatch mcp                                   # stdio, for Claude Code / Claude Desktop
    dispatch mcp --transport http --port 8101      # streamable HTTP

Claude Code: ``claude mcp add dispatch -- dispatch mcp -c /etc/dispatch/dispatch.yaml``

Over HTTP, once the config has ``http.callers``, an agent needs its own token and is recorded under the name that token
belongs to. Without callers, and over stdio, it is recorded as an agent under the name it gives: what only a person may do is
done over HTTP.
"""

from __future__ import annotations

from typing import Any

from .by_project import ByProject
from .decisions import DecisionMade
from .errors import WorkError
from .handover import HandoverState
from .models import ActorKind, CaseState, Priority
from .service import DispatchService
from .signin import Door, May

INSTRUCTIONS = """Dispatch is the work system: cases (one per thing that needs handling) made of tasks (steps for a
person, a role's queue or an agent), each with an SLA. Typical flow: list_processes -> my_work for a person or
'agent:<name>' -> get_case for context -> claim_task -> complete_task with a result that fits the task's form.
Cases opened by alerts start in triage (triage_queue); a person accepts, declines or merges them, never an agent.
Before advising on a thing, list_decisions says what people decided about it before, and why.
A task whose 'decision' is set can't be done without one, and only a person makes it.
Dispatch decides who does what and by when; it never acts on equipment (that is Helm) or judges data (Sigint)."""


def agent_name(given: str) -> str:
    """The name to record for a caller that only says who it is: always an agent's."""
    given = given.strip()
    return given if ActorKind.of(given) is ActorKind.AGENT else f"agent:{given}" if given else "agent"


def build_server(svc: DispatchService) -> Any:
    from fastmcp import FastMCP
    from fastmcp.server.auth import AccessToken, TokenVerifier
    from fastmcp.server.dependencies import get_access_token

    http = svc.cfg.http
    door = Door(None, [c for c in http.callers if c.kind is not ActorKind.PERSON], None, svc.roles_of)

    class Callers(TokenVerifier):
        async def verify_token(self, token: str) -> AccessToken | None:
            who = door.caller(token)
            if who is None or who.name is None or who.exercises is not None or who.cases_of is not None:  # HTTP only
                return None
            return AccessToken(token=token, client_id=who.name, scopes=[str(m) for m in who.may])

    def me(given: str) -> str:
        """Who is calling, once their token says so; else the agent they say they are."""
        token = get_access_token()
        if token is None:
            return agent_name(given)
        if May.WORK not in token.scopes:
            raise PermissionError(f"{token.client_id} may only read")
        if given not in ("agent", token.client_id):
            raise PermissionError(f"this token is {token.client_id}'s, so it can't act as {given}")
        return token.client_id

    mcp = FastMCP(name="dispatch", instructions=INSTRUCTIONS, auth=Callers() if http.callers else None)

    @mcp.tool
    def list_processes() -> list[dict[str, Any]]:
        """Every process a case can follow, with its steps, SLAs and forms."""
        return [svc.process(p.name) for p in svc.processes.all()]

    @mcp.tool
    async def start_case(
        process: str,
        title: str,
        entities: list[str] | None = None,
        data: dict[str, Any] | None = None,
        priority: str = "normal",
        queue: str | None = None,
        actor: str = "agent",
    ) -> dict[str, Any]:
        """Start a case. entities are Lattice ids; priority is low, normal, high or urgent."""
        c = await svc.start_case(
            process, title, entities=entities, data=data, priority=Priority(priority), queue=queue, actor=me(actor)
        )
        return svc.case_detail(c.id)

    @mcp.tool
    def my_work(person: str, roles: list[str] | None = None) -> list[dict[str, Any]]:
        """What's waiting on a person (or 'agent:<name>'): escalated first, then priority, then due."""
        return [t.model_dump(mode="json") for t in svc.work_for(person, roles)]

    @mcp.tool
    def get_case(case_id: str) -> dict[str, Any]:
        """One case with its tasks and full history."""
        return svc.case_detail(case_id)

    @mcp.tool
    def list_projects() -> list[dict[str, Any]]:
        """The projects this Dispatch has work of: the namespace in Lattice (name), its sites, whether it is an exercise (not
        real), and how many cases are open there."""
        return ByProject(svc).listed()

    @mcp.tool
    def open_cases(entity: str | None = None, limit: int = 50, project: str | None = None) -> list[dict[str, Any]]:
        """Open cases, newest first, optionally only those about one Lattice entity, or of one project from list_projects."""
        which: dict[str, Any] = {"state": CaseState.OPEN, "entity": entity}
        rows = ByProject(svc).cases(project, limit, **which) if project else svc.cases(limit=limit, **which)
        return [c.model_dump(mode="json") for c in rows]

    @mcp.tool
    async def claim_task(task_id: str, person: str) -> dict[str, Any]:
        """Take a task so nobody else works it."""
        return (await svc.claim(task_id, me(person))).model_dump(mode="json")

    @mcp.tool
    async def complete_task(
        task_id: str, by: str, result: dict[str, Any] | None = None, decided: str = "", why: str = ""
    ) -> dict[str, Any]:
        """Finish a task. result must fit the task's form; {"close": "<outcome>"} closes the case early. When the task's
        decision is set, a person also says what they decided, and why, unless it is one of its options and not in the task's
        unsafe. Only a person can finish a task that a person has."""
        made = DecisionMade(decided=decided, why=why) if decided or why else None
        return await svc.complete(task_id, me(by), result, made)

    @mcp.tool
    async def decide_case(
        case_id: str, person: str, decided: str, why: str = "", options: list[str] | None = None
    ) -> dict[str, Any]:
        """Keep what a person decided on a case, open or ended, and why. options are what else they considered. Agents propose; a
        person decides, over HTTP."""
        return await svc.decide(case_id, me(person), DecisionMade(decided=decided, why=why, options=options or []))

    @mcp.tool(annotations={"readOnlyHint": True})
    def list_decisions(entity: str | None = None, process: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        """What people decided on past cases, newest first: what, why, on what evidence, by whom, and the process step it came
        under. entity is a Lattice id."""
        return [d.model_dump(mode="json") for d in svc.find_decisions(entity=entity, process=process, limit=limit)]

    @mcp.tool(annotations={"readOnlyHint": True})
    def list_retrospectives(entity: str | None = None, process: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        """What people learned from past cases, newest first: what happened, why, the lesson and what was left to do. entity is a
        Lattice id. Writing one is for people."""
        return [r.model_dump(mode="json") for r in svc.find_retrospectives(entity=entity, process=process, limit=limit)]

    @mcp.tool(annotations={"readOnlyHint": True})
    def get_measures(days: int = 7) -> dict[str, Any]:
        """How well the last days (up to 90) of alarms and cases were handled: the median and longest time to accept and decide,
        in seconds, each with how many it is of; what ended with nobody accepting it; late steps; pages and handovers."""
        return svc.measures(days).model_dump(mode="json")

    @mcp.tool
    async def hand_off_task(
        task_id: str, by: str, queue: str | None = None, agent: str | None = None, note: str = ""
    ) -> dict[str, Any]:
        """Put a task in a role's queue, or give it to an agent, whoever has it now: exactly one of the two. This frees
        a step whose assignee is away, so that someone in the queue can claim it. who_is_on_call lists the roles that have
        a queue. note says what they should know. Offering a task to a person is for people."""
        if bool(queue) == bool(agent):
            raise WorkError("hand off to exactly one of queue or agent")
        return (await svc.handoff(task_id, me(by), queue=queue, agent=agent, note=note)).model_dump(mode="json")

    @mcp.tool
    def who_is_on_call(role: str | None = None) -> list[dict[str, Any]]:
        """Who holds each role now, or one role: the people, why, until when, and who is next."""
        return [o.model_dump(mode="json") for o in ([svc.on_call(role)] if role else svc.rota())]

    @mcp.tool
    async def draft_handover(person: str) -> dict[str, Any]:
        """What a person would hand over now: their open cases, steps and waiting commands, a first note, and who is on
        next. Changes nothing; offering and accepting a handover is for people."""
        return await svc.handovers.draft(person)

    @mcp.tool
    def list_handovers(person: str | None = None, open_only: bool = True) -> list[dict[str, Any]]:
        """Handovers with their notes, newest first: all, or those a person offered, was offered or accepted."""
        state = HandoverState.OFFERED if open_only else None
        return [h.model_dump(mode="json") for h in svc.handovers.find(person, state)]

    @mcp.tool(annotations={"readOnlyHint": True})
    def list_set_aside() -> dict[str, list[dict[str, Any]]]:
        """What nobody is paged about for now: alarms a person shelved (until when, why, how often each went off since) and
        repairs they deferred, with the limits that hold until each is due. Shelving and deferring are for people. ``changes``
        are those that wait for a second person, which people answer."""
        return {
            "shelved": [s.model_dump(mode="json") for s in svc.shelf.shelved()],
            "deferrals": [d.model_dump(mode="json") for d in svc.shelf.deferrals()],
            "changes": [w.model_dump(mode="json") for w in svc.second.waiting()],
        }

    @mcp.tool(annotations={"readOnlyHint": True})
    def list_notes(person: str | None = None) -> list[dict[str, Any]]:
        """What people noted on a case, a thing or the shift and isn't done, newest first, with when each is to be reminded. All,
        or what one person has. Writing notes is for people."""
        return [n.model_dump(mode="json") for n in svc.notes.find(person)]

    @mcp.tool(annotations={"readOnlyHint": True})
    def list_visits(site: str | None = None) -> list[dict[str, Any]]:
        """Who has said that they are out at a place: where, until when, when they check in next and whether that is late. It
        holds only what people said, so never conclude from it that nobody is at a place.
        Saying that somebody is safe is for people."""
        return [v.model_dump(mode="json") for v in svc.visits.find(site=site)]

    @mcp.tool(annotations={"readOnlyHint": True})
    def list_routines(site: str | None = None) -> list[dict[str, Any]]:
        """What starts by the clock: when each routine opens a case next, when it last did, and whether that
        case is still open."""
        return [r.model_dump(mode="json") for r in svc.routines.find(site=site)]

    @mcp.tool(annotations={"readOnlyHint": True})
    async def who_is_at_case(case_id: str) -> dict[str, Any]:
        """Who has said that they are where a case is, or at something it affects. unsure says why somebody may be missing."""
        return (await svc.visits.at_case(case_id)).model_dump(mode="json")

    @mcp.tool
    def triage_queue() -> list[dict[str, Any]]:
        """Open cases waiting in triage (accept, decline or merge), oldest first."""
        return [c.model_dump(mode="json") for c in svc.triage_queue()]

    @mcp.tool
    async def accept_case(case_id: str, person: str) -> dict[str, Any]:
        """Take a case out of triage for a person. Agents propose; a person accepts, over HTTP."""
        return await svc.accept(case_id, me(person))

    @mcp.tool
    async def decline_case(case_id: str, person: str, reason: str = "") -> dict[str, Any]:
        """Close a case in triage as not a real problem; its source learns it was a false alarm."""
        return await svc.decline(case_id, me(person), reason)

    @mcp.tool
    async def merge_case(case_id: str, into: str, person: str) -> dict[str, Any]:
        """Close a case in triage into another open case about the same problem."""
        return await svc.merge(case_id, into, me(person))

    @mcp.tool
    async def send_message(case_id: str, name: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
        """Send a named message into a running case, such as 'cleared'."""
        return await svc.message(case_id, name, data, actor=me("agent"))

    return mcp
