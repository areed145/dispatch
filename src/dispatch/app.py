"""The HTTP API and the consoles, served by ``dispatch serve`` (default port 8100): the terminal console at ``/``
(:mod:`dispatch.terminal`) and the web page at ``/web``.

Every route except those and ``/healthz`` needs ``Authorization: Bearer <token>`` when any kind of token is set; see
:mod:`dispatch.signin` for the kinds and for who a request is from.
"""

from __future__ import annotations

import json
import logging
import secrets
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated, Any, TypeVar

import httpx
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from starlette.routing import Match

from . import __version__, cards
from .by_project import MOST, ByProject
from .changes import ChangeStage, ProcessChange
from .config import Config
from .db import Database
from .decisions import DecisionMade
from .errors import Unreachable, WorkError
from .handover import HandoverState, Note, Scope
from .measures import MOST_DAYS
from .models import CaseState, Priority, Triage
from .node import make_bus, mount_basics
from .recipients import RecipientRule
from .retrospectives import RetrospectiveRule, RetrospectiveWritten
from .rules import RuleChange
from .second_person import Asked
from .service import DispatchService
from .setups import NotTheirs, Setup
from .sight import ONLY_CASES, Sight, open_to, quietly
from .signin import Door, Installer, May, Reader, Worker, may_change, sent_by_hub, sent_on
from .sites import PASSED

T = TypeVar("T")
log = logging.getLogger("dispatch")


# Whoever the token says is asking. A name here has to be the same one.
Named = Field(None, description="Who is asking. Needed only when the token doesn't say")


Project = Annotated[str | None, Query(min_length=1, description="Only of this project, as GET /api/projects names it")]


Why = Annotated[str, Query(max_length=500, description="For what takes two people: why, for whoever agrees")]
Until = Annotated[datetime | None, Query(description="For a rule that takes two people: when it comes back by itself")]
Override = Annotated[bool, Query(description="End what somebody else asked for and two people agreed on, which needs a why too")]


class CaseIn(BaseModel):
    process: str = Field(examples=["queue_item"])
    title: str = Field(examples=["Check the boiler pressure"])
    entities: list[str] = Field(default_factory=list)
    data: dict[str, Any] = Field(default_factory=dict)
    priority: Priority = Priority.NORMAL
    key: str | None = None
    queue: str | None = None
    assignee: str | None = None
    correlation: str | None = None
    actor: str | None = Field(None, description="Who is asking; `api` when neither this nor the token says")


class Who(BaseModel):
    person: str | None = Named


class HandoffIn(BaseModel):
    by: str | None = Named
    person: str | None = None
    queue: str | None = None
    agent: str | None = None
    note: str = Field("", description="What they should know before they take it")


class HandoverIn(BaseModel):
    by: str | None = Named
    person: str | None = Field(None, description="Who it is for, or")
    role: str | None = Field(None, description="the role whose holder it is for")
    note: Note = Field(default_factory=Note, description="Its summary is written from the scope when left out")
    scope: Scope | None = Field(None, description="Everything the person has, when left out")


StayClosed: Any = Field(
    None, description="Why the case stays closed though an alarm of it is still on. Left out, such an alarm opens a case again"
)


CloseAnyway: Any = Field(
    None, description="Why the case closes now though something it took down isn't back. Left out, it waits until everything is"
)


class CompleteIn(BaseModel):
    by: str | None = Named
    result: dict[str, Any] = Field(default_factory=dict)
    decision: DecisionMade | None = Field(None, description="Needed while the task's own `decision` is set")
    stay_closed: str | None = StayClosed
    close_anyway: str | None = CloseAnyway


class DecisionIn(DecisionMade):
    by: str | None = Named


class RetrospectiveIn(RetrospectiveWritten):
    by: str | None = Named


class SkipIn(BaseModel):
    by: str | None = Named
    reason: str = Field("", max_length=1000)


class MessageIn(BaseModel):
    name: str = Field(examples=["cleared"])
    data: dict[str, Any] = Field(default_factory=dict)
    actor: str | None = Field(None, description="Who is asking; `api` when neither this nor the token says")


class DeclineIn(BaseModel):
    by: str | None = Named
    reason: str = ""


class MergeIn(BaseModel):
    by: str | None = Named
    into: str = Field(description="The open case this one is the same problem as")


class CaseUpdate(BaseModel):
    actor: str | None = Named
    priority: Priority | None = None
    close: str | None = None
    cancel: str | None = None
    decision: DecisionMade | None = Field(None, description="Needed to end a case whose process requires one, if it has none")
    stay_closed: str | None = StayClosed
    close_anyway: str | None = CloseAnyway


class BackIn(Who):
    override: bool = Field(False, description="End what somebody else asked for and two people agreed on, which needs a why too")
    why: str = Field("", max_length=500)


class AnswerIn(BaseModel):
    by: str | None = Named
    why: str = Field("", max_length=500, description="Needed to turn down what somebody else asked for")


class ShelveCaseIn(BaseModel):
    by: str | None = Named
    until: datetime = Field(description="When it comes back by itself, with an offset")
    reason: str = Field(description="Why nobody needs to hear of it until then")


class ShelveIn(ShelveCaseIn):
    alarm: str = Field(description="The alarm's name: its record", examples=["front-door-open"])
    entity: str | None = Field(None, description="Only when it is about this thing. Left out: wherever it goes off")
    title: str = Field("", description="What it is called in lists. Its name, when left out")
    entity_name: str = Field("", max_length=200, description="What to call that thing in the reminder")
    put_off: bool = Field(False, description="Keep the reason as a note on that thing, and remind of it when the time is up")
    site: str | None = Field(None, description="Only at this site. Refused when another Dispatch works its cases")


class NoteIn(BaseModel):
    by: str | None = Named
    text: str = Field(examples=["Unit B sounds rough, look again"])
    remind: str | None = Field(
        None,
        description="When to be reminded: after a while (`20m`), at a time on the site's clock (`15:00`), on a day (`tomorrow`, "
        "`Friday 14:00`), or an ISO time",
    )


class LooseNoteIn(NoteIn):
    entity: str | None = Field(None, description="The Lattice id of the thing it is about; none for one about the shift")
    entity_name: str | None = Field(None, max_length=200, description="What to call that thing in the reminder")


