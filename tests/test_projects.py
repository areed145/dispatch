"""Two projects on one node: what is about one never reaches the people of the other (areed145/relay#451)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
from relay import Envelope, Source

from dispatch.bus import MemoryBus
from dispatch.config import Config, LatticeLink
from dispatch.db import Database, loads
from dispatch.lattice import Lattice
from dispatch.service import DispatchService
from dispatch.setups import Setup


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
