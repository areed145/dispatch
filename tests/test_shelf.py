"""An alarm shelved for a while, and a repair that is deferred (areed145/relay#54, areed145/relay#68)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from dispatch.app import create_app
from dispatch.bus import MemoryBus
from dispatch.config import Config
from dispatch.db import Database, now
from dispatch.errors import WorkError
from dispatch.models import CaseState, TaskState
from dispatch.service import DispatchService
from dispatch.shelf import Shelved

from .test_recipients import ALARMS, deliver, pages, went_off
from .test_sites import pair

NODE: dict[str, Any] = {
    "site": "lake",
    "store": "memory",
    "processes": {
        "alarm": {
            "close_on": ["cleared"],
            "steps": [
                {"name": "triage", "role": "on-call", "sla": "15m"},
                {"name": "respond", "role": "ops", "sla": "1h", "escalate_to": "owner"},
            ],
        }
    },
    "triggers": [ALARMS | {"triage": False}],
    "roles": {"adam": ["on-call", "ops"], "sam": ["owner"]},
    "paging": {"batch": "0s", "settle": "0s", "escalation": {"on-call": [{"to": "on-call"}, {"to": "owner", "after": "5m"}]}},
}
HOUR = timedelta(hours=1)


async def node(db: Database | None = None, **kw: Any) -> DispatchService:
    svc = DispatchService(Config.model_validate(NODE | kw), db or Database("memory"), MemoryBus("dispatch", "lake"))
    await svc.connect()
    return svc


async def later(svc: DispatchService, by: timedelta) -> None:
    """What the sweeper does that long from now."""
    at = now() + by
    svc.sweep(at)
    await svc.shelf.give_back()
    svc.page(at)


async def shelve(svc: DispatchService, alarm: str = "front-door", **kw: Any) -> Shelved:
    given: dict[str, Any] = {"until": now() + HOUR, "reason": "Painting the door"}
    return await svc.shelf.shelve(alarm, "adam", **given | kw)


async def kinds(svc: DispatchService, *of: str) -> list[dict[str, Any]]:
    await svc.outbox.flush()
    bus: Any = svc.bus
    return [e.data for e in bus.published if e.kind in of]


async def test_a_shelved_alarm_opens_nothing_and_comes_back_by_itself() -> None:
    svc = await node()
    s = await shelve(svc)
    await deliver(svc, went_off("a-1"), went_off("a-1", kind="closed"), went_off("a-2"), went_off("b-1", record="freezer"))
    assert [c.data["record"] for c in svc.cases()] == ["freezer"]
    [seen] = svc.shelf.shelved()
    assert (seen.id, seen.times, seen.on, seen.by) == (s.id, 2, 1, "adam")
    await later(svc, HOUR / 2)
    assert len(svc.cases()) == 1
    await later(svc, HOUR + timedelta(seconds=1))
    assert [c.data["alert_id"] for c in svc.cases()] == ["a-2", "b-1"]  # a-1 cleared meanwhile
    assert svc.shelf.shelved() == [] and [x.why for x in svc.shelf.shelved(ended=True)] == ["expired"]
    [back] = await kinds(svc, "work.alarm.returned")
    assert (back["by"], back["times"], back["on"]) == ("sla", 2, 1)
    await later(svc, 2 * HOUR)
    assert len(svc.cases()) == 2  # once
    await deliver(svc, went_off("a-2", kind="closed"))
    assert next(c for c in svc.cases() if c.data["alert_id"] == "a-2").state is CaseState.CLOSED


async def test_what_is_shelved_outlives_a_restart(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path}/d.db"
    svc = await node(Database(url))
    await shelve(svc)
    await deliver(svc, went_off("a-1"))
    again = await node(Database(url))
    await deliver(again, went_off("a-2"))
    assert again.cases() == []
    await later(again, 2 * HOUR)
    assert {c.data["alert_id"] for c in again.cases()} == {"a-1", "a-2"}


async def test_one_that_cannot_be_given_back_is_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = await node()
    await shelve(svc)
    await deliver(svc, went_off("a-1"))

    async def fails(*_: Any, **__: Any) -> Any:
        raise RuntimeError("Lattice fell over")

    with monkeypatch.context() as m:
        m.setattr(svc, "start_case", fails)
        await later(svc, 2 * HOUR)
    assert svc.cases() == []
    await later(svc, 2 * HOUR)
    assert len(svc.cases()) == 1


async def test_only_the_thing_it_was_shelved_on() -> None:
    svc = await node()
    await shelve(svc, entity="ent_F")
    other = went_off("a-2")
    other.entities = ["ent_G"]
    await deliver(svc, went_off("a-1"), other)
    assert [c.entities for c in svc.cases()] == [["ent_G"]]


async def test_returning_it_early_opens_its_case_at_once() -> None:
    svc = await node()
    s = await shelve(svc)
    await deliver(svc, went_off("a-1"))
    assert await pages(svc) == []
    await svc.shelf.take_back(s.id, "sam")
    assert len(svc.cases()) == 1 and len(await pages(svc)) == 1
    with pytest.raises(WorkError, match="back already"):
        await svc.shelf.take_back(s.id, "sam")


async def test_shelving_a_case_quiets_it_until_then() -> None:
    svc = await node()
    await deliver(svc, went_off("a-1"))
    [case] = svc.cases()
    [first] = await pages(svc)
    [task] = svc.work_for("adam")
    was_due = task.due
    detail = await svc.shelf.shelve_case(case.id, "adam", until=now() + HOUR, reason="I know")
    assert detail["aside"]["kind"] == "shelved" and detail["tasks"][0]["aside"]["reason"] == "I know"
    await later(svc, HOUR / 2)  # past its time limit, and past the page's next level
    assert len(await pages(svc)) == 1 and not svc.work_for("adam")[0].escalated
    await later(svc, HOUR + timedelta(seconds=1))
    assert [p["to"] for p in await pages(svc)] == [first["to"], ["adam"]]  # from its first level again
    [task] = svc.work_for("adam")
    assert task.aside is None and not task.escalated and was_due and task.due
    assert timedelta(minutes=59) < task.due - was_due <= HOUR + timedelta(minutes=1)
    await later(svc, 3 * HOUR)
    assert svc.work_for("adam")[0].escalated


async def test_whoever_has_the_step_hears_that_it_is_still_open() -> None:
    svc = await node()
    await deliver(svc, went_off("a-1"))
    [case] = svc.cases()
    await svc.claim(svc.work_for("adam")[0].id, "adam")
    await svc.shelf.shelve_case(case.id, "adam", until=now() + HOUR, reason="Waiting for the locksmith")
    await later(svc, HOUR + timedelta(seconds=1))
    last = (await pages(svc))[-1]
    assert last["to"] == ["adam"] and last["title"].startswith("Still open") and "locksmith" in last["message"]


async def test_another_alarm_in_a_shelved_case_is_heard() -> None:
    svc = await node()
    await deliver(svc, went_off("a-1"))
    [case] = svc.cases()
    await svc.shelf.shelve_case(case.id, "adam", until=now() + HOUR, reason="I know")
    knock_on = went_off("k-1", record="hall-cold", root_entity="ent_F")
    knock_on.entities = ["ent_HALL"]
    await deliver(svc, knock_on)
    assert len(svc.cases()) == 1 and svc.cases()[0].aside is None


async def test_a_knock_on_that_was_there_is_quiet_with_its_case_and_rings_when_it_goes_off_again() -> None:
    svc = await node()
    knock_on = went_off("k-1", record="hall-cold", root_entity="ent_F")
    await deliver(svc, went_off("a-1"), knock_on)
    [case] = svc.cases()
    await svc.shelf.shelve_case(case.id, "adam", until=now() + HOUR, reason="I know")
    assert svc.case_detail(case.id)["aside"]
    assert [s.alarm for s in svc.shelf.shelved()] == ["front-door"]


async def test_a_close_that_came_first_is_not_given_back() -> None:
    svc = await node()
    await shelve(svc)
    await deliver(svc, went_off("a-1", kind="closed"), went_off("a-1"))
    await later(svc, 2 * HOUR)
    assert svc.cases() == []


async def test_the_same_message_twice_goes_off_once() -> None:
    svc = await node()
    await shelve(svc)
    env = went_off("a-1")
    await deliver(svc, env, went_off("a-1", kind="closed"), env)
    [s] = svc.shelf.shelved()
    assert (s.times, s.on) == (1, 0)


async def test_a_page_rule_and_a_quiet_recipient_are_silent_too() -> None:
    page = {"name": "doors", "match": "sigint.*.alert.opened", "answered_by": ["sigint.*.alert.closed"],
            "ref": "data.alert_id", "to": "owner", "title": "Door"}  # fmt: skip
    svc = await node(triggers=[], paging=NODE["paging"] | {"events": [page]})
    await shelve(svc)
    await deliver(svc, went_off("a-1"), went_off("a-1", kind="closed"), went_off("a-2"))
    svc.page()
    assert await pages(svc) == []
    await later(svc, 2 * HOUR)
    assert [p["to"] for p in await pages(svc)] == [["sam"]]


async def test_what_can_be_shelved_and_by_whom() -> None:
    svc = await node(shelving={"longest": "8h", "never": ["gas-high"]})
    with pytest.raises(WorkError, match="at most 8h"):
        await shelve(svc, until=now() + 9 * HOUR)
    with pytest.raises(WorkError, match="never shelved"):
        await shelve(svc, "gas-high")
    with pytest.raises(WorkError, match="say why"):
        await shelve(svc, reason=" ")
    with pytest.raises(WorkError, match="future"):
        await shelve(svc, until=now() - HOUR)
    with pytest.raises(WorkError, match="offset"):
        await shelve(svc, until=datetime(2099, 1, 1))
    for who in ("agent:seer", "service:conn"):
        with pytest.raises(WorkError, match="person's to decide"):
            await svc.shelf.shelve("front-door", who, until=now() + HOUR, reason="x")
    case = await svc.start_case("alarm", "By hand")
    with pytest.raises(WorkError, match="no alarm with a name"):
        await svc.shelf.shelve_case(case.id, "adam", until=now() + HOUR, reason="x")
    assert svc.shelf.shelved() == []


async def test_shelving_it_again_changes_the_time() -> None:
    svc = await node()
    one = await shelve(svc)
    await deliver(svc, went_off("a-1"))
    two = await shelve(svc, until=now() + 3 * HOUR, reason="Second coat")
    assert two.id == one.id and two.reason == "Second coat"
    await later(svc, 2 * HOUR)
    assert svc.cases() == []
    await later(svc, 4 * HOUR)
    assert len(svc.cases()) == 1


async def deferred(svc: DispatchService, days: int = 14) -> str:
    """A dead sensor's case, accepted and put off."""
    await deliver(svc, went_off("a-1"))
    [case] = svc.cases(state=CaseState.OPEN)
    await svc.complete(svc.work_for("adam")[0].id, "adam")
    limits = ["Check the room by hand every day", " "]
    await svc.shelf.defer(case.id, "adam", due=now() + timedelta(days=days), reason="The part is on order", limits=limits)
    return case.id