class RemindIn(BaseModel):
    by: str | None = Named
    remind: str | None = Field(description="As when it was written. Null or empty: not to be reminded after all")


class DeferIn(BaseModel):
    by: str | None = Named
    due: datetime = Field(description="When the repair is due after all, with an offset")
    reason: str = Field(description="Why it can't be done now")
    limits: list[str] = Field(default_factory=list, description="What must or must not be done meanwhile")


class VisitIn(BaseModel):
    by: str | None = Named
    person: str | None = Field(None, description="Who is out there, when it isn't whoever says so")
    place: str = Field(description="The place: its id in Lattice, or another reference Lattice knows it by")
    site: str | None = Field(None, description="Needed when several sites here keep visits")
    until: datetime = Field(description="When they mean to be out, with an offset")
    every: str | None = Field(None, description="The longest between two check-ins. The site's when left out", examples=["30m"])
    note: str = Field("", description="Such as what they are there for")


class CheckInIn(BaseModel):
    by: str | None = Named
    until: datetime | None = Field(None, description="When they mean to be out now, if that changed")


class VisitEndIn(BaseModel):
    by: str | None = Named


class OverrideIn(BaseModel):
    role: str = Field(examples=["on-call"])
    person: str
    by: str | None = Named
    ends: datetime = Field(description="When the rota takes over again, with an offset")
    starts: datetime | None = Field(default=None, description="Now, when left out")


def build_service(cfg: Config) -> DispatchService:
    return DispatchService(cfg, Database(cfg.store), make_bus(cfg))


async def _theirs(sight: Sight, case_id: str) -> None:
    sight.case(case_id)


async def call(fn: Callable[[], Awaitable[T]]) -> T:
    try:
        return await fn()
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except WorkError as e:
        raise HTTPException(409, str(e)) from e


def _serve_terminal(app: FastAPI, cfg: Config) -> bool:
    """Serve the terminal console at ``/``, working this Dispatch over its own API. False when it can't be."""
    http = cfg.http
    if not http.console:
        return False
    if (cfg.sign_in or http.callers) and not http.token:
        log.info("no terminal console at /: it uses http.token, and there is none")
        return False
    try:
        from .terminal import mount
        from .tui import MOVED, TABS
    except ImportError as e:
        log.warning("the terminal console needs the tui extra (%s); serving the web page only", e)
        return False
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(http.host, http.host)
    command = [sys.executable, "-m", "dispatch", "--url", f"http://{f'[{host}]' if ':' in host else host}:{http.port}"]
    if http.console_person:
        command += ["--person", http.console_person]
    if not (http.console_sign_in and http.token) and not http.console_act:
        command.append("--read-only")  # nobody has said who they are
    mount(app, piece="dispatch", command=command, env={"DISPATCH_TOKEN": http.token} if http.token else {}, token=http.token,
          sign_in=http.console_sign_in, tabs=[*TABS, *MOVED], limit=http.consoles)  # fmt: skip
    return True


def _said(body: str) -> dict[str, Any]:
    try:
        said = json.loads(body or "{}")
    except ValueError:
        return {}
    return said if isinstance(said, dict) else {}


def _named_in(body: str) -> str | None:
    """Who a request to change something says it is from."""
    said = _said(body)
    named = (said.get(k) for k in ("by", "actor", "person"))
    return next((n.strip() for n in named if isinstance(n, str) and n.strip()), None)


def _with_sites(app: FastAPI, svc: DispatchService) -> None:
    """At a hub, send what changes another site's case to the Dispatch there. At a site, do what the hub sends."""
    door: Door = app.state.door

    @app.middleware("http")
    async def elsewhere(request: Request, go: Callable[[Request], Awaitable[Response]]) -> Response:
        found = PASSED.match(request.url.path) if svc.sites.names and request.method in ("POST", "PATCH") else None
        site = svc.sites.owner(found[1], found[2]) if found else None
        if site is None:
            return await go(request)
        authorization = request.headers.get("authorization", "")
        apart = None
        try:
            who = await door.who(authorization)
            apart = who.name if who.exercises is not None else None
            if who.cases_of is not None:
                raise HTTPException(403, ONLY_CASES.format(who.name, who.cases_of))
            if May.WORK not in who.may:
                raise HTTPException(403, f"{who.name or 'this token'} may only read")
            asked = {"method": request.method, "path": request.url.path, "body": (await request.body()).decode()}
            if who.exercises is not None:
                try:  # as the site will read it, whatever it is encoded in
                    asked["body"] = json.dumps(json.loads(await request.body() or b"{}"))
                except ValueError as e:
                    raise HTTPException(422, "the body isn't JSON") from e
                sight, into = Sight(svc, who.exercises), _said(asked["body"]).get("into")
                routes = (r for r in app.routes if r.matches(request.scope)[0] is Match.FULL)
                open_to(getattr(next(routes, None), "path", None), request.method, who.name)
                try:
                    if not sight.of(site):
                        raise LookupError(f"nothing of {who.name}'s is there")
                    if into:
                        sight.case(str(into))
                except LookupError as e:
                    raise HTTPException(404, str(e)) from e
            if name := who.name or _named_in(asked["body"]):  # only here is it known who is made up
                svc.keep_apart(name, site, f"what {site} works")
            status, body = await svc.sites.pass_on(site, asked | {"who": sent_on(door, who, authorization)})
        except HTTPException as e:
            return quietly(apart, e) if apart else JSONResponse({"detail": e.detail}, e.status_code)
        except Unreachable as e:
            return JSONResponse({"detail": str(e)}, 504 if e.unsure else 503)
        except WorkError as e:
            return quietly(apart, HTTPException(409, str(e))) if apart else JSONResponse({"detail": str(e)}, 409)
        if apart and status >= 400:
            return quietly(apart, HTTPException(status, str(body)))
        return JSONResponse(body, status)

    async def do(asked: dict[str, Any]) -> dict[str, Any]:
        key = secrets.token_urlsafe(24)
        try:
            door.vouched[key] = await sent_by_hub(door, asked.get("who") or {})
            inside = httpx.ASGITransport(app=app, raise_app_exceptions=False)
            async with httpx.AsyncClient(transport=inside, base_url="http://hub") as http:
                headers = {"authorization": f"Bearer {key}", "content-type": "application/json"}
                r = await http.request(asked["method"], asked["path"], content=str(asked.get("body") or ""), headers=headers)
            if r.status_code >= 500:  # it broke on the way, so nobody can say what was done
                raise RuntimeError(f"{asked['path']} answered {r.status_code}")
            return {"status": r.status_code, "body": r.json()}
        except HTTPException as e:
            return {"status": e.status_code, "body": {"detail": e.detail}}
        finally:
            door.vouched.pop(key, None)

    if svc.hub:
        svc.hub.do = do


