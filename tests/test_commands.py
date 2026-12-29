"""Steps that ask Helm for a command and wait for what comes of it (areed145/relay#225)."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from dispatch import commands
from dispatch.bus import MemoryBus
from dispatch.changes import ProcessChange
from dispatch.config import Config
from dispatch.db import Database
from dispatch.decisions import DecisionMade
from dispatch.errors import WorkError
from dispatch.helm import Helm, HelmLink
from dispatch.models import CaseState, Step, Task, TaskState
from dispatch.service import DispatchService
from dispatch.setups import Setup

from .conftest import config

HEAT = {"action": "climate.set_temperature", "params": {"temperature": 68}, "otherwise": "visit", "close": "warm again"}
COLD: dict[str, Any] = {
    "close_on": ["cleared"],
    "steps": [
        {"name": "look", "title": "Look", "role": "ops"},
        {"name": "heat", "title": "Turn up the heat", "role": "ops", "command": HEAT},
        {"name": "visit", "title": "Drive out", "role": "ops"},
    ],
}


class FakeHelm:
    """Helm's side: one command for each key, whatever happens to the answer."""

    def __init__(self) -> None:
        self.commands: dict[str, dict[str, Any]] = {}
        self.keys: dict[str, str] = {}
        self.asks = 0
        self.down = self.deaf = False  # deaf: it hears the request, and its answer is lost
        self.refuses: str | None = None
        self.hides = self.keeps = False
        self.old = False  # from before keys
        self.practice = True  # knows what an exercise is

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("refused", request=req)
        if req.url.path == "/openapi.json":
            fields = {"target": {}} if self.old else {"target": {}, "key": {}} | ({"exercise": {}} if self.practice else {})
            return httpx.Response(200, json={"components": {"schemas": {"CommandIn": {"properties": fields}}}})
        path = req.url.path.split("/")[2:]
        body = json.loads(req.content or "{}")
        if not path and req.method == "GET":
            cid = self.keys.get(req.url.params["key"])
            return httpx.Response(200, json=[self.commands[cid]] if cid else [])
        if not path:
            self.asks += 1
            if self.refuses:
                return httpx.Response(403, json={"detail": self.refuses})
            cid = self.keys.setdefault(body["key"], f"cmd_{len(self.keys) + 1}")
            self.commands.setdefault(cid, body | {"id": cid, "state": "pending", "reasons": []})
            if self.deaf:
                raise httpx.ReadTimeout("slow", request=req)
            return httpx.Response(201, json=self.commands[cid])
        if self.hides:
            return httpx.Response(403, json={"detail": "no"})
        cmd = self.commands[path[0]]
        if path[1:] == ["cancel"] and self.keeps:
            return httpx.Response(403, json={"detail": "no"})
        if path[1:] == ["cancel"]:
            if cmd["state"] != "pending":
                return httpx.Response(409, json={"detail": f"command {path[0]} is {cmd['state']}"})
            cmd["state"] = "cancelled"
        return httpx.Response(200, json=cmd)

    @property
    def only(self) -> dict[str, Any]:
        [cmd] = self.commands.values()
        return cmd

    def did(self, state: str, confirmation: str | None = None, *reasons: str) -> None:
        self.only.update(state=state, reasons=list(reasons), confirmation={"state": confirmation} if confirmation else None)


@pytest.fixture
def helm() -> FakeHelm:
    return FakeHelm()


def node(helm: FakeHelm, process: dict[str, Any] = COLD, db: Database | None = None, **kw: Any) -> DispatchService:
    cfg = config(processes={"cold": process}, triggers=[], helm={"url": "http://helm"}, **kw)
    s = DispatchService(cfg, db or Database("memory"), MemoryBus("dispatch", "lake"))
    s.helm = Helm(HelmLink(url="http://helm"), httpx.MockTransport(helm))
    return s


@pytest.fixture
def svc(helm: FakeHelm) -> DispatchService:
    return node(helm)


