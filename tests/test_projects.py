"""Two projects on one node: what is about one never reaches the people of the other (areed145/relay#451)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from relay import Envelope, Source
from textual.widgets import Static

from dispatch.app import create_app
from dispatch.bus import MemoryBus, own_registry
from dispatch.config import Config, LatticeLink
from dispatch.console import Server
from dispatch.db import Database, loads
from dispatch.lattice import Lattice
from dispatch.models import Priority
from dispatch.service import DispatchService, WorkError
from dispatch.setups import Setup
from dispatch.tui import DispatchConsole


def rules(name: str, who: str, role: str) -> dict[str, Any]:
    """A site's setup whose rules are as wide as they can be written: any site's alarms, commands and cases."""
    return {
        "processes": {name: {"close_on": ["cleared"], "steps": [{"name": "triage", "role": role, "sla": "15m"}]}},
        "triggers": [
            {
                "name": f"{name}-alarms",
                "open": "sigint.*.alert.opened",
                "close": "sigint.*.alert.closed",
                "process": name,
                "key": ["data.alert_id"],
                "title": "{data[summary]}",
            }
        ],
        "roles": {who: [role]},
        "paging": {
            "escalation": {role: [{"to": role}]},
            "events": [
                {"name": f"{name}-commands", "match": "control.*.command.pending", "to": role, "title": "Approve {data[action]}"}
            ],
        },
    }


HOME = rules("home", "adam", "on-call")
FIELD = rules("field", "nora", "pumper") | {"namespace": "field"}


async def node(db: Database | None = None, **kw: Any) -> DispatchService:
    paging = HOME["paging"] | {"batch": "0s"}
    file = {"site": "lake", "store": "memory", "lattice": {"namespace": "home"}} | HOME | {"paging": paging} | kw
    svc = DispatchService(Config.model_validate(file), db or Database("memory"), MemoryBus("dispatch", "lake"))
    await svc.connect()
    return svc


def event(kind: str, source: str = "lake", *, correlation: str | None = None, **data: Any) -> Envelope:
    service = kind.split(".")[0].replace("control", "helm")
    given = {"correlation": correlation} if correlation else {}
    return Envelope(source=Source(service=service, site=source), kind=kind, data=data, entities=["ent_X"], **given)


def alarm(i: str, source: str = "lake", kind: str = "sigint.alert.opened", **data: Any) -> Envelope:
    return event(kind, source, alert_id=i, summary="It went off", **data)


async def deliver(svc: DispatchService, *events: Envelope) -> None:
    bus: Any = svc.bus
    for e in events:
        await bus.deliver(e)


def paged(svc: DispatchService) -> list[str]:
    svc.page()
    return sorted({who for r in svc.db.query("SELECT paged FROM dispatch_pages") for who in loads(r["paged"])})


def opened(svc: DispatchService) -> list[str]:
    return sorted(c.process for c in svc.cases())


async def test_an_alarm_opens_a_case_and_pages_only_in_its_own_project() -> None:
    svc = await node()
    await svc.set_up("field", Setup.model_validate(FIELD), "adam")
    await deliver(svc, alarm("f-1", "field"))
    assert opened(svc) == ["field"] and paged(svc) == ["nora"]
    await deliver(svc, alarm("h-1", "lake"))
    assert opened(svc) == ["field", "home"] and paged(svc) == ["adam", "nora"]


async def test_a_hubs_alarm_is_about_the_site_it_names() -> None:
    svc = await node()
    await svc.set_up("field", Setup.model_validate(FIELD), "adam")
    await deliver(svc, alarm("f-1", "lake", site="field"))
    assert opened(svc) == ["field"] and paged(svc) == ["nora"]


async def test_two_sites_of_one_project_hear_each_other() -> None:
    svc = await node()
    await svc.set_up("hewie", Setup.model_validate(rules("hewie", "sam", "caretaker")), "adam")
    await deliver(svc, alarm("h-1", "hewie"))
    assert opened(svc) == ["hewie", "home"] and paged(svc) == ["adam", "sam"]


async def test_a_command_for_a_case_pages_the_people_of_its_project() -> None:
    svc = await node()
    await svc.set_up("field", Setup.model_validate(FIELD), "adam")
    await deliver(svc, alarm("f-1", "lake", site="field"))
    [case] = svc.cases()
    svc.page()
    svc.db.execute("DELETE FROM dispatch_pages")
    # Helm says no site for a target it has no site for, but it does say which case the command is for
    await deliver(svc, event("control.command.pending", correlation=case.correlation, id="cmd_1", action="stop", site=None))
    assert paged(svc) == ["nora"]


async def test_a_setup_that_is_left_out_leaves_no_one_else_with_its_alarms(tmp_path: Path) -> None:
    store = f"sqlite:///{tmp_path}/d.db"
    svc = await node(Database(store))
    await svc.set_up("field", Setup.model_validate(FIELD), "adam")
    await svc.stop()
    clash = {"processes": HOME["processes"] | FIELD["processes"]}  # the file has taken a name of the setup's
    svc = await node(Database(store), **clash)
    assert "field" in svc.left_out
    await deliver(svc, alarm("f-1", "field"))
    assert not svc.cases() and not paged(svc)


async def test_what_was_opened_before_a_site_moved_to_a_project_still_clears() -> None:
    svc = await node()
    await deliver(svc, alarm("f-1", "field"))
    assert opened(svc) == ["home"]
    await svc.set_up("field", Setup.model_validate(FIELD), "adam")
    await deliver(svc, alarm("f-1", "field", "sigint.alert.closed"))
    assert not [c for c in svc.cases() if c.state == "open"]


async def test_who_hears_an_alarm_names_only_its_project() -> None:
    svc = await node()
    await svc.set_up("field", Setup.model_validate(FIELD), "adam")
    assert [t["name"] for t in svc.triggers_for("sigint.field.alert.opened")] == ["field-alarms"]
    assert [t["name"] for t in svc.triggers_for("sigint.lake.alert.opened")] == ["home-alarms"]
    assert len(svc.triggers_for("sigint.*.alert.opened")) == 2


async def test_a_sites_things_are_asked_for_in_its_own_namespace() -> None:
    asked: list[str] = []

    def answer(req: httpx.Request) -> httpx.Response:
        asked.append(req.url.path)
        if req.url.path.endswith("/lookup"):
            return httpx.Response(200, json={"entities": ["lt-north"]})
        if req.url.path.endswith("/hierarchies"):
            return httpx.Response(200, json={"hierarchies": [{"name": "routes"}]})
        if req.url.path.endswith("/impact"):
            return httpx.Response(200, json={"entities": [], "truncated": False})
        return httpx.Response(200, json={"paths": [[{"id": "lt-north", "name": "North"}]]})

    svc = await node(lattice={"url": "http://lattice", "namespace": "home"})
    svc.lattice = Lattice(LatticeLink(url="http://lattice", namespace="home"), httpx.MockTransport(answer))
    wide = FIELD["triggers"][0] | {"areas": {"hierarchy": "routes", "roles": {"lt-north": "pumper"}}, "impact": {}}
    plan = await svc.set_up("field", Setup.model_validate(FIELD | {"triggers": [wide]}), "adam")
    assert not [w for w in plan.warnings if "Lattice" in w]
    await deliver(svc, alarm("f-1", "lake", site="field"))
    assert opened(svc) == ["field"]
    assert {"lookup", "hierarchies", "path", "impact"} <= {p.rsplit("/", 1)[1] for p in asked}
    assert all(p.startswith("/api/ns/field/") for p in asked), asked


PRACTICE = FIELD | {"exercise": True}


async def requested(svc: DispatchService) -> list[dict[str, Any]]:
    svc.page()
    await svc.outbox.flush()
    bus: Any = svc.bus
    registry = own_registry()
    pages = [e for e in bus.published if e.kind.startswith("work.page.")]
    for e in pages:
        registry.check(e)
    return [e.data for e in pages if e.kind == "work.page.requested"]


async def test_an_exercises_pages_and_cases_say_so_and_make_no_sound() -> None:
    svc = await node()
    await svc.set_up("field", Setup.model_validate(PRACTICE), "adam")
    await deliver(svc, alarm("f-1", "lake", site="field"), alarm("h-1", "lake"))
    pages = {p["to"][0]: p for p in await requested(svc)}
    assert pages["nora"]["title"].startswith("Exercise: ") and pages["nora"]["exercise"] and pages["nora"]["quiet"]
    assert "exercise" not in pages["adam"] and not pages["adam"]["quiet"] and "Exercise" not in pages["adam"]["title"]
    assert {c.process: c.exercise for c in svc.cases()} == {"field": True, "home": False}
    [case] = [c for c in svc.cases() if c.exercise]
    assert svc.case_detail(case.id)["exercise"] is True


async def test_who_takes_part_hears_an_exercise_as_if_it_were_real() -> None:
    svc = await node()
    await svc.set_up("field", Setup.model_validate(PRACTICE | {"taking_part": ["nora"]}), "adam")
    await deliver(svc, alarm("f-1", "field"))
    [page] = await requested(svc)
    assert not page["quiet"] and page["title"].startswith("Exercise: ")


async def test_a_page_about_an_exercises_command_says_so_too() -> None:
    svc = await node()
    await svc.set_up("field", Setup.model_validate(PRACTICE), "adam")
    await deliver(svc, event("control.command.pending", id="cmd_1", action="stop", site="field"))
    [page] = await requested(svc)
    assert page["to"] == ["nora"] and page["title"] == "Exercise: Approve stop" and page["quiet"] and page["exercise"]


async def test_a_page_rules_words_name_the_site_an_event_is_about() -> None:
    svc = await node()
    rule = FIELD["paging"]["events"][0] | {"title": "Approve a command at {site}"}
    await svc.set_up("field", Setup.model_validate(FIELD | {"paging": FIELD["paging"] | {"events": [rule]}}), "adam")
    await deliver(svc, event("control.command.pending", id="cmd_1", action="stop", site="field"))
    assert [p["title"] for p in await requested(svc)] == ["Approve a command at field"]


async def shifts(*, taken: bool = False) -> DispatchService:
    """A house and a made-up field, where nora hands her shift to omar. With ``taken`` she has a case."""
    late = {"accept_within": "10m", "escalate_to": "on-call"}
    svc = await node(roles={"adam": ["on-call"], "kate": ["on-call"]}, handover=late)
    crew = {"nora": ["pumper"], "omar": ["pumper"]}
    await svc.set_up("field", Setup.model_validate(PRACTICE | {"roles": crew}), "adam")
    if taken:
        await deliver(svc, alarm("f-1", "lake", site="field"))
        [step] = svc.work_for("nora")
        await svc.claim(step.id, "nora")
    return svc


@pytest.mark.parametrize("taken", [False, True])
async def test_a_made_up_shifts_handover_says_so_and_stays_in_its_project(taken: bool) -> None:
    svc = await shifts(taken=taken)
    h = await svc.handovers.offer("nora", person="omar")
    page = (await requested(svc))[-1]
    assert page["to"] == ["omar"] and page["title"] == "Exercise: nora hands over a shift" and page["exercise"] and page["quiet"]
    svc.handovers.sweep(h.due)
    late = [p for p in await requested(svc) if "accepted" in p["title"]]
    assert [p["to"] for p in late] == [["nora"]] and late[0]["exercise"]  # nobody at the house hears that omar is late


async def test_a_real_shifts_handover_is_as_it_was() -> None:
    svc = await shifts()
    h = await svc.handovers.offer("adam", person="kate")
    [page] = await requested(svc)
    assert page["title"] == "adam hands over a shift" and "exercise" not in page and not page["quiet"]
    svc.handovers.sweep(h.due)
    assert {who for p in (await requested(svc))[1:] for who in p["to"]} == {"adam", "kate"}


async def test_somebody_who_is_real_too_offers_a_real_shift() -> None:
    svc = await shifts()
    both = PRACTICE | {"roles": {"adam": ["pumper"], "nora": ["pumper"]}}
    await svc.set_up("field", Setup.model_validate(both), "adam")
    await svc.handovers.offer("adam", person="nora")
    [page] = await requested(svc)
    assert "exercise" not in page


async def test_an_exercise_never_holds_up_or_joins_a_real_page() -> None:
    svc = await node(paging=HOME["paging"] | {"batch": "5m"})
    both = PRACTICE | {"roles": {"adam": ["pumper"]}, "taking_part": ["adam"]}
    await svc.set_up("field", Setup.model_validate(both), "adam")
    await deliver(svc, alarm("f-1", "field"))
    assert [p["exercise"] for p in await requested(svc)] == [True]
    await deliver(svc, alarm("h-1", "lake"))  # well within the batch
    pages = await requested(svc)
    assert len(pages) == 2 and "exercise" not in pages[1] and not pages[1]["quiet"] and pages[1]["count"] == 1


async def test_an_exercise_is_a_project_of_its_own() -> None:
    svc = await node()
    for sent in (PRACTICE | {"namespace": "home"}, {k: v for k, v in PRACTICE.items() if k != "namespace"}):
        with pytest.raises(WorkError, match="other than this node's own"):
            await svc.set_up("field", Setup.model_validate(sent), "adam")
    with pytest.raises(WorkError, match="which is for an exercise"):
        await svc.set_up("field", Setup.model_validate(FIELD | {"taking_part": ["nora"]}), "adam")
    await svc.set_up("field", Setup.model_validate(FIELD), "adam")
    with pytest.raises(WorkError, match="field in the same namespace"):
        await svc.set_up("pad", Setup.model_validate({"namespace": "field", "exercise": True}), "adam")


async def two() -> DispatchService:
    svc = await node()
    await svc.set_up("hewie", Setup.model_validate({"namespace": "home", "roles": {"beth": ["on-call"]}}), "adam")
    await svc.set_up("northfield", Setup.model_validate(FIELD | {"exercise": True, "taking_part": ["nora"]}), "adam")
    await svc.start_case("home", "Freezer is warm", priority=Priority.URGENT)
    for n in range(4):
        await svc.start_case("field", f"Well {n} is down", data={"_source": {"site": "northfield"}})
    return svc


async def test_each_list_can_be_of_one_project() -> None:
    svc = await two()
    http = TestClient(create_app(svc.cfg, svc, start=False))

    def got(path: str, field: str, **ask: Any) -> list[Any]:
        r = http.get(path, params=ask)
        assert r.status_code == 200, r.text
        return [x[field] for x in r.json()]

    home, field = http.get("/api/projects").json()
    assert home == {"name": "home", "sites": ["hewie", "lake"], "exercise": False, "own": True, "open": 1, "urgent": 1}
    assert field == {"name": "field", "sites": ["northfield"], "exercise": True, "own": False, "open": 4, "urgent": 0}
    assert got("/cases", "title", project="home", limit=1) == ["Freezer is warm"]  # however many newer ones the field has
    assert len(got("/cases", "title", project="field", limit=2)) == 2
    assert len(got("/cases", "title")) == 5 and got("/cases", "title", project="no-such") == []
    assert len(got("/work", "id", **{"for": "adam"}, project="home")) == 1
    assert got("/work", "id", **{"for": "adam"}, project="field") == []
    assert got("/queues", "queue", project="home") == ["on-call"] and got("/queues", "waiting", project="field") == [4]
    assert got("/api/on-call", "role", project="home") == ["on-call"]
    assert got("/api/on-call", "role", project="field") == ["pumper"]
    assert "field" not in got("/api/processes", "name", project="home")
    assert got("/api/processes", "name", project="field") == ["field"]


async def test_a_handover_is_in_the_project_of_its_work() -> None:
    svc = await two()
    [task] = svc.work_for("adam")
    await svc.claim(task.id, "adam")
    http = TestClient(create_app(svc.cfg, svc, start=False))
    r = http.post("/handovers", json={"by": "adam", "person": "beth"})
    assert r.status_code < 300, r.text
    assert len(http.get("/handovers?project=home").json()) == 1 and http.get("/handovers?project=field").json() == []


async def test_the_console_opens_on_the_nodes_own_and_n_picks_another() -> None:
    svc = await two()
    server = Server("http://dispatch", None, httpx.ASGITransport(app=create_app(svc.cfg, svc, start=False)))
    app = DispatchConsole(server, person="adam", splash=False, tab="cases")
    async with app.run_test(size=(120, 40)) as pilot:

        def line() -> str:
            return str(app.query_one("#cases .choices", Static).render())

        async def until(n: int) -> None:
            for _ in range(100):
                await pilot.pause(0.02)
                if len(app.rows["cases"]) == n:
                    return
            raise AssertionError(f"{len(app.rows['cases'])} cases, not {n}: {line()}")

        await until(1)
        assert "home ▾" in line() and "●" not in line()
        await pilot.press("N", "down", "enter")
        await until(4)
        assert "field ▾" in line() and "● home: 1 case is open" in line()
        await pilot.press("N", "end", "enter")
        await until(5)
        assert "all ▾" in line() and "●" not in line()


async def test_each_message_about_a_case_says_the_site_it_is_at() -> None:
    """Its subject has only the site whose Dispatch says so, and Relay shows a message with its site's project (relay#559)."""
    svc = await two()
    case = next(c for c in svc.cases() if c.title == "Well 0 is down")
    await svc.claim(svc.case_detail(case.id)["tasks"][0]["id"], "pat")
    said = svc.outbox.history(case.id)
    assert {e["kind"] for e in said} >= {"work.case.opened", "work.task.created", "work.task.claimed"}
    assert {e["data"].get("site") for e in said} == {"northfield"}
    house = next(c for c in svc.cases() if c.title == "Freezer is warm")
    assert {e["data"].get("site") for e in svc.outbox.history(house.id)} == {"lake"}
