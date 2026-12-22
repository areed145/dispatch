"""The HTTP API and the console, served by ``dispatch serve`` (default port 8100).

Every route except ``/healthz`` and ``/`` needs ``Authorization: Bearer <DISPATCH_TOKEN>`` when a token is set.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, TypeVar

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

from . import __version__
from .config import Config
from .db import Database
from .models import CaseState, Priority, Triage
from .node import guard, make_bus, mount_basics
from .service import DispatchService, WorkError

T = TypeVar("T")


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
    actor: str = "api"


class Who(BaseModel):
    person: str


class HandoffIn(BaseModel):
    by: str
    person: str | None = None
    queue: str | None = None
    agent: str | None = None


class CompleteIn(BaseModel):
    by: str
    result: dict[str, Any] = Field(default_factory=dict)


class MessageIn(BaseModel):
    name: str = Field(examples=["cleared"])
    data: dict[str, Any] = Field(default_factory=dict)
    actor: str = "api"


class DeclineIn(BaseModel):
    by: str
    reason: str = ""


class MergeIn(BaseModel):
    by: str
    into: str = Field(description="The open case this one is the same problem as")


class CaseUpdate(BaseModel):
    actor: str
    priority: Priority | None = None
    close: str | None = None
    cancel: str | None = None


class OverrideIn(BaseModel):
    role: str = Field(examples=["on-call"])
    person: str
    by: str
    ends: datetime = Field(description="When the rota takes over again, with an offset")
    starts: datetime | None = Field(default=None, description="Now, when left out")


def build_service(cfg: Config) -> DispatchService:
    return DispatchService(cfg, Database(cfg.store), make_bus(cfg))


async def call(fn: Callable[[], Awaitable[T]]) -> T:
    try:
        return await fn()
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except WorkError as e:
        raise HTTPException(409, str(e)) from e


def create_app(cfg: Config, service: DispatchService | None = None, *, start: bool = True) -> FastAPI:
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
    g = guard(cfg.http.token)
    mount_basics(app, lambda: {"ok": True, "site": cfg.site, "relay": svc.bus.connected})

    @app.get("/api/info", dependencies=g)
    async def info() -> dict[str, Any]:
        return svc.info() | {"version": __version__}

    @app.get("/api/processes", dependencies=g)
    async def processes() -> list[dict[str, Any]]:
        return [p.describe() for p in svc.processes.all()]

    @app.post("/cases", dependencies=g, status_code=201)
    async def start_case(body: CaseIn) -> dict[str, Any]:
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
                actor=body.actor,
            )
            return svc.case_detail(c.id)

        return await call(go)

    @app.get("/cases", dependencies=g)
    async def cases(
        state: CaseState | None = None,
        process: str | None = None,
        entity: str | None = None,
        triage: Triage | None = None,
        limit: int = Query(100, ge=1, le=1000),
    ) -> list[dict[str, Any]]:
        return [
            c.model_dump(mode="json") for c in svc.cases(state=state, process=process, entity=entity, limit=limit, triage=triage)
        ]

    @app.get("/cases/{case_id}", dependencies=g)
    async def case(case_id: str) -> dict[str, Any]:
        async def go() -> dict[str, Any]:
            return svc.case_detail(case_id)

        return await call(go)

    @app.patch("/cases/{case_id}", dependencies=g)
    async def update_case(case_id: str, body: CaseUpdate) -> dict[str, Any]:
        return await call(
            lambda: svc.update_case(case_id, body.actor, priority=body.priority, close=body.close, cancel=body.cancel)
        )

    @app.post("/cases/{case_id}/accept", dependencies=g)
    async def accept(case_id: str, body: Who) -> dict[str, Any]:
        """Take a case out of triage: it goes live and the clock to respond starts. 409 if it isn't in triage."""
        return await call(lambda: svc.accept(case_id, body.person))

    @app.post("/cases/{case_id}/decline", dependencies=g)
    async def decline(case_id: str, body: DeclineIn) -> dict[str, Any]:
        """Not a real problem: closes as declined, and the source is told it was a false alarm."""
        return await call(lambda: svc.decline(case_id, body.by, body.reason))

    @app.post("/cases/{case_id}/merge", dependencies=g)
    async def merge(case_id: str, body: MergeIn) -> dict[str, Any]:
        """The same problem as another open case: closes into it, and the source is told it was consequential."""
        return await call(lambda: svc.merge(case_id, body.into, body.by))

    @app.post("/cases/{case_id}/message", dependencies=g)
    async def message(case_id: str, body: MessageIn) -> dict[str, Any]:
        return await call(lambda: svc.message(case_id, body.name, body.data, actor=body.actor))

    @app.get("/api/on-call", dependencies=g, summary="Who is on call")
    async def who_is_on(role: str | None = None, at: datetime | None = None) -> list[dict[str, Any]]:
        """Who holds each role now (or ``at``), why (``override``, ``rota`` or ``role``), until when, and who is next."""
        if at is not None and at.tzinfo is None:
            raise HTTPException(400, "at needs its offset, such as 2026-12-24T18:00:00-06:00")
        rota = [svc.on_call(role, at)] if role else svc.rota(at)
        return [o.model_dump(mode="json") for o in rota]

    @app.get("/api/on-call/overrides", dependencies=g, summary="Overrides that haven't ended")
    async def overrides() -> list[dict[str, Any]]:
        return [o.model_dump(mode="json") for o in svc.overrides()]

    @app.post("/api/on-call/overrides", dependencies=g, status_code=201, summary="Put someone on call for a while")
    async def override(body: OverrideIn) -> dict[str, Any]:
        o = await call(lambda: svc.override(body.role, body.person, body.by, ends=body.ends, starts=body.starts))
        return o.model_dump(mode="json")

    @app.delete("/api/on-call/overrides/{override_id}", dependencies=g, summary="Take an override away")
    async def restore(override_id: str, by: str) -> dict[str, Any]:
        return (await call(lambda: svc.restore(override_id, by))).model_dump(mode="json")

    @app.get("/work", dependencies=g)
    async def work(for_: str = Query(alias="for"), roles: str | None = None) -> list[dict[str, Any]]:
        """What's waiting on someone. ``roles`` (comma-separated) overrides the configured roles."""
        rl = [r for r in roles.split(",") if r] if roles is not None else None
        return [t.model_dump(mode="json") for t in svc.work_for(for_, rl)]

    @app.get("/queues", dependencies=g)
    async def queues() -> list[dict[str, Any]]:
        return svc.queues()

    @app.post("/tasks/{task_id}/claim", dependencies=g)
    async def claim(task_id: str, body: Who) -> dict[str, Any]:
        return (await call(lambda: svc.claim(task_id, body.person))).model_dump(mode="json")

    @app.post("/tasks/{task_id}/release", dependencies=g)
    async def release(task_id: str, body: Who) -> dict[str, Any]:
        return (await call(lambda: svc.release(task_id, body.person))).model_dump(mode="json")

    @app.post("/tasks/{task_id}/handoff", dependencies=g)
    async def handoff(task_id: str, body: HandoffIn) -> dict[str, Any]:
        return (
            await call(lambda: svc.handoff(task_id, body.by, person=body.person, queue=body.queue, agent=body.agent))
        ).model_dump(mode="json")

    @app.post("/tasks/{task_id}/complete", dependencies=g)
    async def complete(task_id: str, body: CompleteIn) -> dict[str, Any]:
        return await call(lambda: svc.complete(task_id, body.by, body.result))

    return app