async def asked(svc: DispatchService, **kw: Any) -> str:
    """A case at the step that asks for the heat."""
    case = await svc.start_case("cold", "The kitchen is cold", entities=["ent_THERMOSTAT", "ent_KITCHEN"], **kw)
    [look] = [t for t in svc.work_for("adam") if t.case_id == case.id]
    await svc.complete(look.id, "adam")
    return case.id


def step(svc: DispatchService, case_id: str) -> Task:
    """The newest step of a case."""
    return svc.task(svc.case_detail(case_id)["tasks"][-1]["id"])


def events(svc: DispatchService, kind: str) -> list[dict[str, Any]]:
    return [json.loads(r["data"]) for r in svc.db.query("SELECT data FROM dispatch_events WHERE kind = ? ORDER BY seq", (kind,))]


async def test_the_case_moves_on_once_helm_saw_it_work(svc: DispatchService, helm: FakeHelm) -> None:
    case_id = await asked(svc, correlation="alert_1")
    await svc.commands.tick()
    heat = step(svc, case_id)
    opened = [h for h in svc.case_detail(case_id)["history"] if h["kind"] == "work.task.created"][-1]
    said = ("target", "action", "params", "reason", "case_id", "correlation", "causation", "requested_by")
    sent = {k: helm.only[k] for k in said}
    assert sent == {
        "target": "ent_THERMOSTAT",
        "action": "climate.set_temperature",
        "params": {"temperature": 68},
        "reason": "Turn up the heat: The kitchen is cold",
        "case_id": case_id,
        "correlation": "alert_1",
        "causation": opened["id"],
        "requested_by": "service:dispatch",
    }
    assert heat.command and (heat.command.id, heat.command.state, heat.open) == ("cmd_1", "pending", True)
    for state, seen, shown in (("running", None, "running"), ("succeeded", "waiting", "confirming")):
        helm.did(state, seen)
        await svc.commands.tick()
        now_is = step(svc, case_id)
        assert now_is.open and now_is.command and now_is.command.state == shown
    helm.did("succeeded", "confirmed")
    await svc.commands.tick()
    case, done = svc.case(case_id), step(svc, case_id)
    assert (case.state, case.outcome) == (CaseState.CLOSED, "warm again")
    assert (done.id, done.state, done.assignee) == (heat.id, TaskState.DONE, "service:dispatch")
    assert done.result == {"command_id": "cmd_1", "command": "confirmed", "close": "warm again"}
    await svc.commands.tick()
    assert helm.asks == 1


async def test_without_a_close_the_next_step_opens(helm: FakeHelm) -> None:
    heat = {k: v for k, v in HEAT.items() if k != "close"}
    svc = node(helm, COLD | {"steps": [COLD["steps"][0], COLD["steps"][1] | {"command": heat}, COLD["steps"][2]]})
    case_id = await asked(svc)
    await svc.commands.tick()
    helm.did("succeeded")  # no way to see it on this device: Helm can't tell, and the adapter said it worked
    await svc.commands.tick()
    assert step(svc, case_id).step == "visit" and step(svc, case_id).mark is None


@pytest.mark.parametrize(
    ("state", "seen", "reasons", "why"),
    [
        ("rejected", None, ["rejected by adam: nobody is there"], "rejected by adam: nobody is there"),
        ("blocked", None, ["temperature is over 82", "it is held"], "Helm refused it: temperature is over 82; it is held"),
        ("expired", None, [], "nobody approved it in time"),
        ("cancelled", None, [], "it was withdrawn in Helm"),
        ("failed", None, ["no answer"], "it failed: no answer"),
        ("succeeded", "unconfirmed", [], "it was sent, and Helm never saw it take effect"),
    ],
)
async def test_a_no_goes_the_other_way_and_says_why(
    svc: DispatchService, helm: FakeHelm, state: str, seen: str | None, reasons: list[str], why: str
) -> None:
    case_id = await asked(svc)
    await svc.commands.tick()
    helm.did(state, seen, *reasons)
    await svc.commands.tick()
    look, heat, visit = (svc.task(t["id"]) for t in svc.case_detail(case_id)["tasks"])
    assert (heat.state, visit.step, visit.open) == (TaskState.CANCELLED, "visit", True)
    assert heat.command and heat.command.said == why
    assert visit.mark == f"Turn up the heat: climate.set_temperature wasn't done, because {why}"
    assert [e["reason"] for e in events(svc, "work.task.cancelled")] == [why]
    await svc.complete(visit.id, "adam")
    assert svc.case(case_id).state is CaseState.CLOSED


