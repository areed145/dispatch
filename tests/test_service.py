from __future__ import annotations

from datetime import timedelta

import pytest

from dispatch.db import now
from dispatch.models import CaseState, Priority, TaskState
from dispatch.service import DispatchService, WorkError


async def test_case_walks_its_steps(svc: DispatchService) -> None:
    case = await svc.start_case("triage", "Boiler", entities=["ent_BOILER"])
    [look] = svc.work_for("adam")
    assert look.step == "look" and look.queue == "ops" and look.due is not None
    await svc.claim(look.id, "adam")
    detail = await svc.complete(look.id, "adam", {"seen": True})
    fix = next(t for t in detail["tasks"] if t["step"] == "fix")
    assert fix["queue"] == "eng" and svc.work_for("adam") == []
    with pytest.raises(WorkError, match="form"):
        await svc.complete(fix["id"], "bea", {})
    detail = await svc.complete(fix["id"], "bea", {"note": "replaced the gauge"})
    assert detail["state"] == "closed" and detail["outcome"] == "done"
    kinds = [h["kind"] for h in detail["history"]]
    assert kinds[0] == "work.case.opened" and kinds[-1] == "work.case.closed"
    assert svc.case(case.id).due is None


async def test_result_can_close_early_and_messages_close(svc: DispatchService) -> None:
    a = await svc.start_case("triage", "A")
    [t] = svc.work_for("adam")
    assert (await svc.complete(t.id, "adam", {"close": "false_alarm"}))["outcome"] == "false_alarm"
    b = await svc.start_case("triage", "B")
    assert (await svc.message(b.id, "noted"))["state"] == "open"
    detail = await svc.message(b.id, "cleared", {"by": "sigint"})
    assert detail["state"] == "closed" and all(t["state"] == "cancelled" for t in detail["tasks"])
    with pytest.raises(WorkError):
        await svc.message(a.id, "cleared")


async def test_claims_and_handoffs(svc: DispatchService) -> None:
    await svc.start_case("task", "Call the plumber", queue="house")
    [t] = svc.work_for("adam", ["house"])
    await svc.claim(t.id, "adam")
    with pytest.raises(WorkError, match="claimed by adam"):
        await svc.claim(t.id, "bea")
    assert svc.work_for("bea", ["house"]) == []
    t2 = await svc.handoff(t.id, "adam", agent="seer")
    assert t2.queue == "agent:seer" and t2.state is TaskState.READY
    assert [x.id for x in svc.work_for("agent:seer")] == [t.id]
    with pytest.raises(WorkError):
        await svc.handoff(t.id, "adam", person="a", queue="b")


async def test_dedupe_by_key(svc: DispatchService) -> None:
    a = await svc.start_case("task", "x", key="k1")
    b = await svc.start_case("task", "x again", key="k1")
    assert a.id == b.id and b.occurrences == 2
    await svc.update_case(a.id, "adam", close="done")
    c = await svc.start_case("task", "x later", key="k1")
    assert c.id != a.id


async def test_sla_escalates_once(svc: DispatchService) -> None:
    case = await svc.start_case("triage", "Slow", priority=Priority.NORMAL)
    assert svc.sweep() == []
    later = now() + timedelta(hours=5)
    [tid] = svc.sweep(later)
    assert svc.sweep(later) == []
    t = svc.task(tid)
    assert t.escalated and t.queue == "eng" and t.priority is Priority.HIGH
    assert svc.work_for("x", ["eng"])[0].id == tid
    assert "work.task.escalated" in [h["kind"] for h in svc.case_detail(case.id)["history"]]


async def test_outbox_publishes_in_order(svc: DispatchService) -> None:
    await svc.start_case("task", "x")
    assert svc.outbox.unsent() == 2
    await svc.outbox.flush()
    assert svc.outbox.unsent() == 0
    bus = svc.bus
    assert [str(e.subject) for e in bus.published] == ["work.lake.case.opened", "work.lake.task.created"]  # type: ignore[attr-defined]


async def test_unknown_process(svc: DispatchService) -> None:
    with pytest.raises(LookupError, match="no process"):
        await svc.start_case("nope", "x")
    assert svc.cases(state=CaseState.OPEN) == []
