"""What a person decided on a case, kept with why and what they had to go by (areed145/relay#52)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import httpx
import pytest
from pydantic import ValidationError
from relay import Envelope, Source

from dispatch.app import create_app
from dispatch.bus import MemoryBus
from dispatch.changes import ProcessChange
from dispatch.config import Config
from dispatch.db import Database, now
from dispatch.decisions import DecisionMade
from dispatch.errors import WorkError
from dispatch.models import CaseState
from dispatch.processes import StepsProcess
from dispatch.service import DispatchService

GO = ["Drive out", "Stay home"]
COLD: dict[str, Any] = {
    "requires_decision": True,
    "close_on": ["cleared"],
    "steps": [
        {"name": "triage", "role": "ops"},
        {"name": "go", "title": "Decide whether to drive out", "decision": {"options": GO}},
        {"name": "watch", "title": "Keep checking"},
    ],
}
ALARMS: dict[str, Any] = {
    "name": "alarms", "open": "sigint.*.alert.opened", "close": "sigint.*.alert.closed", "process": "cold", "triage": True,
    "feedback": "data.alert_id", "key": ["data.alert_id"], "title": "{data[summary]}",
}  # fmt: skip


def config(**kw: Any) -> Config:
    raw: dict[str, Any] = {"site": "lake", "store": "memory", "processes": {"cold": COLD}, "triggers": [ALARMS]}
    raw["roles"] = {"adam": ["ops"], "kim": []}
    return Config.model_validate(raw | kw)


@pytest.fixture
async def svc() -> DispatchService:
    s = DispatchService(config(), Database("memory"), MemoryBus("dispatch", "lake"))
    await s.connect()
    return s


async def alert(svc: DispatchService, alert_id: str, what: str = "opened", entity: str = "ent_KITCHEN") -> str:
    data = {
        "alert_id": alert_id,
        "summary": "Kitchen is cold",
        "reading": {"value": 51, "unit": "°F", "side": "below", "limit": 60},
    }
    assert isinstance(svc.bus, MemoryBus)
    await svc.bus.deliver(
        Envelope(source=Source(service="sigint", site="lake"), kind=f"sigint.alert.{what}", entities=[entity], data=data)
    )
    return next(c.id for c in svc.cases() if c.data["alert_id"] == alert_id)


def step(svc: DispatchService, case_id: str) -> Any:
    return next(t for t in svc.case_detail(case_id)["tasks"] if t["state"] in ("ready", "claimed"))


async def test_a_step_that_asks_for_a_decision_is_not_done_without_one(svc: DispatchService) -> None:
    case = await alert(svc, "a-1")
    assert step(svc, case)["decision"] is None
    await svc.accept(case, "adam")
    go = step(svc, case)
    assert go["decision"] == {"options": GO} and svc.work_for("adam")[0].decision
    with pytest.raises(WorkError, match="say what was decided on 'Decide whether to drive out': Drive out, Stay home"):
        await svc.complete(go["id"], "adam")
    assert step(svc, case)["id"] == go["id"], "nothing moved"
    seen = await svc.complete(go["id"], "adam", decision=DecisionMade(decided="Drive out"))
    [d] = seen["decisions"]
    assert (d["decided"], d["why"], d["by"], d["options"], d["task_id"]) == ("Drive out", "", "adam", GO, go["id"])
    assert d["rule"] == {"process": "cold", "step": "go", "title": "Decide whether to drive out", "followed": True}
    assert [(e["kind"], e["source"], e["ref"]) for e in d["evidence"]] == [
        ("alert", "sigint", "a-1"), ("reading", "sigint", "ent_KITCHEN"),
    ]  # fmt: skip
    assert d["evidence"][1]["text"] == "The reading was 51 °F, below the limit of 60 °F"
    assert step(svc, case)["decision"] is None, "one is enough for the case to close"
    assert (await svc.complete(step(svc, case)["id"], "adam"))["state"] == "closed"


async def test_it_goes_out_on_relay_on_the_cases_chain(svc: DispatchService) -> None:
    case = await alert(svc, "a-1")
    await svc.accept(case, "adam")
    await svc.decide(case, "adam", DecisionMade(decided="Stay home"))
    await svc.outbox.flush()
    assert isinstance(svc.bus, MemoryBus)
    [e] = [e for e in svc.bus.published if e.kind == "work.decision.made"]
    assert str(e.subject) == "work.lake.decision.made" and e.entities == ["ent_KITCHEN"]
    assert e.correlation == svc.case(case).correlation and e.data["decided"] == "Stay home" and e.data["by"] == "adam"


async def test_something_else_than_the_options_needs_a_why_and_departs_from_the_playbook(svc: DispatchService) -> None:
    case = await alert(svc, "a-1")
    await svc.accept(case, "adam")
    with pytest.raises(WorkError, match="say why: it isn't one"):
        await svc.decide(case, "adam", DecisionMade(decided="Call Sue"))
    more = {"kind": "hypothesis", "source": "seer", "ref": "inv_1", "text": "The heat\nis off"}
    made = DecisionMade(decided="Call Sue", why="She is next door", options=["Stay home", "Wait"], evidence=[more])  # type: ignore[list-item]
    [d] = (await svc.decide(case, "adam", made))["decisions"]
    assert not d["rule"]["followed"] and d["options"] == [*GO, "Wait"]
    assert d["evidence"][-1] == more | {"text": "The heat is off"}
    assert step(svc, case)["decision"] is None, "it counts for the step the case is at"


async def test_nobody_closes_a_case_before_somebody_decided(svc: DispatchService) -> None:
    case = await alert(svc, "a-1")
    await svc.accept(case, "adam")
    for how in ({"close": "fixed"}, {"cancel": "a test"}):
        with pytest.raises(WorkError, match="say what was decided before the case closes"):
            await svc.update_case(case, "adam", **how)  # type: ignore[arg-type]
    with pytest.raises(WorkError, match="say why"):
        await svc.update_case(case, "adam", close="fixed", decision=DecisionMade(decided="Reset the furnace"))
    assert svc.case(case).state is CaseState.OPEN and not svc.decisions.of(case)
    made = DecisionMade(decided="Reset the furnace", why="Its light was red")
    assert (await svc.update_case(case, "adam", close="fixed", decision=made))["outcome"] == "fixed"


async def test_a_result_that_closes_the_case_early_needs_one_too() -> None:
    steps = [{"name": "look", "role": "ops"}, {"name": "fix"}]
    svc = DispatchService(
        config(processes={"cold": {"requires_decision": True, "steps": steps}}), Database("memory"), MemoryBus("dispatch", "lake")
    )
    case = await svc.start_case("cold", "Kitchen is cold")
    look = step(svc, case.id)
    assert look["decision"] is None, "only the last one always closes it"
    with pytest.raises(WorkError, match="say what was decided"):
        await svc.complete(look["id"], "adam", {"close": "nothing wrong"})
    assert step(svc, case.id)["id"] == look["id"]
    await svc.complete(look["id"], "adam")
    assert step(svc, case.id)["decision"] == {"options": []}


async def test_an_alarm_that_clears_closes_its_case_and_asks_who_had_it_afterwards(svc: DispatchService) -> None:
    case, nobodys = await alert(svc, "a-1"), await alert(svc, "a-2")
    await svc.accept(case, "adam")
    for i in ("a-1", "a-2"):
        await alert(svc, i, "closed")
    assert svc.case(case).outcome == svc.case(nobodys).outcome == "cleared"
    assert [c.id for c in svc.cases(decision_owed_by="adam")] == [case], "nobody took the other, so nobody decided anything"
    assert await alert(svc, "a-3") not in (case, nobodys), "the next alarm opens a case of its own meanwhile"
    seen = await svc.decide(case, "adam", DecisionMade(decided="Nothing", why="It warmed up by itself"))
    assert seen["decision_owed_by"] is None and seen["state"] == "closed" and seen["decisions"][0]["rule"] is None
    assert not svc.cases(decision_owed_by="adam")


async def test_one_that_was_decided_owes_nothing_when_it_clears(svc: DispatchService) -> None:
    case = await alert(svc, "a-1")
    await svc.accept(case, "adam")
    await svc.decide(case, "adam", DecisionMade(decided="Stay home"))
    await alert(svc, "a-1", "closed")
    assert svc.case(case).decision_owed_by is None


async def test_declining_and_merging_are_decisions(svc: DispatchService) -> None:
    root, false, part = [await alert(svc, f"a-{i}") for i in (1, 2, 3)]
    await svc.decline(false, "adam", "The window was open")
    await svc.merge(part, root, "adam")
    [d], [m] = svc.decisions.of(false), svc.decisions.of(part)
    assert (d.decided, d.why) == ("Not a real problem", "The window was open")
    assert m.decided == "Part of another case" and root in m.why
    assert svc.case(false).decision_owed_by is None


async def test_only_a_person_decides(svc: DispatchService) -> None:
    case = await alert(svc, "a-1")
    await svc.accept(case, "adam")
    for who in ("agent:seer", "service:conn"):
        with pytest.raises(WorkError, match="a person's to say"):
            await svc.decide(case, who, DecisionMade(decided="Drive out"))
        with pytest.raises(WorkError):
            await svc.complete(step(svc, case)["id"], who, decision=DecisionMade(decided="Drive out"))
    assert not svc.decisions.find()
    with pytest.raises(ValidationError, match="a person's to make"):
        StepsProcess("p", [{"name": "a", "agent": "seer", "decision": {}}])
    with pytest.raises(ValueError, match="last step can't be an agent's"):
        StepsProcess("p", [{"name": "a", "agent": "seer"}], requires_decision=True)


async def test_an_agents_answer_is_evidence() -> None:
    steps = [{"name": "brief", "agent": "seer"}, {"name": "go", "role": "ops", "decision": {}}]
    svc = DispatchService(config(processes={"cold": {"steps": steps}}), Database("memory"), MemoryBus("dispatch", "lake"))
    case = await svc.start_case("cold", "Kitchen is cold")
    answer = {"answer": "The furnace\n\nis off", "answer_id": "ans_1"}
    await svc.complete(step(svc, case.id)["id"], "agent:seer", answer)
    [d] = (await svc.decide(case.id, "adam", DecisionMade(decided="Go", why="It is cold")))["decisions"]
    assert d["evidence"] == [{"kind": "answer", "source": "seer", "ref": "ans_1", "text": "The furnace is off"}]
    assert d["rule"] is None, "the step had no options to follow"


async def test_a_change_on_a_screen_keeps_the_need_and_cant_end_on_an_agent(svc: DispatchService) -> None:
    before = await alert(svc, "a-1")
    changed = [*COLD["steps"][:2], {"name": "wrap-up", "title": "Wrap up"}]
    await svc.change_process("cold", ProcessChange(steps=changed, stage="on"), "adam", version=0)  # type: ignore[arg-type]
    after = svc.process_of(svc.case(await alert(svc, "a-2")))
    assert isinstance(after, StepsProcess) and after.requires_decision and after.steps[1].decision
    kept = svc.process_of(svc.case(before))
    assert isinstance(kept, StepsProcess) and kept.requires_decision and kept.steps[-1].name == "watch"
    ends = [*COLD["steps"][:2], {"name": "wrap-up", "agent": "seer", "sla": "1h", "escalate_to": "ops"}]
    with pytest.raises(ValueError, match="a person has to say what was decided before the case closes"):
        await svc.change_process("cold", ProcessChange(steps=ends, stage="on"), "adam", version=1)  # type: ignore[arg-type]


async def test_a_case_from_before_goes_on_without_one() -> None:
    db, was = Database("memory"), {k: v for k, v in COLD.items() if k != "requires_decision"} | {"steps": [{"name": "do"}]}
    old = DispatchService(config(processes={"cold": was}), db, MemoryBus("dispatch", "lake"))
    case = await old.start_case("cold", "Kitchen is cold")
    new = DispatchService(config(), db, MemoryBus("dispatch", "lake"))
    assert step(new, case.id)["decision"] is None
    assert (await new.complete(step(new, case.id)["id"], "adam"))["state"] == "closed"


async def test_past_decisions_about_a_thing(svc: DispatchService) -> None:
    for i, entity in (("a-1", "ent_KITCHEN"), ("a-2", "ent_DOOR"), ("a-3", "ent_KITCHEN")):
        case = await alert(svc, i, entity=entity)
        await svc.accept(case, "adam")
        await svc.decide(case, "adam", DecisionMade(decided=f"Did {i}", why="So"))
    assert [d.decided for d in svc.decisions.find(entity="ent_KITCHEN")] == ["Did a-3", "Did a-1"]
    assert len(svc.decisions.find()) == len(svc.decisions.find(process="cold")) == 3


async def test_the_http_api_and_mcp_have_it(svc: DispatchService) -> None:
    from fastmcp import Client
    from fastmcp.exceptions import ToolError

    from dispatch.mcp_server import build_server

    case = await alert(svc, "a-1")
    await svc.accept(case, "adam")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(create_app(svc.cfg, svc, start=False)), base_url="http://d"
    ) as http:
        go = f"/tasks/{step(svc, case)['id']}/complete"
        assert (await http.post(go, json={"by": "adam"})).status_code == 409
        r = await http.post(go, json={"by": "adam", "decision": {"decided": "Stay home"}})
        assert r.status_code == 200 and r.json()["decisions"][0]["decided"] == "Stay home"
        r = await http.post(f"/cases/{case}/decisions", json={"by": "adam", "decided": "Drive out", "why": "Colder"})
        assert r.status_code == 201 and len(r.json()["decisions"]) == 2, "a change of mind is another one"
        refused = await http.post(f"/cases/{case}/decisions", json={"by": "agent:seer", "decided": "x", "why": "y"})
        assert refused.status_code == 409
        got = (await http.get("/decisions", params={"entity": "ent_KITCHEN"})).json()
        assert [d["decided"] for d in got] == ["Drive out", "Stay home"] and got[0]["title"] == "Kitchen is cold"
        assert (await http.get("/cases", params={"decision_owed_by": "adam"})).json() == []
    async with Client(build_server(svc)) as mcp:
        tools = {t.name: t for t in await mcp.list_tools()}
        assert tools["list_decisions"].annotations and tools["list_decisions"].annotations.readOnlyHint
        assert len((await mcp.call_tool("list_decisions", {"entity": "ent_KITCHEN"})).structured_content["result"]) == 2
        made = {"case_id": case, "person": "adam", "decided": "Go home", "why": "It is warm"}
        with pytest.raises(ToolError, match="person"):
            await mcp.call_tool("decide_case", made)
        assert len(svc.case_detail(case)["decisions"]) == 2


async def test_nobody_closes_it_by_saying_that_the_alarm_cleared(svc: DispatchService) -> None:
    case = await alert(svc, "a-1")
    await svc.accept(case, "adam")
    for who in ("adam", "agent:seer"):
        with pytest.raises(WorkError, match="say what was decided"):
            await svc.message(case, "cleared", actor=who)
    assert svc.case(case).state is CaseState.OPEN
    await svc.decide(case, "adam", DecisionMade(decided="Stay home"))
    assert (await svc.message(case, "cleared", actor="adam"))["state"] == "closed"


async def test_a_step_that_waits_for_a_decision_is_not_handed_to_an_agent(svc: DispatchService) -> None:
    case = await alert(svc, "a-1")
    await svc.accept(case, "adam")
    task = step(svc, case)["id"]
    for to in ({"agent": "seer"}, {"queue": "agent:seer"}):
        with pytest.raises(WorkError, match="only a person"):
            await svc.handoff(task, "adam", **to)
    assert step(svc, case)["assignee"] == "adam"


async def test_who_had_it_last_is_asked_and_not_who_took_it_first(svc: DispatchService) -> None:
    case = await alert(svc, "a-1")
    await svc.accept(case, "adam")
    task = step(svc, case)["id"]
    await svc.handoff(task, "adam", queue="ops")
    await svc.claim(task, "sue")
    await alert(svc, "a-1", "closed")
    assert svc.case(case).decision_owed_by == "sue"


async def test_a_merged_cases_decision_keeps_its_alert(svc: DispatchService) -> None:
    one, two = await alert(svc, "a-1"), await alert(svc, "a-2")
    await svc.merge(two, one, "adam")
    assert [e.ref for e in svc.decisions.of(two)[0].evidence if e.kind == "alert"] == ["a-2"]


async def test_long_names_in_an_alert_dont_stop_a_decision(svc: DispatchService) -> None:
    data = {"_source": {"service": "s" * 60}, "reading": {"value": 1}}
    case = await svc.start_case("cold", "Cold", entities=["e" * 300], data=data)
    await svc.decide(case.id, "adam", DecisionMade(decided="Nothing", why="A test"))
    assert len(svc.decisions.of(case.id)) == 1


async def started(process: dict[str, Any], **kw: Any) -> tuple[DispatchService, str]:
    s = DispatchService(config(processes={"cold": process}), Database("memory"), MemoryBus("dispatch", "lake"))
    await s.connect()
    return s, (await s.start_case("cold", "Kitchen is cold", **kw)).id


@pytest.mark.parametrize(
    "process",
    [
        {"requires_decision": True, "steps": [{"name": "triage", "role": "ops"}]},
        {"steps": [{"name": "triage", "role": "ops", "decision": {"options": GO}}, {"name": "watch"}]},
    ],
)
async def test_accepting_leaves_the_decision_to_whoever_accepted(process: dict[str, Any]) -> None:
    s, case = await started(process, triage=True)
    after = await s.accept(case, "adam")
    assert (after["state"], after["triage"]) == ("open", "accepted")
    task = step(s, case)
    assert (task["step"], task["state"], task["assignee"]) == ("triage", "claimed", "adam")
    with pytest.raises(WorkError, match="say what was decided"):
        await s.complete(task["id"], "adam")
    done = await s.complete(task["id"], "adam", decision=DecisionMade(decided="Stay home", why="It is warm out"))
    assert [t["assignee"] for t in done["tasks"]] == ["adam"] * len(process["steps"])
    assert done["state"] == ("closed" if len(process["steps"]) == 1 else "open")


async def test_accepting_takes_the_decision_from_who_had_only_claimed_it() -> None:
    s, case = await started({"requires_decision": True, "steps": [{"name": "triage"}]}, triage=True)
    await s.claim(step(s, case)["id"], "kim")
    await s.accept(case, "adam")
    assert (step(s, case)["state"], step(s, case)["assignee"]) == ("claimed", "adam")
    assert [t.assignee for t in s.work_for("kim")] == []


@pytest.mark.parametrize(("person", "given"), [("kim", {}), (None, {"assignee": "kim"})])
async def test_accepting_leaves_the_decision_with_who_is_named_for_it(person: str | None, given: dict[str, str]) -> None:
    s, case = await started({"requires_decision": True, "steps": [{"name": "triage", "person": person}]}, triage=True, **given)
    await s.accept(case, "adam")
    assert step(s, case)["assignee"] == "kim"


async def test_an_agent_cant_claim_a_step_that_waits_for_a_decision(svc: DispatchService) -> None:
    case = await alert(svc, "a-1")
    await svc.accept(case, "adam")
    task = step(svc, case)["id"]
    await svc.release(task, "adam")
    with pytest.raises(WorkError, match="only a person"):
        await svc.claim(task, "agent:seer")
    assert (await svc.claim(task, "adam")).assignee == "adam"


@pytest.mark.parametrize("given", [{"queue": "agent:seer"}, {"assignee": "agent:seer"}])
async def test_a_case_given_to_an_agent_still_asks_a_person_to_decide(given: dict[str, str]) -> None:
    s, case = await started({"requires_decision": True, "steps": [{"name": "look"}, {"name": "go"}]}, **given)
    first = step(s, case)
    assert "agent:seer" in (first["queue"], first["assignee"])  # nothing to decide on this one
    await s.complete(first["id"], "agent:seer")
    last = step(s, case)
    assert (last["step"], last["queue"], last["assignee"]) == ("go", s.cfg.default_queue, None)


async def test_a_late_step_that_waits_for_a_decision_doesnt_go_to_an_agent() -> None:
    late = {"name": "go", "role": "ops", "sla": "1m", "escalate_to": "agent:seer", "decision": {"options": GO}}
    s, case = await started({"steps": [late]})
    task = step(s, case)
    assert s.sweep(now() + timedelta(minutes=2)) == [task["id"]]
    after = step(s, case)
    assert (after["queue"], after["priority"]) == ("ops", "high")