async def test_with_nowhere_else_to_go_it_stays_for_a_person(helm: FakeHelm) -> None:
    heat = {k: v for k, v in HEAT.items() if k not in ("otherwise", "close")}
    paging = {"escalation": {"ops": [{"to": "ops"}]}, "batch": "0s"}
    svc = node(helm, {"steps": [COLD["steps"][0], COLD["steps"][1] | {"command": heat}]}, paging=paging)
    case_id = await asked(svc)
    await svc.commands.tick()
    [task] = svc.work_for("adam")
    await svc.claim(task.id, "adam")
    svc.page()
    before = len(events(svc, "work.page.requested"))
    helm.did("rejected", None, "rejected by adam: not yet")
    await svc.commands.tick()
    left = step(svc, case_id)
    assert left.open and left.assignee == "adam" and left.mark and "Do it by hand" in left.mark and "not yet" in left.mark
    svc.page()
    told = events(svc, "work.page.requested")[before:]
    assert [p["to"] for p in told] == [["adam"]]  # it was a step to watch, and is one to do now
    with pytest.raises(WorkError, match="only a person"):
        await svc.complete(task.id, "agent:seer")
    await svc.complete(task.id, "adam")
    await svc.commands.tick()
    assert svc.case(case_id).state is CaseState.CLOSED and helm.asks == 1


async def test_a_lost_answer_and_a_restart_ask_for_one_command(helm: FakeHelm) -> None:
    db = Database("memory")
    svc = node(helm, db=db)
    helm.deaf = True
    case_id = await asked(svc)
    await svc.commands.tick()
    await svc.commands.tick()
    assert step(svc, case_id).mark == commands.SILENT and len(events(svc, "work.task.marked")) == 1
    helm.deaf = False
    again = node(helm, db=db)
    await again.commands.tick()
    assert len(helm.commands) == 1 and step(again, case_id).mark == commands.BACK
    helm.did("succeeded", "confirmed")
    await node(helm, db=db).commands.tick()
    assert svc.case(case_id).state is CaseState.CLOSED


async def test_a_silent_helm_is_asked_once_a_look(svc: DispatchService, helm: FakeHelm) -> None:
    ids = [await asked(svc) for _ in range(3)]
    helm.deaf = True
    await svc.commands.tick()
    assert helm.asks == 1 and [step(svc, i).mark for i in ids] == [commands.SILENT] * 3


async def test_an_alarm_that_clears_takes_the_command_back(svc: DispatchService, helm: FakeHelm) -> None:
    case_id = await asked(svc)
    await svc.commands.tick()
    await svc.message(case_id, "cleared")
    await svc.commands.tick()
    ended = step(svc, case_id)
    assert helm.only["state"] == "cancelled" and ended.command and ended.command.state == "cancelled"
    assert not svc.db.query("SELECT id FROM dispatch_tasks WHERE asking = 1")


@pytest.mark.parametrize("queue", [None, "default", "agent:seer"])
@pytest.mark.parametrize("paging", [{"batch": "0s"}, {"batch": "0s", "escalation": {"ops": [{"to": "ops"}]}}])
async def test_a_command_that_wasnt_done_pages_a_role_when_its_step_names_none(
    helm: FakeHelm, queue: str | None, paging: dict[str, Any]
) -> None:
    """dispatch#189: it came back to people in a queue that nobody holds."""
    steps = [COLD["steps"][0], {"name": "heat", "command": {"action": "climate.set_temperature"}}]
    svc = node(helm, {"steps": steps}, paging=paging)
    case_id = await asked(svc, data={"queue": queue} if queue else {})
    helm.refuses = "too warm"
    svc.page()
    before = [p for p in events(svc, "work.page.requested") if p["task_id"] == step(svc, case_id).id]
    assert before == [] and step(svc, case_id).queue == "ops"  # Helm has it
    await svc.commands.tick()
    svc.page()
    [page] = [p for p in events(svc, "work.page.requested") if p["task_id"] == step(svc, case_id).id]
    assert page["to"] == ["adam"]


