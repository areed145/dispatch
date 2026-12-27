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
    svc.db.execute("UPDATE dispatch_alerts SET alarm = NULL, site = NULL")
    [case] = svc.cases()
    assert (await svc.shelf.shelve_case(case.id, "adam", until=now() + HOUR, reason="x"))["aside"]
    assert [t["state"] for t in svc.case_detail(case.id)["tasks"]] == [TaskState.READY]


DAY = timedelta(days=1)
KEYED = {k: v for k, v in ALARMS.items() if k != "feedback"} | {"triage": False, "key": ["entities", "data.record"]}
DOORS = {"name": "doors", "match": "sigint.*.alert.opened", "answered_by": ["sigint.*.alert.closed"],
         "ref": "data.alert_id", "to": "on-call", "title": "Door"}  # fmt: skip


def long_ago(svc: DispatchService, by: timedelta) -> None:
    """Set back when everything was shelved, put off and opened, as if that long had gone by."""
    at = (now() - by).isoformat(timespec="milliseconds")
    for table, column in (("shelved", "at"), ("shelved", "said"), ("deferrals", "at"), ("tasks", "created")):
        svc.db.execute(f"UPDATE dispatch_{table} SET {column} = ?", (at,))


@pytest.mark.parametrize("claimed", [False, True])
async def test_a_repair_escalates_on_its_day_with_its_alarm_still_on(claimed: bool) -> None:
    svc = await node()
    case = await deferred(svc)
    if claimed:
        await svc.claim(svc.work_for("adam")[0].id, "adam")
    heard = len(await pages(svc))
    await later(svc, 13 * DAY)
    assert len(await pages(svc)) == heard
    await later(svc, 14 * DAY + timedelta(seconds=2))
    step = svc.case_detail(case)["tasks"][-1]
    assert step["escalated"] and step["queue"] == "owner"
    assert [(p["reason"], p["to"]) for p in (await pages(svc))[heard:]] == [("overdue", ["sam"])]


async def test_a_repair_taken_up_after_days_has_only_the_time_it_had_left() -> None:
    svc = await node()
    case = await deferred(svc)
    long_ago(svc, 10 * DAY)
    await svc.shelf.resume(case, "adam")
    [task] = svc.work_for("adam")
    assert task.due and timedelta(minutes=59) < task.due - now() <= HOUR + timedelta(seconds=1)


async def test_the_time_a_step_was_shelved_before_it_was_deferred_counts_once() -> None:
    svc = await node()
    await deliver(svc, went_off("a-1"))
    [case] = svc.cases()
    await svc.shelf.shelve_case(case.id, "adam", until=now() + 20 * HOUR, reason="Asleep")
    long_ago(svc, 5 * HOUR)
    svc.db.execute("UPDATE dispatch_tasks SET due = ?", ((now() - 5 * HOUR + HOUR / 4).isoformat(timespec="milliseconds"),))
    await svc.shelf.defer(case.id, "adam", due=now() + DAY, reason="Snow")
    detail = await svc.shelf.resume(case.id, "adam")
    assert detail["aside"] is None and svc.shelf.shelved() == []  # what was shelved from it too
    [task] = svc.work_for("adam")
    assert task.due and timedelta(minutes=14) < task.due - now() <= HOUR / 4 + timedelta(seconds=1)


async def test_nothing_else_shelved_holds_back_a_repair_that_is_due() -> None:
    svc = await node()
    await deliver(svc, went_off("a-1"), went_off("a-2"))
    one, two = sorted(svc.cases(), key=lambda c: c.data["alert_id"])
    await svc.shelf.defer(one.id, "adam", due=now() + HOUR, reason="One")
    await svc.shelf.defer(two.id, "adam", due=now() + 60 * DAY, reason="Two")
    await svc.shelf.shelve("front-door", "adam", until=now() + 20 * HOUR, reason="Painting")
    await later(svc, 2 * HOUR)
    assert [t["escalated"] for t in svc.case_detail(one.id)["tasks"]] == [True]
    assert svc.case_detail(one.id)["aside"] is None and svc.case_detail(two.id)["aside"]["kind"] == "deferred"


