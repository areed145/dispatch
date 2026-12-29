from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from typing import Any

import httpx
import pytest
from pydantic import ValidationError
from relay import Envelope, Source

from dispatch.bus import MemoryBus, own_registry
from dispatch.db import Database, now
from dispatch.lattice import Lattice, LatticeLink
from dispatch.models import CaseState
from dispatch.paging import PageRule, PagingConfig
from dispatch.rules import RuleChange
from dispatch.service import DispatchService
from dispatch.triggers import RuleConfig

from .conftest import config

SIGINT = Source(service="sigint", site="hewie")
HELM = Source(service="helm", site="lake")
KINDS = own_registry()

ALARM: dict[str, Any] = {
    "close_on": ["cleared"],
    "steps": [
        {"name": "triage", "title": "Triage", "role": "on-call", "sla": "15m", "escalate_to": "owner"},
        {"name": "respond", "title": "Respond", "sla": "1h"},
    ],
}
RULE: dict[str, Any] = {
    "name": "alarms",
    "open": "sigint.*.alert.opened",
    "close": "sigint.*.alert.closed",
    "process": "alarm",
    "key": ["data.alert_id"],
    "feedback": "data.alert_id",
    "group_by": "data.root_entity",
    "triage": True,
    "title": "{data[summary]}",
    "priority": {"field": "data.priority", "map": {"urgent": "urgent", "high": "high"}},
}
PAGING: dict[str, Any] = {
    "escalation": {"on-call": [{"to": "on-call"}, {"to": "on-call", "after": "5m"}, {"to": "owner", "after": "5m"}]},
    "events": [
        {
            "name": "approvals",
            "match": "control.*.command.requested",
            "when": {"data.state": "pending"},
            "answered_by": ["control.*.command.approved", "control.*.command.expired"],
            "ref": "data.command_id",
            "to": "owner",
            "about": "command",
            "title": "Approve {data[action]}",
            "message": "{data[reason]}",
        },
        {
            "name": "expired",
            "match": "control.*.command.expired",
            "ref": "data.command_id",
            "title": "Not approved in time: {data[action]}",
            "message": "{title}",
            "mark": "{data[action]} was not approved in time",
        },
    ],
}
ROLES = {"adam": ["on-call"], "kate": ["on-call"], "sue": ["owner"]}
ROTA = {"rotas": {"on-call": [{"people": ["adam"]}]}}


async def _svc(paging: dict[str, Any] | None = None, **kw: Any) -> DispatchService:
    raw: dict[str, Any] = {"processes": {"alarm": ALARM}, "triggers": [RULE], "roles": ROLES, "on_call": ROTA}
    s = DispatchService(
        config(**raw | {"paging": PAGING | (paging or {})} | kw), Database("memory"), MemoryBus("dispatch", "lake")
    )
    await s.connect()
    return s


def alert(kind: str, i: str, entity: str = "ent_BOILER", **data: Any) -> Envelope:
    body = {"alert_id": i, "summary": f"Alarm {i}", **data}
    return Envelope(source=SIGINT, kind=f"sigint.alert.{kind}", entities=[entity], data=body)


def command(event: str, correlation: str | None, state: str = "pending", **data: Any) -> Envelope:
    body = {"command_id": "cmd_1", "target": "ent_BOILER", "action": "boiler.reset", "state": state, **data}
    return Envelope(source=HELM, kind=f"control.command.{event}", entities=["ent_BOILER"], correlation=correlation, data=body)


async def deliver(s: DispatchService, *envs: Envelope) -> None:
    for e in envs:
        await s.bus.deliver(e)  # type: ignore[attr-defined]


def pages(s: DispatchService) -> list[dict[str, Any]]:
    """Every page Dispatch has asked for, each checked against its registered schema."""
    rows = s.db.query("SELECT kind, data FROM dispatch_events WHERE kind LIKE ? ORDER BY seq", ("work.page.%",))
    out = []
    for r in rows:
        data = json.loads(r["data"])
        KINDS.check(Envelope(source=Source(service="dispatch", site="lake"), kind=r["kind"], data=data))
        out.append({"event": r["kind"].rsplit(".", 1)[-1], **data})
    return out


def after(**kw: float) -> Any:
    return now() + timedelta(**kw)


async def test_a_new_alarm_pages_whoever_is_on_call_and_says_what_it_is() -> None:
    s = await _svc()
    await deliver(s, alert("opened", "a-1", priority="high"))
    [p] = pages(s)
    [case] = s.cases()
    assert p["to"] == ["adam"] and p["role"] == "on-call" and p["reason"] == "new"  # not kate, who holds the role but is off
    assert p["title"] == "Alarm a-1" and p["message"].startswith("High priority. At hewie since ") and p["priority"] == "high"
    assert p["case_id"] == p["tag"] == case.id and not p["quiet"]
    assert s.case_detail(case.id)["pages"][0]["paged"] == ["adam"]


def reading(**kw: Any) -> dict[str, Any]:
    """What Sigint says of a limit, read a moment ago."""
    r = {"value": 57.0, "unit": "°F", "side": "below", "limit": 60.0, "at": now().isoformat(), "since": now().isoformat()}
    return {k: v for k, v in (r | kw).items() if v is not None}


@pytest.mark.parametrize(
    ("said", "expected"),
    [
        (reading(), "57 °F at hewie, below 60 since {t}"),
        (reading(value=59.97), "59.97 °F at hewie, below 60 since {t}"),  # not "60 °F, below 60"
        (reading(value=1482.36, unit="psi", side="above", limit=1450), "1482.4 psi at hewie, above 1450 since {t}"),
        (reading(value=0.0512, unit="in", side="above", limit=0.05), "0.0512 in at hewie, above 0.05 since {t}"),
        (reading(value=59.9999999), "59.9999999 °F at hewie, below 60 since {t}"),
        (reading(value=29.94, unit="inHg", side="above", limit=29.92), "29.94 inHg at hewie, above 29.92 since {t}"),
        (reading(value=99.96, limit=99.98), "99.96 °F at hewie, below 99.98 since {t}"),
        (reading(value=2e6, unit="scf/d", side="above", limit=1500000), "2000000 scf/d at hewie, above 1500000 since {t}"),
        (reading(value=0, limit=0.5), "0 °F at hewie, below 0.5 since {t}"),
        (reading(value=-12.34, limit=-10), "-12.3 °F at hewie, below -10 since {t}"),
        (reading(value=10**400), "At hewie since {t}"),
        (reading(limit=10**400), "57 °F at hewie, since {t}"),
        (reading(value=9, unit="%", limit=15), "9% at hewie, below 15 since {t}"),
        (reading(limit=None, side=None), "57 °F at hewie, since {t}"),
        (reading(since="?"), "57 °F at hewie, below 60 since {t}"),
        (reading(unit=None, value=1, side="above", limit=0.5), "At hewie since {t}"),  # a door: 1 says nothing
        (reading(value="cold"), "At hewie since {t}"),
        ("57 °F", "At hewie since {t}"),
        (None, "At hewie since {t}"),
    ],
)
async def test_a_page_says_what_is_wrong_now(said: Any, expected: str) -> None:
    s = await _svc()
    if isinstance(said, dict):  # the cases above were made when the tests were collected
        said = said | {"at": now().isoformat(), "since": said["since"] if said["since"] == "?" else now().isoformat()}
    e = alert("opened", "a-1", priority="normal", reading=said)
    await deliver(s, e)
    [p] = pages(s)
    assert s.paging
    assert p["message"] == expected.format(t=s.paging._clock(e.time)) + ". Tap to respond."  # and no "Normal"


@pytest.mark.parametrize("at", ["2026-12-22T11:05:00", "2026-12-22", "", "soon", 5, "0001-01-01T00:00:00+14:00",
                                "9999-12-31T23:59:59-14:00"])
async def test_an_odd_time_never_stops_a_page(at: Any) -> None:
    """The reading comes from another piece's payload, and a page that fails is tried again for ever, in silence."""
    s = await _svc()
    await deliver(s, alert("opened", "a-1", reading=reading(at=at, since=at)))
    [p] = pages(s)
    assert "57 °F" in p["message"] or p["message"].startswith("At hewie since")


