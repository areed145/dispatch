from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from dispatch.bus import MemoryBus
from dispatch.console import happened
from dispatch.db import Database, now
from dispatch.models import CaseState, Priority, Step, TaskState
from dispatch.service import DispatchService, WorkError

from .conftest import ALERTS, config


async def test_a_person_can_finish_a_step_someone_else_has_and_the_case_says_whose_it_was(svc: DispatchService) -> None:
    """Its holder may be away. An agent or a service has no such reason (#34)."""
    case = await svc.start_case("triage", "Boiler")
    look = svc.work_for("adam")[0]
    await svc.claim(look.id, "adam")
    for by in ("agent:seer", "service:conn"):
        with pytest.raises(WorkError, match="adam's: only a person"):
            await svc.complete(look.id, by, {"seen": True})
    detail = await svc.complete(look.id, "bea", {"seen": True})
    done = next(h for h in detail["history"] if h["kind"] == "work.task.completed")
    assert (done["actor"], done["data"]["assignee"]) == ("bea", "adam")
    assert happened(done) == "task completed: look (adam had it)"

    fix = next(t for t in detail["tasks"] if t["step"] == "fix")
    await svc.claim(fix["id"], "bea")
    await svc.handoff(fix["id"], "adam", queue="ops")
    moved = svc.case_detail(case.id)["history"][-1]
    assert moved["kind"] == "work.task.handed_off" and moved["data"]["assignee"] == "bea"
    assert happened(moved) == "task handed_off: ops (bea had it)"
    await svc.claim(fix["id"], "adam")
    own = (await svc.complete(fix["id"], "adam", {"note": "replaced"}))["history"]
    assert "assignee" not in next(h for h in reversed(own) if h["kind"] == "work.task.completed")["data"]


async def test_accepting_a_case_says_whose_step_it_finished(svc: DispatchService) -> None:
    case = await svc.start_case("triage", "Boiler", triage=True)
    await svc.claim(svc.case_detail(case.id)["tasks"][0]["id"], "adam")
    done = next(h for h in (await svc.accept(case.id, "bea"))["history"] if h["kind"] == "work.task.completed")
    assert (done["actor"], done["data"]["assignee"]) == ("bea", "adam")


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


@pytest.mark.parametrize("how", ["close", "cancel", "decline", "merge", "message"])
async def test_a_case_that_ends_says_which_steps_it_cancelled(svc: DispatchService, how: str) -> None:
    """areed145/relay#211: a step nobody finished read as still waiting."""
    in_triage = how in ("decline", "merge")
    into = await svc.start_case("triage", "The root")
    case = await svc.start_case("triage", "Boiler", entities=["ent_BOILER"], correlation="alert-1", triage=in_triage)
    if not in_triage:  # one step is done, and the next is with someone
        await svc.complete(svc.case_detail(case.id)["tasks"][0]["id"], "adam", {"seen": True})
        await svc.claim(svc.case_detail(case.id)["tasks"][1]["id"], "bea")
    svc._open_task(svc.case(case.id), Step(name="tell", role="house"), "adam")  # a process may have two steps open at once
    was = [t for t in svc.case_detail(case.id)["tasks"] if t["state"] in ("ready", "claimed")]
    assert [(t["step"], t["assignee"], t["queue"]) for t in was] == [
        ("look", None, "ops") if in_triage else ("fix", "bea", "eng"),
        ("tell", None, "house"),
    ]
    if how == "close":
        detail = await svc.update_case(case.id, "adam", close="fixed itself")
    elif how == "cancel":
        detail = await svc.update_case(case.id, "adam", cancel="a test")
    elif how == "decline":
        detail = await svc.decline(case.id, "adam")
    elif how == "merge":
        detail = await svc.merge(case.id, into.id, "adam")
    else:
        detail = await svc.message(case.id, "cleared", {"by": "sigint"})
    await svc.outbox.flush()
    assert isinstance(svc.bus, MemoryBus)
    ended = [e for e in svc.bus.published if e.kind == "work.task.cancelled"]
    assert [e.data for e in ended] == [
        {"case_id": case.id, "task_id": t["id"], "step": t["step"], "assignee": t["assignee"], "queue": t["queue"],
         "reason": detail["outcome"], "site": "lake"}
        for t in was
    ]
    assert all(e.correlation == "alert-1" and e.entities == ["ent_BOILER"] for e in ended)
    [first] = {e.causation for e in ended}  # what the step that ended the case said first
    says = {"decline": "work.case.triaged", "merge": "work.case.triaged", "message": "work.case.message"}
    assert next(e.kind for e in svc.bus.published if e.id == first) == says.get(how, detail["history"][-3]["kind"])
    assert happened(detail["history"][-1]) == f"task cancelled: tell ({detail['outcome']})"
    assert [h["kind"] for h in detail["history"]][-3:] == [
        "work.case.closed" if how in ("close", "message") else "work.case.cancelled",
        "work.task.cancelled",
        "work.task.cancelled",
    ]
    assert svc.case_detail(into.id)["tasks"][0]["state"] == "ready"


