"""Handovers: offered, accepted, declined, late, and the commands in Helm that go with them (relay#50, relay#51)."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator

from dispatch.app import create_app
from dispatch.bus import MemoryBus
from dispatch.db import Database, now
from dispatch.errors import WorkError
from dispatch.handover import HandoverState, Note, Scope
from dispatch.helm import Helm, HelmLink, HelmSilent
from dispatch.models import Case, Task, TaskState
from dispatch.service import DispatchService

from .conftest import config

ROLES = {"kim": ["operator"], "lee": ["operator"], "ned": ["supervisor"], "sue": ["supervisor"]}
ALARM = {
    "close_on": ["cleared"],
    "steps": [{"name": "look", "title": "Look", "role": "operator"}, {"name": "respond", "title": "Respond", "sla": "4h"}],
}


class FakeHelm:
    """Helm's side of a handover: who owns each waiting command."""

    def __init__(self) -> None:
        self.owner = {"cmd_1": "kim", "cmd_2": "ned"}
        self.down = False
        self.broken: set[str] = set()
        self.had: dict[str, str] = {}
        self.over: set[str] = set()
        self.asked: list[dict[str, Any]] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        import json

        if self.down:
            raise httpx.ConnectError("refused", request=req)
        if req.url.path == "/commands":
            who = req.url.params["owner"]
            return httpx.Response(
                200,
                json=[
                    {"id": c, "action": "well.shut_in", "target": "ent_MW04", "reason": "unload it", "expires": None}
                    for c, o in self.owner.items()
                    if o == who
                ],
            )
        if req.method == "GET":  # one command
            cid = req.url.path.split("/")[2]
            return httpx.Response(200, json={"id": cid, "owner": self.had.get(cid)})
        cid, body = req.url.path.split("/")[2], json.loads(req.content)
        self.asked.append(body)
        if cid in self.broken:
            return httpx.Response(500, text="Internal Server Error")
        if cid in self.over:
            return httpx.Response(409, json={"detail": f"command {cid} is expired"})
        self.owner[cid] = body["to"]
        return httpx.Response(200, json={"id": cid})


@pytest.fixture
def helm() -> FakeHelm:
    return FakeHelm()


@pytest.fixture
def svc(helm: FakeHelm) -> DispatchService:
    cfg = config(
        roles=ROLES,
        processes={"alarm": ALARM},
        triggers=[],
        handover={"accept_within": "10m", "escalate_to": "supervisor"},
        paging={"escalation": {"operator": [{"to": "operator"}]}, "batch": "0s"},
    )
    s = DispatchService(cfg, Database("memory"), MemoryBus("dispatch", "mesa"))
    s.helm = Helm(HelmLink(url="http://helm"), httpx.MockTransport(helm))
    return s


async def kims_case(svc: DispatchService, title: str = "MW-04 loading up") -> tuple[Case, Task]:
    """A case kim accepted, with its respond step hers."""
    case = await svc.start_case("alarm", title, entities=["ent_MW04"], triage=True)
    await svc.accept(case.id, "kim")
    [step] = [t for t in svc.work_for("kim") if t.case_id == case.id]
    assert step.step == "respond" and step.assignee == "kim"
    return svc.case(case.id), step


def pages(svc: DispatchService, to: str) -> list[str]:
    rows = svc.db.query("SELECT data FROM dispatch_events WHERE kind = 'work.page.requested' ORDER BY seq")
    import json

    found = [json.loads(r["data"]) for r in rows]
    return [p["title"] for p in found if to in p["to"]]


def kinds(svc: DispatchService) -> list[str]:
    return [r["kind"] for r in svc.db.query("SELECT kind FROM dispatch_events ORDER BY seq")]