async def test_a_deferred_repair_is_quiet_until_its_day_and_then_escalates() -> None:
    svc = await node()
    case = await deferred(svc)
    detail = svc.case_detail(case)
    assert detail["aside"]["kind"] == "deferred" and detail["aside"]["limits"] == ["Check the room by hand every day"]
    [d] = svc.shelf.deferrals()
    assert d.alarms == ["front-door"] and [s.deferral_id for s in svc.shelf.shelved()] == [d.id]
    heard = len(await pages(svc))
    # the sensor comes and goes: neither opens another case, nor ends this one
    await deliver(svc, went_off("a-1", kind="closed"), went_off("a-2"), went_off("a-2", kind="closed"))
    await later(svc, timedelta(days=13))
    assert len(svc.cases()) == 1 and svc.case(case).state is CaseState.OPEN
    assert len(await pages(svc)) == heard
    await later(svc, timedelta(days=14, seconds=2))
    [step] = [t for t in svc.case_detail(case)["tasks"] if t["step"] == "respond"]
    assert step["escalated"] and step["queue"] == "owner" and "part is on order" in step["mark"]
    assert (await pages(svc))[-1]["to"] == ["sam"] and (await pages(svc))[-1]["reason"] == "overdue"
    assert svc.shelf.deferrals() == [] == svc.shelf.shelved()
    assert [e["why"] for e in await kinds(svc, "work.case.resumed")] == ["due"]
    await deliver(svc, went_off("a-3"))
    assert len(svc.cases()) == 2  # in service again