async def test_a_step_can_be_handed_to_any_queue_the_config_names() -> None:
    levels = {"on-call": [{"to": "on-call", "after": "0s"}]}
    s = DispatchService(config(triggers=[ALERTS | {"queue": "stewards"}], paging={"escalation": levels}), Database("memory"),
                        MemoryBus("dispatch", "lake"))
    await s.connect()
    odd = s.processes.get("task")
    odd.describe = lambda: {"steps": ["a step that says nothing"]}  # type: ignore[method-assign]
    case = await s.start_case("task", "Read the meter", assignee="adam")
    [t] = s.case_detail(case.id)["tasks"]
    for queue in ("stewards", "on-call", "eng", "default", "agent:seer"):
        assert (await s.handoff(t["id"], "adam", queue=queue)).queue == queue
    with pytest.raises(LookupError, match="no queue 'opps'"):
        await s.handoff(t["id"], "adam", queue="opps")
    await s.outbox.stop()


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
    with pytest.raises(LookupError, match=r"no queue 'opps' here \(have: .*eng, house, ops"):
        await svc.handoff(t.id, "adam", queue="opps")
    assert (await svc.handoff(t.id, "adam", queue=" house ")).queue == "house"  # where its case put it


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


async def test_triage_accept_decline_merge() -> None:
    from dispatch.bus import MemoryBus
    from dispatch.db import Database
    from dispatch.models import Triage

    from .conftest import config

    alerts = {
        "name": "alerts",
        "open": "sigint.*.alert.opened",
        "close": "sigint.*.alert.closed",
        "process": "alarm",
        "key": ["data.alert_id"],
        "title": "{data[summary]}",
        "triage": True,
        "when": {"data.class": "alarm"},
        "feedback": "data.alert_id",
        "priority": {"field": "data.priority", "map": {"high": "high", "urgent": "urgent"}},
    }
    alarm = {
        "close_on": ["cleared"],
        "steps": [{"name": "triage", "title": "Triage", "role": "ops", "sla": "15m"}, {"name": "respond", "title": "Respond"}],
    }
    bus = MemoryBus("dispatch", "lake")
    s = DispatchService(config(processes={"alarm": alarm}, triggers=[alerts]), Database("memory"), bus)
    await s.connect()
    from relay import Envelope, Source

    def alert(n: int, cls: str = "alarm") -> Envelope:
        return Envelope(
            source=Source(service="sigint", site="lake"),
            kind="sigint.alert.opened",
            entities=["ent_FREEZER"],
            data={
                "alert_id": f"a{n}",
                "monitor": "freezer-warm",
                "severity": "warning",
                "class": cls,
                "priority": "high",
                "summary": "Lake freezer is warm",
            },
        )

    await bus.deliver(alert(0, cls="event"))  # not an alarm: no case
    assert s.cases() == []
    first = alert(1)
    await bus.deliver(first)
    [case] = s.triage_queue()
    assert case.triage is Triage.PENDING and case.priority is Priority.HIGH and case.title == "Lake freezer is warm"
    assert case.correlation == first.id and case.data["_source"]["ref"] == "a1"
    [triage_task] = s.work_for("adam")
    assert triage_task.step == "triage" and triage_task.due is not None

    with pytest.raises(WorkError, match="person's decision"):
        await s.accept(case.id, "agent:seer")
    detail = await s.accept(case.id, "adam")
    assert detail["triage"] == "accepted" and detail["accepted"] is not None
    respond = next(t for t in detail["tasks"] if t["step"] == "respond")
    assert respond["assignee"] == "adam" and respond["state"] == "ready"
    with pytest.raises(WorkError, match="not in triage"):
        await s.decline(case.id, "adam")

    # A second alert on the same freezer: merged into the first, and Sigint learns it was consequential.
    await bus.deliver(alert(2))
    second = next(c for c in s.triage_queue())
    merged = await s.merge(second.id, case.id, "adam")
    assert merged["state"] == "cancelled" and merged["outcome"] == f"merged into {case.id}"
    assert s.case(case.id).occurrences == 2

    # A third, declined: a false alarm.
    await bus.deliver(alert(3))
    third = s.triage_queue()[0]
    declined = await s.decline(third.id, "adam", "door was open for a delivery")
    assert declined["state"] == "cancelled" and declined["outcome"] == "declined"
    await s.outbox.flush()
    triaged = [e for e in bus.published if e.kind == "work.case.triaged"]
    assert [(e.data["decision"], e.data["label"], e.data["source"]["ref"]) for e in triaged] == [
        ("accepted", "true", "a1"),
        ("merged", "consequential", "a2"),
        ("declined", "false", "a3"),
    ]
    assert all(e.correlation for e in triaged) and triaged[0].correlation == first.id

    # Its own alert clears, but a2 was merged into it and is still open: the case waits for it (relay#99).
    def cleared(n: int) -> Envelope:
        return Envelope(
            source=Source(service="sigint", site="lake"),
            kind="sigint.alert.closed",
            entities=["ent_FREEZER"],
            data={"alert_id": f"a{n}"},
        )

    await bus.deliver(cleared(1))
    assert s.case(case.id).state is CaseState.OPEN
    await bus.deliver(cleared(2))
    assert s.case(case.id).state is CaseState.CLOSED and s.case(case.id).outcome == "cleared"
    await s.outbox.stop()


