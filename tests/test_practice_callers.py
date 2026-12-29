"""A caller for exercises sees and does what is at its own sites, and nothing that is real (areed145/dispatch#174)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from dispatch.app import create_app
from dispatch.models import Case
from dispatch.service import DispatchService, WorkError
from dispatch.setups import Setup
from dispatch.sight import ROUTES

from .test_made_up_people import CREW, step
from .test_projects import FIELD, alarm, deliver, node

CALLERS: list[dict[str, Any]] = [
    {"name": "service:practice", "token": "p", "may": ["setup"], "exercises": ["field"]},
    {"name": "service:onboard", "token": "o", "may": ["setup"]},
    {"name": "service:score", "token": "s", "may": [], "exercises": ["field"]},
    {"name": "nora", "token": "n", "exercises": ["field"]},
    {"name": "omar", "token": "m", "exercises": ["field"]},
    {"name": "carl", "token": "c"},
]


async def both() -> tuple[DispatchService, Case, Case]:
    svc = await node(http={"callers": CALLERS})
    await svc.set_up("field", Setup.model_validate(CREW), "adam")
    await deliver(svc, alarm("h-1", "lake", record="freezer-warm"), alarm("f-1", "lake", site="field", record="well-down"))
    cases = {c.process: c for c in svc.cases()}
    return svc, cases["home"], cases["field"]


def ask(svc: DispatchService, how: str, path: str, token: str, **body: Any) -> httpx.Response:
    http = TestClient(create_app(svc.cfg, svc, start=False), headers={"Authorization": f"Bearer {token}"})
    return http.request(how, path, json=body or None)


async def test_it_sees_only_its_own() -> None:
    svc, house, field = await both()
    for token in "ns":
        assert [c["id"] for c in ask(svc, "GET", "/cases", token).json()] == [field.id]
        assert [c["id"] for c in ask(svc, "GET", "/cases?project=home&limit=1", token).json()] == [field.id]
        assert ask(svc, "GET", f"/cases/{field.id}", token).status_code == 200
        for path in (f"/cases/{house.id}", f"/cases/{house.id}/visits"):
            assert (r := ask(svc, "GET", path, token)).status_code == 404 and "went off" not in r.text
        assert ask(svc, "GET", "/api/on-call?role=pumper", token).status_code == 200
        for path in ("/api/on-call", "/api/on-call?role=on-call", "/handovers/draft?for=adam"):
            assert ask(svc, "GET", path, token).status_code == 403, path
        assert ask(svc, "GET", "/handovers/draft?for=nora", token).status_code == 200
    assert len(ask(svc, "GET", "/cases", "c").json()) == 2


async def test_a_route_is_closed_until_it_is_listed() -> None:
    svc, house, _ = await both()
    here = ("/api/", "/cases", "/tasks", "/work", "/queues", "/handovers", "/visits", "/shelved")
    here += ("/deferrals", "/decisions", "/retro")
    for r in create_app(svc.cfg, svc, start=False).routes:
        path = getattr(r, "path", "")
        for how in (getattr(r, "methods", None) or set()) - {"HEAD"} if path.startswith(here) else ():
            if path not in ROUTES.get(how, ()):
                url = path.replace("{case_id}", house.id).replace("{task_id}", step(svc, house).id).replace(":path", "")
                assert ask(svc, how, url, "n", x=1).status_code == 403, (how, path)
    assert ask(svc, "GET", "/api/me", "n").json()["name"] == "nora"


@pytest.mark.parametrize("does", ["claim", "release", "handoff", "complete"])
async def test_a_real_step_isnt_there_for_it(does: str) -> None:
    svc, house, field = await both()
    before = svc.case_detail(house.id)
    r = ask(svc, "POST", f"/tasks/{step(svc, house).id}/{does}", "n", person="nora", by="nora", queue="pumper")
    assert r.status_code == 404 and svc.case_detail(house.id) == before
    assert ask(svc, "POST", f"/tasks/{step(svc, field).id}/claim", "n", person="nora").status_code == 200


async def test_a_name_no_setup_has_is_made_up_all_the_same() -> None:
    svc, house, _ = await both()
    await svc.set_up("field", Setup.model_validate(FIELD | {"exercise": True, "roles": {"omar": ["pumper"]}}), "adam")
    with pytest.raises(WorkError, match="made up for the exercise at field"):
        await svc.claim(step(svc, house).id, "nora")
    with pytest.raises(WorkError, match="made up for the exercise at field"):
        await svc.accept(house.id, "nora")


async def test_it_sets_up_only_its_own_exercise() -> None:
    svc, _, _ = await both()
    real = {k: v for k, v in CREW.items() if k != "exercise"}
    paging = CREW["paging"]
    for site, body, why in (
        ("lake", CREW, "not for lake"),
        ("hewie", real, "not for hewie"),
        ("field", real, "isn't one's"),
        ("field", CREW | {"roles": {"adam": ["pumper"]}}, "adam can be real"),
        ("field", CREW | {"roles": {"carl": ["pumper"]}}, "carl can be real"),
        ("field", CREW | {"taking_part": ["dana"]}, "dana can be real"),
        ("field", CREW | {"roles": {"nora": ["on-call"]}}, "on-call is somebody's"),
        ("field", CREW | {"paging": paging | {"escalation": {"pumper": [{"to": "on-call"}]}}}, "on-call is somebody's"),
    ):
        for dry in ("", "?dry_run=true"):
            r = ask(svc, "PUT", f"/api/setups/{site}{dry}", "p", **body)
            assert r.status_code == 403 and why in r.json()["detail"], (site, r.text)
    r = ask(svc, "PUT", "/api/setups/field", "p", **CREW | {"namespace": "home"})
    assert r.status_code == 409 and "home" not in r.text
    assert ask(svc, "PUT", "/api/setups/field", "p", **CREW).status_code == 200
    assert ask(svc, "PUT", "/api/setups/hewie", "o", **{"roles": {"sam": ["caretaker"]}}).status_code == 200
    assert ask(svc, "DELETE", "/api/setups/hewie", "p").status_code == 403


async def test_a_site_of_an_exercise_says_nothing_about_what_is_real() -> None:
    svc, _, _ = await both()
    before = len(svc.cases())
    await deliver(svc, alarm("x-1", "field", site="lake", record="freezer-warm"))
    await deliver(svc, alarm("h-1", "field", kind="sigint.alert.closed", site="lake", record="freezer-warm"))
    assert len(svc.cases()) == before and all(c.state == "open" for c in svc.cases())
    await deliver(svc, alarm("f-2", "field", record="well-down"))
    assert len(svc.cases()) == before + 1


async def test_the_file_doesnt_call_somebody_real_and_made_up() -> None:
    for caller in ({"name": "adam"}, {"name": "zoe", "exercises": ["lake"]}):
        with pytest.raises(ValueError, match="which is real"):
            await node(http={"callers": [{"token": "x", "exercises": ["field"]} | caller]})