async def test_an_old_reading_says_when_it_was_read() -> None:
    s = await _svc()
    await deliver(s, alert("opened", "a-1", priority="urgent", reading=reading()))
    assert s.paging
    t = s.paging._clock(now())
    s.page(after(minutes=5.1))
    assert pages(s)[-1]["message"] == f"Urgent priority. 57 °F at {t} at hewie, below 60 since {t}. Nobody has answered."


async def test_nobody_answers_so_it_climbs_the_levels_then_stops() -> None:
    s = await _svc()
    await deliver(s, alert("opened", "a-1"))
    assert s.page(after(minutes=4)) == 0
    s.page(after(minutes=5.1))
    s.page(after(minutes=11))
    s.page(after(hours=5))
    assert [(p["to"], p["reason"], p["level"]) for p in pages(s)] == [
        (["adam"], "new", 0),
        (["adam"], "unanswered", 1),
        (["sue"], "unanswered", 2),
    ]
    assert pages(s)[2]["title"] == "Unanswered: Alarm a-1"
    assert len({p["tag"] for p in pages(s)}) == 1  # each replaces the one before it on a phone


@pytest.mark.parametrize("how", ["claim", "accept", "decline", "complete"])
async def test_an_answer_stops_it(how: str) -> None:
    s = await _svc()
    await deliver(s, alert("opened", "a-1"))
    [case] = s.cases()
    task = s.case_detail(case.id)["tasks"][0]["id"]
    if how == "claim":
        await s.claim(task, "adam")
    elif how == "complete":
        await s.complete(task, "adam")
    else:
        await getattr(s, how)(case.id, "adam")
    s.page(after(hours=1))
    assert [p["task_id"] for p in pages(s)].count(task) == 1
    assert len(pages(s)) == (2 if how == "complete" else 1)  # nobody accepted the case, so its next step is anyone's (#189)
    assert s.case_detail(case.id)["pages"][0] | {"by": "adam", "state": "answered"} == s.case_detail(case.id)["pages"][0]


async def test_a_burst_is_one_page_and_a_more_urgent_alarm_doesnt_wait() -> None:
    s = await _svc()
    await deliver(s, *(alert("opened", f"a-{i}", f"ent_{i}") for i in range(6)))
    assert len(pages(s)) == 1
    await deliver(s, alert("opened", "a-u", "ent_u", priority="urgent"))
    assert [p["title"] for p in pages(s)] == ["Alarm a-0", "Alarm a-u"]
    s.page(after(seconds=31))
    burst = pages(s)[-1]
    assert len(pages(s)) == 3 and burst["count"] == 5 and burst["about"] == "triage" and len(burst["cases"]) == 5
    assert burst["title"] == "5 new cases at hewie" and burst["message"] == "Alarm a-1; Alarm a-2; Alarm a-3; and 2 more"


async def test_knock_ons_update_the_roots_page_without_a_sound() -> None:
    s = await _svc()
    await deliver(s, alert("opened", "a-0", "ent_ROOT"))
    await deliver(s, *(alert("opened", f"a-{i}", f"ent_{i}", root_entity="ent_ROOT") for i in range(1, 25)))
    s.page(after(seconds=31))
    s.page(after(seconds=62))
    first, update = pages(s)
    assert first["event"] == "requested" and update["event"] == "updated" and update["quiet"]
    assert update["tag"] == first["tag"] and "with 24 knock-on alarms" in update["message"]


def rung(s: DispatchService, since: int) -> list[dict[str, Any]]:
    """What made a sound after the first ``since`` pages, once every level has had its time."""
    for minutes in (1, 10, 40):
        s.page(after(minutes=minutes))
    return [p for p in pages(s)[since:] if p["event"] == "requested" and not p["quiet"] and p["reason"] == "event"]


GAS: dict[str, Any] = {"root_entity": "ent_ROOT", "priority": "urgent", "summary": "Gas at GL-12"}


async def test_a_more_urgent_knock_on_rings_whoever_accepted_the_case() -> None:
    s = await _svc()
    await deliver(s, alert("opened", "a-0", "ent_ROOT", priority="high"))
    [case] = s.cases()
    await s.accept(case.id, "kate")
    n = len(pages(s))
    await deliver(s, alert("opened", "a-1", "ent_1", root_entity="ent_ROOT", priority="high"))
    await deliver(s, alert("opened", "a-2", "ent_2", **GAS))
    await deliver(s, alert("opened", "a-2", "ent_2", **GAS))  # delivered twice
    await deliver(s, alert("opened", "a-3", "ent_3", root_entity="ent_ROOT", priority="urgent"))  # as urgent as the case is now
    [p] = rung(s, n)
    assert p["to"] == ["kate"] and p["title"] == "Gas at GL-12" and p["case_id"] == case.id and p["priority"] == "urgent"
    assert p["message"] == "Urgent priority. At hewie. It joined an open case: Alarm a-0."
    assert len(s.cases()) == 1


async def test_a_more_urgent_knock_on_rings_who_was_paged_while_nobody_has_the_case() -> None:
    s = await _svc()
    await deliver(s, alert("opened", "a-0", "ent_ROOT"))
    await deliver(s, alert("opened", "a-1", "ent_1", **GAS))
    [p] = rung(s, 1)
    assert p["to"] == ["adam"] and "It joined an open case: Alarm a-0" in p["message"]


def looks(*steps: dict[str, Any]) -> dict[str, Any]:
    return {"processes": {"alarm": {"close_on": ["cleared"], "steps": list(steps)}}}


async def _accepted(**kw: Any) -> tuple[DispatchService, str]:
    s = await _svc(**kw)
    await deliver(s, alert("opened", "a-0", "ent_ROOT", priority="high"))
    [case] = s.cases()
    await s.accept(case.id, "kate")
    return s, next(t["id"] for t in s.case_detail(case.id)["tasks"] if t["state"] in ("ready", "claimed"))


GAS_ALARM = ("opened", "a-2", "ent_2")


async def test_a_step_back_in_a_queue_rings_who_was_paged_for_it_not_who_gave_it_up() -> None:
    s, step = await _accepted()
    await s.handoff(step, "kate", queue="on-call")
    s.page(after(seconds=31))
    n = len(pages(s))
    await deliver(s, alert(*GAS_ALARM, **GAS))
    assert [p["to"] for p in rung(s, n)] == [["adam"]]


async def test_an_overdue_step_rings_who_it_moved_to() -> None:
    steps = looks({"name": "triage", "role": "on-call"}, {"name": "restore", "sla": "15m", "escalate_to": "owner"})
    s, _ = await _accepted(**steps)
    s.sweep(after(minutes=16))
    n = len(pages(s))
    assert pages(s)[-1]["to"] == ["sue"]
    await deliver(s, alert(*GAS_ALARM, **GAS))
    assert [p["to"] for p in rung(s, n)] == [["sue"]]


async def test_a_step_nobody_was_paged_for_rings_its_role_until_someone_takes_it() -> None:
    s = await _svc(**looks({"name": "look", "role": "on-call"}, {"name": "fix", "role": "owner"}))
    await deliver(s, alert("opened", "a-0", "ent_ROOT", priority="high"))
    [case] = s.cases()
    await s.accept(case.id, "kate")
    n = len(pages(s))
    await deliver(s, alert(*GAS_ALARM, **GAS))  # `owner` has no escalation, so nobody was paged for its step
    assert [p["to"] for p in rung(s, n)] == [["sue"]]


async def test_a_released_step_that_waits_where_nobody_looks_rings_whoever_is_on_call() -> None:
    s, step = await _accepted()
    await s.release(step, "kate")
    s.db.execute("UPDATE dispatch_tasks SET queue = 'default'")  # as a release before #188 left it, where nobody looks
    s.db.execute("DELETE FROM dispatch_pages WHERE state = 'waiting'")
    n = len(pages(s))
    await deliver(s, alert(*GAS_ALARM, **GAS))
    assert [p["to"] for p in rung(s, n)] == [["adam"], ["adam"], ["sue"]]