async def test_a_person_who_does_it_by_hand_takes_the_command_back(svc: DispatchService, helm: FakeHelm) -> None:
    case_id = await asked(svc)
    await svc.commands.tick()
    await svc.complete(step(svc, case_id).id, "adam")
    await svc.commands.tick()
    assert helm.only["state"] == "cancelled" and step(svc, case_id).step == "visit"


async def test_what_already_ran_stays_helms(svc: DispatchService, helm: FakeHelm) -> None:
    case_id = await asked(svc)
    await svc.commands.tick()
    helm.did("running")
    await svc.message(case_id, "cleared")
    await svc.commands.tick()
    ended = step(svc, case_id)
    assert helm.only["state"] == "running" and ended.command and ended.command.state == "running"


@pytest.mark.parametrize("end", [("succeeded", "confirmed"), ("succeeded", "unconfirmed"), ("failed", None)])
async def test_what_became_of_a_command_is_kept_when_its_case_closed_first(
    svc: DispatchService, helm: FakeHelm, end: tuple[str, str | None]
) -> None:
    case_id = await asked(svc)
    await svc.commands.tick()
    helm.did("succeeded", "waiting")
    await svc.message(case_id, "cleared")  # what it did cleared the alarm, before Helm saw that it worked
    await svc.commands.tick()
    helm.did(*end)
    await svc.commands.tick()
    ended = step(svc, case_id)
    assert ended.command and ended.command.state == (end[1] or end[0]) and ended.state.value == "cancelled"
    assert svc.case(case_id).state is CaseState.CLOSED
    assert not svc.db.query("SELECT id FROM dispatch_tasks WHERE asking = 1")


async def test_a_step_that_ends_before_its_answer_leaves_nothing_waiting(
    svc: DispatchService, helm: FakeHelm, monkeypatch: pytest.MonkeyPatch
) -> None:
    case_id = await asked(svc)
    await svc.message(case_id, "cleared")
    await svc.commands.tick()
    assert helm.asks == 0  # nothing was asked for, so there is nothing to withdraw

    helm.deaf = True
    case_id = await asked(svc)
    await svc.commands.tick()
    helm.deaf = False
    await svc.message(case_id, "cleared")
    await svc.commands.tick()
    assert helm.asks == 1 and helm.only["state"] == "cancelled"  # it had heard, and it wasn't asked again to find out

    helm.commands.clear()
    helm.keys.clear()
    helm.down = True
    case_id = await asked(svc)
    await svc.commands.tick()
    helm.down = False
    await svc.message(case_id, "cleared")
    await svc.commands.tick()
    left = "SELECT id FROM dispatch_tasks WHERE asking = 1"
    assert svc.db.query(left)  # it may still be on its way
    monkeypatch.setattr(commands, "LOST", timedelta(0))
    await svc.commands.tick()
    assert not svc.db.query(left) and not helm.commands


async def test_nothing_is_asked_for_before_a_person_accepts_the_case(helm: FakeHelm) -> None:
    svc = node(helm, {"steps": COLD["steps"][1:]})
    case = await svc.start_case("cold", "Cold", entities=["ent_THERMOSTAT"], triage=True)
    await svc.commands.tick()
    assert helm.asks == 0
    await svc.accept(case.id, "adam")
    await svc.commands.tick()
    now_is = step(svc, case.id)
    assert helm.asks == 1 and (now_is.step, now_is.assignee) == ("heat", "adam")
    helm.did("succeeded", "confirmed")
    await svc.commands.tick()
    assert svc.case(case.id).outcome == "warm again"
    assert step(svc, case.id).assignee == "adam"


