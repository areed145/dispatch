"""Looking back on a big case once it is over (areed145/relay#59)."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

import httpx
import pytest
from pydantic import ValidationError
from relay import Envelope, Source

from dispatch.app import create_app
from dispatch.bus import MemoryBus
from dispatch.config import Config
from dispatch.db import Database, iso
from dispatch.decisions import DecisionMade
from dispatch.errors import WorkError
from dispatch.models import CaseState
from dispatch.retrospectives import RetrospectiveRule, RetrospectiveWritten, span
from dispatch.service import DispatchService

COLD: dict[str, Any] = {
    "close_on": ["cleared"],
    "steps": [{"name": "triage", "role": "ops"}, {"name": "watch", "title": "Watch"}],
}
ALARMS: dict[str, Any] = {
    "name": "alarms", "open": "sigint.*.alert.opened", "close": "sigint.*.alert.closed", "process": "cold", "triage": True,
    "key": ["data.alert_id"], "title": "{data[summary]}", "group_by": "data.root_entity",
    "priority": {"field": "data.priority", "map": {"high": "high", "low": "low"}},
}  # fmt: skip
BIG = {"priority": "high", "lasted": "1h", "alerts": 3, "unconfirmed": True}
LEARNED = RetrospectiveWritten(lesson="Check the breaker first", why="It tripped")


def make(db: Database | None = None, **kw: Any) -> DispatchService:
    raw = {"site": "lake", "store": "memory", "processes": {"cold": COLD}, "triggers": [ALARMS], "roles": {"adam": ["ops"]}}
    cfg = Config.model_validate(raw | {"retrospectives": BIG} | kw)
    return DispatchService(cfg, db or Database("memory"), MemoryBus("dispatch", "lake"))


@pytest.fixture
async def svc() -> DispatchService:
    s = make()
    await s.connect()
    return s


async def say(svc: DispatchService, kind: str, service: str = "sigint", correlation: str | None = None, **data: Any) -> None:
    assert isinstance(svc.bus, MemoryBus)
    source = Source(service=service, site="lake")
    await svc.bus.deliver(Envelope(source=source, kind=kind, entities=["ent_KITCHEN"], data=data, correlation=correlation))


async def alert(svc: DispatchService, alert_id: str, priority: str = "high", **more: Any) -> str:
    said = {"summary": "Kitchen is cold", "record": "kitchen-cold", "reading": {"value": 51, "unit": "°F"}} | more
    await say(svc, "sigint.alert.opened", alert_id=alert_id, priority=priority, **said)
    return next(c.id for c in svc.cases() if f"alarms:{alert_id}" in c.data["_alerts"])


async def over(svc: DispatchService, case_id: str, after: str = "2h") -> Any:
    """The case's alerts clear, as if it had opened that long ago."""
    case = svc.case(case_id)
    ago = {"2h": timedelta(hours=2), "10m": timedelta(minutes=10)}[after]
    svc.db.execute("UPDATE dispatch_cases SET opened = ? WHERE id = ?", (iso(case.opened - ago), case_id))
    for a in case.data["_alerts"]:
        await say(svc, "sigint.alert.closed", alert_id=a.removeprefix("alarms:"))
    done = svc.case(case_id)
    assert done.state is CaseState.CLOSED
    return done


def said(svc: DispatchService, kind: str) -> list[Envelope]:
    assert isinstance(svc.bus, MemoryBus)
    return [e for e in svc.bus.published if e.kind == f"work.retrospective.{kind}"]


async def test_a_big_case_asks_whoever_worked_it_once_it_is_over(svc: DispatchService) -> None:
    case = await alert(svc, "a-1")
    await svc.accept(case, "adam")
    assert svc.case(case).retrospective_owed_by is None
    done = await over(svc, case)
    assert done.retrospective_owed_by == "adam" and done.retrospective_because == ["it was high priority and lasted 2 h"]
    assert [c.id for c in svc.cases(retrospective_owed_by="adam")] == [case] and not svc.cases(retrospective_owed_by="kate")
    await svc.outbox.flush()
    [e] = said(svc, "asked")
    assert e.data["person"] == "adam" and e.correlation == done.correlation