def create_app(
    cfg: Config, service: DispatchService | None = None, *, start: bool = True, transport: httpx.AsyncBaseTransport | None = None
) -> FastAPI:
    svc = service or build_service(cfg)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if start:
            await svc.start()
        try:
            yield
        finally:
            if start:
                await svc.stop()

    app = FastAPI(
        title="Dispatch",
        version=__version__,
        lifespan=lifespan,
        description="The work system: cases, tasks, queues and SLAs, started from events on Relay.",
    )
    app.state.service = svc

    @app.exception_handler(Asked)
    async def asked(_: Request, e: Asked) -> JSONResponse:
        """It takes two people, so nothing was changed yet: 202, with what waits."""
        return JSONResponse({"asked": True, "waiting": e.waiting.model_dump(mode="json"), "says": str(e)}, 202)

    app.state.door = Door(cfg.http.token, cfg.http.callers, cfg.sign_in, svc.roles_of, transport)
    _with_sites(app, svc)

    @app.exception_handler(HTTPException)
    async def refused(request: Request, e: HTTPException) -> Response:
        name = getattr(request.state, "kept_apart", None)
        return quietly(name, e) if name else await http_exception_handler(request, e)

    mount_basics(app, svc.health)
    if not _serve_terminal(app, cfg):

        @app.get("/", include_in_schema=False)
        async def console() -> RedirectResponse:
            return RedirectResponse("web")

    @app.get("/api/info")
    async def info(who: Reader) -> dict[str, Any]:
        return svc.info() | {"version": __version__}

    @app.get("/api/projects", summary="The projects this Dispatch has work of")
    async def projects(who: Reader) -> list[dict[str, Any]]:
        """Each is a namespace in Lattice (``name``) and its ``sites``; ``own`` is this node's. ``open`` counts its open cases,
        but not those put off or shelved, and ``urgent`` those of the highest priority or still in triage."""
        return [p for p in ByProject(svc).listed() if who.cases_of in (None, p["name"])]

    @app.get("/api/processes")
    async def processes(who: Reader, project: Project = None) -> list[dict[str, Any]]:
        names = [p.name for p in svc.processes.all()]
        return [svc.process(n) for n in names if not project or ByProject(svc).has_process(project, n)]

    @app.get("/api/processes/{name:path}", summary="One process, with the version to send back when changing it")
    async def process(who: Reader, name: str) -> dict[str, Any]:
        """The steps new cases follow. ``changed`` says who changed them on a screen, with the site's own; ``draft`` has steps
        nobody follows yet, and the ``problems`` that keep them from being turned on."""

        async def go() -> dict[str, Any]:
            return svc.process(name)

        return await call(go)

    @app.put("/api/processes/{name:path}", summary="Change a process's steps, as a draft or for the next case")
    async def change_process(
        who: Worker, name: str, body: ProcessChange, version: int, by: str | None = None, dry_run: bool = False, why: Why = ""
    ) -> dict[str, Any]:
        """All of its steps, in place of the ones it has. Open cases keep theirs. ``dry_run`` says what is wrong with them and
        saves nothing. An agent may only draft. 409 when someone changed it since, 422 when a case would wait for no one."""
        may_change(who, draft=body.stage is ChangeStage.DRAFT)
        try:
            named = who.named(by, "by", "api")
            plan = await call(lambda: svc.change_process(name, body, named, version=version, dry_run=dry_run, why=why))
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        return plan.model_dump(mode="json")

    @app.delete("/api/processes/{name:path}", summary="Put a process back to how its site has it")
    async def restore_process(
        who: Installer, name: str, version: int, by: str | None = None, draft: bool = False, why: Why = ""
    ) -> dict[str, Any]:
        """For the next case, and without its draft. ``draft`` drops only the draft."""
        named = who.named(by, "by", "api")
        plan = await call(lambda: svc.restore_process(name, named, version=version, draft=draft, why=why))
        return plan.model_dump(mode="json")

    @app.get("/api/setups", summary="What each site adds to this node")
    async def setups(who: Reader) -> list[dict[str, Any]]:
        return [s.model_dump(mode="json", exclude_unset=True) for s in svc.setups.all()]

    @app.get("/api/setups/{site}", summary="What one site adds")
    async def setup(who: Reader, site: str) -> dict[str, Any]:
        async def go() -> dict[str, Any]:
            return svc.setup(site).model_dump(mode="json", exclude_unset=True)

        return await call(go)

    @app.put("/api/setups/{site}", summary="Set a site up")
    async def set_up(
        who: Installer, site: str, body: Setup, by: str | None = None, dry_run: bool = False, why: Why = ""
    ) -> dict[str, Any]:
        """The site's processes, triggers, roles, rotas and paging, in place of the ones it had, without a restart.
        The same setup again changes nothing; ``dry_run`` only checks it. ``warnings`` say what would reach nobody.
        409 when a name is already in the config file or another site's setup, or when open cases need what it drops."""
        try:
            named = who.named(by, "by", "api")
            plan = await call(lambda: svc.set_up(site, body, named, dry_run=dry_run, only=who.exercises, why=why))
        except NotTheirs as e:
            raise HTTPException(403, str(e)) from e
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        return plan.model_dump(mode="json")

    @app.delete("/api/setups/{site}", summary="Take a site's setup away")
    async def take_down(who: Installer, site: str, by: str | None = None, why: Why = "") -> dict[str, Any]:
        try:
            gone = await call(lambda: svc.take_down(site, who.named(by, "by", "api"), only=who.exercises, why=why))
        except NotTheirs as e:
            raise HTTPException(403, str(e)) from e
        return gone.model_dump(mode="json", exclude_unset=True)

    @app.get("/api/triggers", summary="The triggers a recipient rule can name")
    async def triggers(who: Reader, subject: str | None = None) -> list[dict[str, Any]]:
        """All of them, or those that open a case on ``subject``, such as ``sigint.lake.alert.opened``. ``to`` is whose queue
        the case goes to when no rule says otherwise."""
        return svc.triggers_for(subject)

    @app.get("/api/recipients", summary="Who hears about single alarms")
    async def recipients(who: Reader) -> list[dict[str, Any]]:
        return [r.model_dump(mode="json") for r in svc.recipients.all()]

    @app.get("/api/recipients/{alarm}", summary="One recipient rule, with the version to send back when changing it")
    async def recipient(who: Reader, alarm: str) -> dict[str, Any]:
        async def go() -> dict[str, Any]:
            return svc.recipient(alarm).model_dump(mode="json")

        return await call(go)

    @app.put("/api/recipients/{alarm}", summary="Say who hears about one alarm")
    async def set_recipient(
        who: Installer, alarm: str, body: RecipientRule, version: int | None = None, by: str | None = None,
        dry_run: bool = False, why: Why = "", until: Until = None, override: Override = False,
    ) -> dict[str, Any]:  # fmt: skip
        """A new rule, or a change to the ``version`` of it you name. The same rule again changes nothing; ``dry_run``
        only checks it. 409 when someone changed it since, 422 when nobody would hear."""
        try:
            named = who.named(by, "by", "api")
            plan = await call(lambda: svc.set_recipient(
                alarm, body, named, version=version, dry_run=dry_run, why=why, until=until, override=override))  # fmt: skip
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        return plan.model_dump(mode="json")

    @app.delete("/api/recipients/{alarm}", summary="Take a recipient rule away")
    async def remove_recipient(
        who: Installer, alarm: str, version: int, by: str | None = None, why: Why = "", override: Override = False
    ) -> dict[str, Any]:
        named = who.named(by, "by", "api")
        gone = await call(lambda: svc.remove_recipient(alarm, named, version=version, why=why, override=override))
        return gone.model_dump(mode="json")

    @app.get("/api/standing-rules", summary="The page rules and triggers that the config file or a setup brings")
    async def standing_rules(who: Reader) -> list[dict[str, Any]]:
        """Each with what a person changed about it, what it says without that, and the ``version`` to change."""
        return [r.model_dump(mode="json") for r in svc.standing_rules()]

    @app.get("/api/standing-rules/{rule}", summary="One standing rule, by its id: page:<name> or trigger:<name>")
    async def standing_rule(who: Reader, rule: str) -> dict[str, Any]:
        async def go() -> dict[str, Any]:
            return svc.standing_rule(rule).model_dump(mode="json")

        return await call(go)

    @app.put("/api/standing-rules/{rule}", summary="Turn a standing rule off or on, or change whom it tells and how")
    async def change_rule(
        who: Installer, rule: str, body: RuleChange, version: int, by: str | None = None, dry_run: bool = False,
        why: Why = "", until: Until = None, override: Override = False,
    ) -> dict[str, Any]:  # fmt: skip
        """A change to the ``version`` you name, in place of what was changed before; what you leave out is as the site has
        it. The same change again changes nothing, and ``dry_run`` only checks it. 409 when someone changed it since, 422
        when nobody would hear or the rule can't be changed that way."""
        try:
            named = who.named(by, "by", "api")
            plan = await call(lambda: svc.change_rule(
                rule, body, named, version=version, dry_run=dry_run, why=why, until=until, override=override))  # fmt: skip
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        return plan.model_dump(mode="json")

    @app.delete("/api/standing-rules/{rule}", summary="Put a standing rule back as the site has it")
    async def restore_rule(
        who: Installer, rule: str, version: int, by: str | None = None, why: Why = "", override: Override = False
    ) -> dict[str, Any]:
        named = who.named(by, "by", "api")
        plan = await call(lambda: svc.restore_rule(rule, named, version=version, why=why, override=override))
        return plan.model_dump(mode="json")

    @app.post("/cases", status_code=201)
    async def start_case(who: Worker, body: CaseIn) -> dict[str, Any]:
        async def go() -> dict[str, Any]:
            c = await svc.start_case(
                body.process,
                body.title,
                entities=body.entities,
                data=body.data,
                priority=body.priority,
                key=body.key,
                queue=body.queue,
                assignee=body.assignee,
                correlation=body.correlation,
                actor=who.named(body.actor, "actor", "api"),
            )
            return svc.case_detail(c.id)

        return await call(go)

    @app.get("/cases")
    async def cases(
        who: Reader,
        state: CaseState | None = None,
        process: str | None = None,
        entity: str | None = None,
        triage: Triage | None = None,
        decision_owed_by: str | None = None,
        retrospective_owed_by: str | None = None,
        site: str | None = None,
        project: Project = None,
        limit: int = Query(100, ge=1, le=1000),
    ) -> list[dict[str, Any]]:
        """Newest first. ``decision_owed_by`` keeps those that closed by themselves before that person said what they decided,
        and ``retrospective_owed_by`` the big ones that person hasn't looked back on. ``copied`` is set on a case that another
        site's Dispatch works: which site, whether it answers, and when it last did."""
        which: dict[str, Any] = {
            "state": state,
            "process": process,
            "entity": entity,
            "triage": triage,
            "decision_owed_by": decision_owed_by,
            "retrospective_owed_by": retrospective_owed_by,
            "site": site,
        }
        if who.exercises is not None:
            rows = Sight(svc, who.exercises).cases(limit, **which)
        elif who.cases_of is not None:
            rows = Sight(svc, None, who.cases_of).cases(limit, **which) if project in (None, who.cases_of) else []
        else:
            rows = ByProject(svc).cases(project, limit, **which) if project else svc.cases(limit=limit, **which)
        return [c.model_dump(mode="json") for c in rows]

    @app.get("/api/cards", summary="What to show about one thing")
    async def things_cards(who: Reader, entity: str, inside: list[str] = Query([], max_length=1000)) -> dict[str, Any]:  # noqa: B008
        """Its open and past cases, as the cards that every piece offers in one shape. ``inside`` has the ids of the things in it,
        for the open cases about those."""
        find: cards.Cases = svc.cases
        if who.exercises is not None or who.cases_of is not None:
            find = Sight(svc, who.exercises, who.cases_of).cases
        return {"cards": cards.about(svc, find, entity, inside)}

    @app.get("/cases/{case_id}")
    async def case(who: Reader, case_id: str) -> dict[str, Any]:
        async def go() -> dict[str, Any]:
            return svc.case_detail(case_id)

        return await call(go)

    @app.patch("/cases/{case_id}")
    async def update_case(who: Worker, case_id: str, body: CaseUpdate) -> dict[str, Any]:
        by = who.named(body.actor, "actor")
        change = body.model_dump(include={"priority", "close", "cancel", "stay_closed", "close_anyway"})
        return await call(lambda: svc.update_case(case_id, by, **change, decision=body.decision))

    @app.post("/cases/{case_id}/decisions", status_code=201, summary="Say what was decided on a case")
    async def decide(who: Worker, case_id: str, body: DecisionIn) -> dict[str, Any]:
        """Open or ended. The case's alerts, reading and answers are kept with it as evidence. 409 when an agent asks."""
        by, made = who.named(body.by, "by"), DecisionMade.model_validate(body.model_dump(exclude={"by"}))
        return await call(lambda: svc.decide(case_id, by, made))

    @app.get("/decisions", summary="What was decided before")
    async def decisions(
        who: Reader,
        entity: str | None = None,
        case_id: str | None = None,
        process: str | None = None,
        limit: int = Query(100, ge=1, le=1000),
    ) -> list[dict[str, Any]]:
        """Newest first. ``entity`` keeps those on cases about it, or that hold an alert about it."""
        some = who.cases_of is not None
        rows = svc.find_decisions(entity=entity, case_id=case_id, process=process, limit=MOST if some else limit)
        if some:
            sight = Sight(svc, None, who.cases_of)
            rows = [d for d in rows if sight.has(d.case_id)][:limit]
        return [d.model_dump(mode="json") for d in rows]

    @app.post("/cases/{case_id}/retrospective", status_code=201, summary="Look back on a case that has ended")
    async def look_back(who: Worker, case_id: str, body: RetrospectiveIn) -> dict[str, Any]:
        """Why it happened and the lesson, beside what Dispatch knows of it. Each follow-up opens a case for who wrote it.
        409 while the case is open, and when an agent asks."""
        by, said = who.named(body.by, "by"), RetrospectiveWritten.model_validate(body.model_dump(exclude={"by"}))
        return await call(lambda: svc.look_back(case_id, by, said))

    @app.post("/cases/{case_id}/retrospective/skip", summary="Say that a big case has nothing to teach")
    async def skip_retrospective(who: Worker, case_id: str, body: SkipIn) -> dict[str, Any]:
        return await call(lambda: svc.skip_retrospective(case_id, who.named(body.by, "by"), body.reason))

    @app.get("/retrospectives", summary="What was learned from past cases")
    async def retrospectives(
        who: Reader,
        entity: str | None = None,
        case_id: str | None = None,
        process: str | None = None,
        limit: int = Query(100, ge=1, le=1000),
    ) -> list[dict[str, Any]]:
        """The newest of each case, newest first. ``entity`` keeps those on cases about it, or that hold an alert about it."""
        rows = svc.find_retrospectives(entity=entity, case_id=case_id, process=process, limit=limit)
        return [r.model_dump(mode="json") for r in rows]

    @app.get("/api/measures", summary="How well alarms and cases are handled")
    async def measures(who: Reader, days: int = Query(7, ge=1, le=MOST_DAYS)) -> dict[str, Any]:
        """The last ``days``: how soon cases were accepted and decided, and how pages and handovers went. Only what this Dispatch
        works, not a hub's copies."""
        return svc.measures(days).model_dump(mode="json")

    @app.get("/api/retrospective-rule", summary="Which cases are big enough to look back on")
    async def retrospective_rule(who: Reader) -> dict[str, Any]:
        """The rule in use, what the config file says, and the ``version`` to send back with a change."""
        return svc.retrospective_rule().model_dump(mode="json")

    @app.put("/api/retrospective-rule", summary="Say which cases are big enough to look back on")
    async def set_retrospective_rule(
        who: Installer, body: RetrospectiveRule, version: int, by: str | None = None, dry_run: bool = False
    ) -> dict[str, Any]:
        """For the cases that end from now on, in place of the config file's. ``{}`` asks about none. 409 when someone changed it
        since."""
        named = who.named(by, "by", "api")
        seen = await call(lambda: svc.set_retrospective_rule(body, named, version=version, dry_run=dry_run))
        return seen.model_dump(mode="json")

    @app.delete("/api/retrospective-rule", summary="Go by the config file again")
    async def restore_retrospective_rule(who: Installer, version: int, by: str | None = None) -> dict[str, Any]:
        named = who.named(by, "by", "api")
        return (await call(lambda: svc.set_retrospective_rule(None, named, version=version))).model_dump(mode="json")

    @app.post("/cases/{case_id}/accept")
    async def accept(who: Worker, case_id: str, body: Who) -> dict[str, Any]:
        """Take a case out of triage: it goes live and the clock to respond starts. 409 if it isn't in triage."""
        return await call(lambda: svc.accept(case_id, who.named(body.person, "person")))

    @app.post("/cases/{case_id}/decline")
    async def decline(who: Worker, case_id: str, body: DeclineIn) -> dict[str, Any]:
        """Not a real problem: closes as declined, and the source is told it was a false alarm."""
        return await call(lambda: svc.decline(case_id, who.named(body.by, "by"), body.reason))

    @app.post("/cases/{case_id}/merge")
    async def merge(who: Worker, case_id: str, body: MergeIn) -> dict[str, Any]:
        """The same problem as another open case: closes into it, and the source is told it was consequential."""
        by = who.named(body.by, "by")
        if who.exercises is not None:
            await call(lambda: _theirs(Sight(svc, who.exercises), body.into))
        return await call(lambda: svc.merge(case_id, body.into, by, roles=svc.roles_of(by, who.roles)))

    @app.post("/cases/{case_id}/shelve", summary="Shelve a case's alarms for a while")
    async def shelve_case(who: Worker, case_id: str, body: ShelveCaseIn) -> dict[str, Any]:
        """Nobody is paged about the case, and its steps don't run late, until then. Its alarms open no other case meanwhile.
        409 for longer than the site allows, for an alarm that is never shelved, and when an agent asks."""
        by = who.named(body.by, "by")
        return await call(lambda: svc.shelf.shelve_case(case_id, by, until=body.until, reason=body.reason))

    @app.post("/cases/{case_id}/defer", summary="Put a case's repair off until a date")
    async def defer(who: Worker, case_id: str, body: DeferIn) -> dict[str, Any]:
        """Its alarms are out of service and its steps are due then, when they escalate. Deferring it again changes the date, the
        reason and the limits. 409 while it is in triage, when the caller doesn't hold `deferral.approve_by`, and when an agent
        asks."""
        by = who.named(body.by, "by")
        said = body.model_dump(exclude={"by"})
        return await call(lambda: svc.shelf.defer(case_id, by, **said, roles=svc.roles_of(by, who.roles)))

    @app.post("/cases/{case_id}/resume", summary="Take a deferred or shelved case up again")
    async def resume(who: Worker, case_id: str, body: BackIn) -> dict[str, Any]:
        """Its alarms are back in service, and its steps have the time they had left."""
        by = who.named(body.person, "person")
        return await call(lambda: svc.shelf.resume(case_id, by, override=body.override, why=body.why))

    @app.get("/visits", summary="Who has said that they are out at a place")
    async def visits(
        who: Reader, site: str | None = None, project: Project = None, ended: bool = False
    ) -> list[dict[str, Any]]:
        """The one whose check-in is due first before the others; ``late`` when that has passed, with the ``case_id`` once one
        opened. ``ended`` adds past ones that are still kept. It holds what people said, so nobody listed
        doesn't mean nobody there."""
        sight, found = Sight(svc, who.exercises), svc.visits.find(project=project, site=site, ended=ended)
        return [v.model_dump(mode="json") for v in found if sight.of(v.site)]

    @app.get("/visits/sites", summary="The sites that keep visits")
    async def visit_sites(who: Reader, project: Project = None) -> list[dict[str, Any]]:
        """Each with ``every``, the longest between two check-ins, and ``grace``, how long after one was due a case opens."""
        sight = Sight(svc, who.exercises)
        return [s for s in svc.visits.sites(project) if sight.of(s["site"])]

    @app.get("/routines", summary="What starts by the clock, and when it does next")
    async def routines(who: Reader, site: str | None = None, project: Project = None) -> list[dict[str, Any]]:
        """The one that is due first before the others. ``last`` is when it last came due, with its ``case_id``, and ``open``
        whether that case still is, in which case the next time opens no other."""
        sight, found = Sight(svc, who.exercises), svc.routines.find(project=project, site=site)
        return [r.model_dump(mode="json") for r in found if sight.of(r.site)]

    @app.get("/cases/{case_id}/visits", summary="Who has said that they are where a case is")
    async def case_visits(who: Reader, case_id: str) -> dict[str, Any]:
        """``visits``, each ``because`` they are ``there`` or at something it ``affected``, and ``near`` what they and the case
        are both at. ``kept`` is whether the site keeps visits, and ``unsure`` why somebody may be missing from the list."""
        return (await call(lambda: svc.visits.at_case(case_id))).model_dump(mode="json")

    @app.post("/visits", status_code=201, summary="Say that somebody is out at a place")
    async def start_visit(who: Worker, body: VisitIn) -> dict[str, Any]:
        """It ends the one they had elsewhere. 404 for a place that Lattice doesn't know, and 409 where a site keeps no visits,
        for check-ins further apart than it allows, and when an agent asks."""
        by, said = who.named(body.by, "by"), body.model_dump(exclude={"by"})
        return (await call(lambda: svc.visits.start(by, **said))).model_dump(mode="json")

    @app.post("/visits/{visit_id}/check-in", summary="Say that somebody who is out was heard from")
    async def check_in(who: Worker, visit_id: str, body: CheckInIn) -> dict[str, Any]:
        """It clears the case about a check-in they missed."""
        by = who.named(body.by, "by")
        return (await call(lambda: svc.visits.check_in(visit_id, by, until=body.until))).model_dump(mode="json")

    @app.post("/visits/{visit_id}/end", summary="Say that somebody is out of there")
    async def end_visit(who: Worker, visit_id: str, body: VisitEndIn) -> dict[str, Any]:
        by = who.named(body.by, "by")
        return (await call(lambda: svc.visits.end(visit_id, by))).model_dump(mode="json")

    @app.get("/deferrals", summary="The repairs that are put off")
    async def deferrals(who: Reader, ended: bool = False) -> list[dict[str, Any]]:
        """The first due first. ``ended`` adds those that are over."""
        return [d.model_dump(mode="json") for d in svc.shelf.deferrals(ended=ended)]

    @app.get("/shelved", summary="The alarms that are shelved")
    async def shelved(who: Reader, ended: bool = False) -> list[dict[str, Any]]:
        """The first to come back first, those out of service for a deferral too. ``times`` says how often each went off
        meanwhile, and ``on`` how many of those are still on. ``ended`` adds those that are back."""
        return [s.model_dump(mode="json") for s in svc.shelf.shelved(ended=ended)]

    @app.post("/shelved", status_code=201, summary="Shelve one alarm by its name")
    async def shelve(who: Worker, body: ShelveIn) -> dict[str, Any]:
        """Until then it opens no case and pages nobody. One that is still on then opens its case. Shelving it again changes the
        time and the reason. With an `entity` and no case open about it, it can be put off for longer than `shelving.longest`,
        as a repair can: up to `deferral.longest`, by whoever may defer one. The reason is then a note, which reminds them,
        as with `put_off` for a shorter time."""
        by, about = who.named(body.by, "by"), body.model_dump(exclude={"by", "alarm"})
        roles = svc.roles_of(by, who.roles)
        return (await call(lambda: svc.shelf.shelve(body.alarm, by, **about, roles=roles))).model_dump(mode="json")

    @app.post("/shelved/{shelved_id}/return", summary="Return a shelved alarm to service")
    async def take_back(who: Worker, shelved_id: str, body: BackIn) -> dict[str, Any]:
        """Before its time. If it is on, its case opens now."""
        by = who.named(body.person, "person")
        back = await call(lambda: svc.shelf.take_back(shelved_id, by, override=body.override, why=body.why))
        return back.model_dump(mode="json")

    @app.get("/waiting-changes", summary="What one person asked for and a second has to agree to")
    async def waiting_changes(who: Reader) -> list[dict[str, Any]]:
        """Such as shelving an alarm that the site lists under `second_person`. The oldest first."""
        sight = Sight(svc, who.exercises)
        return [w.model_dump(mode="json") for w in svc.second.waiting() if sight.of(w.site)]

    @app.post("/waiting-changes/{change_id}/agree", summary="Want it too. It is made once two people do")
    async def agree(who: Worker, change_id: str, body: AnswerIn) -> dict[str, Any]:
        """For whoever holds the list's `role`, or may set a site up when it names none. 409 for whoever asked, for an agent, and
        when it can't be done any more."""
        by, setup = who.named(body.by, "by"), May.SETUP in who.may
        try:
            return await call(lambda: svc.second.agree(change_id, by, roles=who.roles, setup=setup))
        except NotTheirs as e:
            raise HTTPException(403, str(e)) from e
        except ValueError as e:
            raise HTTPException(409, str(e)) from e

    @app.post("/waiting-changes/{change_id}/turn-down", summary="Say no to it, with why, or take back your own")
    async def turn_down(who: Worker, change_id: str, body: AnswerIn) -> dict[str, Any]:
        by, setup = who.named(body.by, "by"), May.SETUP in who.may
        found = await call(lambda: svc.second.turn_down(change_id, by, body.why, roles=who.roles, setup=setup))
        return found.model_dump(mode="json")

    @app.get("/notes", summary="Notes")
    async def notes(
        who: Reader,
        for_: str | None = Query(None, alias="for"),
        entity: str | None = None,
        ended: bool = False,
        limit: int = Query(100, ge=1, le=1000),
    ) -> list[dict[str, Any]]:
        """What people noted, newest first: all, what the person ``for`` has, or what is about the thing
        ``entity``. ``ended`` adds those that are done, and those on
        a case that is over."""
        return [n.model_dump(mode="json") for n in svc.notes.find(for_, entity=entity, ended=ended, limit=limit)]

    @app.post("/notes", status_code=201, summary="Write a note on a thing or on the shift")
    async def note(who: Worker, body: LooseNoteIn) -> dict[str, Any]:
        """It stays with its writer until it is done, or until someone takes their shift over."""
        by = who.named(body.by, "by")
        about = {"entity": body.entity, "entity_name": body.entity_name}
        return (await call(lambda: svc.notes.write(by, body.text, remind=body.remind, **about))).model_dump(mode="json")

    @app.post("/cases/{case_id}/notes", status_code=201, summary="Write a note on a case")
    async def note_on_case(who: Worker, case_id: str, body: NoteIn) -> dict[str, Any]:
        by = who.named(body.by, "by")
        return (await call(lambda: svc.notes.write(by, body.text, remind=body.remind, case_id=case_id))).model_dump(mode="json")

    @app.post("/notes/{note_id}/remind", summary="Say when to be reminded of a note")
    async def remind(who: Worker, note_id: str, body: RemindIn) -> dict[str, Any]:
        """Again, after all, or not. Whoever asks has the note from then on."""
        by = who.named(body.by, "by")
        return (await call(lambda: svc.notes.remind(note_id, by, body.remind))).model_dump(mode="json")

    @app.post("/notes/{note_id}/done", summary="Say that a note is done")
    async def note_done(who: Worker, note_id: str, body: Who) -> dict[str, Any]:
        by = who.named(body.person, "person")
        return (await call(lambda: svc.notes.finish(note_id, by))).model_dump(mode="json")

    @app.post("/cases/{case_id}/message")
    async def message(who: Worker, case_id: str, body: MessageIn) -> dict[str, Any]:
        return await call(lambda: svc.message(case_id, body.name, body.data, actor=who.named(body.actor, "actor", "api")))

    @app.get("/api/on-call", summary="Who is on call")
    async def who_is_on(
        who: Reader, role: str | None = None, at: datetime | None = None, project: Project = None
    ) -> list[dict[str, Any]]:
        """Who holds each role now (or ``at``), why (``override``, ``rota`` or ``role``), until when, and who is next."""
        if at is not None and at.tzinfo is None:
            raise HTTPException(400, "at needs its offset, such as 2026-12-24T18:00:00-06:00")
        if not Sight(svc, who.exercises).role(role):
            raise HTTPException(403, f"{who.name} is for exercises only: name a role of its own")
        rota = [svc.on_call(role, at)] if role else svc.rota(at)
        if project:
            rota = [o for o in rota if ByProject(svc).has_role(project, o.role)]
        return [o.model_dump(mode="json") for o in rota]

    @app.get("/api/on-call/overrides", summary="Overrides that haven't ended")
    async def overrides(who: Reader) -> list[dict[str, Any]]:
        return [o.model_dump(mode="json") for o in svc.overrides()]

    @app.post("/api/on-call/overrides", status_code=201, summary="Put someone on call for a while")
    async def override(who: Worker, body: OverrideIn) -> dict[str, Any]:
        o = await call(lambda: svc.override(body.role, body.person, who.named(body.by, "by"), ends=body.ends, starts=body.starts))
        return o.model_dump(mode="json")

    @app.delete("/api/on-call/overrides/{override_id}", summary="Take an override away")
    async def restore(who: Worker, override_id: str, by: str | None = None) -> dict[str, Any]:
        return (await call(lambda: svc.restore(override_id, who.named(by, "by")))).model_dump(mode="json")

    @app.get("/work")
    async def work(
        who: Reader, for_: str | None = Query(None, alias="for"), roles: str | None = None, project: Project = None
    ) -> list[dict[str, Any]]:
        """What's waiting on someone, the caller unless ``for`` says otherwise. ``roles`` (comma-separated) overrides
        the roles they hold: a signed-in caller's come from their groups, anyone else's from the config."""
        person = for_ or who.name
        if not person:
            raise HTTPException(422, "for is needed: the request doesn't say who it is from")
        if who.cases_of is not None:
            if person != who.name:
                raise HTTPException(403, f"{who.name} may only read the cases of {who.cases_of}, and steps of its own there")
            roles = ""
        if roles is not None:
            held = [r for r in roles.split(",") if r]
        else:
            held = svc.roles_of(person, who.roles if person == who.name else None)
        tasks = svc.work_for(person, held)
        if who.cases_of is not None:
            sight = Sight(svc, None, who.cases_of)
            tasks = [t for t in tasks if sight.has(t.case_id)]
        return [t.model_dump(mode="json") for t in (ByProject(svc).work(project, tasks) if project else tasks)]

    @app.get("/api/me", summary="Who this request is from")
    async def me(who: Reader) -> dict[str, Any]:
        """``name`` is null when the token doesn't say who is asking."""
        roles = svc.roles_of(who.name, who.roles) if who.name else []
        return {"name": who.name, "kind": who.kind, "roles": roles, "may": sorted(who.may)}

    @app.get("/api/sites", summary="The sites whose own Dispatch works their cases")
    async def sites(who: Reader) -> list[dict[str, Any]]:
        """Whether each answers now, and when it was last heard. Empty at a site that keeps no copies."""
        return svc.sites.status()

    @app.get("/queues")
    async def queues(who: Reader, project: Project = None) -> list[dict[str, Any]]:
        return ByProject(svc).queues(project) if project else svc.queues()

    @app.post("/tasks/{task_id}/claim")
    async def claim(who: Worker, task_id: str, body: Who) -> dict[str, Any]:
        return (await call(lambda: svc.claim(task_id, who.named(body.person, "person")))).model_dump(mode="json")

    @app.post("/tasks/{task_id}/release")
    async def release(who: Worker, task_id: str, body: Who) -> dict[str, Any]:
        return (await call(lambda: svc.release(task_id, who.named(body.person, "person")))).model_dump(mode="json")

    @app.post("/tasks/{task_id}/handoff")
    async def handoff(who: Worker, task_id: str, body: HandoffIn) -> dict[str, Any]:
        """To a queue or an agent at once; to a person as an offer (``offer`` on the task) they accept by claiming it."""
        by = who.named(body.by, "by")
        return (
            await call(lambda: svc.handoff(task_id, by, person=body.person, queue=body.queue, agent=body.agent, note=body.note))
        ).model_dump(mode="json")

    @app.post("/tasks/{task_id}/complete")
    async def complete(who: Worker, task_id: str, body: CompleteIn) -> dict[str, Any]:
        by = who.named(body.by, "by")
        return await call(lambda: svc.complete(task_id, by, body.result, body.decision, body.stay_closed, body.close_anyway))

    @app.get("/handovers", summary="Handovers")
    async def handovers(
        who: Reader,
        for_: str | None = Query(None, alias="for"),
        state: HandoverState | None = None,
        project: Project = None,
        limit: int = Query(100, ge=1, le=1000),
    ) -> list[dict[str, Any]]:
        """Newest first. ``for`` keeps those someone offered, was offered (by name or as a role's holder) or accepted."""
        roles = svc.roles_of(for_, who.roles if for_ == who.name else None) if for_ else None
        found = svc.handovers.find(for_, state, MOST if project else limit, roles)
        if project:
            found = ByProject(svc).handovers(project, found)[:limit]
        return [h.model_dump(mode="json") for h in found]

    @app.get("/handovers/draft", summary="What someone would hand over now")
    async def draft(who: Reader, for_: str | None = Query(None, alias="for")) -> dict[str, Any]:
        """Everything they have, a first note to edit, who comes on ``next``, and what is ``queued`` for their roles.
        Nothing is stored or offered."""
        person = for_ or who.name
        if not person:
            raise HTTPException(422, "for is needed: the request doesn't say who it is from")
        if who.exercises is not None and svc.exercise_of(person) not in who.exercises:
            raise HTTPException(403, f"{who.name} is for exercises only, and {person} isn't part of one")
        return Sight(svc, who.exercises).handed(await svc.handovers.draft(person))

    @app.get("/handovers/{handover_id}", summary="One handover")
    async def handover(who: Reader, handover_id: str) -> dict[str, Any]:
        async def go() -> dict[str, Any]:
            return Sight(svc, who.exercises).handed(svc.handovers.get(handover_id).model_dump(mode="json"))

        return await call(go)

    @app.post("/handovers", status_code=201, summary="Offer your work to the next person")
    async def offer(who: Worker, body: HandoverIn) -> dict[str, Any]:
        """Nothing moves until they accept. 409 when something in it isn't yours or is offered already."""
        by = who.named(body.by, "by")
        h = await call(lambda: svc.handovers.offer(by, person=body.person, role=body.role, note=body.note, scope=body.scope))
        return Sight(svc, who.exercises).handed(h.model_dump(mode="json"))

    @app.post("/handovers/{handover_id}/accept", summary="Take a handover")
    async def accept_handover(who: Worker, handover_id: str, body: Who) -> dict[str, Any]:
        """Its cases and steps are yours from now, and Helm is asked to move its commands."""
        by = who.named(body.person, "person")
        h = await call(lambda: svc.handovers.accept(handover_id, by, svc.roles_of(by, who.roles)))
        return Sight(svc, who.exercises).handed(h.model_dump(mode="json"))

    @app.post("/handovers/{handover_id}/decline", summary="Turn a handover down")
    async def decline_handover(who: Worker, handover_id: str, body: DeclineIn) -> dict[str, Any]:
        """Everything stays with the person who offered it, and they are told why."""
        by = who.named(body.by, "by")
        h = await call(lambda: svc.handovers.decline(handover_id, by, body.reason, svc.roles_of(by, who.roles)))
        return Sight(svc, who.exercises).handed(h.model_dump(mode="json"))

    @app.post("/handovers/{handover_id}/withdraw", summary="Take your own offer back")
    async def withdraw_handover(who: Worker, handover_id: str, body: Who) -> dict[str, Any]:
        h = await call(lambda: svc.handovers.withdraw(handover_id, who.named(body.person, "person")))
        return Sight(svc, who.exercises).handed(h.model_dump(mode="json"))

    return app