async def test_a_case_that_needs_a_decision_still_gets_it_from_a_person(helm: FakeHelm) -> None:
    svc = node(helm, COLD | {"requires_decision": True})
    case_id = await asked(svc)
    await svc.commands.tick()
    helm.did("succeeded", "confirmed")
    await svc.commands.tick()
    left = step(svc, case_id)
    assert left.open and left.mark == "climate.set_temperature is done. Say what was decided, to close the case."
    await svc.commands.tick()
    assert svc.case(case_id).state is CaseState.OPEN
    with pytest.raises(WorkError, match="say what was decided"):
        await svc.complete(left.id, "adam")
    await svc.complete(left.id, "adam", decision=DecisionMade(decided="Warm it and watch", why="Nobody is there"))
    case = svc.case(case_id)  # as the process says, and nobody is sent out to a house that is warm
    assert (case.state, case.outcome, step(svc, case_id).step) == (CaseState.CLOSED, "warm again", "heat")


async def test_helm_wont_have_it(svc: DispatchService, helm: FakeHelm) -> None:
    helm.refuses = "service:dispatch may not ask"
    case_id = await asked(svc)
    await svc.commands.tick()
    assert (step(svc, case_id).mark or "").endswith("because Helm refused it: service:dispatch may not ask")


async def test_an_answer_that_comes_after_a_person_finished_opens_nothing_twice(
    svc: DispatchService, helm: FakeHelm, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another process on the same database finishes the step between this one's look at it and its write."""
    case_id = await asked(svc)
    await svc.commands.tick()
    heat = step(svc, case_id)
    await svc.complete(heat.id, "adam")
    for state in ("rejected", "succeeded"):
        helm.did(state)
        monkeypatch.setattr(svc, "task", lambda _: heat)
        svc.commands._heard(heat.id, helm.only)
        monkeypatch.undo()
    with pytest.raises(WorkError, match="someone else has just finished"):
        svc.finish(heat, svc.case(case_id), "sam", {})
    assert [t["step"] for t in svc.case_detail(case_id)["tasks"]] == ["look", "heat", "visit"]


async def test_a_command_helm_wont_show_is_still_followed(svc: DispatchService, helm: FakeHelm) -> None:
    helm.deaf = True
    case_id = await asked(svc)
    await svc.commands.tick()
    helm.deaf, helm.refuses = False, "not today"  # it heard the first time
    await svc.commands.tick()
    assert step(svc, case_id).open and helm.only["state"] == "pending"
    helm.hides = True
    await svc.commands.tick()
    assert step(svc, case_id).mark == commands.STALE
    helm.hides = False
    helm.did("succeeded", "confirmed")
    await svc.commands.tick()
    assert svc.case(case_id).outcome == "warm again"


async def test_one_that_cant_be_withdrawn_is_watched_until_it_is_over(svc: DispatchService, helm: FakeHelm) -> None:
    case_id = await asked(svc)
    await svc.commands.tick()
    await svc.message(case_id, "cleared")
    left = "SELECT id FROM dispatch_tasks WHERE asking = 1"
    for helm.hides, helm.keeps in ((True, False), (False, True)):  # nothing may be read or done; then only read
        await svc.commands.tick()
        assert svc.db.query(left) and helm.only["state"] == "pending"
    helm.keeps = False
    await svc.commands.tick()
    assert not svc.db.query(left) and helm.only["state"] == "cancelled"


async def test_a_helm_from_before_keys_is_never_asked(svc: DispatchService, helm: FakeHelm) -> None:
    helm.old = True
    case_id = await asked(svc)
    await svc.commands.tick()
    assert helm.asks == 0 and "too old to be asked safely" in (step(svc, case_id).mark or "")


async def test_a_no_never_goes_back_to_an_agent(helm: FakeHelm) -> None:
    """The step it goes to names nobody, and whoever started the case gave it to one."""
    svc = node(helm, {"steps": [{"name": "look"}, {"name": "heat", "command": HEAT | {"otherwise": "look"}}]})
    case = await svc.start_case("cold", "Cold", entities=["ent_THERMOSTAT"], queue="agent:seer")
    await svc.complete(step(svc, case.id).id, "agent:seer")
    await svc.commands.tick()
    helm.did("rejected")
    await svc.commands.tick()
    again = step(svc, case.id)
    assert (again.step, again.queue) == ("look", svc.cfg.default_queue)


async def test_a_case_about_nothing_and_a_node_without_helm(helm: FakeHelm) -> None:
    svc = node(helm)
    case = await svc.start_case("cold", "Cold")
    await svc.complete(svc.work_for("adam")[0].id, "adam")
    await svc.commands.tick()
    assert (step(svc, case.id).mark or "").endswith("because the case doesn't say which thing it is about")

    alone = DispatchService(config(processes={"cold": COLD}, triggers=[]), Database("memory"), MemoryBus("dispatch", "lake"))
    case_id = await asked(alone)
    await alone.commands.tick()
    assert (step(alone, case_id).mark or "").endswith("because Helm isn't set up on this node")
    assert "asks Helm for climate.set_temperature at step 'heat', and helm.url isn't set" in alone.health()["detail"]
    steps = ProcessChange(steps=[Step.model_validate(s) for s in COLD["steps"]]).steps
    assert any("Helm isn't set up on this node" in p for p in alone._judged_change("cold", steps)[1])  # the site says so too


async def test_an_agent_doesnt_take_it(svc: DispatchService) -> None:
    case_id = await asked(svc)
    heat = step(svc, case_id)
    tries = svc.claim(heat.id, "agent:seer"), svc.complete(heat.id, "service:x"), svc.handoff(heat.id, "adam", agent="seer")
    for try_it in tries:
        with pytest.raises(WorkError, match="waits for Helm, and only a person can do it instead"):
            await try_it


@pytest.mark.parametrize(
    ("steps", "why"),
    [
        ([{"name": "a", "command": HEAT}], "there is no such step"),
        ([{"name": "a", "command": HEAT | {"otherwise": "a"}}], "can't go back to 'a'"),
        ([{"name": "a", "agent": "seer"}, {"name": "b", "command": HEAT | {"otherwise": "a"}}], "can't go back to 'a'"),
        ([{"name": "a", "escalate_to": "agent:x"}, {"name": "b", "command": HEAT | {"otherwise": "a"}}], "can't go back to 'a'"),
        ([{"name": "a", "agent": "seer", "command": {"action": "x.y"}}], "can't be an agent's"),
        ([{"name": "a", "form": {}, "command": {"action": "x.y"}}], "nobody fills in a form"),
        ([{"name": "a", "command": {"action": "x.y", "when": "now"}}], "Extra inputs"),
    ],
)
def test_what_a_process_cant_say(steps: list[dict[str, Any]], why: str) -> None:
    with pytest.raises((ValidationError, ValueError), match=why):
        cfg: Config = config(processes={"cold": {"steps": steps}}, triggers=[])
        DispatchService(cfg, Database("memory"), MemoryBus("dispatch", "lake"))


async def test_a_command_of_an_exercise_says_so_and_waits_for_a_helm_that_knows(svc: DispatchService, helm: FakeHelm) -> None:
    await svc.set_up("field", Setup.model_validate({"namespace": "field", "exercise": True}), "adam")
    helm.practice = False
    of_it = await asked(svc, source={"service": "sigint", "site": "field"})
    await svc.commands.tick()
    assert helm.asks == 0
    helm.practice = True
    of_it = await asked(svc, source={"service": "sigint", "site": "field"})
    await svc.commands.tick()
    assert helm.only["case_id"] == of_it and helm.only["exercise"] is True
    await asked(svc)
    await svc.commands.tick()
    assert [c.get("exercise") for c in helm.commands.values()] == [True, None]
