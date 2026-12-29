"""A caller that reads one project's cases and what was decided on them, and nothing else (areed145/dispatch#173)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from relay import Envelope, Source

from dispatch.app import create_app
from dispatch.config import Config
from dispatch.decisions import DecisionMade
from dispatch.mcp_server import build_server
from dispatch.models import Case
from dispatch.service import DispatchService
from dispatch.setups import Setup
from dispatch.sight import CASE_ROUTES

from .test_made_up_people import CREW, step
from .test_projects import alarm, deliver, node
from .test_sites import pair

CALLERS: list[dict[str, Any]] = [
    {"name": "agent:seer", "token": "s", "may": [], "cases_of": "home"},
    {"name": "agent:lost", "token": "l", "cases_of": "nowhere"},
    {"name": "service:reader", "token": "r", "may": []},
]


async def both() -> tuple[DispatchService, Case, Case]:
    svc = await node(http={"callers": CALLERS})
    await svc.set_up("field", Setup.model_validate(CREW), "adam")
    await deliver(svc, alarm("h-1", "lake", record="freezer-warm"), alarm("f-1", "lake", site="field", record="well-down"))
    cases = {c.process: c for c in svc.cases()}
    for c, by in ((cases["home"], "adam"), (cases["field"], "nora")):
        await svc.decide(c.id, by, DecisionMade(decided="look at it", why="it is warm"))
    return svc, cases["home"], cases["field"]


def ask(svc: DispatchService, path: str, token: str = "s", how: str = "GET", **body: Any) -> httpx.Response:
    http = TestClient(create_app(svc.cfg, svc, start=False), headers={"Authorization": f"Bearer {token}"})
    return http.request(how, path, json=body or None)


async def test_it_reads_its_projects_cases_and_no_others() -> None:
    svc, house, field = await both()
    for path in ("/cases", "/cases?project=home&limit=1", "/cases?state=open&limit=1"):
        assert [c["id"] for c in ask(svc, path).json()] == [house.id], path
    assert ask(svc, "/cases?project=field").json() == []
    assert ask(svc, "/cases?site=field").json() == []
    assert ask(svc, f"/cases/{house.id}").json()["title"] == house.title
    theirs, nobodys = ask(svc, f"/cases/{field.id}"), ask(svc, "/cases/nope")
    assert theirs.status_code == nobodys.status_code == 404
    assert theirs.text.replace(field.id, "nope") == nobodys.text  # it can't tell that there is one
    assert len(ask(svc, "/cases", "r").json()) == 2


async def test_it_reads_what_was_decided_on_those() -> None:
    svc, house, field = await both()
    for path in ("/decisions", "/decisions?limit=1", f"/decisions?case_id={house.id}"):
        assert [d["case_id"] for d in ask(svc, path).json()] == [house.id], path
    assert ask(svc, f"/decisions?case_id={field.id}").json() == []
    assert len(ask(svc, "/decisions", "r").json()) == 2


async def test_it_hears_of_its_own_project_only() -> None:
    svc, _, _ = await both()
    assert [p["name"] for p in ask(svc, "/api/projects").json()] == ["home"]
    assert ask(svc, "/api/projects", "l").json() == [] == ask(svc, "/cases", "l").json()  # a wrong name shows nothing


async def test_it_sees_no_ones_work_but_its_own() -> None:
    svc, house, field = await both()
    assert ask(svc, "/work?for=agent:seer&roles=").json() == []
    assert ask(svc, "/work?roles=on-call,pumper").json() == []  # a role is only its own when somebody gave it
    assert ask(svc, "/work?for=adam").status_code == 403
    for c in (house, field):
        await svc.handoff(step(svc, c).id, "adam" if c is house else "nora", queue="agent:seer")
    assert [t["case_id"] for t in ask(svc, "/work?for=agent:seer&roles=").json()] == [house.id]


async def test_every_other_route_is_closed_to_it() -> None:
    svc, house, _ = await both()
    before = svc.case_detail(house.id)
    free = {"/", "/web", "/healthz", "/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc", "/static/{name}"}
    tried = 0
    for r in create_app(svc.cfg, svc, start=False).routes:
        path = getattr(r, "path", "")
        for how in (getattr(r, "methods", None) or set()) - {"HEAD"} if path not in free else ():
            if how != "GET" or path not in CASE_ROUTES:
                url = path.replace("{case_id}", house.id).replace("{task_id}", step(svc, house).id).replace(":path", "")
                assert ask(svc, url, how=how, x=1).status_code == 403, (how, path)
                tried += 1
    assert tried > 50
    assert svc.case_detail(house.id) == before


@pytest.mark.parametrize("wrong", [{"may": ["work"]}, {"may": ["setup"]}, {"exercises": ["field"]}, {"cases_of": " "}])
def test_it_can_be_nothing_else(wrong: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Config.model_validate({"http": {"callers": [{"name": "service:x", "token": "x", "cases_of": "home"} | wrong]}})


async def test_it_has_no_mcp() -> None:
    svc, _, _ = await both()
    door = build_server(svc).auth
    assert await door.verify_token("s") is None
    assert await door.verify_token("r") is not None


async def test_a_case_started_by_hand_goes_by_its_process_when_it_names_no_site() -> None:
    svc, house, _ = await both()
    ours, theirs = await svc.start_case("home", "By hand"), await svc.start_case("field", "By hand there")
    assert {c["id"] for c in ask(svc, "/cases").json()} == {house.id, ours.id}
    assert ask(svc, f"/cases/{ours.id}").status_code == 200
    assert ask(svc, f"/cases/{theirs.id}").status_code == 404


async def test_a_copy_goes_by_the_site_it_is_about_not_the_one_that_works_it() -> None:
    callers = [{"name": "agent:h", "token": "h", "cases_of": "home"}, {"name": "agent:f", "token": "f", "cases_of": "field"}]
    async with pair(hub={"http": {"callers": callers}, "lattice": {"namespace": "home"}}) as p:
        there = {"alert_id": "z", "monitor": "cold", "severity": "critical", "site": "field"}
        source = Source(service="sigint", site="hewie")
        await p.wires[1].deliver(Envelope(source=source, kind="sigint.alert.opened", entities=["ent_Z"], data=there))
        await p.alert(alert="a-1")
        field, home = sorted(p.site.cases(), key=lambda c: c.entities != ["ent_Z"])
        await p.hub.set_up("field", Setup.model_validate({"namespace": "field"}), "adam")
        for c in (field, home):
            await p.site.decide(c.id, "adam", DecisionMade(decided="x", why="y"))
            await p.site.handoff(step(p.site, c).id, "adam", queue="agent:h")
        await p.copied()
        for token, sees, not_there in (("h", home, field), ("f", field, home)):
            got: Any = {"headers": {"Authorization": f"Bearer {token}"}}
            assert [c["id"] for c in (await p.api.get("/cases", **got)).json()] == [sees.id]
            assert [d["case_id"] for d in (await p.api.get("/decisions", **got)).json()] == [sees.id]
            assert (await p.api.get(f"/cases/{sees.id}", **got)).status_code == 200
            assert (await p.api.get(f"/cases/{not_there.id}", **got)).status_code == 404
            work = (await p.api.get("/work", **got)).json()
            assert [t["case_id"] for t in work] == ([home.id] if token == "h" else [])
            refused = {(await p.api.post(f"/cases/{i}/accept", json={}, **got)).text for i in (sees.id, not_there.id, "nope")}
            assert len(refused) == 1 and "may only read the cases" in refused.pop()


@pytest.mark.parametrize("limit", ["cases_of", "exercises"])
def test_a_limit_with_nothing_after_it_is_refused(limit: str) -> None:
    with pytest.raises(ValidationError, match=f"{limit} of service:x is empty"):
        Config.model_validate({"http": {"callers": [{"name": "service:x", "token": "x", "may": [], limit: None}]}})