@pytest.mark.parametrize("by_name", [False, True])
async def test_a_step_without_a_role_goes_back_to_whom_the_case_went_to_and_pages_them(by_name: bool) -> None:
    """dispatch#188: it waited in `default`, which nobody holds, and nobody was paged."""
    s, step = await _accepted()
    n = len(pages(s))
    back = await (s.handoff(step, "kate", queue="default") if by_name else s.release(step, "kate"))
    assert (back.queue, back.assignee) == ("on-call", None)
    s.page(after(seconds=31))
    assert [(p["to"], p["reason"]) for p in pages(s)[n:]] == [(["adam"], "new")]
    s.page(after(minutes=6))
    s.page(after(minutes=12))
    assert pages(s)[-1]["to"] == ["sue"]  # and it climbs like any other
    [told] = s.db.query("SELECT data FROM dispatch_events WHERE kind IN ('work.task.released', 'work.task.handed_off')")
    assert json.loads(told["data"])["to_queue"] == "on-call"


async def test_a_step_that_opens_with_nobody_to_do_it_goes_to_a_role_that_somebody_holds() -> None:
    """dispatch#189: triage was finished and nobody accepted the case, or a person started one and named nobody."""
    s = await _svc()
    await deliver(s, alert("opened", "a-0", "ent_ROOT", priority="high"))
    [case] = s.cases()
    n = len(pages(s))
    await s.complete(await step_of(s, case.id), "kate")
    [step] = s.open_tasks(s.case(case.id))
    assert (step.step, step.queue, step.assignee) == ("respond", "on-call", None)
    s.page(after(seconds=31))
    assert [p["to"] for p in pages(s)[n:]] == [["adam"]]

    fix = {"name": "fix", "sla": "1h"}
    s = await _svc({"escalation": {}}, **looks(fix, {"name": "check", "role": "owner"}))
    case = await s.start_case("alarm", "Leaking tap", actor="kate")
    s.page(after(seconds=31))
    assert [p["to"] for p in pages(s)] == [["sue"]]  # though that role has no escalation
    [step] = s.open_tasks(case)
    await s.claim(step.id, "sue")
    await s.release(step.id, "sue")
    s.page(after(minutes=2))
    assert [p["to"] for p in pages(s)] == [["sue"], ["sue"]]  # each time it is handed back

    heat = {"name": "heat", "command": {"action": "climate.set_temperature"}}
    s = await _svc({"escalation": {}}, helm={"url": "http://helm"}, **looks(heat, {"name": "check", "role": "owner"}))
    await deliver(s, alert("opened", "a-0", "ent_ROOT", priority="high"))
    assert [p["to"] for p in pages(s)] == [["sue"]]  # Helm isn't asked before a person accepts the case

    s = await _svc({"escalation": {}}, **looks(fix, {"name": "check", "role": "owner"}))
    given = await s.start_case("alarm", "Leaking tap", data={"assignee": "kate"}, actor="adam")
    assert s.open_tasks(given)[0].assignee == "kate"  # somebody was named, so it is theirs

    s = await _svc(**looks(fix))
    case = await s.start_case("alarm", "Leaking tap", actor="kate")
    s.page(after(seconds=31))
    assert s.open_tasks(case)[0].queue == "default" and pages(s) == []  # its process names nobody to choose


async def test_a_step_goes_back_to_a_role_that_somebody_holds() -> None:
    roles: dict[str, Any] = {"roles": {"kate": ["owner"]}, "on_call": {}}  # nobody is on call any more
    s, step = await _accepted(**roles)
    n = len(pages(s))
    assert (await s.release(step, "kate")).queue == "owner"  # who the process escalates to
    s.page(after(seconds=31))
    assert [p["to"] for p in pages(s)[n:]] == [["kate"]]  # though that role has no escalation of its own

    s, step = await _accepted(roles={**ROLES, "ben": ["default"]})
    assert (await s.release(step, "kate")).queue == "default"  # somebody looks there

    s, step = await _accepted(**looks({"name": "look", "role": "on-call"}, {"name": "fix", "role": "owner"}))
    assert (await s.release(step, "sue")).queue == "owner"  # a team's own step stays its own

    s, step = await _accepted(paging={"escalation": PAGING["escalation"] | {"default": [{"to": "owner"}]}})
    assert (await s.release(step, "kate")).queue == "default"  # its escalation reaches somebody
    s.page(after(seconds=31))
    assert pages(s)[-1]["to"] == ["sue"]

    s, step = await _accepted(paging={"escalation": {}})
    [case] = s.cases()
    data = json.dumps(s.case(case.id).data | {"_not_heard": "adam"})
    s.db.execute("UPDATE dispatch_cases SET data = ? WHERE id = ?", (data, case.id))
    assert (await s.release(step, "kate")).queue == "owner"  # adam is on call, and is who the case is looking for

    steps = [{"name": "look", "role": "on-call"}, {"name": "pump", "role": "owner", "branch": "a"},
             {"name": "valve", "branch": "b"}, {"name": "test", "role": "fitter", "branch": "b"}, {"name": "end"}]  # fmt: skip
    s = await _svc(**looks(*steps), roles=ROLES | {"ben": ["fitter"]})
    await deliver(s, alert("opened", "a-0", "ent_ROOT", priority="high"))
    [case] = s.cases()
    await s.accept(case.id, "kate")
    [valve] = [t for t in s.open_tasks(s.case(case.id)) if t.step == "valve"]
    assert (await s.release(valve.id, "kate")).queue == "fitter"  # its own team's, not the other's

    s, step = await _accepted(roles={}, on_call={})
    assert (await s.release(step, "kate")).queue == "default"  # there is nobody to choose


async def test_no_page_rule_or_bad_row_keeps_the_others_from_going() -> None:
    rule = {"name": "raised", "match": "control.*.command.requested", "ref": "data.command_id", "to": "owner", "title": "Approve"}
    s = await _svc({"events": [rule]})
    asked = Envelope(source=HELM, kind="control.command.requested", data={"command_id": "c-1"})
    await deliver(s, asked)
    assert [p["to"] for p in pages(s)] == [["sue"]]
    s.db.execute("UPDATE dispatch_pages SET id = 'raised_x', state = 'waiting', next_at = ?", (now().isoformat(),))
    await deliver(s, alert("opened", "a-9", "ent_9", priority="high"))
    assert pages(s)[-1]["title"] == "Alarm a-9"


async def test_with_an_agent_at_work_it_rings_whoever_accepted_or_else_climbs_the_first_role() -> None:
    steps = looks({"name": "look", "role": "on-call"}, {"name": "brief", "agent": "seer"}, {"name": "fix"})
    s = await _svc(**steps)
    await deliver(s, alert("opened", "a-0", "ent_ROOT", priority="high"))
    await s.accept(s.cases()[0].id, "kate")
    n = len(pages(s))
    await deliver(s, alert(*GAS_ALARM, **GAS))
    assert [p["to"] for p in rung(s, n)] == [["kate"]]

    steps = looks({"name": "brief", "agent": "seer"}, {"name": "look", "role": "on-call"})
    s = await _svc(**steps, triggers=[RULE | {"triage": False}])
    await deliver(s, alert("opened", "a-0", "ent_ROOT", priority="high"), alert(*GAS_ALARM, **GAS))
    assert [p["to"] for p in rung(s, 0)] == [["adam"], ["adam"], ["sue"]]


async def test_it_climbs_no_further_once_someone_takes_the_step() -> None:
    steps = looks({"name": "brief", "agent": "seer"}, {"name": "look", "role": "on-call"})
    s = await _svc(**steps, triggers=[RULE | {"triage": False}])
    await deliver(s, alert("opened", "a-0", "ent_ROOT", priority="high"), alert(*GAS_ALARM, **GAS))
    [brief] = s.case_detail(s.cases()[0].id)["tasks"]
    await s.claim(brief["id"], "agent:seer")
    await s.complete(brief["id"], "agent:seer")  # an agent's doing doesn't count
    s.page(after(minutes=6))
    look = next(t for t in s.case_detail(s.cases()[0].id)["tasks"] if t["step"] == "look")
    await s.claim(look["id"], "adam")
    assert [p["to"] for p in rung(s, 0)] == [["adam"], ["adam"]]


async def test_taking_the_step_before_a_late_ring_goes_out_doesnt_lose_it() -> None:
    s, step = await _accepted()
    n = len(pages(s))
    late = alert(*GAS_ALARM, **GAS)
    await deliver(s, late.model_copy(update={"sent": now() - timedelta(minutes=2)}))
    assert len(pages(s)) == n  # its close may be right behind it
    await s.claim(step, "kate")
    assert [p["to"] for p in rung(s, n)] == [["kate"]]