async def test_events_name_the_message_that_caused_them() -> None:
    from relay import Envelope, Source

    from dispatch.bus import MemoryBus
    from dispatch.db import Database

    from .conftest import config

    alerts = {
        "name": "alerts",
        "open": "sigint.*.alert.opened",
        "close": "sigint.*.alert.closed",
        "process": "alarm",
        "key": ["data.alert_id"],
        "title": "{data[summary]}",
        "triage": True,
    }
    alarm = {"close_on": ["cleared"], "steps": [{"name": "triage", "title": "Triage"}, {"name": "respond", "title": "Respond"}]}
    db = Database("memory")
    bus = MemoryBus("dispatch", "lake")
    s = DispatchService(config(processes={"alarm": alarm}, triggers=[alerts]), db, bus)
    await s.connect()

    def env(kind: str) -> Envelope:
        return Envelope(source=Source(service="sigint", site="lake"), kind=kind, data={"alert_id": "a1", "summary": "Warm"})

    opened = env("sigint.alert.opened")
    await bus.deliver(opened)
    [case] = s.triage_queue()
    await s.accept(case.id, "adam")
    closed = env("sigint.alert.closed")
    await bus.deliver(closed)
    rows = db.query("SELECT kind, id, causation FROM dispatch_events ORDER BY seq")
    steps: list[list[dict[str, Any]]] = []
    for r in rows:  # group the events by the step that wrote them: a step's first event has its own cause
        if not steps or r["causation"] != steps[-1][0]["id"]:
            steps.append([r])
        else:
            steps[-1].append(r)
    first = [(step[0]["kind"], step[0]["causation"]) for step in steps]
    assert first[0] == ("work.case.opened", opened.id)  # the alert caused the case
    assert ("work.case.triaged", None) in first  # a person's accept has no message cause
    assert first[-1][1] == closed.id  # the clearing alert caused the close
    assert all(r["causation"] == step[0]["id"] for step in steps for r in step[1:])
    await s.outbox.stop()