async def test_a_shift_moves_only_when_it_is_accepted(svc: DispatchService, helm: FakeHelm) -> None:
    case, step = await kims_case(svc)
    draft = await svc.handovers.draft("kim")
    assert [c["id"] for c in draft["cases"]] == [case.id] and [t["id"] for t in draft["tasks"]] == [step.id]
    assert [c["id"] for c in draft["commands"]] == ["cmd_1"] and draft["next"] == ["lee"]
    assert "MW-04 loading up (normal): Respond" in draft["note"]["summary"] and "well.shut_in" in draft["note"]["summary"]
    assert "work.handover.offered" not in kinds(svc)

    h = await svc.handovers.offer("kim", person="lee", note=Note(summary="MW-04 is loading", watch="casing pressure"))
    assert svc.task(step.id).assignee == "kim" and svc.case(case.id).data["assignee"] == "kim" and helm.owner["cmd_1"] == "kim"
    assert pages(svc, "lee")[-1] == "kim hands over a shift"

    done = await svc.handovers.accept(h.id, "lee")
    assert done.state is HandoverState.ACCEPTED and done.settled_by == "lee" and done.settled
    t = svc.task(step.id)
    assert t.assignee == "lee" and t.state is TaskState.CLAIMED
    assert svc.case(case.id).data["assignee"] == "lee"  # its next step is lee's too
    assert helm.owner == {"cmd_1": "lee", "cmd_2": "ned"} and done.commands[0].state == "moved"
    assert helm.asked == [{"by": "service:dispatch", "to": "lee", "from": "kim", "handover_id": h.id}]
    assert svc.work_for("kim") == [] and (await svc.handovers.draft("kim"))["cases"] == []
    moved = next(e for e in svc.case_detail(case.id)["history"] if e["kind"] == "work.task.handed_off")
    assert moved["data"]["summary"] == "kim to lee: MW-04 is loading" and moved["data"]["handover_id"] == h.id
    assert "assignee" not in moved["data"]  # kim handed off what was theirs
    with pytest.raises(WorkError, match="already accepted by lee"):
        await svc.handovers.accept(h.id, "lee")


async def test_every_event_fits_its_schema(svc: DispatchService) -> None:
    _, step = await kims_case(svc)
    h = await svc.handovers.offer("kim", role="operator")
    svc.sweep(now() + timedelta(minutes=11))
    await svc.handovers.decline(h.id, "lee", "I'm on MW-02")
    await svc.handovers.withdraw((await svc.handovers.offer("kim", person="lee")).id, "kim")
    await svc.handoff(step.id, "kim", person="lee", note="take this")
    await svc.claim(step.id, "lee")
    schemas = {k["kind"]: k["versions"][1] for k in yaml.safe_load(Path("src/dispatch/kinds/work.yaml").read_text())["kinds"]}
    import json

    for r in svc.db.query("SELECT kind, data FROM dispatch_events"):
        Draft202012Validator(schemas[r["kind"]]).validate(json.loads(r["data"]))
    assert {f"work.handover.{x}" for x in ("offered", "escalated", "declined", "withdrawn", "accepted")} <= set(kinds(svc))


async def test_only_who_it_is_for_can_answer(svc: DispatchService) -> None:
    await kims_case(svc)
    h = await svc.handovers.offer("kim", role="operator")
    for who, why in (("kim", "someone else"), ("sue", "isn't now"), ("agent:seer", "only a person"), ("", "name is needed")):
        with pytest.raises(WorkError, match=why):
            await svc.handovers.accept(h.id, who)
    with pytest.raises(WorkError, match="only kim"):
        await svc.handovers.withdraw(h.id, "lee")
    assert [x.id for x in svc.handovers.find("lee", HandoverState.OFFERED)] == [h.id]
    assert svc.handovers.find("sue") == []
    await svc.handovers.withdraw(h.id, "kim")
    h = await svc.handovers.offer("kim", person="lee")
    with pytest.raises(WorkError, match="offered to lee, not sue"):
        await svc.handovers.accept(h.id, "sue")
    with pytest.raises(WorkError, match="only a person"):
        await svc.handovers.offer("agent:seer", person="lee")
    with pytest.raises(WorkError, match="someone else"):
        await svc.handovers.offer("lee", person="lee")
    with pytest.raises(LookupError, match="no role"):
        await svc.handovers.offer("lee", role="pilot")
    with pytest.raises(WorkError, match="already has a handover"):
        await svc.handovers.offer("kim", person="sue")


async def test_declined_stays_where_it_was(svc: DispatchService, helm: FakeHelm) -> None:
    _, step = await kims_case(svc)
    h = await svc.handovers.offer("kim", person="lee")
    done = await svc.handovers.decline(h.id, "lee", "I'm on MW-02")
    assert done.reason == "I'm on MW-02" and svc.task(step.id).assignee == "kim" and helm.owner["cmd_1"] == "kim"
    assert pages(svc, "kim")[-1] == "lee declined your handover"
    assert (await svc.handovers.offer("kim", person="lee")).open  # and can be offered again