async def test_it_rings_at_once_but_not_when_its_alarm_or_case_is_over() -> None:
    s, _ = await _accepted()
    n = len(pages(s))
    await deliver(s, alert(*GAS_ALARM, **GAS))
    assert [p["title"] for p in pages(s)[n:]] == ["Gas at GL-12"]

    s, _ = await _accepted()
    n = len(pages(s))
    await deliver(s, alert("closed", "a-2", "ent_2"), alert(*GAS_ALARM, **GAS))  # the close came first
    assert not rung(s, n)

    s, _ = await _accepted()
    n = len(pages(s))
    late = alert(*GAS_ALARM, **GAS).model_copy(update={"sent": now() - timedelta(minutes=2)})
    await deliver(s, late, alert("closed", "a-2", "ent_2"))
    assert not rung(s, n)


def test_apart_needs_something_to_be_apart_from() -> None:
    with pytest.raises(ValueError, match="without `group_by`"):
        RuleConfig.model_validate({k: v for k, v in RULE.items() if k != "group_by"} | {"apart": ["gas-high"]})


async def test_an_alarm_kept_apart_has_its_own_case_and_page() -> None:
    s = await _svc(triggers=[RULE | {"apart": ["gas-high"]}])
    await deliver(s, alert("opened", "a-0", "ent_ROOT", priority="urgent"))
    await s.accept(s.cases()[0].id, "kate")
    await deliver(
        s, alert("opened", "a-1", "ent_1", record="gas-high", **GAS), alert("opened", "a-2", "ent_2", record="x", **GAS)
    )
    assert sorted((c.title, c.occurrences) for c in s.cases()) == [("Alarm a-0", 2), ("Gas at GL-12", 1)]
    s.page(after(seconds=31))
    assert pages(s)[-1]["title"] == "Gas at GL-12" and pages(s)[-1]["to"] == ["adam"]
    await deliver(s, alert("closed", "a-1", "ent_1"))
    assert [c.title for c in s.cases(state=CaseState.OPEN)] == ["Alarm a-0"]


async def test_a_page_about_another_site_names_that_one_and_not_the_hub_that_said_so() -> None:
    """The lake's hub says that Hewie went quiet: the page's title was right, and then it read "At lake" (#59)."""
    quiet = {
        "name": "quiet-sites",
        "open": "relay.*.site.quiet",
        "close": "relay.*.site.back",
        "process": "alarm",
        "key": ["data.site"],
        "title": "{data[site]} went quiet",
    }
    s = await _svc(triggers=[quiet])

    def say(kind: str) -> Envelope:
        return Envelope(source=Source(service="relay", site="lake"), kind=f"relay.site.{kind}", data={"site": "hewie"})

    await deliver(s, say("quiet"))
    await deliver(s, say("back"))
    first, last = pages(s)[0], pages(s)[-1]
    assert first["title"] == "hewie went quiet" and first["message"].startswith("At hewie since ")
    assert last["title"] == "Cleared: hewie went quiet" and last["message"].startswith("At hewie, from ")


async def test_an_alarm_that_cleared_before_its_page_went_out_is_a_quiet_note() -> None:
    s = await _svc()
    await deliver(s, alert("closed", "a-1"), alert("opened", "a-1"))  # after a backlog: over before it was heard of
    [p] = pages(s)
    assert p["event"] == "cleared" and p["quiet"] and not p["withdraw"] and p["to"] == ["adam"]
    assert p["title"] == "Cleared: Alarm a-1" and p["message"].startswith("At hewie, from ")


async def test_news_that_comes_late_waits_to_be_overtaken() -> None:
    """The outage drill: hours of alarms cross a mended link at once, each open a moment before its close."""
    s = await _svc()
    late = alert("opened", "a-1").model_copy(update={"sent": now() - timedelta(hours=3), "time": now() - timedelta(hours=3)})
    await deliver(s, late, alert("closed", "a-1"))
    assert [p["event"] for p in pages(s)] == ["cleared"]
    still = alert("opened", "a-2").model_copy(update={"sent": now() - timedelta(hours=3)})
    await deliver(s, still)
    assert len(pages(s)) == 1
    s.page(after(seconds=11))
    assert pages(s)[-1]["title"] == "Alarm a-2"


async def test_the_note_can_be_turned_off() -> None:
    s = await _svc({"cleared": "drop"})
    await deliver(s, alert("closed", "a-1"), alert("opened", "a-1"))
    assert pages(s) == []
    await deliver(s, alert("opened", "a-2"), alert("closed", "a-2"))  # this one had gone out: take it off the phone
    first, gone = pages(s)
    assert gone["event"] == "cleared" and gone["withdraw"] and gone["tag"] == first["tag"]


async def test_a_burst_that_cleared_unheard_is_one_note() -> None:
    s = await _svc()
    await deliver(s, *(alert("opened", f"a-{i}", f"ent_{i}") for i in range(4)))
    await deliver(s, *(alert("closed", f"a-{i}", f"ent_{i}") for i in range(4)))
    s.page(after(seconds=31))
    s.page(after(seconds=62))
    got = [(p["event"], p["count"]) for p in pages(s)]
    assert got[0] == ("requested", 1) and all(e == "cleared" for e, _ in got[1:]) and sum(n for _, n in got[1:]) == 4
    assert len(got) <= 4


async def test_someone_working_a_case_isnt_told_it_cleared() -> None:
    s = await _svc()
    await deliver(s, alert("opened", "a-1"))
    await s.accept(s.cases()[0].id, "adam")
    await deliver(s, alert("closed", "a-1"))
    assert s.cases()[0].state is CaseState.CLOSED and len(pages(s)) == 1


async def test_a_missed_deadline_pages_someone_who_can_act_and_names_the_alarm() -> None:
    s = await _svc()
    await deliver(s, alert("opened", "a-1", summary="Edge lights dim"))
    s.sweep(after(minutes=16))
    late = pages(s)[-1]
    assert late["to"] == ["sue"] and late["reason"] == "overdue" and late["title"] == "Overdue: Edge lights dim"
    [esc] = s.db.query("SELECT data FROM dispatch_events WHERE kind = 'work.task.escalated'")
    assert '"title": "Edge lights dim"' in esc["data"]
    # a step someone holds, with nowhere to escalate to, goes to them, once
    await s.accept(s.cases()[0].id, "adam")
    s.sweep(after(hours=2))
    s.page(after(hours=9))
    assert pages(s)[-1]["to"] == ["adam"] and pages(s)[-1]["message"].startswith("Respond was due at ")
    assert len([p for p in pages(s) if p["reason"] == "overdue"]) == 2


async def test_escalations_batch_too() -> None:
    s = await _svc()
    await deliver(s, *(alert("opened", f"a-{i}", f"ent_{i}") for i in range(5)))
    s.sweep(after(minutes=16))
    [late] = [p for p in pages(s) if p["reason"] == "overdue"]
    assert late["count"] == 5 and late["title"] == "5 overdue at hewie"


async def test_a_command_pages_the_approver_until_answered() -> None:
    s = await _svc()
    await deliver(s, command("requested", None, reason="stuck"), command("requested", None, reason="stuck"))
    [p] = pages(s)
    assert p["to"] == ["sue"] and p["title"] == "Approve boiler.reset" and p["message"] == "stuck"
    assert p["about"] == "command" and p["command_id"] == "cmd_1"
    await deliver(s, command("requested", None, state="approved", command_id="cmd_2"))  # needs nobody
    await deliver(s, command("approved", None, state="approved", by="sue"))
    [row] = s.db.query("SELECT state, by FROM dispatch_pages")
    assert (row["state"], row["by"]) == ("answered", "sue")


async def test_an_expired_command_reaches_whoever_has_the_step_and_marks_it() -> None:
    s = await _svc()
    a = alert("opened", "a-1", summary="Glide slope")
    await deliver(s, a)
    [case] = s.cases()
    await s.accept(case.id, "adam")
    step = s.case_detail(case.id)["tasks"][1]
    await s.handoff(step["id"], "adam", person="kate")
    await s.claim(step["id"], "kate")
    await deliver(s, command("requested", case.correlation), command("expired", case.correlation, state="expired"))
    p = pages(s)[-1]
    assert p["to"] == ["kate"] and p["title"] == "Not approved in time: boiler.reset" and p["message"] == "Glide slope"
    assert p["case_id"] == case.id
    assert s.task(step["id"]).mark == "boiler.reset was not approved in time"
    kinds = [h["kind"] for h in s.case_detail(case.id)["history"]]
    assert "work.task.marked" in kinds