async def test_an_alarm_two_repairs_wait_on_is_out_of_service_until_both_are_over() -> None:
    svc = await node()
    await deliver(svc, went_off("a-1"), went_off("a-2"))
    one, two = svc.cases()
    for case in (one, two):
        await svc.shelf.defer(case.id, "adam", due=now() + DAY, reason="The part is on order")
    await svc.update_case(two.id, "adam", close="Replaced it")
    await deliver(svc, went_off("a-3"))
    assert len(svc.cases()) == 2 and svc.case_detail(one.id)["aside"]
    await svc.update_case(one.id, "adam", close="Replaced it")
    await svc.shelf.give_back()
    assert [c.data["alert_id"] for c in svc.cases(state=CaseState.OPEN)] == ["a-3"]


async def test_one_that_is_back_but_shelved_by_a_person_waits_for_that_too_and_joins_its_case() -> None:
    svc = await node()
    case = await deferred(svc, days=1)
    await deliver(svc, went_off("a-1", kind="closed"), went_off("a-2"))
    await shelve(svc, until=now() + 24 * HOUR)
    await svc.shelf.resume(case, "adam")
    assert [s.on for s in svc.shelf.shelved()] == [1]
    await later(svc, 25 * HOUR)
    assert [c.id for c in svc.cases()] == [case]
    assert {a["id"]: a["state"] for a in svc.case_detail(case)["alerts"]} == {"a-1": "cleared", "a-2": "open"}


async def test_only_the_site_it_was_shelved_at() -> None:
    svc = await node()
    await shelve(svc, site="lake")
    await deliver(svc, went_off("a-1"))  # at hewie
    assert len(svc.cases()) == 1 and svc.cases()[0].aside is None
    await shelve(svc, site="hewie")
    assert svc.cases()[0].aside
    await deliver(svc, went_off("a-2"))
    assert len(svc.cases()) == 1


async def test_an_alarm_about_nothing_is_shelved_about_nothing() -> None:
    svc = await node()
    bare = went_off("a-1")
    bare.entities = []
    await deliver(svc, bare)
    [case] = svc.cases()
    assert (await svc.shelf.shelve_case(case.id, "adam", until=now() + HOUR, reason="I know"))["aside"]
    await deliver(svc, went_off("a-2"))
    assert len(svc.cases()) == 2


async def test_one_that_is_never_shelved_rings_whenever_it_goes_off_again() -> None:
    svc = await node(triggers=[KEYED], shelving={"never": ["front-door"]})
    await deliver(svc, went_off("a-1"))
    [case] = svc.cases()
    await svc.shelf.defer(case.id, "adam", due=now() + 14 * DAY, reason="The part is on order")
    assert svc.case_detail(case.id)["aside"]
    await deliver(svc, went_off("a-1", kind="closed"))
    assert svc.case_detail(case.id)["aside"]
    await deliver(svc, went_off("a-2"))
    assert svc.case_detail(case.id)["aside"] is None


async def test_a_site_can_say_later_that_it_is_never_shelved(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path}/d.db"
    svc = await node(Database(url))
    case = await deferred(svc)
    again = await node(Database(url), shelving={"never": ["front-door"]})
    [d] = again.shelf.deferrals()
    assert d.alarms == [] and d.still_ring == ["front-door"]
    await deliver(again, went_off("a-2"))
    assert [c.data["alert_id"] for c in again.cases() if c.id != case] == ["a-2"]
    await later(again, timedelta(seconds=1))
    assert again.shelf.shelved() == [] and again.shelf.shelved(ended=True)[0].why == "never"
    assert again.case_detail(case)["aside"]


async def test_a_knock_on_that_clears_and_goes_off_again_is_heard() -> None:
    svc = await node(triggers=[KEYED])
    hall, over = (went_off("k-1", record="hall", root_entity="ent_F", kind=k) for k in ("opened", "closed"))
    await deliver(svc, went_off("a-1"), hall)
    [case] = svc.cases()
    await svc.shelf.shelve_case(case.id, "adam", until=now() + HOUR, reason="I know")
    await deliver(svc, over)
    assert svc.cases()[0].aside
    await deliver(svc, went_off("k-2", record="hall", root_entity="ent_F"))
    assert svc.cases()[0].aside is None