@pytest.mark.parametrize("late", [False, True])
async def test_who_has_it_as_it_closes_is_asked(late: bool) -> None:
    """Not who had it before, nor who is on call, though the open steps are cancelled as it closes (#114)."""
    svc = make(roles={"adam": ["ops"], "kim": ["ops"]})
    await svc.connect()
    case, other = await alert(svc, "a-1"), await alert(svc, "a-2", root_entity="ent_PORCH")
    assert case != other
    await svc.accept(case, "adam")
    [step] = [t for t in svc.case_detail(case)["tasks"] if t["state"] == "ready"]
    await svc.handoff(step["id"], "adam", queue="ops")
    await svc.claim(step["id"], "kim")
    await svc.claim(svc.case_detail(other)["tasks"][0]["id"], "kim")  # and nothing is done yet
    for c in (case, other):
        done = await over(svc, c, "10m" if late else "2h")
        if late:
            assert done.retrospective_owed_by is None
            await say(svc, "control.command.unconfirmed", "helm", done.correlation, command_id="cmd_1", action="x")
        assert svc.case(c).retrospective_owed_by == "kim"


@pytest.mark.parametrize(("priority", "after"), [("high", "10m"), ("low", "2h")])
async def test_a_short_or_a_minor_case_asks_nobody(svc: DispatchService, priority: str, after: str) -> None:
    case = await alert(svc, "a-1", priority)
    await svc.accept(case, "adam")
    assert (await over(svc, case, after)).retrospective_owed_by is None


async def test_no_case_asks_until_the_site_says_which_are_big() -> None:
    svc = make(retrospectives={})
    await svc.connect()
    case = await alert(svc, "a-1")
    assert (await over(svc, case)).retrospective_owed_by is None


async def test_many_alerts_make_a_minor_case_big(svc: DispatchService) -> None:
    case = await alert(svc, "a-1", "low")
    for n in (2, 3):
        assert await alert(svc, f"a-{n}", "low", summary=f"Room {n} is cold", root_entity="ent_KITCHEN") == case
    done = await over(svc, case, "10m")
    assert done.retrospective_because == ["it held 3 alerts"]
    assert "2 more alerts joined it: Room 2 is cold, Room 3 is cold" in [f["text"] for f in svc.case_detail(case)["facts"]]


async def test_a_big_case_nobody_took_asks_who_was_on_call(svc: DispatchService) -> None:
    case = await alert(svc, "a-1")
    assert (await over(svc, case)).retrospective_owed_by == "adam"
    assert "Nobody accepted it" in [f["text"] for f in svc.case_detail(case)["facts"]]


async def test_a_declined_or_cancelled_case_is_not_big(svc: DispatchService) -> None:
    case = await alert(svc, "a-1")
    svc.db.execute("UPDATE dispatch_cases SET opened = ? WHERE id = ?", (iso(svc.case(case).opened - timedelta(hours=2)), case))
    await svc.decline(case, "adam", "the window was open")
    assert svc.case(case).retrospective_owed_by is None


@pytest.mark.parametrize("late", [False, True])
async def test_a_command_not_seen_to_work_makes_a_case_big_also_once_it_is_over(svc: DispatchService, late: bool) -> None:
    case = await alert(svc, "a-1", "low")
    await svc.accept(case, "adam")
    chain = svc.case(case).correlation

    async def lost() -> None:
        await asyncio.sleep(0.01)  # times are kept to the millisecond
        body = {"command_id": "cmd_1", "action": "climate.set_temperature"}
        for _ in range(2):  # Relay can say a thing twice
            await say(svc, "control.command.unconfirmed", "helm", chain, **body)

    if not late:
        await lost()
    assert (await over(svc, case, "10m")).retrospective_owed_by == (None if late else "adam")
    if late:
        await lost()
    done = svc.case(case)
    assert done.retrospective_owed_by == "adam" and done.retrospective_because == ["a command wasn't seen to work"]
    facts = [f["text"] for f in svc.case_detail(case)["facts"]]
    assert facts.count("A command wasn't seen to work: climate.set_temperature") == 1
    assert facts[-1].startswith("A command wasn't seen" if late else "It was over"), "in order"
    await say(svc, "control.command.unconfirmed", "helm", "somebody-else", command_id="cmd_2")