async def test_the_same_fault_still_on_when_the_repair_is_due_joins_its_case() -> None:
    svc = await node()
    case = await deferred(svc)
    await deliver(svc, went_off("a-1", kind="closed"), went_off("a-2"))
    await later(svc, timedelta(days=14, seconds=2))
    assert [c.id for c in svc.cases()] == [case]
    assert {a["id"]: a["state"] for a in svc.case_detail(case)["alerts"]} == {"a-1": "cleared", "a-2": "open"}
    await deliver(svc, went_off("a-2", kind="closed"))
    assert svc.case(case).state is CaseState.CLOSED


async def test_taking_it_up_again_gives_its_steps_the_time_they_had() -> None:
    svc = await node()
    await deliver(svc, went_off("a-1"))
    [case] = svc.cases()
    [task] = svc.work_for("adam")
    await svc.shelf.defer(case.id, "adam", due=now() + timedelta(days=2), reason="Snow")
    await svc.shelf.defer(case.id, "adam", due=now() + timedelta(days=3), reason="More snow")
    [d] = svc.shelf.deferrals()
    assert d.reason == "More snow" and [x.why for x in svc.shelf.deferrals(ended=True)] == ["replaced", None]
    [put_off] = svc.work_for("adam")
    assert put_off.due == d.due
    detail = await svc.shelf.resume(case.id, "adam")
    assert detail["aside"] is None and svc.shelf.shelved() == []
    [now_due] = svc.work_for("adam")
    assert task.due and now_due.due and abs(now_due.due - task.due) < timedelta(seconds=5)
    with pytest.raises(WorkError, match="isn't deferred"):
        await svc.shelf.resume(case.id, "adam")


