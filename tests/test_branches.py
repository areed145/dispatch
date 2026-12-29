"""Several teams at work on one case at once: steps with a branch (areed145/relay#579)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from relay import Envelope, Source

from dispatch.bus import MemoryBus
from dispatch.changes import ProcessChange, warnings
from dispatch.config import Config
from dispatch.db import Database, loads, now
from dispatch.decisions import DecisionMade
from dispatch.errors import WorkError
from dispatch.models import Task
from dispatch.processes import StepsProcess
from dispatch.service import DispatchService
from dispatch.setups import Setup

ROLES = {"ivy": ["ops"], "kai": ["techops"], "pat": ["tow"], "max": ["manager"]}
STORM: list[dict[str, Any]] = [
    {"name": "triage", "title": "Accept it", "role": "ops"},
    {"name": "look", "title": "What do we do?", "decision": {"options": ["Hold the ramp", "Wait"], "opens": {"Wait": "resume"}}},
    {"name": "airlines", "title": "Call the airlines", "role": "ops", "sla": "20m", "branch": "airlines"},
    {"name": "park", "title": "Tie down what is parked", "role": "tow", "sla": "30m", "escalate_to": "manager", "branch": "ramp"},
    {"name": "chocks", "title": "Look at the chocks", "role": "tow", "branch": "ramp"},
    {"name": "power", "title": "Start the standby power", "role": "techops", "sla": "2h", "branch": "power"},
    {"name": "resume", "title": "Send the ramp out again", "role": "ops"},
]
RULE: dict[str, Any] = {
    "name": "alarms", "open": "sigint.*.alert.opened", "close": "sigint.*.alert.closed", "process": "storm", "triage": True,
    "key": ["data.alert_id"], "title": "{data[summary]}", "group_by": "data.root_entity",
    "priority": {"field": "data.priority", "map": {"urgent": "urgent", "high": "high", "normal": "normal"}},
}  # fmt: skip


async def desk(steps: list[dict[str, Any]] = STORM, roles: dict[str, list[str]] = ROLES, **kw: Any) -> DispatchService:
    raw: dict[str, Any] = {
        "site": "airport", "store": "memory", "roles": roles, "processes": {"storm": {"steps": steps, "close_on": ["cleared"]}},
        "triggers": [RULE],
        "on_call": {"rotas": {r: [{"people": [p for p, held in roles.items() if r in held]}] for x in roles.values() for r in x}},
        "paging": {"batch": "0s", "escalation": {
            r: [{"to": r}, {"to": "manager", "after": "15m"}] for r in ("ops", "techops", "tow")}},
    }  # fmt: skip
    s = DispatchService(Config.model_validate(raw | kw), Database("memory"), MemoryBus("dispatch", "airport"))
    await s.connect()
    return s


def alert(i: str = "a-1", event: str = "opened", **data: Any) -> Envelope:
    body = {"alert_id": i, "summary": f"Alarm {i}", "priority": "normal", **data}
    return Envelope(source=Source(service="sigint", site="airport"), kind=f"sigint.alert.{event}", entities=["ent_WX"], data=body)


async def at_work(s: DispatchService) -> str:
    """A storm whose ramp is held, so that three teams have a step."""
    await s.bus.deliver(alert())  # type: ignore[attr-defined]
    [case] = s.cases()
    await s.accept(case.id, "ivy")
    await s.complete(is_open(s, case.id)["look"].id, "ivy", decision=DecisionMade(decided="Hold the ramp"))
    return case.id


def is_open(s: DispatchService, case_id: str) -> dict[str, Task]:
    return {t.step: t for t in reversed(s.open_tasks(s.case(case_id)))}


def pages(s: DispatchService, since: int = 0) -> list[dict[str, Any]]:
    history = s.db.query("SELECT kind, data FROM dispatch_events WHERE kind = 'work.page.requested' ORDER BY seq")
    return [loads(r["data"]) for r in history][since:]


async def test_every_team_has_its_step_at_once_and_the_case_goes_on_when_all_are_done() -> None:
    s = await desk()
    case = await at_work(s)
    now_open = is_open(s, case)
    assert list(now_open) == ["airlines", "park", "power"]
    assert [t.queue for t in now_open.values()] == ["ops", "tow", "techops"]
    await s.claim(now_open["park"].id, "pat")
    await s.claim(now_open["power"].id, "kai")
    assert {t.assignee for t in is_open(s, case).values()} == {None, "pat", "kai"}
    await s.complete(now_open["power"].id, "kai")
    assert list(is_open(s, case)) == ["airlines", "park"]
    await s.complete(now_open["park"].id, "pat")
    assert list(is_open(s, case)) == ["airlines", "chocks"]  # a team has steps of its own, one after another
    await s.complete(now_open["airlines"].id, "ivy")
    assert list(is_open(s, case)) == ["chocks"]
    seen = await s.complete(is_open(s, case)["chocks"].id, "pat")
    assert list(is_open(s, case)) == ["resume"] and seen["state"] == "open"
    seen = await s.complete(is_open(s, case)["resume"].id, "ivy")
    assert seen["state"] == "closed" and [t["step"] for t in seen["tasks"]].count("resume") == 1


async def test_a_step_says_who_else_the_case_waits_for() -> None:
    s = await desk()
    case = await at_work(s)
    beside = {t["step"]: t["beside"] for t in s.case_detail(case)["tasks"] if t["state"] == "ready"}
    assert beside == {
        "airlines": ["Tie down what is parked", "Start the standby power"],
        "park": ["Call the airlines", "Start the standby power"],
        "power": ["Call the airlines", "Tie down what is parked"],
    }
    [mine] = s.work_for("kai")
    assert mine.beside == beside["power"]


async def test_each_team_is_paged_and_escalated_on_its_own() -> None:
    s = await desk()
    case = await at_work(s)
    ours = {t.id for t in is_open(s, case).values()}
    rung = {p["to"][0]: p for p in pages(s) if p.get("task_id") in ours}
    assert set(rung) == {"ivy", "pat", "kai"}
    assert len({p["tag"] for p in rung.values()}) == 3  # so that one team's page never replaces or ends another's
    assert rung["pat"]["message"].startswith("Tie down what is parked. ") and rung["pat"]["case_id"] == case
    await s.claim(is_open(s, case)["power"].id, "kai")
    await s.claim(is_open(s, case)["airlines"].id, "ivy")
    n = len(pages(s))
    s.page(now() + timedelta(minutes=16))
    [again] = pages(s, n)
    assert again["to"] == ["max"] and again["task_id"] == is_open(s, case)["park"].id  # only the team that didn't answer

    assert s.sweep(now() + timedelta(minutes=31)) == [is_open(s, case)["airlines"].id, is_open(s, case)["park"].id]
    late = is_open(s, case)
    assert (late["park"].queue, late["airlines"].assignee, late["power"].escalated) == ("manager", "ivy", False)


async def test_one_person_who_does_it_all_gets_one_page_about_one_case() -> None:
    s = await desk(roles={"adam": ["ops", "techops", "tow", "manager"]})
    await s.bus.deliver(alert())  # type: ignore[attr-defined]
    [case] = s.cases()
    await s.accept(case.id, "adam")
    await s.complete(is_open(s, case.id)["look"].id, "adam", decision=DecisionMade(decided="Hold the ramp"))
    page = pages(s)[-1]
    assert len(pages(s)) == 2  # the first is the alarm
    assert (page["count"], page["about"], page["case_id"], page["title"]) == (1, "case", case.id, "Alarm a-1")
    for part in ("Call the airlines", "Tie down what is parked", "Start the standby power"):
        assert page["message"].count(part) == 1


async def test_an_option_can_go_past_the_teams_to_what_follows_them() -> None:
    s = await desk()
    await s.bus.deliver(alert())  # type: ignore[attr-defined]
    [case] = s.cases()
    await s.accept(case.id, "ivy")
    await s.complete(is_open(s, case.id)["look"].id, "ivy", decision=DecisionMade(decided="Wait"))
    assert list(is_open(s, case.id)) == ["resume"]


async def test_the_end_of_the_alarm_ends_every_teams_step() -> None:
    s = await desk()
    case = await at_work(s)
    await s.bus.deliver(alert(event="closed"))  # type: ignore[attr-defined]
    seen = s.case_detail(case)
    assert seen["state"] == "closed" and [t["state"] for t in seen["tasks"]].count("cancelled") == 3


async def test_a_case_that_ends_with_its_teams_closes_with_the_last_of_them() -> None:
    s = await desk(STORM[:-1][:1] + STORM[2:-1])
    await s.bus.deliver(alert())  # type: ignore[attr-defined]
    [case] = s.cases()
    await s.accept(case.id, "ivy")
    for step in ("airlines", "park", "power"):
        assert (await s.complete(is_open(s, case.id)[step].id, "max"))["state"] == "open"
    [last] = s.case_detail(case.id)["tasks"][-1:]
    assert last["step"] == "chocks" and last["still_on"]  # it would close the case now, and says what that leaves on
    assert (await s.complete(last["id"], "max"))["state"] == "closed"


async def test_a_decision_on_the_case_counts_for_the_step_of_whoever_made_it() -> None:
    steps = [*STORM[:2], *(s | {"decision": {"options": ["Yes", "No"]}} for s in STORM[2:4]), STORM[-1]]
    s = await desk(steps)
    case = await at_work(s)
    now_open = is_open(s, case)
    await s.decide(case, "pat", DecisionMade(decided="Yes"))  # it is for the tow crew's queue
    await s.claim(now_open["airlines"].id, "ivy")
    await s.decide(case, "ivy", DecisionMade(decided="No"))
    made = {d["task_id"]: d["decided"] for d in s.case_detail(case)["decisions"]}
    assert (made[now_open["park"].id], made[now_open["airlines"].id]) == ("Yes", "No")


async def test_a_second_alarm_rings_everyone_at_work_and_whoever_accepted_the_case() -> None:
    s = await desk()
    case = await at_work(s)
    await s.claim(is_open(s, case)["park"].id, "pat")
    n = len(pages(s))
    s.page(now() + timedelta(seconds=1))
    await s.bus.deliver(alert("a-2", priority="urgent", root_entity="ent_WX"))  # type: ignore[attr-defined]
    s.page(now() + timedelta(seconds=2))
    [rung] = [p for p in pages(s, n) if p["reason"] == "event"]
    assert rung["title"] == "Alarm a-2" and rung["to"] == ["ivy", "pat"]


async def test_news_of_a_command_reaches_the_team_that_asked_for_it() -> None:
    rule = {"name": "expired", "match": "control.*.command.expired", "ref": "data.command_id", "title": "Not approved in time",
            "mark": "not approved in time"}  # fmt: skip
    s = await desk(paging={"events": [rule]})
    case = await at_work(s)
    for step, who in (("park", "pat"), ("power", "kai")):
        await s.claim(is_open(s, case)[step].id, who)
    said = Envelope(
        source=Source(service="helm", site="airport"), kind="control.command.expired", entities=["ent_PWR"],
        correlation=s.case(case).correlation, data={"command_id": "cmd_1", "requested_by": "pat"},
    )  # fmt: skip
    await s.bus.deliver(said)  # type: ignore[attr-defined]
    assert {step: t.mark for step, t in is_open(s, case).items()} == {
        "airlines": None, "park": "not approved in time", "power": None}  # fmt: skip
    s.page(now() + timedelta(seconds=1))
    assert pages(s)[-1]["to"] == ["pat"]


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"look": {"decision": {"options": ["Wait"], "opens": {"Wait": "power"}}}}, "branches open together"),
        ({"park": {"decision": {"options": ["Wait"], "opens": {"Wait": "power"}}}}, "isn't in its branch, 'ramp'"),
        ({"park": {"decision": {"options": ["Wait"], "opens": {"Wait": "resume"}}}}, "isn't in its branch, 'ramp'"),
        ({"park": {"command": {"action": "x", "otherwise": "power"}}}, "isn't in its branch, 'ramp'"),
        ({"park": {"command": {"action": "x", "close": "done"}}}, "other branches may be at work"),
        ({"resume": {"command": {"action": "x", "otherwise": "park"}}}, "only one team's part"),
    ],
)
def test_no_step_can_leave_another_team_behind(change: dict[str, Any], says: str) -> None:
    with pytest.raises(ValueError, match=says):
        StepsProcess("storm", [s | change.get(s["name"], {}) for s in STORM])


def test_a_step_can_skip_ahead_in_its_own_branch_and_an_option_can_open_all_of_them() -> None:
    steps = [dict(s) for s in STORM]
    steps[1]["decision"] = {"options": ["Hold the ramp"], "opens": {"Hold the ramp": "airlines"}}
    steps[3]["decision"] = {"options": ["Go on"], "opens": {"Go on": "chocks"}}
    process = StepsProcess("storm", steps)
    opened = process.chosen("look", "Hold the ramp")
    assert opened and [s.name for s in opened.steps] == ["airlines", "park", "power"]
    opened = process.chosen("park", "Go on")
    assert opened and [s.name for s in opened.steps] == ["chocks"]


async def test_a_change_on_a_screen_keeps_the_branches_and_says_what_is_wrong_with_them() -> None:
    s = await desk()
    first = [STORM[2], *STORM[:2], *STORM[3:]]
    plan = await s.change_process("storm", ProcessChange.model_validate({"steps": first}), "max", version=0)
    assert any("one person to accept" in p for p in plan.problems)
    alone = [x for x in STORM if x.get("branch") != "ramp" and x["name"] != "power"]
    steps = ProcessChange.model_validate({"steps": alone}).steps
    assert any("only branch" in w for w in warnings(steps, [], s._here(s.cfg)))
    on = {"steps": STORM, "stage": "on"}
    await s.change_process("storm", ProcessChange.model_validate(on), "max", version=plan.version)
    assert [x.get("branch") for x in s.process("storm")["steps"]] == [x.get("branch") for x in STORM]


async def test_one_person_accepts_a_case_and_one_says_what_was_decided_so_neither_end_has_branches() -> None:
    with pytest.raises(ValueError, match="one person accept"):
        await desk(STORM[2:])
    s = await desk(triggers=[])
    theirs = {"processes": {"wind": {"steps": STORM[2:]}}, "triggers": [RULE | {"name": "theirs", "process": "wind"}]}
    with pytest.raises(WorkError, match="one person accept"):
        await s.set_up("other", Setup.model_validate(theirs), "max")
    with pytest.raises(ValueError, match="wait for every branch"):
        StepsProcess("storm", STORM[2:-1], requires_decision=True)
    s = await desk(processes={"storm": {"steps": STORM, "close_on": ["cleared"], "requires_decision": True}})
    plan = await s.change_process("storm", ProcessChange.model_validate({"steps": STORM[:1] + STORM[2:-1]}), "max", version=0)
    assert any("wait for every branch" in p for p in plan.problems)


async def test_who_hears_about_an_alarm_does_not_take_a_teams_part() -> None:
    s = await desk(STORM[2:], triggers=[RULE | {"triage": False}])
    case = await s.start_case("storm", "Storm", data={"_to": "manager"}, actor="max")
    where = {t.step: t.queue for t in is_open(s, case.id).values()}
    assert where == {"airlines": "ops", "park": "tow", "power": "techops"}


async def test_two_who_finish_the_last_steps_at_once_open_what_follows_once() -> None:
    s = await desk([STORM[0], STORM[2], STORM[5], STORM[6]])
    await s.bus.deliver(alert())  # type: ignore[attr-defined]
    [case] = s.cases()
    await s.accept(case.id, "ivy")
    now_open = is_open(s, case.id)
    await s.complete(now_open["airlines"].id, "ivy")
    with pytest.raises(WorkError):
        await s.complete(now_open["airlines"].id, "ivy")
    await s.complete(now_open["power"].id, "kai")
    assert [t.step for t in s.open_tasks(s.case(case.id))] == ["resume"]
