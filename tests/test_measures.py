"""How well alarms and cases are handled (#113)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import httpx
import pytest
from fastmcp import Client
from relay import Envelope, Source

from dispatch.app import create_app
from dispatch.bus import MemoryBus
from dispatch.config import Config
from dispatch.db import Database, iso, now
from dispatch.decisions import DecisionMade
from dispatch.errors import WorkError
from dispatch.handover import Note
from dispatch.mcp_server import build_server
from dispatch.measures import took
from dispatch.service import DispatchService

COLD: dict[str, Any] = {"close_on": ["cleared"], "steps": [{"name": "triage", "role": "ops", "sla": "1h"}, {"name": "watch"}]}
ALARMS: dict[str, Any] = {
    "name": "alarms", "open": "sigint.*.alert.opened", "close": "sigint.*.alert.closed", "process": "cold", "triage": True,
    "key": ["data.alert_id"], "title": "{data[alert_id]}",
    "priority": {"field": "data.priority", "map": {"high": "high", "low": "low"}},
}  # fmt: skip
PAGING = {"batch": "0s", "escalation": {"ops": [{"to": "ops"}, {"to": "boss", "after": "10m"}]}}


def make(**kw: Any) -> DispatchService:
    raw = {"site": "lake", "store": "memory", "processes": {"cold": COLD}, "triggers": [ALARMS], "paging": PAGING}
    cfg = Config.model_validate(raw | {"roles": {"kate": ["ops"], "sam": ["boss"]}} | kw)
    return DispatchService(cfg, Database("memory"), MemoryBus("dispatch", "lake"))


@pytest.fixture
async def svc() -> DispatchService:
    s = make()
    await s.connect()
    return s


async def alert(svc: DispatchService, name: str, event: str = "opened", priority: str = "high") -> str:
    assert isinstance(svc.bus, MemoryBus)
    data = {"alert_id": name, "priority": priority}
    await svc.bus.deliver(
        Envelope(source=Source(service="sigint", site="lake"), kind=f"sigint.alert.{event}", entities=["ent_A"], data=data)
    )
    return next(c.id for c in svc.cases() if c.title == name)


def earlier(svc: DispatchService, case_id: str, **ago: float) -> None:
    """The case opened, and its page rang, that long before now."""
    t = iso(now() - timedelta(**ago))
    svc.db.execute("UPDATE dispatch_cases SET opened = ? WHERE id = ?", (t, case_id))
    svc.db.execute("UPDATE dispatch_pages SET sent = ? WHERE case_id = ?", (t, case_id))


async def test_each_alarm_is_counted_once_by_what_became_of_it(svc: DispatchService) -> None:
    quick, slow = await alert(svc, "quick"), await alert(svc, "slow", priority="low")
    declined, merged, passed = await alert(svc, "declined"), await alert(svc, "merged"), await alert(svc, "passed")
    earlier(svc, await alert(svc, "waiting"), minutes=30)
    svc.page()
    earlier(svc, quick, minutes=4)
    earlier(svc, slow, minutes=20)
    await svc.accept(quick, "kate")
    await svc.accept(slow, "kate")
    await svc.decline(declined, "kate", "the door was open")
    await svc.merge(merged, quick, "kate")
    await alert(svc, "passed", "closed")
    await svc.start_case("cold", "a person's own", actor="kate")

    m = svc.measures()
    a = m.alarms
    assert (m.site, m.cases, a.opened) == ("lake", 7, 6)
    assert (a.accepted.count, a.declined, a.merged, a.passed, a.waiting) == (2, 1, 1, 1, 1)
    assert a.accepted.median_s == pytest.approx(12 * 60, abs=5) and a.accepted.longest_s == pytest.approx(20 * 60, abs=5)
    assert a.waiting_longest_s == pytest.approx(30 * 60, abs=5)
    assert {p.value: h.opened for p, h in m.by_priority.items()} == {"high": 5, "low": 1}
    assert m.by_priority[svc.case(slow).priority].accepted.count == 1
    # a page is answered by whoever accepts, declines or merges its case, and one whose alarm cleared was never answered
    assert (m.pages.asked, m.pages.answered.count, m.pages.passed, m.pages.waiting) == (7, 4, 1, 2)  # with the own case
    assert m.pages.answered.longest_s == pytest.approx(20 * 60, abs=5)
    assert svc.case(passed).closed


async def test_rings_count_every_level_and_who_heard_most(svc: DispatchService) -> None:
    await alert(svc, "cold")
    svc.page()
    assert svc.measures().pages.rings == 1
    svc.page(now() + timedelta(minutes=11))  # nobody answered, so the next level is rung about the same page
    p = svc.measures().pages
    assert (p.rings, p.asked, p.waiting) == (2, 1, 1)
    assert p.busiest and (p.busiest.person, p.busiest.rings) == ("kate", 1)


async def test_an_answer_counts_from_the_first_ring_also_after_the_step_ran_late(svc: DispatchService) -> None:
    case = await alert(svc, "cold")
    svc.page()
    earlier(svc, case, minutes=76)
    svc.sweep(now() + timedelta(hours=2))  # the first page ends, and another goes out for the late step
    svc.page()
    await svc.accept(case, "kate")
    p = svc.measures().pages
    assert (p.asked, p.answered.count, p.passed) == (1, 1, 0)
    assert p.answered.median_s == pytest.approx(76 * 60, abs=5)


async def test_who_had_a_step_before_it_rang_and_gave_it_up_didnt_answer_the_ring(svc: DispatchService) -> None:
    case = await alert(svc, "cold")
    svc.db.execute("UPDATE dispatch_pages SET sent = NULL, state = 'waiting'")
    task = svc.case_detail(case)["tasks"][0]["id"]
    await svc.claim(task, "kate")
    await svc.release(task, "kate")
    svc.page(now() + timedelta(minutes=1))
    p = svc.measures().pages
    assert (p.asked, p.answered.count, p.waiting) == (1, 0, 1)


async def test_a_page_that_told_someone_about_their_own_step_asks_for_no_answer(svc: DispatchService) -> None:
    case = await alert(svc, "a")
    svc.page()
    await svc.accept(case, "adam")
    task = svc.open_step(svc.case(case))
    assert task and svc.paging
    svc.paging.given(task, svc.case(case), "agent:seer")
    svc.page()
    before = svc.measures().pages
    await svc.complete(task.id, "adam")
    svc.page(now() + timedelta(seconds=1))
    [told] = [p for p in svc.paging.of(svc.case(case)) if p["state"] == "over"]
    after = svc.measures().pages
    assert told["task_id"] == task.id and (after.asked, after.answered) == (before.asked, before.answered)


async def test_a_note_about_an_alarm_that_was_over_already_is_no_ring() -> None:
    svc = make(paging=PAGING | {"escalation": {"ops": [{"to": "ops", "after": "10m"}]}})
    await svc.connect()
    await alert(svc, "blip")
    await alert(svc, "blip", "closed")
    svc.page(now() + timedelta(minutes=1))
    assert svc.db.query("SELECT kind FROM dispatch_events WHERE kind = 'work.page.cleared'")  # the note went out
    p = svc.measures().pages
    assert (p.rings, p.asked, p.passed) == (0, 0, 0)


async def test_a_step_finished_late_while_nothing_watched(svc: DispatchService) -> None:
    case = await alert(svc, "cold")
    svc.db.execute("UPDATE dispatch_tasks SET due = ?", (iso(now() - timedelta(minutes=1)),))
    assert svc.measures().steps_late == 1  # nothing has swept yet
    await svc.accept(case, "kate")
    assert svc.measures().steps_late == 1


async def test_decisions_and_late_steps(svc: DispatchService) -> None:
    case = await alert(svc, "cold")
    earlier(svc, case, minutes=30)
    await svc.accept(case, "kate")
    await svc.decide(case, "kate", DecisionMade(decided="Opened the drain", why="it will freeze"))
    await svc.decide(case, "kate", DecisionMade(decided="Called a plumber", why="it froze"))
    late = await alert(svc, "late")
    svc.sweep(now() + timedelta(hours=2))
    m = svc.measures()
    assert m.decided.count == 1 and m.decided.median_s == pytest.approx(30 * 60, abs=5)  # the first one
    assert (m.steps, m.steps_late, m.undecided) == (2, 1, 0)
    svc.db.execute("UPDATE dispatch_cases SET decision_owed_by = 'kate' WHERE id = ?", (late,))
    assert svc.measures().undecided == 1


async def test_handovers_of_a_shift_and_whether_they_say_anything(svc: DispatchService) -> None:
    case = await alert(svc, "cold")
    await svc.accept(case, "kate")
    draft = (await svc.handovers.draft("kate"))["note"]["summary"]
    same = await svc.handovers.offer("kate", person="sam", note=Note(summary=draft))  # sent on as it was drafted
    await svc.accept(await alert(svc, "later"), "kate")
    await svc.handovers.accept(same.id, "sam")
    said = await svc.handovers.offer("sam", person="kate", note=Note(summary=draft + "\nThe pump is noisy"))
    assert said.written and not same.written
    await svc.handovers.offer("kate", person="sam", note=Note(watch="The sky"))
    h = svc.measures().handovers
    assert (h.offered, h.accepted.count, h.written, h.late) == (3, 1, 2, 0)


async def test_only_the_days_asked_for(svc: DispatchService) -> None:
    earlier(svc, await alert(svc, "old"), days=8)
    assert (svc.measures(7).alarms.opened, svc.measures(9).alarms.opened) == (0, 1)
    assert svc.measures(7).alarms.accepted.median_s is None  # nothing to say, which isn't no time at all
    for days in (0, 91):
        with pytest.raises(WorkError):
            svc.measures(days)


def test_the_median_says_how_many_it_is_of() -> None:
    t = now()
    s = took([(t, t + timedelta(seconds=n)) for n in (10, 20, 90)] + [(t, None)])
    assert (s.count, s.median_s, s.longest_s) == (3, 20, 90)


async def test_over_http_and_mcp(svc: DispatchService) -> None:
    await alert(svc, "cold")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(create_app(svc.cfg, svc)), base_url="http://d") as http:
        got = (await http.get("/api/measures", params={"days": 1})).json()
        assert (await http.get("/api/measures", params={"days": 91})).status_code == 422
    # Conn reads these names
    assert (got["days"], got["alarms"]["waiting"]) == (1, 1)
    assert got["alarms"]["accepted"] == got["decided"] == {"count": 0, "median_s": None, "longest_s": None}
    assert set(got["pages"]) == {"rings", "busiest", "asked", "answered", "passed", "waiting", "unrouted"}
    assert set(got["handovers"]) == {"offered", "accepted", "written", "late"}
    async with Client(build_server(svc)) as mcp:
        told = (await mcp.call_tool("get_measures", {"days": 1})).data["alarms"]
    assert 0 <= got["alarms"].pop("waiting_longest_s") <= told.pop("waiting_longest_s")  # it goes on waiting
    assert told == got["alarms"]