async def test_a_step_that_opens_meanwhile_is_due_with_the_rest() -> None:
    svc = await node()
    await deliver(svc, went_off("a-1"))
    [case] = svc.cases()
    await svc.shelf.defer(case.id, "adam", due=now() + timedelta(days=2), reason="Snow")
    [d] = svc.shelf.deferrals()
    await svc.complete(svc.work_for("adam")[0].id, "adam")
    [respond] = svc.work_for("adam")
    assert respond.step == "respond" and respond.due == d.due
    await svc.shelf.resume(case.id, "adam")
    [respond] = svc.work_for("adam")
    assert respond.due and timedelta(minutes=59) < respond.due - now() <= HOUR + timedelta(seconds=1)


async def test_closing_the_case_ends_the_deferral() -> None:
    svc = await node()
    case = await deferred(svc)
    await deliver(svc, went_off("a-2"))
    await svc.update_case(case, "adam", close="Replaced it")
    assert svc.shelf.deferrals() == [] == svc.shelf.shelved()
    await svc.shelf.give_back()
    [again] = svc.cases(state=CaseState.OPEN)
    assert again.data["alert_id"] == "a-2"  # it isn't fixed after all


async def test_a_deferred_case_takes_in_no_new_alarm() -> None:
    svc = await node()
    case = await deferred(svc)
    knock_on = went_off("k-1", record="hall-cold", root_entity="ent_F")
    knock_on.entities = ["ent_HALL"]
    await deliver(svc, knock_on)
    [new] = [c for c in svc.cases() if c.id != case]
    assert new.data["alert_id"] == "k-1" and svc.case_detail(case)["aside"]


async def test_who_may_defer_and_what() -> None:
    svc = await node(triggers=[ALARMS], deferral={"longest": "30d", "approve_by": "owner"}, shelving={"never": ["front-door"]})
    await deliver(svc, went_off("a-1"))
    [case] = svc.cases()
    due = now() + timedelta(days=2)
    with pytest.raises(WorkError, match="only whoever is owner"):
        await svc.shelf.defer(case.id, "adam", due=due, reason="x")
    with pytest.raises(WorkError, match="accept the case first"):
        await svc.shelf.defer(case.id, "sam", due=due, reason="x")
    await svc.accept(case.id, "adam")
    with pytest.raises(WorkError, match="at most 30d"):
        await svc.shelf.defer(case.id, "sam", due=now() + timedelta(days=31), reason="x")
    with pytest.raises(WorkError, match="person's to decide"):
        await svc.shelf.defer(case.id, "agent:seer", due=due, reason="x")
    await svc.shelf.defer(case.id, "sam", due=due, reason="x")
    [d] = svc.shelf.deferrals()
    assert d.alarms == [] and d.still_ring == ["front-door"]


async def test_out_of_service_ends_with_its_deferral_only() -> None:
    svc = await node()
    case = await deferred(svc)
    [s] = svc.shelf.shelved()
    with pytest.raises(WorkError, match="resume that"):
        await svc.shelf.take_back(s.id, "adam")
    with pytest.raises(WorkError, match="resume that"):
        await shelve(svc, entity="ent_F")
    with pytest.raises(WorkError, match="out of service already"):
        await svc.shelf.shelve_case(case, "adam", until=now() + HOUR, reason="x")