async def test_a_command_from_a_merged_case_counts_for_the_one_it_joined(svc: DispatchService) -> None:
    kept, gone = await alert(svc, "a-1", "low"), await alert(svc, "b-1", "low")
    await svc.merge(gone, kept, "adam")
    await say(svc, "control.command.unconfirmed", "helm", svc.case(gone).correlation, command_id="cmd_1")
    await svc.accept(kept, "adam")
    await over(svc, kept, "10m")
    assert svc.case(kept).retrospective_owed_by == "adam" and svc.case(gone).retrospective_owed_by is None


async def test_what_happened_is_written_already_and_the_person_adds_the_lesson(svc: DispatchService) -> None:
    case = await alert(svc, "a-1")
    await svc.accept(case, "adam")
    await svc.decide(case, "adam", DecisionMade(decided="Drive out", why="It is freezing"))
    await over(svc, case)
    before = svc.case_detail(case)
    assert before["retrospective"] is None
    assert [f["text"] for f in before["facts"]] == [
        "Kitchen is cold (51 °F)", "adam accepted it after 2 h", "adam decided: Drive out, because It is freezing",
        "It was over after 2 h: cleared",
    ]  # fmt: skip
    more = LEARNED.model_copy(update={"follow_ups": ["Label the breakers"]})
    r = (await svc.look_back(case, "adam", more))["retrospective"]
    assert (r["lesson"], r["why"], r["alarm"], r["by"]) == ("Check the breaker first", "It tripped", "kitchen-cold", "adam")
    assert r["facts"] == before["facts"] and r["because"] and r["entities"] == ["ent_KITCHEN"]
    assert svc.case(case).retrospective_owed_by is None
    [todo] = svc.work_for("adam")
    follow = svc.case(todo.case_id)
    assert follow.title == "Label the breakers" and follow.data["follow_up_of"] == case and follow.entities == ["ent_KITCHEN"]
    assert r["follow_ups"] == [{"title": "Label the breakers", "case_id": follow.id}]
    await svc.outbox.flush()
    [e] = said(svc, "written")
    assert e.data["lesson"] == "Check the breaker first" and e.data["alarm"] == "kitchen-cold" and e.entities == ["ent_KITCHEN"]


async def test_one_written_again_counts_and_opens_no_follow_up_twice(svc: DispatchService) -> None:
    case = await alert(svc, "a-1", "low")
    await over(svc, case)  # a small one: a person may still write
    first = RetrospectiveWritten(lesson="Check the heat", follow_ups=["Label the breakers"])
    await svc.look_back(case, "adam", first)
    again = RetrospectiveWritten(lesson="Check the breaker", follow_ups=["Label  the breakers ", "Buy a spare", ""])
    r = (await svc.look_back(case, "adam", again))["retrospective"]
    assert r["lesson"] == "Check the breaker" and [f["title"] for f in r["follow_ups"]] == ["Label the breakers", "Buy a spare"]
    assert len(svc.work_for("adam")) == 2
    assert [x.lesson for x in svc.retrospectives.find(entity="ent_KITCHEN")] == ["Check the breaker"]
    assert not svc.retrospectives.find(entity="ent_OTHER") and svc.retrospectives.find(process="cold")


async def test_saying_there_is_nothing_to_learn_ends_the_asking(svc: DispatchService) -> None:
    case = await alert(svc, "a-1")
    await over(svc, case)
    await svc.skip_retrospective(case, "adam", "the usual")
    assert svc.case(case).retrospective_owed_by is None and svc.case_detail(case)["retrospective"] is None
    await say(svc, "control.command.unconfirmed", "helm", svc.case(case).correlation, command_id="cmd_1")
    assert svc.case(case).retrospective_owed_by is None, "it was answered"
    with pytest.raises(WorkError, match="nobody is asked"):
        await svc.skip_retrospective(case, "adam")


async def test_only_a_person_looks_back_and_only_once_it_is_over(svc: DispatchService) -> None:
    case = await alert(svc, "a-1")
    with pytest.raises(WorkError, match="still open"):
        await svc.look_back(case, "adam", LEARNED)
    await over(svc, case)
    for who in ("agent:seer", "service:conn"):
        with pytest.raises(WorkError, match="a person's to do"):
            await svc.look_back(case, who, LEARNED)
        with pytest.raises(WorkError, match="a person's to do"):
            await svc.skip_retrospective(case, who)


