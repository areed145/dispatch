"""The steps a person gave a process on a screen (areed145/relay#224)."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from dispatch.app import create_app
from dispatch.bus import MemoryBus
from dispatch.changes import ProcessChange
from dispatch.config import Config
from dispatch.db import Database
from dispatch.errors import WorkError
from dispatch.service import DispatchService

from .test_recipients import ALARMS, NODE, node, went_off
from .test_setups import setup

BRIEF = {"name": "brief", "agent": "seer", "sla": "5m", "escalate_to": "ops"}
TRIAGE: dict[str, Any] = {"name": "triage", "role": "on-call"}
RESPOND: dict[str, Any] = {"name": "respond", "role": "ops"}
CHECK: dict[str, Any] = {"name": "check", "title": "Check the house", "role": "ops", "sla": "2h", "escalate_to": "owner"}


def change(*steps: dict[str, Any], stage: str = "on") -> ProcessChange:
    return ProcessChange.model_validate({"steps": list(steps), "stage": stage})


async def alarm(svc: DispatchService, i: str) -> str:
    bus: Any = svc.bus
    await bus.deliver(went_off(i))
    rows = svc.db.query("SELECT case_id FROM dispatch_alerts WHERE member = ?", (i,))
    return str(rows[0]["case_id"])


async def walk(svc: DispatchService, case_id: str) -> list[str]:
    """The steps a case goes through from here, each done by the first who may."""
    seen = []
    if svc.case(case_id).triage == "pending":
        seen.append(svc.case_detail(case_id)["tasks"][-1]["step"])
        await svc.accept(case_id, "adam")
    while svc.case(case_id).state == "open":
        task = next(t for t in svc.case_detail(case_id)["tasks"] if t["state"] in ("ready", "claimed"))
        seen.append(task["step"])
        await svc.complete(task["id"], "adam")
    return seen


async def test_the_next_case_follows_the_new_steps_and_open_ones_keep_theirs() -> None:
    db = Database("memory")
    svc = await node(db)
    before = await alarm(svc, "a-1")
    plan = await svc.change_process("alarm", change(TRIAGE, CHECK, RESPOND, stage="draft"), "adam", version=0)
    assert plan.changed and plan.version == 1 and not plan.problems
    drafted = svc.process("alarm")
    assert [s["name"] for s in drafted["steps"]] == ["triage", "respond"], "a draft does nothing"
    assert [s["name"] for s in drafted["draft"]["steps"]] == ["triage", "check", "respond"] and drafted["draft"]["by"] == "adam"
    during = await alarm(svc, "a-2")

    plan = await svc.change_process("alarm", change(TRIAGE, CHECK, RESPOND), "adam", version=1)
    assert plan.changed and plan.version == 2
    on = svc.process("alarm")
    assert on["draft"] is None and on["changed"]["by"] == "adam" and not on["changed"]["site_moved_on"]
    assert on["changed"]["site_steps"] == [TRIAGE, RESPOND]
    after = await alarm(svc, "a-3")
    assert await walk(svc, before) == await walk(svc, during) == ["triage", "respond"]

    again = DispatchService(Config.model_validate(NODE), db, MemoryBus("dispatch", "lake"))  # after a restart
    assert await walk(again, after) == ["triage", "check", "respond"]


async def test_a_case_opened_with_a_change_keeps_it_when_the_process_goes_back() -> None:
    svc = await node()
    await svc.change_process("alarm", change(TRIAGE, CHECK, RESPOND), "adam", version=0)
    opened = await alarm(svc, "a-1")
    plan = await svc.restore_process("alarm", "adam", version=1)
    assert plan.changed and svc.process("alarm")["changed"] is None
    assert await walk(svc, opened) == ["triage", "check", "respond"]
    assert await walk(svc, await alarm(svc, "a-2")) == ["triage", "respond"]
    assert not (await svc.restore_process("alarm", "adam", version=2)).changed


async def test_a_changed_case_still_closes_when_its_alarm_clears() -> None:
    svc = await node()
    await svc.change_process("alarm", change(TRIAGE, CHECK), "adam", version=0)
    case = await alarm(svc, "a-1")
    bus: Any = svc.bus
    await bus.deliver(went_off("a-1", kind="closed"))
    assert svc.case(case).outcome == "cleared"


async def test_a_case_from_an_older_release_keeps_the_steps_it_is_following() -> None:
    db = Database("memory")
    svc = await node(db)
    old = await alarm(svc, "a-1")
    db.execute("UPDATE dispatch_cases SET steps = NULL")
    svc = await node(db)
    await svc.change_process("alarm", change(TRIAGE, CHECK, RESPOND), "adam", version=0)
    assert await walk(svc, old) == ["triage", "respond"]


@pytest.mark.parametrize(
    ("steps", "why"),
    [
        ([TRIAGE, CHECK | {"role": "opps"}, RESPOND], "nobody holds 'opps'"),
        ([TRIAGE, CHECK | {"escalate_to": "opps"}, RESPOND], "nobody holds 'opps', who gets 'Check the house'"),
        ([TRIAGE, {"name": "check", "person": "adma"}, RESPOND], "no person 'adma'"),
        ([TRIAGE, CHECK | {"sla": "0m"}, RESPOND], "no time at all"),
        ([TRIAGE, {"name": "brief", "agent": "seer"}, RESPOND], "if seer never does 'brief', no person gets it"),
        ([TRIAGE, {"name": "brief", "agent": "seer", "sla": "5m"}, RESPOND], "a time limit and someone to go to"),
        ([TRIAGE, {"name": "brief", "agent": "seer", "escalate_to": "ops"}, RESPOND], "a time limit and someone to go to"),
        ([BRIEF, TRIAGE, RESPOND], "the first step can't be an agent's"),
        ([{"name": "look"}, TRIAGE, RESPOND], "names no one, and nobody holds 'default'"),
        ([TRIAGE, CHECK], "gives step 'respond' the alarm's own time"),
    ],
)
async def test_steps_that_would_strand_a_case_stay_a_draft(steps: list[dict[str, Any]], why: str) -> None:
    timed = ALARMS | {"sla_from": {"field": "data.respond_within_s", "steps": ["respond"]}}
    svc = await node(triggers=[timed])
    checked = await svc.change_process("alarm", change(*steps), "adam", version=0, dry_run=True)
    assert why in checked.problems[0]
    with pytest.raises(ValueError, match=why):
        await svc.change_process("alarm", change(*steps), "adam", version=0)
    assert svc.process("alarm")["version"] == 0
    kept = await svc.change_process("alarm", change(*steps, stage="draft"), "adam", version=0)
    assert kept.changed and why in svc.process("alarm")["draft"]["problems"][0]


async def test_what_works_and_may_not_be_meant_is_a_warning() -> None:
    svc = await node()
    odd = {"name": "check", "role": "ops", "escalate_to": "owner"}
    plan = await svc.change_process("alarm", change(TRIAGE, odd, RESPOND), "adam", version=0)
    assert plan.warnings == [
        "'check' has no time limit, so it never goes to 'owner'",
        "work waiting for 'ops' pages nobody: it has no escalation",
    ]


@pytest.mark.parametrize(
    "steps",
    [
        [],
        [TRIAGE, TRIAGE],
        [TRIAGE | {"person": "adam"}],
        [TRIAGE | {"sla": "soon"}],
        [TRIAGE | {"sla": "99999999999999w"}],
        [TRIAGE | {"sla": "9999w"}],
        [TRIAGE | {"title": "x" * 201}],
        [TRIAGE | {"title": "a\x00b"}],
        [TRIAGE | {"title": "Check \ud83d"}],
        [TRIAGE | {"form": {"properties": {"x": {"maximum": float("nan")}}}}],
        [TRIAGE, {"name": ""}],
        [TRIAGE | {"role": "agent:seer"}],
        [TRIAGE, {"name": "brief", "agent": "agent:seer"}],
        [{"name": f"s{i}"} for i in range(31)],
    ],
)
def test_steps_that_are_not_steps_are_not_even_a_draft(steps: list[dict[str, Any]]) -> None:
    with pytest.raises(ValidationError):
        change(*steps, stage="draft")


async def test_a_change_names_the_version_it_changes_and_is_a_persons() -> None:
    svc = await node()
    await svc.change_process("alarm", change(TRIAGE, stage="draft"), "adam", version=0)
    with pytest.raises(WorkError, match="is at version 1, not 0"):
        await svc.change_process("alarm", change(TRIAGE, CHECK, stage="draft"), "sam", version=0)
    with pytest.raises(WorkError, match="is at version 1, not 0"):
        await svc.restore_process("alarm", "sam", version=0)
    with pytest.raises(WorkError, match="a person's to decide"):
        await svc.change_process("alarm", change(TRIAGE), "agent:seer", version=1)
    with pytest.raises(WorkError, match="agent"):
        await svc.change_process("alarm", change(TRIAGE), "agent:seer", version=1, dry_run=True)
    with pytest.raises(WorkError, match="built in"):
        await svc.change_process("task", change(TRIAGE), "adam", version=0)
    with pytest.raises(LookupError):
        await svc.change_process("nope", change(TRIAGE), "adam", version=0)
    assert not (await svc.change_process("alarm", change(TRIAGE, stage="draft"), "adam", version=1)).changed
    dropped = await svc.restore_process("alarm", "adam", version=1, draft=True)
    assert dropped.changed and dropped.version == 2 and svc.process("alarm")["draft"] is None


async def test_an_agent_keeps_a_draft_and_nothing_more() -> None:
    svc = await node()
    await svc.change_process("alarm", change(TRIAGE, CHECK, RESPOND, stage="draft"), "agent:seer", version=0)
    got = svc.process("alarm")
    assert got["draft"]["by"] == "agent:seer" and got["changed"] is None
    await svc.change_process("alarm", change(TRIAGE, CHECK, stage="draft"), "agent:seer", version=1)  # its own again
    for draft in (True, False):
        with pytest.raises(WorkError, match="agent"):
            await svc.restore_process("alarm", "agent:seer", version=2, draft=draft)
    await svc.change_process("alarm", change(TRIAGE, RESPOND, CHECK, stage="draft"), "adam", version=2)
    with pytest.raises(WorkError, match="the draft adam made"):
        await svc.change_process("alarm", change(TRIAGE, CHECK, stage="draft"), "agent:seer", version=3)
    await svc.change_process("alarm", change(TRIAGE, RESPOND, CHECK), "adam", version=3)
    await svc.change_process("alarm", change(TRIAGE, CHECK, stage="draft"), "agent:seer", version=4)
    assert [s["name"] for s in svc.process("alarm")["steps"]] == ["triage", "respond", "check"], "what is on goes on"


async def test_dropping_a_draft_leaves_what_is_on() -> None:
    svc = await node()
    await svc.change_process("alarm", change(TRIAGE, CHECK), "adam", version=0)
    await svc.change_process("alarm", change(TRIAGE, stage="draft"), "adam", version=1)
    await svc.restore_process("alarm", "adam", version=2, draft=True)
    assert [s["name"] for s in svc.process("alarm")["steps"]] == ["triage", "check"]


async def test_the_sites_own_steps_again_are_no_change() -> None:
    svc = await node()
    assert not (await svc.change_process("alarm", change(TRIAGE, RESPOND), "adam", version=0)).changed
    await svc.change_process("alarm", change(TRIAGE), "adam", version=0)
    assert (await svc.change_process("alarm", change(TRIAGE, RESPOND), "adam", version=1)).changed
    assert svc.process("alarm")["changed"] is None
    bus: Any = svc.bus
    await svc.outbox.flush()
    told = [(e.kind, e.data["steps"]) for e in bus.published if e.kind.startswith("work.process")]
    assert told == [("work.process.changed", ["triage"]), ("work.process.restored", ["triage", "respond"])]


async def test_a_setup_sent_again_leaves_the_change_and_says_when_it_moved_on() -> None:
    svc = await node()
    house = {"close_on": ["cleared"], "steps": [{"name": "look", "role": "on-call"}]}
    hewie = {"processes": {"house": house}, "triggers": [], "paging": {}}
    await svc.set_up("hewie", setup(**hewie), "adam")
    await svc.change_process("house", change({"name": "look", "role": "on-call"}, CHECK), "adam", version=0)
    assert not [w for w in (await svc.set_up("hewie", setup(**hewie), "adam")).warnings if "changed on a screen" in w]
    moved = house | {"steps": [{"name": "look", "role": "owner"}], "close_on": ["cleared", "ended"]}
    plan = await svc.set_up("hewie", setup(**(hewie | {"processes": {"house": moved}})), "adam")
    assert any("changed on a screen by adam" in w for w in plan.warnings)
    now = svc.process("house")
    assert [s["name"] for s in now["steps"]] == ["look", "check"] and now["changed"]["site_moved_on"]
    assert now["close_on"] == ["cleared", "ended"], "what closes it stays the site's"


async def test_a_role_taken_away_later_shows() -> None:
    svc = await node()
    plain: dict[str, Any] = {"processes": {}, "triggers": [], "paging": {}, "on_call": {}}
    await svc.set_up("hewie", setup(**plain, roles={"kim": ["keeper"]}), "adam")
    await svc.change_process("alarm", change(TRIAGE, CHECK | {"role": "keeper"}, RESPOND), "adam", version=0)
    assert svc.health()["ok"]
    plan = await svc.set_up("hewie", setup(**plain, roles={}), "adam")
    assert any("nobody holds 'keeper'" in w for w in plan.warnings)
    assert "nobody holds 'keeper'" in svc.health()["detail"]


def test_over_http() -> None:
    with TestClient(create_app(Config.model_validate(NODE))) as c:
        body = {"steps": [TRIAGE, CHECK, RESPOND], "stage": "on"}
        assert c.get("/api/processes/nope").status_code == 404
        got = c.get("/api/processes/alarm").json()
        assert got["can_change"] and got["version"] == 0
        assert got["started_by"] == [{"trigger": "sigint-alarms", "queue": None, "triage": True, "timed": None, "alarms": None}]
        assert c.put("/api/processes/alarm", json=body).status_code == 422, "it says which version it changes"
        lost = {"steps": [TRIAGE | {"role": "nobody"}], "stage": "on"}
        assert "nobody holds" in c.put("/api/processes/alarm?version=0", json=lost).json()["detail"]
        assert c.put("/api/processes/alarm?version=0&by=adam&dry_run=true", json=body).json()["changed"]
        assert c.put("/api/processes/alarm?version=0&by=adam", json=body).json()["version"] == 1
        assert c.put("/api/processes/alarm?version=0&by=sam", json=body).status_code == 409
        assert next(p for p in c.get("/api/processes").json() if p["name"] == "alarm")["changed"]["by"] == "adam"
        assert c.delete("/api/processes/alarm?version=1&by=adam").json() == {
            "process": "alarm", "changed": True, "version": 2, "problems": [], "warnings": [],
        }  # fmt: skip
        assert not c.get("/api/processes/task").json()["can_change"]


async def test_a_step_for_no_one_goes_to_whoever_accepted_or_is_refused() -> None:
    accepted = await node()
    assert not (await accepted.change_process("alarm", change(TRIAGE, {"name": "check"}), "adam", version=0)).problems
    opened = await node(triggers=[ALARMS | {"triage": False}])  # nobody accepts it, so there is no one to go to
    with pytest.raises(ValueError, match="'check' names no one"):
        await opened.change_process("alarm", change(TRIAGE, {"name": "check"}), "adam", version=0)
    queued = await node(triggers=[ALARMS | {"triage": False, "queue": "ops"}])
    assert not (await queued.change_process("alarm", change(TRIAGE, {"name": "check"}), "adam", version=0)).problems


async def test_a_step_that_pages_no_person_says_so() -> None:
    svc = await node()
    steps = [TRIAGE, {"name": "brief", "agent": "seer"}, {"name": "check", "person": "sam"}]
    said = (await svc.change_process("alarm", change(*steps, stage="draft"), "adam", version=0)).warnings
    assert said == [
        "sam isn't paged for 'check': it only shows in their work",
    ]


async def test_a_person_gets_an_agents_step_when_it_is_late() -> None:
    svc = await node()
    plan = await svc.change_process("alarm", change(TRIAGE, BRIEF, RESPOND), "adam", version=0)
    assert plan.changed and not plan.problems
    timed = ALARMS | {"sla_from": {"field": "data.respond_within_s", "steps": ["brief"]}}  # an alarm may not say its time
    svc = await node(triggers=[timed])
    with pytest.raises(ValueError, match="no person gets it"):
        await svc.change_process("alarm", change(TRIAGE, BRIEF | {"sla": None}, RESPOND), "adam", version=0)


async def test_what_a_site_leaves_to_an_agent_is_put_right_with_the_next_change() -> None:
    alone = {"name": "brief", "agent": "seer", "sla": "5m"}
    svc = await node(processes={"alarm": {"steps": [TRIAGE, alone, RESPOND]}})
    assert not svc._lost_steps()  # the site's own steps go on working
    for steps in ([TRIAGE, alone, CHECK, RESPOND], [TRIAGE, alone, RESPOND | {"title": "Go"}], [TRIAGE, BRIEF | {"sla": None}]):
        with pytest.raises(ValueError, match="no person gets it"):
            await svc.change_process("alarm", change(*steps), "adam", version=0)
    as_it_was = await svc.change_process("alarm", change(TRIAGE, alone, RESPOND), "adam", version=0)
    assert not as_it_was.problems
    assert (await svc.change_process("alarm", change(TRIAGE, BRIEF, CHECK, RESPOND), "adam", version=0)).changed


async def test_a_change_that_already_runs_doesnt_make_the_node_unwell(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = await node()
    with monkeypatch.context() as m:
        m.setattr("dispatch.service.left_to_agents", lambda steps: [])  # turned on before this was asked
        await svc.change_process("alarm", change(TRIAGE, BRIEF | {"sla": None}, RESPOND), "adam", version=0)
    assert not svc._lost_steps()


async def test_with_sign_in_a_role_nobody_is_known_to_hold_is_a_warning() -> None:
    sign_in = {"issuer": "https://id.example", "audience": ["dispatch"], "roles": {"plant-ops": ["ops"]}}
    svc = await node(sign_in=sign_in)
    plan = await svc.change_process("alarm", change(TRIAGE | {"role": "opps"}, RESPOND), "adam", version=0, dry_run=True)
    assert (
        not plan.problems and "no one here is known to hold 'opps', so who gets 'triage' is up to who signs in" in plan.warnings
    )
    plan = await svc.change_process("alarm", change({"name": "look"}), "adam", version=0, dry_run=True)
    assert "names no one" in plan.problems[0]


async def test_a_node_that_names_nobody_cant_say_who_is_missing() -> None:
    svc = await node(roles={}, paging=None)
    assert not (await svc.change_process("alarm", change(TRIAGE, CHECK, RESPOND), "adam", version=0)).problems


@pytest.mark.parametrize("close", [{"close_on": ["cleared", "ended"]}, {"close_on": ["ended"], "message": "ended"}])
async def test_an_open_case_closes_the_way_its_process_does_now(close: dict[str, Any]) -> None:
    house = {"close_on": [], "steps": [TRIAGE]}
    trigger = ALARMS | {"name": "house", "process": "house", "open": "sigint.*.alert.opened"}
    svc = await node(triggers=[], processes={})
    await svc.set_up("hewie", setup(processes={"house": house}, triggers=[trigger], paging={}), "adam")
    case = await alarm(svc, "a-1")
    trigger |= {"message": close["message"]} if "message" in close else {}
    await svc.set_up(
        "hewie", setup(processes={"house": house | {"close_on": close["close_on"]}}, triggers=[trigger], paging={}), "adam"
    )
    bus: Any = svc.bus
    await bus.deliver(went_off("a-1", kind="closed"))
    assert svc.case(case).state == "closed"


async def test_what_another_release_kept_stops_nothing() -> None:
    db = Database("memory")
    svc = await node(db)
    await svc.change_process("alarm", change(TRIAGE, CHECK), "adam", version=0)
    await svc.change_process("alarm", change(TRIAGE, stage="draft"), "adam", version=1)
    case = await alarm(svc, "a-1")
    for table, column in (
        ("dispatch_process_changes", "live"),
        ("dispatch_process_changes", "draft"),
        ("dispatch_cases", "steps"),
    ):
        db.execute(f'UPDATE {table} SET {column} = REPLACE({column}, \'"name"\', \'"later": 1, "name"\')')
    svc = await node(db)
    assert "don't load" in svc.health()["detail"]
    shown = svc.process("alarm")
    assert [s["name"] for s in shown["steps"]] == ["triage", "respond"] and "drop it" in shown["draft"]["problems"][0]
    assert await walk(svc, case) == ["triage", "respond"]
    await svc.restore_process("alarm", "adam", version=2)
    assert svc.health()["ok"]


async def test_a_case_without_kept_steps_gets_them_before_a_change() -> None:
    svc = await node()
    old = await alarm(svc, "a-1")
    svc.db.execute("UPDATE dispatch_cases SET steps = NULL")  # an older Dispatch still running beside this one opened it
    await svc.change_process("alarm", change(TRIAGE, CHECK, RESPOND), "adam", version=0)
    assert await walk(svc, old) == ["triage", "respond"]


async def test_the_same_steps_again_after_the_site_moved_on_settle_it() -> None:
    svc = await node()
    look = {"name": "look", "role": "on-call"}

    def hewie(*steps: dict[str, Any]) -> Any:
        return setup(processes={"house": {"steps": list(steps)}} if steps else {}, triggers=[], roles={}, on_call={}, paging={})

    await svc.set_up("hewie", hewie(look), "adam")
    await svc.change_process("house", change(look, CHECK), "adam", version=0)
    await svc.set_up("hewie", hewie(look | {"sla": "1h"}), "adam")
    assert svc.process("house")["changed"]["site_moved_on"]
    assert (await svc.change_process("house", change(look, CHECK), "adam", version=1)).changed
    assert not svc.process("house")["changed"]["site_moved_on"]

    await svc.set_up("hewie", hewie(), "adam")  # the process is gone, and what was changed about it goes with it
    await svc.set_up("other", hewie(look), "adam")
    assert svc.process("house")["changed"] is None and svc.process("house")["version"] == 3


@pytest.mark.parametrize(
    ("step", "why"),
    [
        ({"name": "Check it"}, "must be lowercase"),
        ({"name": "check", "form": {"type": "nonsense"}}, "isn't a JSON Schema"),
        ({"name": "check", "form": {"type": "string"}}, "no result ever fits"),
        ({"name": "check", "form": {"properties": {"x": {"$ref": "#/nowhere"}}}}, "write it out"),
    ],
)
async def test_a_new_step_that_cant_be_worked_is_not_even_a_draft(step: dict[str, Any], why: str) -> None:
    svc = await node()
    with pytest.raises(ValueError, match=why):
        await svc.change_process("alarm", change(TRIAGE, step, RESPOND, stage="draft"), "adam", version=0)


async def test_what_is_wrong_with_the_sites_own_steps_doesnt_stop_a_change() -> None:
    form = {"$defs": {"n": {"type": "string"}}, "properties": {"note": {"$ref": "#/$defs/n"}}}
    own = [{"name": "Look at it", "role": "on-call", "sla": "1h", "escalate_to": "gone", "form": form}]
    house: dict[str, Any] = {"triggers": [], "roles": {}, "on_call": {}, "paging": {}}
    svc = await node()
    await svc.set_up("hewie", setup(processes={"house": {"steps": own}}, **house), "adam")
    plan = await svc.change_process("house", change(*own, CHECK), "adam", version=0)
    assert plan.changed and "nobody holds 'gone'" in plan.warnings[0]
    await svc.set_up("hewie", setup(processes={"house": {"steps": [{"name": "look", "role": "on-call"}]}}, **house), "adam")
    assert "lowercase" not in svc.health().get("detail", "")


async def test_a_draft_still_shows_that_the_site_moved_on_after_another_edit() -> None:
    house: dict[str, Any] = {"triggers": [], "roles": {}, "on_call": {}, "paging": {}}
    look = {"name": "look", "role": "on-call"}
    svc = await node()
    await svc.set_up("hewie", setup(processes={"house": {"steps": [look]}}, **house), "adam")
    await svc.change_process("house", change(look, CHECK, stage="draft"), "adam", version=0)
    await svc.set_up("hewie", setup(processes={"house": {"steps": [look, {"name": "safety", "role": "ops"}]}}, **house), "adam")
    later = [look, CHECK | {"sla": "4h"}]
    await svc.change_process("house", change(*later, stage="draft"), "adam", version=1)
    assert svc.process("house")["draft"]["site_moved_on"]
    plan = await svc.change_process("house", change(*later), "adam", version=2)
    assert "brought other steps since" in plan.warnings[-1] and not svc.process("house")["changed"]["site_moved_on"]
    plan = await svc.set_up("hewie", setup(processes={}, **house), "adam", dry_run=True)
    assert "the steps that adam gave process 'house' on a screen go with it" in plan.warnings


async def test_taking_down_a_setup_that_was_left_out_leaves_the_change() -> None:
    db = Database("memory")
    svc = await node(db)
    look = {"name": "look", "role": "on-call"}
    await svc.set_up("hewie", setup(processes={"house": {"steps": [look]}}, triggers=[], roles={}, on_call={}, paging={}), "adam")
    await svc.change_process("house", change(look, CHECK), "adam", version=0)
    svc = await node(db, processes=NODE["processes"] | {"house": {"steps": [look]}})  # the node's file has it now
    assert "hewie" in svc.left_out
    await svc.take_down("hewie", "adam")
    assert svc.process("house")["changed"] and [s["name"] for s in svc.process("house")["steps"]] == ["look", "check"]


async def test_a_form_the_site_wrote_goes_along_when_someone_else_does_the_step() -> None:
    form = {"$defs": {"n": {"type": "string"}}, "properties": {"note": {"$ref": "#/$defs/n"}}}
    steps = [TRIAGE, RESPOND | {"form": form}]
    svc = await node(processes={"alarm": {"close_on": ["cleared"], "steps": steps}})
    assert (
        await svc.change_process("alarm", change(TRIAGE, RESPOND | {"form": form, "role": "owner"}), "adam", version=0)
    ).changed


async def test_a_new_step_isnt_excused_by_the_sites_of_the_same_title() -> None:
    look = {"name": "look", "title": "Look", "role": "gone"}
    svc = await node(processes={"alarm": {"steps": [TRIAGE, look]}})
    plan = await svc.change_process("alarm", change(TRIAGE, look, look | {"name": "again"}), "adam", version=0, dry_run=True)
    assert plan.problems == ["nobody holds 'gone', so 'Look' would wait for no one"]


async def test_a_left_out_setup_takes_its_own_changes_with_it() -> None:
    db = Database("memory")
    look = {"name": "look", "role": "on-call"}
    clash = [ALARMS | {"name": "bell", "process": "house"}]
    svc = await node(db)
    await svc.set_up(
        "hewie", setup(processes={"house": {"steps": [look]}}, triggers=clash, roles={}, on_call={}, paging={}), "adam"
    )
    await svc.change_process("house", change(look, CHECK), "adam", version=0)
    svc = await node(db, triggers=[ALARMS, ALARMS | {"name": "bell"}])
    assert "hewie" in svc.left_out
    await svc.take_down("hewie", "adam")
    assert not svc.changes.live()


async def test_a_step_the_site_strands_cant_come_first() -> None:
    look = {"name": "look", "role": "gone"}
    svc = await node(processes={"alarm": {"steps": [TRIAGE, look]}})
    for steps in ([look], [look, TRIAGE]):
        plan = await svc.change_process("alarm", change(*steps), "adam", version=0, dry_run=True)
        assert plan.problems == ["nobody holds 'gone', so 'look' would wait for no one"]
    assert (await svc.change_process("alarm", change(TRIAGE, CHECK, look), "adam", version=0)).changed
    assert svc.health()["ok"], "it was so before the change"