async def test_late_offers_escalate_once(svc: DispatchService) -> None:
    _, step = await kims_case(svc)
    h = await svc.handovers.offer("kim", person="lee")
    svc.sweep(now() + timedelta(minutes=9))
    assert not svc.handovers.get(h.id).escalated
    for _ in range(2):
        svc.sweep(now() + timedelta(minutes=11))
    assert svc.handovers.get(h.id).escalated and kinds(svc).count("work.handover.escalated") == 1
    assert pages(svc, "kim")[-1] == "lee hasn't accepted your handover"
    assert pages(svc, "sue") == ["lee hasn't accepted kim's handover"]
    assert svc.task(step.id).assignee == "kim"
    assert (await svc.handovers.accept(h.id, "lee")).state is HandoverState.ACCEPTED  # late, but not too late


async def test_part_of_a_shift(svc: DispatchService) -> None:
    a, step_a = await kims_case(svc, "A")
    b, step_b = await kims_case(svc, "B")
    h = await svc.handovers.offer("kim", person="lee", scope=Scope(cases=[a.id]))
    assert [t.id for t in h.tasks] == [step_a.id] and h.commands == []
    await svc.handovers.accept(h.id, "lee")
    assert svc.task(step_a.id).assignee == "lee" and svc.task(step_b.id).assignee == "kim"
    with pytest.raises(WorkError, match="kim has no open case"):
        await svc.handovers.offer("kim", person="lee", scope=Scope(cases=[a.id]))
    await svc.handoff(step_b.id, "kim", person="sue")
    with pytest.raises(WorkError, match="already offered to sue"):
        await svc.handovers.offer("kim", person="lee", scope=Scope(tasks=[step_b.id]))
    rest = await svc.handovers.offer("kim", person="lee")  # the rest of the shift goes without it, and says so
    assert [c.id for c in rest.cases] == [b.id] and rest.tasks == [] and "already offered to sue" in rest.problems[0]


async def test_what_changed_since_the_offer(svc: DispatchService, helm: FakeHelm) -> None:
    a, step_a = await kims_case(svc, "A")
    b, step_b = await kims_case(svc, "B")
    h = await svc.handovers.offer("kim", person="lee")
    await svc.update_case(a.id, "kim", close="fixed")
    helm.over.add("cmd_1")
    done = await svc.handovers.accept(h.id, "lee")
    assert set(done.skipped) == {a.id, step_a.id} and svc.case(a.id).data["assignee"] == "kim"
    assert svc.task(step_b.id).assignee == "lee"
    assert (done.commands[0].state, done.commands[0].detail) == ("refused", "command cmd_1 is expired")


async def test_a_step_opened_after_the_offer_goes_with_its_case(svc: DispatchService) -> None:
    case, step = await kims_case(svc)
    h = await svc.handovers.offer("kim", person="lee")
    with svc.db.transaction():
        from dispatch.models import Step

        later = svc._open_task(svc.case(case.id), Step(name="report", title="Report"), "kim")
    assert later.assignee == "kim"
    done = await svc.handovers.accept(h.id, "lee")
    assert svc.task(later.id).assignee == "lee" and [t.id for t in done.tasks] == [step.id, later.id]


async def test_helm_down(svc: DispatchService, helm: FakeHelm) -> None:
    await kims_case(svc)
    h = await svc.handovers.offer("kim", person="lee")
    helm.down = True
    done = await svc.handovers.accept(h.id, "lee")  # the rest moves; the command waits for Helm
    assert (
        done.state is HandoverState.ACCEPTED
        and done.commands[0].state == "waiting"
        and "did not answer" in done.commands[0].detail
    )
    await svc.handovers.move_commands()
    helm.down = False
    await svc.handovers.move_commands()
    assert svc.handovers.get(h.id).commands[0].state == "moved" and helm.owner["cmd_1"] == "lee"
    await svc.handovers.move_commands()
    assert len(helm.asked) == 1
    helm.down = True
    blind = await svc.handovers.offer("lee", person="kim")
    assert blind.commands == [] and "aren't listed" in blind.problems[0]