async def test_a_handover_lists_what_will_not_ring() -> None:
    svc = await node()
    case = await deferred(svc)
    await shelve(svc, "freezer", title="Freezer warm")
    draft = await svc.handovers.draft("sam")  # whoever leaves, whoever did it
    assert [(a["kind"], a["title"], a["case_id"]) for a in draft["aside"]] == [
        ("deferred", "Front door open {10 min}", case),
        ("shelved", "Freezer warm", None),
    ]
    assert draft["aside"][0]["limits"] == ["Check the room by hand every day"]
    h = await svc.handovers.offer("sam", person="adam")
    await svc.shelf.resume(case, "adam")
    assert len(svc.handovers.get(h.id).aside) == 2  # as it was offered


async def test_the_http_api_and_mcp_have_it() -> None:
    from dispatch.mcp_server import build_server

    svc = await node()
    await deliver(svc, went_off("a-1"))
    [case] = svc.cases()
    http = TestClient(create_app(svc.cfg, svc, start=False))
    until = (datetime.now(UTC) + HOUR).isoformat()
    r = http.post(f"/cases/{case.id}/shelve", json={"by": "adam", "until": until, "reason": "I know"})
    assert r.status_code == 200 and r.json()["aside"]["by"] == "adam"
    [s] = http.get("/shelved").json()
    r = http.post(f"/shelved/{s['id']}/return", json={"person": "adam"})
    assert r.status_code == 200 and r.json()["why"] == "returned" and http.get("/shelved").json() == []
    assert len(http.get("/shelved", params={"ended": True}).json()) == 1
    r = http.post(f"/cases/{case.id}/defer", json={"by": "adam", "due": until, "reason": "Snow", "limits": ["Stay out"]})
    assert r.status_code == 200 and http.get("/deferrals").json()[0]["limits"] == ["Stay out"]
    assert http.get("/cases").json()[0]["aside"]["kind"] == "deferred"
    assert http.post(f"/cases/{case.id}/resume", json={"person": "adam"}).status_code == 200
    r = http.post("/shelved", json={"by": "agent:seer", "alarm": "freezer", "until": until, "reason": "x"})
    assert r.status_code == 409
    r = http.post("/shelved", json={"by": "adam", "alarm": "freezer", "until": until, "reason": "x"})
    assert r.status_code == 201 and r.json()["title"] == "freezer"
    assert http.post("/shelved/nope/return", json={"person": "adam"}).status_code == 404
    tool = await build_server(svc).get_tool("list_set_aside")
    got = (await tool.run({})).structured_content
    assert [x["alarm"] for x in got["shelved"]] == ["freezer"] and got["deferrals"] == []


async def test_a_hub_shows_and_returns_what_a_site_has_shelved() -> None:
    async with pair() as p:
        await p.alert()
        [case] = p.site.cases()
        # an alarm without a name can't be shelved, so this one is given its record
        p.site.db.execute("UPDATE dispatch_alerts SET alarm = 'cold'")
        await p.hub.sites.refresh("hewie")
        until = (now() + HOUR).isoformat()
        r = await p.api.post(f"/cases/{case.id}/shelve", json={"by": "adam", "until": until, "reason": "I know"})
        assert r.status_code == 200, r.text
        [s] = (await p.api.get("/shelved")).json()
        assert s["site"] == "hewie" and (await p.api.get(f"/cases/{case.id}")).json()["aside"]["reason"] == "I know"
        r = await p.api.post("/shelved", json={"by": "adam", "alarm": "cold", "until": until, "reason": "x", "site": "hewie"})
        assert r.status_code == 409 and "hewie" in r.json()["detail"]
        r = await p.api.post(f"/shelved/{s['id']}/return", json={"person": "adam"})
        assert r.status_code == 200, r.text
        assert (await p.api.get("/shelved")).json() == [] == p.site.shelf.shelved()
        assert (await p.api.get(f"/cases/{case.id}")).json()["aside"] is None


async def test_a_case_from_before_alerts_kept_their_alarm_can_be_shelved() -> None:
    svc = await node()
    await deliver(svc, went_off("a-1"))
    svc.db.execute("UPDATE dispatch_alerts SET alarm = NULL")
    [case] = svc.cases()
    assert (await svc.shelf.shelve_case(case.id, "adam", until=now() + HOUR, reason="x"))["aside"]
    assert [t["state"] for t in svc.case_detail(case.id)["tasks"]] == [TaskState.READY]