async def test_a_case_that_outlives_its_alarm_is_quiet_as_long_and_then_heard_of() -> None:
    steps = NODE["processes"]["alarm"]["steps"]
    svc = await node(processes={"alarm": {"steps": steps}})  # nothing closes it but a person
    await deliver(svc, went_off("a-1"))
    [case] = svc.cases()
    await svc.claim(svc.work_for("adam")[0].id, "adam")
    await svc.shelf.shelve_case(case.id, "adam", until=now() + 8 * HOUR, reason="Asleep")
    heard = len(await pages(svc))
    await deliver(svc, went_off("a-1", kind="closed"), went_off("a-2"))
    await later(svc, HOUR)  # past its time limit
    assert len(await pages(svc)) == heard
    await later(svc, 8 * HOUR + timedelta(seconds=1))
    assert [(p["to"], p["title"][:10]) for p in (await pages(svc))[heard:]] == [(["adam"], "Still open")]
    assert {a["id"]: a["state"] for a in svc.case_detail(case.id)["alerts"]} == {"a-1": "cleared", "a-2": "open"}


async def test_a_close_that_comes_while_its_alarm_is_given_back_ends_the_case(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = await node(triggers=[ALARMS | {"triage": False, "impact": {"depth": 3}}])
    await shelve(svc)
    await deliver(svc, went_off("a-1"))

    async def slowly(*_: Any, **__: Any) -> None:
        await deliver(svc, went_off("a-1", kind="closed"))

    monkeypatch.setattr(svc.lattice, "downstream", slowly)
    await later(svc, 2 * HOUR)
    assert [c.state for c in svc.cases()] == [CaseState.CLOSED]


async def test_a_page_that_rang_climbs_no_further_while_its_alarm_is_shelved() -> None:
    svc = await node(triggers=[], paging=NODE["paging"] | {"events": [DOORS]})
    await deliver(svc, went_off("a-1"))
    svc.page()
    await shelve(svc)
    await later(svc, HOUR / 2)
    assert [p["to"] for p in await pages(svc)] == [["adam"]]
    await later(svc, HOUR + timedelta(seconds=1))
    assert [p["to"] for p in await pages(svc)] == [["adam"], ["adam"]]  # from its first level
    await later(svc, HOUR + timedelta(minutes=6))
    assert [p["to"] for p in await pages(svc)] == [["adam"], ["adam"], ["sam"]]


@pytest.mark.parametrize("put_off", [False, True])
async def test_taking_it_up_again_rings_the_first_level_and_tells_whoever_has_it(put_off: bool) -> None:
    async def aside(case_id: str) -> None:
        if put_off:
            await svc.shelf.defer(case_id, "adam", due=now() + DAY, reason="Snow")
        else:
            await svc.shelf.shelve_case(case_id, "adam", until=now() + HOUR, reason="Snow")

    svc = await node()
    await deliver(svc, went_off("a-1"))
    [case] = svc.cases()
    assert len(await pages(svc)) == 1
    await aside(case.id)
    svc.db.execute("UPDATE dispatch_pages SET next_at = ?", ((now() - HOUR).isoformat(timespec="milliseconds"),))
    await svc.shelf.resume(case.id, "adam")
    assert [p["to"] for p in await pages(svc)] == [["adam"], ["adam"]]  # not the next level at once
    await svc.claim(svc.work_for("adam")[0].id, "adam")
    for who, told in (("adam", 0), ("sam", 1)):
        heard = len(await pages(svc))
        await aside(case.id)
        await svc.shelf.resume(case.id, who)
        assert [p["to"] for p in (await pages(svc))[heard:]] == [["adam"]] * told


async def test_what_is_shelved_follows_its_case_into_another() -> None:
    svc = await node()
    hall = went_off("b-1", record="hall")
    hall.entities = ["ent_HALL"]
    await deliver(svc, went_off("a-1"), hall)
    door, other = sorted(svc.cases(), key=lambda c: c.data["alert_id"])
    await svc.shelf.shelve_case(door.id, "adam", until=now() + HOUR, reason="Painting")
    svc.db.execute("UPDATE dispatch_cases SET triage = 'pending'")
    await svc.merge(door.id, other.id, "adam")
    await deliver(svc, went_off("a-1", kind="closed"), went_off("a-2"))
    await svc.shelf.resume(other.id, "adam")
    assert {a["id"]: a["state"] for a in svc.case_detail(other.id)["alerts"]} == {"a-1": "cleared", "b-1": "open", "a-2": "open"}


async def test_an_alarm_without_a_name_is_said_to_ring() -> None:
    svc = await node(triggers=[KEYED | {"record": "data.nothing"}])
    await deliver(svc, went_off("a-1"))
    [case] = svc.cases()
    await svc.shelf.defer(case.id, "adam", due=now() + DAY, reason="Snow")
    [d] = svc.shelf.deferrals()
    assert d.alarms == [] and d.still_ring == [case.title]


@pytest.mark.parametrize("claimed", [False, True])
@pytest.mark.parametrize("how", ["never", "no name", "another alarm", "another alarm, told apart by nothing"])
async def test_an_alarm_that_is_not_put_off_rings_in_a_deferred_case(claimed: bool, how: str) -> None:
    trigger = {**KEYED, "key": ["entities"]}
    if how == "no name":
        trigger["record"] = "data.nothing"
    if how == "another alarm":
        trigger["feedback"] = "data.alert_id"
    svc = await node(triggers=[trigger], shelving={"never": ["front-door"]} if how == "never" else {})
    await deliver(svc, went_off("a-1"))
    svc.page()
    [case] = svc.cases()
    if claimed:
        await svc.claim(svc.work_for("adam")[0].id, "adam")
    await svc.shelf.defer(case.id, "adam", due=now() + 14 * DAY, reason="The part is on order")
    heard = len(await pages(svc))
    if how in ("never", "no name"):
        await deliver(svc, went_off("a-1", kind="closed"), went_off("a-2"))
    else:
        await deliver(svc, went_off("g-1", record="gas-high"))
    svc.page()
    assert [p["to"] for p in (await pages(svc))[heard:]] == [["adam"]]
    assert len(svc.cases()) == 1 and svc.case_detail(case.id)["aside"] is None


async def test_a_repair_that_is_due_while_an_agent_has_its_step_tells_whoever_put_it_off() -> None:
    svc = await node()
    await deliver(svc, went_off("a-1"))
    [case] = svc.cases()
    await svc.handoff(svc.work_for("adam")[0].id, "adam", agent="seer")
    await svc.shelf.defer(case.id, "sam", due=now() + DAY, reason="Snow")
    heard = len(await pages(svc))
    await later(svc, DAY + timedelta(seconds=2))
    assert [(p["to"], p["title"][:7]) for p in (await pages(svc))[heard:]] == [(["sam"], "Due now")]


async def test_two_cases_about_one_alarm_are_shelved_each_for_its_own_time() -> None:
    svc = await node()
    hall = went_off("k-1", record="hall", root_entity="ent_F")
    await deliver(svc, went_off("a-1"), hall, went_off("a-2"))
    one, two = sorted(svc.cases(), key=lambda c: c.data["alert_id"])
    await svc.shelf.shelve_case(one.id, "adam", until=now() + 8 * HOUR, reason="Asleep")
    await svc.shelf.shelve_case(two.id, "adam", until=now() + HOUR, reason="Asleep")
    assert all(c.aside for c in svc.cases())
    await later(svc, 2 * HOUR)
    assert svc.case_detail(one.id)["aside"]
    await svc.shelf.resume(two.id, "adam")  # an alarm is back for every case, or it isn't
    assert svc.shelf.shelved() == [] and not any(c.aside for c in svc.cases())


async def test_a_case_merged_into_a_deferred_one_waits_with_it() -> None:
    svc = await node(triggers=[ALARMS])
    await deliver(svc, went_off("a-1"))
    [case] = svc.cases()
    await svc.accept(case.id, "adam")
    await svc.shelf.defer(case.id, "adam", due=now() + 30 * DAY, reason="The part is on order")

    def hall(ref: str, kind: str = "opened") -> Any:
        env = went_off(ref, record="hall", kind=kind)
        env.entities = ["ent_HALL"]
        return env

    await deliver(svc, hall("b-1"))
    [other] = [c for c in svc.cases() if c.id != case.id]
    await svc.merge(other.id, case.id, "adam")
    assert svc.case_detail(case.id)["aside"]["kind"] == "deferred"
    assert svc.shelf.deferrals()[0].alarms == ["front-door", "hall"]
    await deliver(svc, hall("b-1", "closed"), hall("b-2"))
    assert len(svc.cases(state=CaseState.OPEN)) == 1


@pytest.mark.parametrize("told_apart", [False, True])
async def test_each_alarm_that_is_not_put_off_rings_once_for_as_long_as_it_is_on(told_apart: bool) -> None:
    trigger = {**KEYED, "key": ["entities"], **({"feedback": "data.alert_id"} if told_apart else {})}
    svc = await node(triggers=[trigger])
    await deliver(svc, went_off("a-1"))
    svc.page()
    [case] = svc.cases()
    await svc.claim(svc.work_for("adam")[0].id, "adam")
    await svc.shelf.defer(case.id, "adam", due=now() + 14 * DAY, reason="The part is on order")

    async def rings(*what: Any) -> list[str]:
        before = len(await pages(svc))
        await deliver(svc, *what)
        svc.page()
        return [p["title"] for p in (await pages(svc))[before:]]

    assert await rings(went_off("h-1", record="hall", summary="Hall")) == ["Hall"]
    assert await rings(went_off("g-1", record="gas-high", summary="Gas")) == ["Gas"]  # the case is loud already
    assert await rings(went_off("g-1", record="gas-high", summary="Gas"), went_off("a-1")) == []
    if told_apart:
        assert await rings(went_off("g-1", record="gas-high", kind="closed")) == []
        assert await rings(went_off("g-1", record="gas-high", summary="Gas")) == ["Gas"]
        await rings(went_off("g-1", record="gas-high", kind="closed"), went_off("h-1", record="hall", kind="closed"))
        assert svc.case_detail(case.id)["aside"]
    detail = svc.case_detail(case.id)
    assert detail["deferral"]["reason"] == "The part is on order"  # whether or not another alarm made it loud


async def test_a_page_about_an_alarm_that_cleared_climbs_no_further() -> None:
    svc = await node(triggers=[{**KEYED, "key": ["entities"], "feedback": "data.alert_id"}])
    await deliver(svc, went_off("a-1"))
    [case] = svc.cases()
    svc.page()
    await svc.shelf.defer(case.id, "adam", due=now() + 14 * DAY, reason="The part is on order")
    await deliver(svc, went_off("h-1", record="hall"))
    svc.page()
    heard = len(await pages(svc))
    await deliver(svc, went_off("h-1", record="hall", kind="closed"))
    await later(svc, HOUR)
    assert len(await pages(svc)) == heard


async def test_another_alarm_in_a_shelved_case_is_heard_after_the_first_cleared() -> None:
    open_on = {"alarm": {"steps": NODE["processes"]["alarm"]["steps"]}}  # it doesn't close when its alarm clears
    svc = await node(triggers=[{**KEYED, "key": ["entities"]}], processes=open_on)
    await deliver(svc, went_off("a-1"))
    svc.page()
    [case] = svc.cases()
    await svc.claim(svc.work_for("adam")[0].id, "adam")
    await svc.shelf.shelve_case(case.id, "adam", until=now() + 20 * HOUR, reason="Painting the door")
    heard = len(await pages(svc))
    await deliver(svc, went_off("a-1", kind="closed"), went_off("g-1", record="gas-high", summary="Gas"))
    svc.page()
    assert [p["title"] for p in (await pages(svc))[heard:]] == ["Gas"]


@pytest.mark.parametrize("by", ["sam", "adam"])
async def test_merging_puts_an_alarm_off_only_for_who_may_defer(by: str) -> None:
    trigger = {**KEYED, "key": ["entities"], "feedback": "data.alert_id", "triage": True}
    svc = await node(triggers=[trigger], deferral={"approve_by": "owner"}, shelving={"never": ["gas-high"]})
    await deliver(svc, went_off("a-1"))
    [case] = svc.cases()
    await svc.accept(case.id, "adam")
    await svc.shelf.defer(case.id, "sam", due=now() + 14 * DAY, reason="The part is on order")
    hall = went_off("h-1", record="hall")
    hall.entities = ["ent_HALL"]
    await deliver(svc, hall)
    [other] = [c for c in svc.cases() if c.id != case.id]
    await svc.merge(other.id, case.id, by)
    assert ("hall" in svc.shelf.deferrals()[0].alarms) is (by == "sam")
    assert (svc.case_detail(case.id)["aside"] is not None) is (by == "sam")
    await deliver(svc, went_off("g-1", record="gas-high"))  # one that is on and never shelved stays loud through a merge
    porch = went_off("p-1", record="porch")
    porch.entities = ["ent_PORCH"]
    await deliver(svc, porch)
    [third] = [c for c in svc.cases(state=CaseState.OPEN) if c.id != case.id]
    await svc.merge(third.id, case.id, "sam")
    assert svc.case_detail(case.id)["aside"] is None


@pytest.mark.parametrize("cleared", [False, True])
async def test_an_alarm_is_back_with_its_repair_however_often_that_was_put_off(cleared: bool) -> None:
    svc = await node(triggers=[{**KEYED, "key": ["entities"]}])
    await deliver(svc, went_off("a-1"))
    [case] = svc.cases()
    await svc.shelf.defer(case.id, "adam", due=now() + 60 * DAY, reason="The part is on order")
    if cleared:
        await deliver(svc, went_off("a-1", kind="closed"))
    await deliver(svc, went_off("g-1", record="gas-high"))  # under the same alert, so the case goes by its name now
    await svc.shelf.defer(case.id, "adam", due=now() + 2 * DAY, reason="It comes sooner")
    assert {s.until for s in svc.shelf.shelved()} == {svc.shelf.deferrals()[0].due}
    await svc.shelf.resume(case.id, "adam")
    assert svc.shelf.shelved() == []


async def test_an_alarm_that_joins_after_weeks_rings_whoever_is_on_call_now() -> None:
    svc = await node(triggers=[{**KEYED, "key": ["entities"], "feedback": "data.alert_id"}])
    await deliver(svc, went_off("a-1"))
    svc.page()
    [case] = svc.cases()
    await svc.shelf.defer(case.id, "adam", due=now() + 30 * DAY, reason="The part is on order")
    assert [p["to"] for p in await pages(svc)] == [["adam"]]
    svc.cfg.roles = {"pat": ["on-call", "ops"], "sam": ["owner"]}
    await deliver(svc, went_off("g-1", record="gas-high", summary="Gas"))
    svc.page()
    await later(svc, timedelta(minutes=6))
    assert [p["to"] for p in await pages(svc) if p["title"] == "Gas"] == [["pat"], ["sam"]]


async def test_what_a_step_said_already_is_kept_when_its_repair_is_due() -> None:
    svc = await node()
    await deliver(svc, went_off("a-1"))
    [case] = svc.cases()
    [task] = svc.work_for("adam")
    svc.mark_task(task, case, "Nobody approved the command in time", "sla")
    await svc.shelf.defer(case.id, "adam", due=now() + DAY, reason="Snow")
    await later(svc, DAY + timedelta(seconds=2))
    assert svc.task(task.id).mark == "The repair was deferred until now: Snow. Nobody approved the command in time"


async def test_an_alarm_that_two_systems_raise_is_shelved_once_and_comes_back_as_one_case() -> None:
    """relay#347: both alerts have the same record and are about the same thing, so shelving one holds the other too."""
    svc = await node(triggers=[ALARMS | {"triage": False, "group_by": "data.root_entity"}])
    await deliver(svc, went_off("a-1"))
    [case] = svc.cases()
    await svc.shelf.shelve_case(case.id, "adam", until=now() + HOUR, reason="Painting the door")
    await deliver(svc, went_off("a-2", same_as="a-1"))
    assert [c.id for c in svc.cases()] == [case.id] and [a["id"] for a in svc.case_detail(case.id)["alerts"]] == ["a-1"]
    await later(svc, HOUR + timedelta(seconds=1))
    assert [c.id for c in svc.cases()] == [case.id]
    assert [(a["id"], a["joined"]) for a in svc.case_detail(case.id)["alerts"]] == [("a-1", "opened"), ("a-2", "same")]


@pytest.mark.parametrize("how", ["shelved", "deferred"])
async def test_a_known_alarm_seen_a_second_way_leaves_its_case_quiet(how: str) -> None:
    """dispatch#130: the knock-on was on when its case was set aside, so another system that sees it too says nothing new."""
    svc = await node()
    first = went_off("k-1", record="hall-cold", root_entity="ent_F")
    await deliver(svc, went_off("a-1"), first)
    [case] = svc.cases()
    if how == "shelved":
        await svc.shelf.shelve_case(case.id, "adam", until=now() + HOUR, reason="I know")
    else:
        await svc.shelf.defer(case.id, "adam", due=now() + 14 * DAY, reason="The part is on order")
    had = len(await pages(svc))
    await deliver(svc, went_off("k-2", record="HALL.LO", root_entity="ent_F", same_as="k-1"))
    assert [c.id for c in svc.cases()] == [case.id] and svc.cases()[0].aside
    await deliver(svc, went_off("k-1", record="hall-cold", root_entity="ent_F", kind="closed"))  # still on, the other way
    assert svc.cases()[0].aside and len(await pages(svc)) == had
    await deliver(svc, went_off("k-2", record="HALL.LO", root_entity="ent_F", kind="closed"))
    assert svc.cases()[0].aside
    await deliver(svc, went_off("k-3", record="HALL.LO", root_entity="ent_F"))  # it went off again
    if how == "shelved":
        assert svc.cases()[0].aside is None and len(await pages(svc)) == had + 1


async def test_the_first_way_seen_last_is_as_quiet() -> None:
    svc = await node()
    await deliver(svc, went_off("a-1"), went_off("k-2", record="HALL.LO", root_entity="ent_F", same_as="k-1"))
    [case] = svc.cases()
    await svc.shelf.shelve_case(case.id, "adam", until=now() + HOUR, reason="I know")
    await deliver(svc, went_off("k-1", record="hall-cold", root_entity="ent_F"))
    assert [c.id for c in svc.cases()] == [case.id] and svc.cases()[0].aside


async def test_the_second_way_of_an_alarm_shelved_by_its_name_is_quiet_in_its_case() -> None:
    svc = await node()
    await deliver(svc, went_off("a-1"))
    [case] = svc.cases()
    await shelve(svc)
    await deliver(svc, went_off("a-2", record="DOOR.OPEN", same_as="a-1"))
    assert [c.id for c in svc.cases()] == [case.id] and svc.cases()[0].aside
    await deliver(svc, went_off("a-3", record="hall-cold", root_entity="ent_F"))
    assert svc.cases()[0].aside is None


async def test_a_second_way_that_is_never_shelved_rings() -> None:
    svc = await node(shelving={"never": ["GAS.HI"]})
    await deliver(svc, went_off("a-1"), went_off("k-1", record="gas", root_entity="ent_F"))
    [case] = svc.cases()
    await svc.shelf.shelve_case(case.id, "adam", until=now() + HOUR, reason="I know")
    had = len(await pages(svc))
    await deliver(svc, went_off("k-2", record="GAS.HI", root_entity="ent_F", same_as="k-1"))
    assert svc.cases()[0].aside is None and len(await pages(svc)) == had + 1


async def test_the_second_way_rings_nobody_where_another_alarm_made_a_deferred_case_loud() -> None:
    svc = await node(shelving={"never": ["GAS.HI"]})
    await deliver(svc, went_off("a-1"), went_off("k-1", record="hall-cold", root_entity="ent_F"))
    [case] = svc.cases()
    await svc.shelf.defer(case.id, "adam", due=now() + 14 * DAY, reason="The part is on order")
    await deliver(svc, went_off("a-2", record="GAS.HI", same_as="a-1"))
    had = len(await pages(svc))
    assert svc.case_detail(case.id)["aside"] is None
    await deliver(svc, went_off("k-2", record="HALL.LO", root_entity="ent_F", same_as="k-1"))
    assert [c.id for c in svc.cases()] == [case.id] and len(await pages(svc)) == had
    await deliver(svc, went_off("a-2", record="GAS.HI", same_as="a-1", kind="closed"))
    assert svc.case_detail(case.id)["aside"]


@pytest.mark.parametrize("named", ["by the second", "by the first"])
async def test_declining_a_shelved_case_judges_the_second_way_on_the_shelf_too(named: str) -> None:
    svc = await node(triggers=[ALARMS])
    one, two = ({}, {"same_as": "a-1"}) if named == "by the second" else ({"same_as": "a-2"}, {})
    await deliver(svc, went_off("a-1", **one))
    [case] = svc.cases()
    await svc.shelf.shelve_case(case.id, "adam", until=now() + HOUR, reason="Painting the door")
    await deliver(svc, went_off("a-2", **two), went_off("a-3"))
    await svc.decline(case.id, "adam")
    await later(svc, HOUR + timedelta(seconds=1))
    assert [c.data["alert_id"] for c in svc.cases(state=CaseState.OPEN)] == ["a-3"]  # that one is another alarm
    await deliver(svc, went_off("a-2", kind="closed", **two), went_off("a-2", **two))
    assert len(svc.cases(state=CaseState.OPEN)) == 2  # it went off again, which nobody judged


async def test_the_second_way_goes_back_to_the_case_that_has_its_alarm() -> None:
    """The shelf was filled from one case, and the alarm it is the same as is in another."""
    svc = await node()
    await deliver(svc, went_off("a-1"), went_off("b-1"))
    has, other = sorted(svc.cases(), key=lambda c: c.data["alert_id"])
    await svc.shelf.shelve_case(other.id, "adam", until=now() + HOUR, reason="Painting the door")
    await deliver(svc, went_off("a-2", same_as="a-1"))
    await later(svc, HOUR + timedelta(seconds=1))
    assert [a["id"] for a in svc.case_detail(has.id)["alerts"]] == ["a-1", "a-2"]
    assert [a["id"] for a in svc.case_detail(other.id)["alerts"]] == ["b-1"]


async def test_declining_a_case_says_nothing_about_a_knock_on_on_the_shelf() -> None:
    """The first way of seeing it has cleared, and the second is still on: it needs someone when it is back."""
    svc = await node(triggers=[ALARMS])
    await deliver(svc, went_off("a-1"), went_off("k-1", record="hall-cold", root_entity="ent_F"))
    [case] = svc.cases()
    await shelve(svc, "HALL.LO")
    await deliver(svc, went_off("k-2", record="HALL.LO", root_entity="ent_F", same_as="k-1"))
    await deliver(svc, went_off("k-1", record="hall-cold", root_entity="ent_F", kind="closed"))
    await svc.decline(case.id, "adam")
    await later(svc, HOUR + timedelta(seconds=1))
    assert [c.data["alert_id"] for c in svc.cases(state=CaseState.OPEN)] == ["k-2"]


@pytest.mark.parametrize("how", ["shelved", "deferred"])
async def test_a_more_urgent_second_way_rings_in_a_quiet_case(how: str) -> None:
    urgent = {"field": "data.severity", "map": {"urgent": "urgent"}}
    svc = await node(triggers=[ALARMS | {"triage": False, "priority": urgent}])
    await deliver(svc, went_off("a-1"), went_off("k-1", record="hall-cold", root_entity="ent_F"))
    [case] = svc.cases()
    if how == "shelved":
        await svc.shelf.shelve_case(case.id, "adam", until=now() + HOUR, reason="I know")
    else:
        await svc.shelf.defer(case.id, "adam", due=now() + 14 * DAY, reason="The part is on order")
    had = len(await pages(svc))
    await deliver(svc, went_off("k-2", record="HALL.LO", root_entity="ent_F", same_as="k-1", severity="urgent"))
    assert svc.cases()[0].priority.value == "urgent" and svc.cases()[0].aside is None and len(await pages(svc)) == had + 1


@pytest.mark.parametrize("cleared", [True, False])
async def test_shelving_one_way_an_alarm_is_seen_leaves_the_other_in_service(cleared: bool) -> None:
    """Its contact is faulty, say. The alarm that was there first is on and nobody answered it."""
    svc = await node()
    await deliver(svc, went_off("a-1"), went_off("a-2", record="DOOR.OPEN", same_as="a-1"))
    if cleared:
        await deliver(svc, went_off("a-2", record="DOOR.OPEN", same_as="a-1", kind="closed"))
    await shelve(svc, "DOOR.OPEN")
    assert svc.cases()[0].aside is None


async def test_an_alert_that_comes_again_as_another_alarm_is_heard() -> None:
    svc = await node(shelving={"never": ["GAS.HI"]})
    first, second = went_off("a-1"), went_off("k-1", record="hall-cold", root_entity="ent_F")
    again = {"record": "HALL.LO", "root_entity": "ent_F", "same_as": "k-1"}
    await deliver(svc, first, second)
    [case] = svc.cases()
    await svc.shelf.shelve_case(case.id, "adam", until=now() + HOUR, reason="I know")
    await deliver(svc, went_off("k-2", **again), went_off("k-2", **again, kind="closed"))
    had = len(await pages(svc))
    await deliver(svc, went_off("k-2", record="GAS.HI", root_entity="ent_F"))
    assert svc.cases()[0].aside is None and len(await pages(svc)) == had + 1


async def test_a_second_way_shelved_by_name_is_quiet_until_it_clears_itself() -> None:
    svc = await node()
    await deliver(svc, went_off("a-1"))
    await shelve(svc)
    second = {"record": "DOOR.OPEN", "same_as": "a-1"}
    await deliver(svc, went_off("a-2", **second), went_off("a-1", kind="closed"))
    assert svc.cases()[0].aside
    await deliver(svc, went_off("a-2", **second, kind="closed"))
    assert [(s.alarm, s.case_id) for s in svc.shelf.shelved()] == [("front-door", None)]
    assert svc.db.query("SELECT members FROM dispatch_shelved")[0]["members"] == "[]"