async def test_one_step_waits_for_the_next_person(svc: DispatchService) -> None:
    """relay#51: the sender has it until it is accepted, and it shows in both people's queues."""
    _, step = await kims_case(svc)
    t = await svc.handoff(step.id, "kim", person="lee", note="Call the pumper first")
    assert t.assignee == "kim" and t.offer and t.offer.person == "lee"
    assert [x.id for x in svc.work_for("kim")] == [x.id for x in svc.work_for("lee")] == [step.id]
    assert pages(svc, "lee")[-1] == "kim hands over 'Respond'"
    with pytest.raises(WorkError, match="already offered to lee"):
        await svc.handoff(step.id, "kim", person="sue")
    with pytest.raises(WorkError, match="claimed by|is offered"):
        await svc.claim(step.id, "lee") and await svc.claim(step.id, "sue")
    t = svc.task(step.id)
    assert t.assignee == "lee" and t.offer is None and svc.work_for("kim") == []


async def test_a_step_that_ends_or_escalates_takes_its_offer_with_it(svc: DispatchService) -> None:
    _, step = await kims_case(svc)
    await svc.handoff(step.id, "kim", person="lee")
    [h] = svc.handovers.find("lee")
    await svc.complete(step.id, "kim", {})
    assert svc.work_for("lee") == []
    with pytest.raises(WorkError, match="finished"):
        await svc.handovers.accept(h.id, "lee")
    svc.sweep()
    assert svc.handovers.get(h.id).state is HandoverState.LAPSED


async def test_a_queue_or_an_agent_gets_it_at_once(svc: DispatchService) -> None:
    _, step = await kims_case(svc)
    assert (await svc.handoff(step.id, "kim", queue="supervisor")).assignee is None
    assert [t.id for t in svc.work_for("sue")] == [step.id]
    assert svc.handovers.find() == []


async def test_who_is_next_comes_from_the_rota() -> None:
    all_day = [{"people": ["kim"], "starts": "00:00", "ends": "12:00"}, {"people": ["lee"], "starts": "12:00", "ends": "00:00"}]
    s = DispatchService(config(roles=ROLES, on_call={"rotas": {"operator": all_day}}), Database("memory"), MemoryBus("d", "mesa"))
    assert (await s.handovers.draft("kim"))["next"] == ["lee"] and (await s.handovers.draft("lee"))["next"] == ["kim"]


def test_http(svc: DispatchService) -> None:
    c = TestClient(create_app(svc.cfg, svc, start=False))
    case = c.post("/cases", json={"process": "task", "title": "Gate code", "assignee": "kim"}).json()
    assert c.get("/handovers/draft", params={"for": "kim"}).json()["cases"][0]["id"] == case["id"]
    assert c.get("/handovers/draft").status_code == 422
    r = c.post("/handovers", json={"by": "kim", "role": "operator", "note": {"unusual": "the gate is broken"}})
    assert r.status_code == 201, r.text
    hid = r.json()["id"]
    assert [h["id"] for h in c.get("/handovers", params={"for": "lee", "state": "offered"}).json()] == [hid]
    assert c.post(f"/handovers/{hid}/accept", json={"person": "sue"}).status_code == 409
    assert c.post(f"/handovers/{hid}/accept", json={"person": "lee"}).json()["state"] == "accepted"
    assert c.get(f"/handovers/{hid}").json()["note"]["unusual"] == "the gate is broken"
    assert c.get("/handovers/nope").status_code == 404
    task = c.get("/work", params={"for": "lee"}).json()[0]
    offered = c.post(f"/tasks/{task['id']}/handoff", json={"by": "lee", "person": "kim", "note": "yours again"}).json()
    hid = offered["offer"]["handover_id"]
    assert c.post(f"/handovers/{hid}/decline", json={"by": "kim", "reason": "no"}).json()["reason"] == "no"
    hid = c.post("/handovers", json={"by": "lee", "person": "kim"}).json()["id"]
    assert c.post(f"/handovers/{hid}/withdraw", json={"person": "lee"}).json()["state"] == "withdrawn"


async def test_a_step_offered_to_someone_else_stays_out_of_the_shift(svc: DispatchService) -> None:
    case, step = await kims_case(svc)
    await svc.handoff(step.id, "kim", person="sue")
    await svc.handovers.accept((await svc.handovers.offer("kim", person="lee")).id, "lee")
    assert svc.case(case.id).data["assignee"] == "lee" and svc.task(step.id).assignee == "kim"
    assert (await svc.claim(step.id, "sue")).assignee == "sue"