async def test_a_page_nobody_can_get_is_said_out_loud() -> None:
    s = await _svc(roles={"adam": ["eng"]}, on_call={})
    await deliver(s, alert("opened", "a-1"))
    rows = s.db.query("SELECT kind FROM dispatch_events WHERE kind LIKE ?", ("work.page.%",))
    assert [r["kind"] for r in rows] == ["work.page.unrouted"]


async def test_handing_a_task_back_to_the_queue_pages_again() -> None:
    s = await _svc({"batch": "0s"})
    await deliver(s, alert("opened", "a-1"))
    task = s.case_detail(s.cases()[0].id)["tasks"][0]["id"]
    await s.claim(task, "adam")
    await s.release(task, "adam")
    s.page(after(seconds=1))
    assert [p["reason"] for p in pages(s)] == ["new", "new"]


async def test_without_a_paging_section_nothing_pages() -> None:
    s = DispatchService(config(), Database("memory"), MemoryBus("dispatch", "lake"))
    await s.connect()
    await deliver(s, alert("opened", "a-1", monitor="m"))
    s.sweep(after(days=1))
    assert s.db.query("SELECT kind FROM dispatch_events WHERE kind LIKE ?", ("work.page.%",)) == []


@pytest.mark.parametrize("bad", [{"escalation": {"q": []}}, {"templates": {"nwe": {}}}, {"cleared": "maybe"}, {"batch": "soon"}])
def test_a_bad_policy_is_refused(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        config(paging=bad)


async def test_one_page_that_fails_doesnt_stop_the_others(monkeypatch: pytest.MonkeyPatch) -> None:
    s = await _svc({"batch": "0s"})
    assert s.paging
    words = s.paging._words

    def broken(r: dict[str, Any], at: Any) -> dict[str, Any]:
        if s.case(r["case_id"]).title == "Alarm a-1":
            raise LookupError("gone")
        return words(r, at)

    monkeypatch.setattr(s.paging, "_words", broken)
    await deliver(s, alert("opened", "a-1", "ent_1"))
    s.db.execute("UPDATE dispatch_pages SET queue = NULL, person = 'kate'")  # to someone else, so not in one page with a-2
    await deliver(s, alert("opened", "a-2", "ent_2"))
    assert [p["title"] for p in pages(s)] == ["Alarm a-2"]


async def test_an_events_page_and_the_cases_own_are_two_pages() -> None:
    rule = {"name": "holds", "match": "control.*.hold.placed", "to": "owner", "title": "Hold at {data[where][x]}"}
    s = await _svc({"events": [rule]})
    await deliver(s, alert("opened", "a-0", "ent_ROOT"))
    [case] = s.cases()
    hold = Envelope(source=HELM, kind="control.hold.placed", correlation=case.correlation, data={"hold_id": "h"})
    await deliver(s, hold, alert("opened", "a-1", "ent_1", root_entity="ent_ROOT"))
    s.page(after(seconds=31))
    alarm, told, update = pages(s)
    assert told["to"] == ["sue"] and told["title"] == "holds"  # the template didn't fit, so the rule's name
    assert update["event"] == "updated" and update["count"] == 1 and update["tag"] == alarm["tag"] != told["tag"]


async def test_the_same_thing_can_need_someone_again() -> None:
    rule = {"name": "quiet", "match": "relay.*.site.quiet", "answered_by": ["relay.*.site.back"], "ref": "data.site"}
    s = await _svc({"events": [rule | {"to": "owner", "title": "{data[site]} is quiet"}]})

    def site(event: str) -> Envelope:
        return Envelope(source=Source(service="relay", site="lake"), kind=f"relay.site.{event}", data={"site": "hewie"})

    first = site("quiet")
    await deliver(s, first, first, site("back"), first, site("quiet"))
    assert [p["title"] for p in pages(s)] == ["hewie is quiet"] * 2


async def test_a_backlog_of_commands_rings_nobody_for_one_already_approved() -> None:
    s = await _svc()
    sent = {"sent": now() - timedelta(hours=3)}
    await deliver(s, command("requested", None).model_copy(update=sent), command("approved", None).model_copy(update=sent))
    s.page(after(minutes=1))
    assert pages(s) == []


async def test_releasing_a_task_nobody_had_doesnt_page_twice() -> None:
    s = await _svc()
    await deliver(s, alert("opened", "a-1"))
    await s.release(s.case_detail(s.cases()[0].id)["tasks"][0]["id"], "adam")
    s.page(after(minutes=1))
    assert len(pages(s)) == 1


async def test_a_page_is_as_urgent_as_its_case_is_now() -> None:
    s = await _svc()
    await deliver(s, alert("opened", "a-0", "ent_0"), alert("opened", "a-1", "ent_ROOT"))
    assert len(pages(s)) == 1
    await deliver(s, alert("opened", "a-2", "ent_2", root_entity="ent_ROOT", priority="urgent"))
    s.page(after(seconds=31))
    assert pages(s)[-1]["title"] == "Alarm a-1" and pages(s)[-1]["priority"] == "urgent"


async def _two_in_one_page() -> tuple[DispatchService, dict[str, str]]:
    s = await _svc()
    await deliver(s, *(alert("opened", f"a-{i}", f"ent_{i}") for i in range(3)))
    s.page(after(seconds=31))
    assert pages(s)[-1]["count"] == 2
    return s, {c.title[-3:]: c.id for c in s.cases()}


@pytest.mark.parametrize("how", ["cleared", "accepted"])
async def test_a_page_about_several_cases_drops_the_ones_that_are_over(how: str) -> None:
    s, cases = await _two_in_one_page()
    both = pages(s)[-1]
    if how == "cleared":
        await deliver(s, alert("closed", "a-1", "ent_1"))
    else:
        await s.accept(cases["a-1"], "adam")
    s.page(after(seconds=1))
    left = pages(s)[-1]
    assert left["event"] == "updated" and left["quiet"] and left["tag"] == both["tag"]
    assert left["count"] == 1 and left["title"] == "Alarm a-2" and left["case_id"] == cases["a-2"]


async def test_a_case_that_climbs_alone_doesnt_take_anothers_page_away() -> None:
    s, cases = await _two_in_one_page()
    both = pages(s)[-1]
    s.db.execute("UPDATE dispatch_pages SET next_at = NULL WHERE case_id != ?", (cases["a-1"],))
    s.page(after(minutes=6))
    up, rest = pages(s)[-2:]
    assert up["reason"] == "unanswered" and up["tag"] == cases["a-1"] != both["tag"]
    assert rest["event"] == "updated" and rest["tag"] == both["tag"] and rest["title"] == "Alarm a-2"


async def test_cases_paged_apart_that_climb_together_leave_no_old_page() -> None:
    s = await _svc({"batch": "0s"})
    await deliver(s, alert("opened", "a-1", "ent_1"), alert("opened", "a-2", "ent_2"))
    s.page(after(minutes=6))
    first, second, up, *gone = pages(s)
    assert up["count"] == 2 and up["tag"] not in (first["tag"], second["tag"])
    assert {p["tag"] for p in gone} == {first["tag"], second["tag"]} and all(p["withdraw"] and p["quiet"] for p in gone)


async def test_after_a_restart_the_backlog_is_read_before_anyone_is_rung() -> None:
    s = await _svc()
    await deliver(s, alert("opened", "a-1"))
    s.db.execute("UPDATE dispatch_pages SET next_at = ?", ((now() - timedelta(minutes=8)).isoformat(),))
    again = DispatchService(s.cfg, s.db, MemoryBus("dispatch", "lake"))
    again._catching_up = True  # as start() leaves it
    assert again.page() == 0
    await again.connect()
    again._catching_up = False  # as the pager does once every consumer is subscribed
    assert again.page() == 0
    await deliver(again, alert("closed", "a-1"))
    again.page(after(minutes=1))
    assert [p["event"] for p in pages(again)] == ["requested", "cleared"]
    await again.outbox.stop()


async def test_two_rules_of_one_name_both_page() -> None:
    ask, late = (r | {"name": "commands", "to": "owner"} for r in PAGING["events"])
    s = await _svc({"events": [ask, late | {"match": "control.*.command.late"}]})
    await deliver(s, command("requested", None), command("late", None))  # the same command, and nobody answered yet
    assert [p["title"] for p in pages(s)] == ["Approve boiler.reset", "Not approved in time: boiler.reset"]
    await deliver(s, command("approved", None, by="sue"))  # ends the page that asked, and not the other's
    rows = s.db.query("SELECT state FROM dispatch_pages ORDER BY created, id")
    assert [r["state"] for r in rows] == ["answered", "sent"]


async def test_two_rules_of_one_name_can_read_one_subject() -> None:
    ask = PAGING["events"][0] | {"answered_by": []}
    stuck = ask | {"when": {"data.state": "stuck"}, "title": "Stuck: {data[action]}"}
    s = await _svc({"events": [ask, stuck]})
    await deliver(s, command("requested", None, state="stuck"), command("requested", None, command_id="cmd_2"))
    assert [p["title"] for p in pages(s)] == ["Stuck: boiler.reset", "Approve boiler.reset"]


async def test_a_page_rule_that_just_changed_still_hears_its_old_consumer() -> None:
    s = await _svc({"events": [PAGING["events"][0]]})
    s.cfg.paging.events[0] = s.cfg.paging.events[0].model_copy(update={"answered_by": []})  # type: ignore[union-attr]
    await deliver(s, command("requested", None))
    assert len(pages(s)) == 1


# -- quiet pages ------------------------------------------------------------------------------------------------------
OPENED = {
    "name": "door-opened",
    "match": "ha.*.state.changed",
    "when": {"data.component": "door", "data.old_state.state": "off", "data.new_state.state": "on"},
    "to": "on-call",
    "quiet": True,
    "title": "{data[new_state][attributes][friendly_name]} opened",
    "message": "At {site}, {time}",
}


def door(old: str | None, new: str, ago: float = 0, name: str = "Front Door") -> Envelope:
    data = {
        "entity_id": "binary_sensor.front_door",
        "component": "door",
        "old_state": {"state": old} if old else None,
        "new_state": {"state": new, "attributes": {"friendly_name": name}},
    }
    at = now() - timedelta(minutes=ago)
    source = Source(service="home-assistant", site="lake")
    return Envelope(source=source, kind="ha.state.changed", data=data, entities=["ent_DOOR"], time=at)


async def test_a_quiet_page_goes_once_without_a_case() -> None:
    s = await _svc({"events": [OPENED]})
    await deliver(s, door("off", "on"), door("off", "on", name="Bedroom Door"))
    s.page()
    s.page(after(hours=1))  # nobody is asked to answer it, so it doesn't climb
    first, second = pages(s)
    assert (first["title"], second["title"]) == ("Front Door opened", "Bedroom Door opened")
    assert first["message"].startswith("At lake, ") and first["tag"] != second["tag"]
    assert (first["quiet"], first["final"], first["withdraw"], first["about"]) == (True, True, False, "triage")
    assert "case_id" not in first and not s.cases()


async def test_only_a_real_change_is_a_quiet_page() -> None:
    s = await _svc({"events": [OPENED]})
    await deliver(s, door("on", "on"), door("off", "unavailable"), door("unavailable", "on"), door(None, "on"), door("on", "off"))
    s.page(after(minutes=1))
    assert pages(s) == []


async def test_a_quiet_page_about_old_news_isnt_sent() -> None:
    s = await _svc({"events": [OPENED]})
    await deliver(s, door("off", "on", ago=11))
    s.page()
    assert pages(s) == []
    s._catching_up = True  # it came in time, but Dispatch stopped before it could send it
    await deliver(s, door("off", "on"))
    s._catching_up = False
    s.page(after(minutes=11))
    assert pages(s) == []


OVERRIDDEN = {"name": "overridden", "match": "control.*.hold.overridden", "person": "data.placed_by", "to": "on-call",
              "title": "{data[by]} lifted your hold"}  # fmt: skip


def overridden(by: str = "adam", **data: Any) -> Envelope:
    return Envelope(source=HELM, kind="control.hold.overridden", entities=["ent_BOILER"], data={"by": by} | data)


async def test_an_event_pages_the_person_it_names_once() -> None:
    s = await _svc({"events": [OVERRIDDEN]})
    await deliver(s, overridden(placed_by="sue"))
    s.page()
    s.page(after(hours=1))
    [p] = pages(s)
    assert (p["to"], p["title"], p["quiet"]) == (["sue"], "adam lifted your hold", False)
    [rule] = [r for r in s.standing_rules() if r.name == "overridden"]
    assert (rule.named, rule.to) == ("data.placed_by", "on-call")


@pytest.mark.parametrize("named", [{}, {"placed_by": "nobody-here"}, {"placed_by": "agent:seer"}, {"placed_by": ["sue"]}])
async def test_an_event_that_names_nobody_here_pages_the_rules_role(named: dict[str, Any]) -> None:
    s = await _svc({"events": [OVERRIDDEN]})
    await deliver(s, overridden(**named))
    s.page()
    [p] = pages(s)
    assert p["to"] == s.on_call("on-call").people and p["role"] == "on-call"


def test_a_rule_that_pages_a_named_person_says_who_else() -> None:
    with pytest.raises(ValueError, match="needs a `to`"):
        PagingConfig.model_validate({"events": [OVERRIDDEN | {"to": None}]})


@pytest.mark.parametrize("bad", [{"to": None}, {"mark": "x"}, {"answered_by": ["ha.*.state.changed"]}])
def test_a_quiet_rule_has_nothing_to_answer(bad: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="quiet"):
        PagingConfig.model_validate({"events": [OPENED | bad]})


def rounds(*steps: dict[str, Any]) -> dict[str, Any]:
    """An alarm's process: triage, then ``steps``."""
    return {"processes": {"alarm": {"close_on": ["cleared"], "steps": [{"name": "triage", "role": "on-call"}, *steps]}}}


async def step_of(s: DispatchService, case_id: str) -> str:
    [t] = [t for t in s.case_detail(case_id)["tasks"] if t["state"] in ("ready", "claimed")]
    return str(t["id"])


async def test_a_step_after_one_that_was_handed_on_is_told_to_whoever_has_it() -> None:
    s = await _svc(**rounds({"name": "check"}, {"name": "report", "title": "Write it up"}))
    await deliver(s, alert("opened", "a-1"))
    [case] = s.cases()
    await s.accept(case.id, "adam")
    check = await step_of(s, case.id)
    assert len(pages(s)) == 1  # accepting gave him the step, so he knows
    await s.handoff(check, "adam", person="kate")
    await s.claim(check, "kate")
    before = len(pages(s))
    await s.complete(check, "kate")
    s.page(after(minutes=1))
    [p] = pages(s)[before:]
    assert p["to"] == ["adam"] and p["reason"] == "new" and p["title"] == "For you: Write it up"
    assert p["message"].startswith("Alarm a-1. At hewie since ") and p["case_id"] == case.id
    s.sweep(after(hours=1))
    assert len(pages(s)) == before + 1  # once: it is already theirs


async def test_a_step_after_an_agents_brief_is_told_to_whoever_accepted() -> None:
    s = await _svc(**rounds({"name": "brief", "agent": "seer"}, {"name": "respond"}))
    await deliver(s, alert("opened", "a-1"))
    [case] = s.cases()
    await s.accept(case.id, "adam")
    await s.complete(await step_of(s, case.id), "agent:seer")
    s.page(after(minutes=1))
    assert [p["to"] for p in pages(s)[1:]] == [["adam"]]


async def test_a_step_that_names_a_person_is_told_to_them_and_an_agents_is_not() -> None:
    s = await _svc(**rounds({"name": "sign", "person": "sue"}, {"name": "file", "person": "agent:seer"}))
    await deliver(s, alert("opened", "a-1"))
    [case] = s.cases()
    await s.accept(case.id, "adam")
    assert [p["to"] for p in pages(s)[1:]] == [["sue"]]
    await s.complete(await step_of(s, case.id), "sue")
    s.page(after(minutes=1))
    assert [(p["to"], p["withdraw"]) for p in pages(s)[1:]] == [(["sue"], False), (["sue"], True)]


async def test_your_own_next_step_rings_nobody() -> None:
    s = await _svc(**rounds({"name": "check"}, {"name": "report"}))
    await deliver(s, alert("opened", "a-1"))
    [case] = s.cases()
    await s.accept(case.id, "adam")
    await s.complete(await step_of(s, case.id), "adam")
    s.page(after(minutes=1))
    assert len(pages(s)) == 1


async def briefed(s: DispatchService, *ids: str) -> list[str]:
    """Alarms that adam accepted and Seer briefed, so that a step of each opens as his. Their cases."""
    await deliver(s, *(alert("opened", i) for i in ids))
    cases = [c.id for c in s.cases()]
    for c in cases:
        await s.accept(c, "adam")
    for c in cases:
        await s.complete(await step_of(s, c), "agent:seer")
    return cases


BRIEFED = rounds({"name": "brief", "agent": "seer"}, {"name": "respond"})


async def test_each_of_your_steps_has_a_page_that_opens_its_case() -> None:
    s = await _svc(**BRIEFED)
    cases = await briefed(s, "a-1", "a-2")
    await deliver(s, alert("opened", "a-3"))
    s.page(after(minutes=1))
    mine = [p for p in pages(s) if p["title"].startswith("For you")]
    assert sorted(p["case_id"] for p in mine) == sorted(cases) and {p["about"] for p in mine} == {"case"}
    assert [p["title"] for p in pages(s)][-1] == "Alarm a-3"  # the new alarm isn't counted with them


@pytest.mark.parametrize("does", ["release", "clear", "claim"])
async def test_a_page_about_your_step_that_has_not_gone_out_never_does(does: str) -> None:
    s = await _svc(**BRIEFED)
    late = alert("opened", "a-1")
    late.time = now() - timedelta(hours=2)  # its link was down, so what it opens waits for ``settle``
    late.sent = late.time
    await deliver(s, late)
    [case] = s.cases()
    await s.accept(case.id, "adam")
    await s.complete(await step_of(s, case.id), "agent:seer")
    before = len(pages(s))
    step = await step_of(s, case.id)
    if does == "release":
        s.cfg.on_call.rotas["on-call"][0].people = ["kate"]  # who hears that it is theirs to take now (#188)
        await s.release(step, "adam")
    elif does == "claim":
        await s.claim(step, "adam")
    else:
        await deliver(s, alert("closed", "a-1"))
    s.page(after(minutes=1))
    assert [p["to"] for p in pages(s)[before:]] == ([["kate"]] if does == "release" else [])


async def test_a_later_step_of_an_alarm_that_came_on_time_is_told_at_once() -> None:
    s = await _svc({"settle": "1s"}, **BRIEFED)
    fresh = alert("opened", "a-1")
    fresh.sent = now()
    await deliver(s, fresh)
    [case] = s.cases()
    await s.accept(case.id, "adam")
    await asyncio.sleep(1.1)  # Seer takes longer than ``settle``
    await s.complete(await step_of(s, case.id), "agent:seer")
    assert pages(s)[-1]["title"] == "For you: respond"


async def test_a_refused_page_about_a_step_rings_again_only_while_it_waits_for_them() -> None:
    s = await _svc(**BRIEFED)
    await briefed(s, "a-1")
    page = pages(s)[-1]
    assert page["title"] == "For you: respond" and s.paging
    s.paging.resend("work.page.requested", page)
    s.page(after(minutes=1))
    assert [p["title"] for p in pages(s)][-2:] == ["For you: respond"] * 2
    await s.claim(page["task_id"], "adam")
    s.paging.resend("work.page.requested", page)
    s.page(after(minutes=1))
    assert len([p for p in pages(s) if p["title"].startswith("For you")]) == 2


LATE = rounds({"name": "brief", "agent": "seer"}, {"name": "respond", "sla": "1h"})


def on_phones(s: DispatchService) -> dict[str, dict[str, Any]]:
    """What adam's phone shows after every page so far: a tag's newest page, unless it was taken away."""
    shown: dict[str, dict[str, Any]] = {}
    for p in pages(s):
        if p["event"] == "unrouted" or "adam" not in p["to"]:
            continue
        if p.get("withdraw"):
            shown.pop(p["tag"], None)
        else:
            shown[p["tag"]] = p
    return shown


@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize("how", ["complete", "another", "release", "hand on", "clear", "close"])
async def test_a_page_about_your_step_leaves_the_phone_once_it_isnt_yours_to_do(how: str, late: bool) -> None:
    s = await _svc(**LATE)
    [case] = await briefed(s, "a-1")
    step = await step_of(s, case)
    if late:
        s.sweep(after(hours=2))
        assert on_phones(s)[case]["reason"] == "overdue"
    rang = [p for p in pages(s) if p["event"] == "requested"]
    assert rang[-1]["tag"] == case and rang[-1]["to"] == ["adam"]
    if how in ("complete", "another"):
        await s.complete(step, "adam" if how == "complete" else "sue")
    elif how == "release":
        s.cfg.on_call.rotas["on-call"][0].people = ["kate"]  # who it goes to now (#188)
        await s.release(step, "adam")
    elif how == "hand on":
        await s.handoff(step, "adam", queue="owner")
    elif how == "clear":
        await deliver(s, alert("closed", "a-1"))
    else:
        await s.update_case(case, "sue", close="done")
    s.page(after(seconds=1))
    assert case not in on_phones(s)
    last = [p for p in pages(s) if p["event"] == "updated"][-1]
    assert last["withdraw"] and last["quiet"] and last["final"] and last["to"] == ["adam"]
    n = len(pages(s))
    s.page(after(seconds=2))
    assert len(pages(s)) == n  # once


async def test_a_page_about_your_step_stays_when_you_claim_it() -> None:
    s = await _svc(**BRIEFED)
    [case] = await briefed(s, "a-1")
    step = await step_of(s, case)
    await s.claim(step, "adam")
    s.page(after(seconds=1))
    assert on_phones(s)[case]["title"] == "For you: respond"
    await s.complete(step, "adam")
    s.page(after(seconds=2))
    assert case not in on_phones(s)


async def test_a_page_about_the_next_step_isnt_taken_away_with_the_last_ones() -> None:
    s = await _svc(**rounds({"name": "brief", "agent": "seer"}, {"name": "respond"}, {"name": "check"}))
    [case] = await briefed(s, "a-1")
    await s.complete(await step_of(s, case), "sue")
    s.page(after(seconds=1))
    assert on_phones(s)[case]["title"] == "For you: check"


async def test_your_step_put_in_the_queue_you_are_on_call_for_rings_you_again() -> None:
    s = await _svc(**BRIEFED)
    [case] = await briefed(s, "a-1")
    await s.handoff(await step_of(s, case), "sue", queue="on-call")
    s.page(after(seconds=31))
    assert on_phones(s)[case]["role"] == "on-call"  # its new page came after the old one was taken away


async def test_a_page_about_several_late_steps_drops_the_one_that_is_done() -> None:
    s = await _svc(**LATE)
    first, second = await briefed(s, "a-1", "a-2")
    s.sweep(after(hours=2))
    both = pages(s)[-1]
    assert both["reason"] == "overdue" and both["count"] == 2
    await s.complete(await step_of(s, first), "adam")
    s.page(after(hours=2))
    left = on_phones(s)[both["tag"]]
    assert left["event"] == "updated" and left["quiet"] and left["count"] == 1 and left["case_id"] == second
    await s.complete(await step_of(s, second), "adam")
    s.page(after(hours=2, seconds=1))
    assert on_phones(s) == {}


async def _mine_and_the_queues() -> tuple[DispatchService, str, str, str]:
    """One page to adam about two late steps: his own, and one in the queue he is on call for."""
    s = await _svc(**LATE)
    mine, queues = sorted(await briefed(s, "a-1", "a-2"), key=lambda c: s.case(c).title)
    await s.handoff(await step_of(s, queues), "sue", queue="on-call")
    s.sweep(after(hours=2))
    both = pages(s)[-1]
    assert both["reason"] == "overdue" and both["count"] == 2 and both["to"] == ["adam"]
    return s, mine, queues, both["tag"]


@pytest.mark.parametrize("done", ["mine", "queues", "cleared"])
async def test_a_page_about_your_late_step_and_a_queues_says_which_is_left(done: str) -> None:
    s, mine, queues, tag = await _mine_and_the_queues()
    if done == "cleared":
        await deliver(s, alert("closed", "a-2"))
    else:
        await s.complete(await step_of(s, mine if done == "mine" else queues), "adam")
    s.page(after(hours=2, seconds=1))
    left = on_phones(s)[tag]
    assert left["count"] == 1 and left["case_id"] == (queues if done == "mine" else mine) and left["quiet"]
    if done != "mine":
        await s.complete(await step_of(s, mine), "adam")
        s.page(after(hours=2, seconds=2))
        assert tag not in on_phones(s)


async def test_a_refused_page_that_another_replaced_doesnt_ring_again() -> None:
    s = await _svc({"batch": "0s"})
    await deliver(s, alert("opened", "a-1", "ent_1"), alert("opened", "a-2", "ent_2"))
    first = pages(s)[0]
    s.page(after(minutes=6))
    n = len(pages(s))
    assert s.paging and not s.paging.resend("work.page.requested", first)
    s.page(after(minutes=7))
    assert len(pages(s)) == n


async def test_a_refused_update_doesnt_put_older_words_back() -> None:
    s = await _svc(**LATE)
    [case] = await briefed(s, "a-1")
    s.sweep(after(hours=2))
    late = on_phones(s)[case]
    assert s.paging and not s.paging.resend("work.page.updated", late | {"quiet": True})
    s.page(after(hours=2, seconds=1))
    again = on_phones(s)[case]
    assert again["quiet"] and again["title"] == late["title"] and again["count"] == 1


async def test_a_refused_withdrawal_is_sent_again_when_the_new_page_is_someone_elses() -> None:
    s = await _svc(**BRIEFED)
    [case] = await briefed(s, "a-1")
    await s.handoff(await step_of(s, case), "adam", queue="on-call")
    s.page(after(minutes=1))
    [gone] = [p for p in pages(s) if p.get("withdraw")]
    assert s.paging and not s.paging.resend("work.page.updated", gone)  # adam is on call: the new page is his
    assert s.paging.resend("work.page.updated", gone | {"to": ["kate"]})


async def test_a_refused_page_rings_again_without_the_others_about_its_case() -> None:
    s = await _svc(**BRIEFED)
    await deliver(s, alert("opened", "a-1"))
    s.page()
    [triage] = [p for p in pages(s) if p["event"] == "requested"]
    [case] = s.cases()
    await s.accept(case.id, "adam")
    await s.complete(await step_of(s, case.id), "agent:seer")
    mine = pages(s)[-1]
    assert mine["title"] == "For you: respond" and mine["tag"] == triage["tag"] and s.paging
    s.paging.resend("work.page.requested", triage)
    s.page(after(minutes=1))
    assert pages(s)[-1] == mine


async def test_a_refused_withdrawal_isnt_sent_once_its_place_is_taken() -> None:
    s = await _svc(**rounds({"name": "brief", "agent": "seer"}, {"name": "respond"}, {"name": "check"}))
    [case] = await briefed(s, "a-1")
    await s.complete(await step_of(s, case), "sue")
    [gone] = [p for p in pages(s) if p.get("withdraw")]
    assert s.paging and not s.paging.resend("work.page.updated", gone)
    await s.complete(await step_of(s, case), "sue")
    assert s.paging.resend("work.page.updated", gone)


# -- what a thing is called -------------------------------------------------------------------------------------------
class Names:
    """A stand-in for Lattice that knows one thing's name."""

    def __init__(self, s: DispatchService, status: int = 200, name: str | None = "Boiler 2", wait: float = 0.0) -> None:
        self.asked: list[str] = []

        async def answer(req: httpx.Request) -> httpx.Response:
            self.asked.append(req.url.path)
            await asyncio.sleep(wait)
            return httpx.Response(status, json={"id": "ent_BOILER", "name": name})

        s.lattice = Lattice(LatticeLink(url="http://lattice", timeout=0.05), httpx.MockTransport(answer))


ASK = PAGING["events"][0] | {"message": "{data[action]} on {thing}"}


async def test_a_page_to_approve_a_command_names_the_equipment() -> None:
    s = await _svc({"events": [ASK]})
    names = Names(s)
    await deliver(s, command("requested", None), command("approved", None, state="approved"))
    assert [p["message"] for p in pages(s)] == ["boiler.reset on Boiler 2"]
    assert names.asked == ["/api/ns/home/entities/ent_BOILER"]  # not for the answer, which says nothing


@pytest.mark.parametrize("lattice", [{"status": 404}, {"status": 500}, {"name": None}, {"wait": 5.0}])
async def test_without_a_name_the_page_goes_out_with_the_id(lattice: dict[str, Any]) -> None:
    s = await _svc({"events": [ASK]})
    Names(s, **lattice)
    await deliver(s, command("requested", None))
    assert [p["message"] for p in pages(s)] == ["boiler.reset on ent_BOILER"]


async def test_lattice_isnt_asked_for_a_name_no_page_says() -> None:
    s = await _svc({"events": [ASK | {"message": "{data[reason]}"}]})
    names = Names(s)
    await deliver(s, command("requested", None))
    assert len(pages(s)) == 1 and not names.asked


async def test_a_person_can_have_a_rule_say_the_name() -> None:
    s = await _svc({"events": [PAGING["events"][0]]})
    Names(s)
    await s.change_rule("page:approvals", RuleChange(message="It is for {thing}"), "sue", version=0)
    await deliver(s, command("requested", None))
    assert [p["message"] for p in pages(s)] == ["It is for Boiler 2"]


LEAVES_OUT = PAGING["events"][0] | {"not_to": {"person": "data.requested_by", "unless": {"data.own_approval": True}}}
SHIFT: dict[str, Any] = {"rotas": {"owner": [{"people": ["sue"]}], "on-call": [{"people": ["adam"]}]}}
TWO_OWNERS = {"adam": ["on-call"], "sue": ["owner"], "max": ["owner"]}


@pytest.mark.parametrize(
    ("asked", "roles", "levels", "to"),
    [
        ({"requested_by": "adam"}, TWO_OWNERS, [{"to": "owner"}], ["sue"]),
        ({"requested_by": "sue"}, TWO_OWNERS, [{"to": "owner"}, {"to": "on-call", "after": "5m"}], ["adam"]),  # at once
        ({"requested_by": "sue"}, TWO_OWNERS, [{"to": "owner"}], ["max"]),  # who is off
        ({"requested_by": "sue", "own_approval": True}, TWO_OWNERS, [{"to": "owner"}], ["sue"]),
        ({}, TWO_OWNERS, [{"to": "owner"}], ["sue"]),  # a Helm that doesn't say
    ],
)
async def test_a_page_goes_to_somebody_who_can_answer_it(
    asked: dict[str, Any], roles: dict[str, list[str]], levels: list[dict[str, str]], to: list[str]
) -> None:
    s = await _svc({"events": [LEAVES_OUT], "escalation": {"owner": levels}}, roles=roles, on_call=SHIFT)
    await deliver(s, command("requested", None, **asked))
    [p] = pages(s)
    assert (p["to"], p["title"]) == (to, "Approve boiler.reset")
    s.page(after(hours=1))
    assert all(p["to"] != ["sue"] for p in pages(s)[1:])


async def test_who_cant_answer_hears_that_nobody_else_can() -> None:
    s = await _svc({"events": [LEAVES_OUT]}, on_call=SHIFT)  # sue is the only owner
    await deliver(s, command("requested", None, requested_by="sue"))
    s.page(after(hours=1))
    [p] = pages(s)
    assert (p["to"], p["title"]) == (["sue"], "Nobody else to answer: Approve boiler.reset")
    await deliver(s, command("expired", None, state="expired"))
    [row] = s.db.query("SELECT state FROM dispatch_pages")
    assert row["state"] == "answered"


@pytest.mark.parametrize("bad", [{"to": None}, {"person": "data.by"}])
def test_leaving_somebody_out_needs_a_role_to_page_instead(bad: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="not_to"):
        PageRule(**LEAVES_OUT | bad)