def test_old_stores_gain_the_triage_columns(tmp_path: Any) -> None:
    import sqlite3

    from dispatch.bus import MemoryBus
    from dispatch.db import Database

    from .conftest import config

    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE dispatch_cases (id TEXT PRIMARY KEY, process TEXT NOT NULL, title TEXT NOT NULL, "
        "state TEXT NOT NULL, priority TEXT NOT NULL, site TEXT NOT NULL, entities TEXT NOT NULL, "
        "data TEXT NOT NULL, key TEXT, correlation TEXT, due TEXT, outcome TEXT, "
        "occurrences INTEGER NOT NULL DEFAULT 1, opened TEXT NOT NULL, closed TEXT)"
    )
    con.commit()
    con.close()
    db = Database(f"sqlite:///{path}")
    DispatchService(config(), db, MemoryBus("dispatch", "lake"))
    assert {"triage", "accepted"} <= {r["name"] for r in db.query("PRAGMA table_info(dispatch_cases)")}


async def test_a_step_after_an_agent_goes_to_whoever_accepted() -> None:
    """triage, an agent's brief, then respond: respond goes to the person who accepted, not the default queue."""
    from dispatch.bus import MemoryBus
    from dispatch.db import Database

    from .conftest import config

    alarm = {
        "close_on": ["cleared"],
        "steps": [
            {"name": "triage", "title": "Triage", "role": "ops"},
            {"name": "brief", "title": "Brief", "agent": "seer"},
            {"name": "respond", "title": "Respond"},
        ],
    }
    s = DispatchService(config(processes={"alarm": alarm}), Database("memory"), MemoryBus("dispatch", "lake"))
    await s.connect()
    case = await s.start_case("alarm", "Unit B tripped", triage=True)
    await s.accept(case.id, "adam")
    assert s.case(case.id).data["assignee"] == "adam"
    [brief] = s.work_for("agent:seer")
    await s.claim(brief.id, "agent:seer")
    detail = await s.complete(brief.id, "agent:seer", {"answer": "one lesson"})
    respond = next(t for t in detail["tasks"] if t["step"] == "respond")
    assert respond["assignee"] == "adam" and respond["id"] in [x.id for x in s.work_for("adam", [])]
    await s.outbox.stop()


async def test_only_its_assignee_claims_a_step_that_waits_for_them(svc: DispatchService) -> None:
    case = await svc.start_case("task", "Gate code", assignee="kim")
    [step] = [t for t in svc.work_for("kim") if t.case_id == case.id]
    assert (step.state, step.assignee) == ("ready", "kim")
    with pytest.raises(WorkError, match="assigned to kim"):
        await svc.claim(step.id, "lee")
    assert svc.task(step.id).assignee == "kim" and svc.task(step.id).state == "ready"
    assert (await svc.claim(step.id, "kim")).assignee == "kim"


async def test_a_step_whose_assignee_is_away_can_go_back_to_a_queue(svc: DispatchService) -> None:
    case = await svc.start_case("task", "Gate code", assignee="kim")
    [step] = [t for t in svc.work_for("kim") if t.case_id == case.id]
    await svc.handoff(step.id, "sue", queue="ops")
    assert (await svc.claim(step.id, "lee")).assignee == "lee"


async def test_a_blank_assignee_is_nobody(svc: DispatchService) -> None:
    await svc.start_case("task", "Gate code", data={"assignee": ""}, queue="house")
    [step] = svc.work_for("lee", ["house"])
    assert (await svc.claim(step.id, "lee")).assignee == "lee"