async def test_only_its_holder_offers_a_step(svc: DispatchService) -> None:
    _, step = await kims_case(svc)
    with pytest.raises(WorkError, match="kim's to hand over"):
        await svc.handoff(step.id, "sue", person="ned")
    with pytest.raises(WorkError, match="only a person"):
        await svc.handoff(step.id, "agent:seer", person="ned")
    with pytest.raises(LookupError, match="no person 'leee'"):
        await svc.handoff(step.id, "kim", person="leee")


async def test_an_offer_nobody_can_read_holds_nothing_up(svc: DispatchService) -> None:
    _, step = await kims_case(svc)
    await svc.handovers.offer("kim", person="lee")
    _, other = await kims_case(svc, "B")
    await svc.handoff(other.id, "kim", person="sue")
    svc.db.execute('UPDATE dispatch_handovers SET body = \'{"later": 1, "note": {"x": 1}}\' WHERE task_id IS NULL')
    assert svc.task(step.id).assignee == "kim" and svc.task(other.id).offer
    assert svc.work_for("lee") == [] and len(svc.handovers.find("kim")) == 1 and await svc.handovers.draft("kim")
    assert step.id in svc.sweep(now() + timedelta(hours=5))
    assert kinds(svc).count("work.handover.escalated") == 1


async def test_a_step_back_in_its_queue_is_claimed_as_usual(svc: DispatchService) -> None:
    _, step = await kims_case(svc)
    await svc.handoff(step.id, "kim", person="lee")
    await svc.release(step.id, "kim")
    assert (await svc.claim(step.id, "lee")).assignee == "lee"
    assert svc.handovers.find()[0].state is HandoverState.LAPSED


async def test_an_offer_from_a_queue_lapses_when_the_step_moves_queue(svc: DispatchService) -> None:
    case = await svc.start_case("task", "Gate", queue="operator")
    [t] = svc.work_for("kim")
    await svc.handoff(t.id, "kim", person="lee")
    await svc.handoff(t.id, "kim", queue="supervisor")
    svc.sweep()
    assert svc.handovers.find()[0].state is HandoverState.LAPSED and svc.case(case.id).closed is None


async def test_commands_still_on_their_way_are_said(svc: DispatchService, helm: FakeHelm) -> None:
    await kims_case(svc)
    h = await svc.handovers.offer("kim", person="lee")
    helm.down = True
    await svc.handovers.accept(h.id, "lee")
    helm.down = False
    draft = await svc.handovers.draft("lee")
    assert "still on its way to lee" in draft["problems"][0]


async def test_a_lost_answer_from_helm_is_not_a_refusal(svc: DispatchService, helm: FakeHelm) -> None:
    await kims_case(svc)
    h = await svc.handovers.offer("kim", person="lee")
    helm.over.add("cmd_1")
    helm.had["cmd_1"] = "lee"
    assert (await svc.handovers.accept(h.id, "lee")).commands[0].state == "moved"


async def test_a_silent_helm_is_asked_once_a_sweep(svc: DispatchService, helm: FakeHelm) -> None:
    helm.owner = {f"cmd_{i}": "kim" for i in range(3)}
    a = await svc.handovers.offer("kim", person="lee", scope=Scope(commands=["cmd_0", "cmd_1"]))
    calls = 0

    async def silent(*a: Any, **k: Any) -> None:
        nonlocal calls
        calls += 1
        raise HelmSilent("Helm did not answer")

    svc.helm.reassign = silent  # type: ignore[method-assign]
    await svc.handovers.accept(a.id, "lee")
    b = await svc.handovers.offer("kim", person="lee", scope=Scope(commands=["cmd_2"]))
    await svc.handovers.accept(b.id, "lee")
    calls = 0
    await svc.handovers.move_commands()
    assert calls == 1 and all(c.detail for c in svc.handovers.get(a.id).commands)