async def test_a_person_says_which_cases_are_big_without_a_restart(svc: DispatchService) -> None:
    seen = svc.retrospective_rule()
    assert (seen.version, seen.changed) == (0, False) and seen.rule == RetrospectiveRule.model_validate(BIG)
    small = RetrospectiveRule.model_validate({"priority": "low"})
    assert (await svc.set_retrospective_rule(small, "adam", version=0, dry_run=True)).changed
    assert svc.retrospective_rule() == seen
    now = await svc.set_retrospective_rule(small, "adam", version=0)
    assert now.changed and now.by == "adam" and now.own == seen.rule and "dispatch-unconfirmed" not in svc._heard
    assert (await svc.set_retrospective_rule(small, "adam", version=0)).version == 1, "the same again changes nothing"
    with pytest.raises(WorkError, match="changed since"):
        await svc.set_retrospective_rule(RetrospectiveRule(), "adam", version=0)
    with pytest.raises(WorkError, match="a person's to decide"):
        await svc.set_retrospective_rule(RetrospectiveRule(), "agent:seer", version=1)
    case = await alert(svc, "a-1", "low")
    assert (await over(svc, case, "10m")).retrospective_because == ["it was low priority"]
    back = await svc.set_retrospective_rule(None, "adam", version=1)
    assert (back.changed, back.version) == (False, 2) and back.rule == seen.rule and "dispatch-unconfirmed" in svc._heard


async def test_a_kept_rule_that_no_longer_loads_stops_no_case_from_closing() -> None:
    db = Database("memory")
    svc = make(db)
    await svc.connect()
    sql = "INSERT INTO dispatch_retrospective_rule (one, body, version, at, by) VALUES (1, ?, 3, ?, 'adam')"
    db.execute(sql, ('{"weather": "bad"}', "2026-12-26T00:00:00+00:00"))
    assert (svc.retrospective_rule().version, svc.retrospective_rule().rule.alerts) == (3, 3)
    assert (await over(svc, await alert(svc, "a-1"))).retrospective_owed_by == "adam"


def test_what_a_rule_and_a_retrospective_may_say() -> None:
    for bad in ({"lasted": "1h"}, {"priority": "high", "lasted": "soon"}, {"alerts": 1}, {"severity": "high"}):
        with pytest.raises(ValidationError):
            RetrospectiveRule.model_validate(bad)
    assert not RetrospectiveRule().on
    for bad in ({"lesson": "  "}, {"why": "x"}, {"lesson": "x", "follow_ups": ["y" * 201]}):
        with pytest.raises(ValidationError):
            RetrospectiveWritten.model_validate(bad)
    said = [span(timedelta(minutes=m)) for m in (0, 4, 60, 310, 1441, 3060)]
    assert said == ["less than a minute", "4 min", "1 h", "5 h 10 min", "1 d", "2 d 3 h"]


async def test_over_http(svc: DispatchService) -> None:
    case = await alert(svc, "a-1")
    app = create_app(svc.cfg, svc, start=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://d") as http:
        path = f"/cases/{case}/retrospective"
        assert (await http.post(path, json={"by": "adam", "lesson": "x"})).status_code == 409
        await over(svc, case)
        [owed] = (await http.get("/cases", params={"retrospective_owed_by": "adam"})).json()
        assert owed["id"] == case and owed["retrospective_because"]
        assert (await http.post(path, json={"by": "adam"})).status_code == 422
        r = await http.post(path, json={"by": "adam", "lesson": "Check the breaker"})
        assert r.status_code == 201 and r.json()["retrospective"]["lesson"] == "Check the breaker"
        assert [x["case_id"] for x in (await http.get("/retrospectives", params={"entity": "ent_KITCHEN"})).json()] == [case]
        assert (await http.post(f"{path}/skip", json={"by": "adam"})).status_code == 409
        rule = "/api/retrospective-rule"
        assert (await http.get(rule)).json()["rule"]["alerts"] == 3
        assert (await http.put(rule, params={"version": 0, "by": "adam"}, json={"lasted": "1h"})).status_code == 422
        assert (await http.put(rule, params={"version": 0, "by": "adam"}, json={"alerts": 5})).json()["rule"]["alerts"] == 5
        assert (await http.put(rule, params={"version": 0, "by": "adam"}, json={"alerts": 6})).status_code == 409
        assert (await http.delete(rule, params={"version": 1, "by": "adam"})).json()["rule"]["alerts"] == 3