async def test_one_command_helm_fails_on_or_a_bad_row_holds_up_no_other(svc: DispatchService, helm: FakeHelm) -> None:
    helm.owner = {f"cmd_{i}": "kim" for i in range(3)}
    helm.broken = {"cmd_0", "cmd_1", "cmd_2"}
    made = []
    for i in range(3):
        h = await svc.handovers.offer("kim", person="lee", scope=Scope(commands=[f"cmd_{i}"]))
        made.append(await svc.handovers.accept(h.id, "lee"))
    svc.db.execute('UPDATE dispatch_handovers SET body = \'{"note": {"x": 1}}\' WHERE id = ?', (made[0].id,))
    helm.broken = {"cmd_1"}
    await svc.handovers.move_commands()
    [broken], [fine] = (svc.handovers.get(h.id).commands for h in made[1:])
    assert (broken.state, broken.detail) == ("waiting", "Helm answered 500, and not in JSON") and fine.state == "moved"


async def test_an_offer_nobody_can_read_doesnt_stop_a_claim(svc: DispatchService) -> None:
    _, step = await kims_case(svc)
    await svc.handoff(step.id, "kim", person="lee")
    await svc.release(step.id, "kim")
    svc.db.execute('UPDATE dispatch_handovers SET body = \'{"note": {"x": 1}}\'')
    assert (await svc.claim(step.id, "lee")).assignee == "lee"


async def test_an_expired_command_they_once_had_is_not_moved(svc: DispatchService, helm: FakeHelm) -> None:
    await kims_case(svc)
    h = await svc.handovers.offer("kim", person="lee")
    helm.over.add("cmd_1")
    helm.had["cmd_1"] = "kim"
    assert (await svc.handovers.accept(h.id, "lee")).commands[0].state == "refused"


async def test_a_slow_helm_doesnt_keep_whoever_accepts_waiting(svc: DispatchService, helm: FakeHelm) -> None:
    helm.owner = {f"cmd_{i}": "kim" for i in range(4)}
    h = await svc.handovers.offer("kim", person="lee")
    real, svc.cfg.helm.timeout = svc.helm.reassign, 0.15

    async def slow(*a: Any, **k: Any) -> None:
        await asyncio.sleep(0.06)
        await real(*a, **k)

    svc.helm.reassign = slow  # type: ignore[method-assign]
    states = [c.state for c in (await svc.handovers.accept(h.id, "lee")).commands]
    assert states[0] == "moved" and states[-1] == "waiting"
    await svc.handovers.move_commands()
    assert {c.state for c in svc.handovers.get(h.id).commands} == {"moved"}


async def test_another_process_gets_there_first(svc: DispatchService, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two on one Postgres: what the other wrote since this one looked stands."""
    _, step = await kims_case(svc)
    await svc.release(step.id, "kim")
    look = svc.handovers.claimed

    def beaten(task_id: str, person: str) -> bool:
        svc.db.execute("UPDATE dispatch_tasks SET state = 'claimed', assignee = 'sue' WHERE id = ?", (task_id,))
        return look(task_id, person)

    with monkeypatch.context() as m:
        m.setattr(svc.handovers, "claimed", beaten)
        with pytest.raises(WorkError, match="just claimed"):
            await svc.claim(step.id, "lee")
    case = svc.case

    def finished(case_id: str) -> Any:
        svc.db.execute("UPDATE dispatch_tasks SET state = 'done' WHERE id = ?", (step.id,))
        return case(case_id)

    monkeypatch.setattr(svc, "case", finished)
    assert step.id not in svc.sweep(now() + timedelta(days=9))
    assert svc.task(step.id).state is TaskState.DONE


async def test_a_step_on_offer_is_claimed_only_by_its_assignee_or_who_it_is_offered_to(svc: DispatchService) -> None:
    _, step = await kims_case(svc)
    await svc.handoff(step.id, "kim", person="lee")
    with pytest.raises(WorkError, match="assigned to kim"):
        await svc.claim(step.id, "sue")
    t = svc.task(step.id)
    assert t.assignee == "kim" and t.offer and t.offer.person == "lee"  # the offer still stands
    assert (await svc.claim(step.id, "lee")).assignee == "lee"


async def test_a_step_offered_with_a_shift_is_taken_by_accepting_the_shift(svc: DispatchService) -> None:
    _, step = await kims_case(svc)
    h = await svc.handovers.offer("kim", person="lee")
    with pytest.raises(WorkError, match="accept that instead"):
        await svc.claim(step.id, "lee")
    await svc.handovers.accept(h.id, "lee")
    assert (await svc.claim(step.id, "lee")).assignee == "lee"
