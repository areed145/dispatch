"""A case isn't over until what it took down is back (areed145/relay#578)."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from textual.widgets import Input

from dispatch.app import create_app
from dispatch.db import dumps, now
from dispatch.errors import WorkError
from dispatch.lattice import Lattice, LatticeLink
from dispatch.models import CaseState
from dispatch.service import DispatchService
from dispatch.sigint import Sigint, SigintDown, SigintLink
from dispatch.tui import Ask, DispatchConsole, Server

from .test_recipients import ALARMS, deliver, pages, went_off
from .test_shelf import kinds
from .test_shelf import node as _node
from .test_tui import pick, settle, shown

MIN = timedelta(minutes=1)
WELLS = ["W-1", "W-2", "W-3", "W-4", "W-5"]
BACK = ALARMS | {"triage": False, "back_for": "15m", "impact": {"depth": 6}}


class Field:
    """A pad with five wells: what Sigint says of each now, and Lattice of what the pad reaches."""

    def __init__(self) -> None:
        self.down: dict[str, str] = {}  # and how: down or silent
        self.before: set[str] = set()
        self.says = 200
        self.watched = {"ent_PAD", *WELLS}
        self.asked: list[dict[str, Any]] = []

    def sigint(self, req: httpx.Request) -> httpx.Response:
        asked = json.loads(req.content)
        self.asked.append(asked)
        if self.says != 200:
            return httpx.Response(self.says)
        things = [
            {"entity": e, "name": e.lower(), "state": self.down.get(e, "fine"), "before": e in self.before}
            for e in asked["entities"]
            if e in self.watched
        ]
        return httpx.Response(200, json={"things": things, "unwatched": []})

    def lattice(self, req: httpx.Request) -> httpx.Response:
        if not req.url.path.endswith("/impact"):
            return httpx.Response(404, json={"error": "no such thing"})
        rows = [{"id": w, "name": w.lower(), "kind": "well", "depth": 1} for w in WELLS]
        return httpx.Response(200, json={"entities": rows if "ent_PAD" in req.url.path else []})


@pytest.fixture
def field() -> Field:
    return Field()


async def node(field: Field, trigger: dict[str, Any] | None = None, **kw: Any) -> DispatchService:
    svc = await _node(triggers=[BACK | (trigger or {})], sigint={"url": "http://sigint"}, **kw)
    svc.sigint = Sigint(SigintLink(url="http://sigint"), httpx.MockTransport(field.sigint))
    svc.lattice = Lattice(LatticeLink(url="http://lattice"), httpx.MockTransport(field.lattice))
    return svc


def alarm(i: str = "pad", kind: str = "opened", about: str = "ent_PAD", **data: Any) -> Any:
    env = went_off(i, kind=kind, record=f"r-{i}", **data)
    env.entities = [about]
    return env


async def dip(svc: DispatchService, field: Field, *down: str) -> str:
    """The power dips over the pad, and comes back. Its wells stay shut."""
    await deliver(svc, alarm())
    field.down = dict.fromkeys(down, "down")
    await svc.recovery.look()
    await deliver(svc, alarm(kind="closed"))
    [case] = svc.cases()
    return case.id


def is_open(svc: DispatchService, case_id: str) -> bool:
    return svc.case(case_id).state is CaseState.OPEN


async def test_a_case_stays_open_until_the_last_well_is_back(field: Field) -> None:
    svc = await node(field)
    case = await dip(svc, field, *WELLS)
    assert is_open(svc, case)
    seen = svc.case_detail(case)["recovery"]
    assert (seen["of"], seen["back"], seen["waiting"], seen["closes"]) == (5, 0, True, None)
    field.down = {"W-5": "down"}
    assert await svc.recovery.look(now() + 60 * MIN) == 0
    seen = svc.case_detail(case)["recovery"]
    assert (seen["back"], [m["name"] for m in seen["missing"]]) == (4, ["w-5"])
    field.down = {}
    assert await svc.recovery.look(now() + 70 * MIN) == 0 and svc.case_detail(case)["recovery"]["closes"]
    assert await svc.recovery.look(now() + 80 * MIN) == 0
    assert await svc.recovery.look(now() + 86 * MIN) == 1
    done = svc.case(case)
    assert (done.state, done.outcome) == (CaseState.CLOSED, "cleared") and svc.case_detail(case)["recovery"] is None
    assert [e["message"] for e in await kinds(svc, "work.case.message")] == ["cleared"]  # said once


async def test_an_alarm_of_what_it_waits_for_joins_it(field: Field) -> None:
    svc = await node(field)
    case = await dip(svc, field, *WELLS)
    await deliver(svc, *(alarm(f"a-{w}", about=w) for w in WELLS))
    assert [c.id for c in svc.cases()] == [case] and svc.case(case).occurrences == 6
    field.down = {}
    await svc.recovery.look(now() + 60 * MIN)
    assert await svc.recovery.look(now() + 80 * MIN) == 0  # their alarms are still on
    await deliver(svc, *(alarm(f"a-{w}", kind="closed", about=w) for w in WELLS))
    assert is_open(svc, case) and await svc.recovery.look(now() + 61 * MIN) == 0
    assert await svc.recovery.look(now() + 80 * MIN) == 1
    await deliver(svc, alarm("later", about="W-1"))  # it is over, so this is news
    assert len(svc.cases()) == 2


async def test_an_alarm_of_what_came_back_only_a_moment_ago_joins_it_too(field: Field) -> None:
    """An alarm with an on-delay is told minutes after the well stopped, when it may flow again already."""
    svc = await node(field)
    case = await dip(svc, field, *WELLS)
    field.down = {"W-2": "down"}
    await svc.recovery.look(now() - 14 * MIN)  # the others came back then
    await deliver(svc, alarm("a-1", about="W-1"))
    assert [c.id for c in svc.cases()] == [case]


async def test_a_case_whose_steps_are_done_doesnt_close_over_a_late_alarm(field: Field) -> None:
    svc = await node(field, {"back_within": "4h"})
    case = await dip(svc, field, *WELLS)
    await finish(svc, case)
    field.down = {}
    await svc.recovery.look(now() - 14 * MIN)
    await deliver(svc, alarm("a-1", about="W-1"))
    assert [c.id for c in svc.cases()] == [case] and svc.case_detail(case)["recovery"]["closes"] is None
    assert await svc.recovery.look(now() + 5 * MIN) == 0 and is_open(svc, case)
    await svc.recovery.look(now() + 241 * MIN)  # nobody is on it, so somebody is asked
    [step] = [t for t in svc.case_detail(case)["tasks"] if t["state"] == "ready"]
    assert step["title"] == "See why an alarm of it is still on"
    await deliver(svc, alarm("a-1", kind="closed", about="W-1"))
    await svc.recovery.look(now() + 242 * MIN)
    assert await svc.recovery.look(now() + 258 * MIN) == 1


async def test_nor_over_one_of_its_own_that_goes_off_again(field: Field) -> None:
    svc = await node(field)
    case = await dip(svc, field, *WELLS)
    await finish(svc, case)
    field.down = {}
    await svc.recovery.look()
    await deliver(svc, alarm())
    assert [c.id for c in svc.cases()] == [case]
    assert await svc.recovery.look(now() + 16 * MIN) == 0 and is_open(svc, case)


async def test_one_that_was_on_when_its_steps_were_done_holds_nothing_until_it_clears(field: Field) -> None:
    svc = await node(field)
    case = await dip(svc, field, *WELLS)
    await deliver(svc, alarm("a-1", about="W-1"))
    await finish(svc, case)
    field.down = {}
    await svc.recovery.look()
    assert svc.case_detail(case)["recovery"]["closes"]
    assert await svc.recovery.look(now() + 16 * MIN) == 1


async def test_an_alarm_of_what_has_been_back_for_long_is_news(field: Field) -> None:
    svc = await node(field)
    await dip(svc, field, *WELLS)
    field.down = {"W-2": "down"}
    await svc.recovery.look(now() - 16 * MIN)
    await deliver(svc, alarm("a-1", about="W-1"))
    assert len(svc.cases()) == 2


async def test_an_alarm_that_never_joins_another_case_doesnt(field: Field) -> None:
    svc = await node(field, {"apart": ["r-gas"]})
    await dip(svc, field, *WELLS)
    await deliver(svc, alarm("gas", about="W-1"), alarm("else", about="W-elsewhere"))
    assert len(svc.cases()) == 3


async def test_one_that_goes_down_late_is_still_seen(field: Field) -> None:
    """A radio brings a well's pressure every ten minutes, so when the pad's alarm clears nothing looks wrong yet."""
    svc = await node(field)
    case = await dip(svc, field)
    assert is_open(svc, case)
    field.down = {"W-2": "silent"}
    await svc.recovery.look(now() + 10 * MIN)
    assert await svc.recovery.look(now() + 60 * MIN) == 0
    assert svc.case_detail(case)["recovery"]["missing"][0]["state"] == "silent"


async def test_what_was_down_before_isnt_waited_for(field: Field) -> None:
    field.before = {"W-3"}
    svc = await node(field)
    case = await dip(svc, field, "W-3")
    assert svc.case_detail(case)["recovery"]["of"] == 0
    await svc.recovery.look(now())
    assert await svc.recovery.look(now() + 16 * MIN) == 1


async def test_a_well_that_is_worked_on_by_now_isnt_waited_for(field: Field) -> None:
    svc = await node(field)
    case = await dip(svc, field, "W-3")
    field.watched.discard("W-3")
    await svc.recovery.look(now())
    assert svc.case_detail(case)["recovery"]["back"] == 1 and await svc.recovery.look(now() + 16 * MIN) == 1


async def test_a_case_with_nothing_else_to_see_closes_at_once(field: Field) -> None:
    field.watched = {"ent_PAD"}
    svc = await node(field)
    assert not is_open(svc, await dip(svc, field))


async def test_nobody_is_paged_while_everything_looks_well(field: Field) -> None:
    svc = await node(field)
    case = await dip(svc, field)
    rang = len(await pages(svc))
    svc.page(now() + 6 * MIN)  # when whoever is next would hear
    assert len(await pages(svc)) == rang
    field.down = {"W-1": "down"}
    await svc.recovery.look()
    svc.page(now() + 7 * MIN)
    assert [p["case_id"] for p in (await pages(svc))[rang:]] == [case]


@pytest.mark.parametrize("silent", [500, 401])
async def test_not_knowing_isnt_being_back(field: Field, silent: int) -> None:
    svc = await node(field)
    case = await dip(svc, field)
    await svc.recovery.look(now())
    field.says = silent
    assert await svc.recovery.look(now() + 60 * MIN) == 0
    seen = svc.case_detail(case)["recovery"]
    assert str(silent) in seen["trouble"] and seen["closes"] is None
    field.says = 200
    assert await svc.recovery.look(now() + 61 * MIN) == 0  # counted afresh
    assert await svc.recovery.look(now() + 77 * MIN) == 1


async def finish(svc: DispatchService, case: str, **kw: Any) -> None:
    for i in range(2):
        [task] = [t for t in svc.case_detail(case)["tasks"] if t["state"] in ("ready", "claimed")]
        await svc.complete(task["id"], "adam", **(kw if i else {}))


async def test_the_last_step_leaves_it_open_until_things_are_back(field: Field) -> None:
    svc = await node(field)
    case = await dip(svc, field, "W-1", "W-2")
    [look] = svc.case_detail(case)["tasks"]
    assert look["not_back"] is None  # another step comes after it
    await finish(svc, case)
    assert is_open(svc, case) and not svc.has_open_step(svc.case(case))
    field.down = {}
    await svc.recovery.look(now())
    assert await svc.recovery.look(now() + 16 * MIN) == 1 and svc.case(case).outcome == "done"


async def test_a_step_opens_when_nobody_is_on_it_and_things_stay_down(field: Field) -> None:
    svc = await node(field, {"back_within": "2h"})
    case = await dip(svc, field, "W-1", "W-2")
    await finish(svc, case)
    await svc.recovery.look(now() + 60 * MIN)
    assert not svc.has_open_step(svc.case(case))
    for _ in range(2):  # once
        await svc.recovery.look(now() + 121 * MIN)
    task = svc.case_detail(case)["tasks"][-1]
    assert (task["title"], task["queue"], task["not_back"]) == ("See why w-1, w-2 aren't back", "ops", ["w-1", "w-2"])
    await svc.complete(task["id"], "adam")
    assert is_open(svc, case)
    field.down = {}
    await svc.recovery.look(now())
    assert await svc.recovery.look(now() + 16 * MIN) == 1


async def test_a_person_closes_it_sooner_and_says_why(field: Field) -> None:
    svc = await node(field)
    case = await dip(svc, field, *WELLS)
    with pytest.raises(WorkError, match="w-1, w-2, w-3 and 2 more aren't back yet"):
        await svc.update_case(case, "adam", close="done")
    with pytest.raises(WorkError, match="say why"):
        await svc.update_case(case, "adam", close="done", close_anyway=" ")
    with pytest.raises(WorkError, match="a person's to say"):
        await svc.update_case(case, "agent:seer", close="done", close_anyway="fine")
    with pytest.raises(WorkError, match="only when this closes it"):
        await svc.update_case(case, "adam", close_anyway="x")
    [task] = svc.case_detail(case)["tasks"]
    with pytest.raises(WorkError, match="doesn't close the case"):
        await svc.complete(task["id"], "adam", close_anyway="x")
    await finish(svc, case, close_anyway="They are shut in for the month")
    kept = svc.case_detail(case)["close_anyway"]
    assert not is_open(svc, case) and (kept["by"], len(kept["missing"])) == ("adam", 5)
    [event] = await kinds(svc, "work.case.closed")
    assert event["close_anyway"] == "They are shut in for the month"


async def test_a_declined_case_waits_for_nothing(field: Field) -> None:
    svc = await node(field, {"triage": True})
    case = await dip(svc, field, "W-1")
    await svc.decline(case, "adam", "the meter is wrong")
    assert not is_open(svc, case) and await svc.recovery.look(now() + 99 * MIN) == 0


async def test_a_merged_case_takes_what_it_waits_for_along(field: Field) -> None:
    svc = await node(field, {"triage": True})
    await deliver(svc, alarm("grid", about="ent_GRID"), alarm())
    grid, pad = sorted(svc.cases(), key=lambda c: c.data["alert_id"])
    await svc.merge(pad.id, grid.id, "adam")
    field.down = {"W-1": "down"}
    await svc.recovery.look()
    await deliver(svc, alarm("grid", kind="closed", about="ent_GRID"), alarm(kind="closed"))
    assert is_open(svc, grid.id) and svc.case_detail(grid.id)["recovery"]["of"] == 1


async def test_it_is_off_unless_the_trigger_asks_and_sigint_is_there(field: Field) -> None:
    svc = await node(field, {"back_for": None})
    assert not is_open(svc, await dip(svc, field, "W-1")) and field.asked == []
    svc = await _node(triggers=[BACK])
    await deliver(svc, alarm(), alarm(kind="closed"))
    assert svc.cases(state=CaseState.OPEN) == [] and "sigint.url isn't set" in svc.health()["detail"]
    for wrong in ({"back_for": "0s"}, {"close": None}):
        with pytest.raises(ValueError, match="back_for"):
            await node(field, wrong)


async def test_over_http(field: Field) -> None:
    svc = await node(field)
    case = await dip(svc, field, "W-1")
    with TestClient(create_app(svc.cfg, svc, start=False)) as http:
        assert http.get(f"/cases/{case}").json()["recovery"]["missing"][0]["id"] == "W-1"
        said = http.patch(f"/cases/{case}", json={"actor": "adam", "close": "done"})
        assert said.status_code == 409 and "w-1 isn't back yet" in said.json()["detail"]
        body = {"actor": "adam", "close": "done", "close_anyway": "Shut in"}
        assert http.patch(f"/cases/{case}", json=body).json()["close_anyway"]["reason"] == "Shut in"


async def test_the_console_names_them_and_asks_why_it_closes(field: Field) -> None:
    svc = await node(field)
    case = await dip(svc, field, "W-1", "W-2")
    server = Server("http://dispatch", None, httpx.ASGITransport(app=create_app(svc.cfg, svc, start=False)))
    app = DispatchConsole(server, person="adam", splash=False, tab="cases")
    async with app.run_test(size=(120, 60)) as p:
        await settle(app, p)
        await pick(app, p, "cases", case)
        assert "0 of 2 back. Not yet: w-1, w-2" in shown(app, "#cases-detail")
        await p.press("e")
        await settle(app, p)
        assert isinstance(app.screen, Ask) and "Not yet: w-1, w-2" in app.screen.about
        at = {f.name: i for i, f in enumerate(app.screen.fields)}
        for name, value in {"close": "done", "close_anyway_because": "Shut in for the month"}.items():
            app.screen.query_one(f"#field-{at[name]}", Input).value = value
        await p.press("enter")
        await settle(app, p)
        assert svc.case_detail(case)["close_anyway"]["reason"] == "Shut in for the month"
        await pick(app, p, "cases", case)
        assert "adam closed it before w-1, w-2 were back: Shut in for the month" in shown(app, "#cases-detail")


async def test_a_page_isnt_held_back_while_sigint_cant_say(field: Field) -> None:
    svc = await node(field, {"back_within": "1h"})
    field.says = 404  # an older one, say
    await deliver(svc, alarm())
    await svc.recovery.look()
    await deliver(svc, alarm(kind="closed"))
    [case] = svc.cases()
    assert not svc.recovery.quiet(case) and is_open(svc, case.id)
    assert svc.recovery.wrong() == []  # it may be a restart
    svc.recovery._down = now() - 11 * MIN
    assert "can't tell whether things are back" in svc.recovery.wrong()[0]
    field.says = 200
    await svc.recovery.look()
    assert svc.recovery.wrong() == []


async def test_one_case_that_sigint_is_slow_about_doesnt_starve_the_others(field: Field) -> None:
    svc = await node(field, {"impact": None})
    await deliver(svc, alarm(), alarm("other", about="W-1"))
    first, other = sorted(svc.cases(), key=lambda c: c.opened)
    real, asked = svc.sigint.recovery, []

    async def slow(entities: list[str], since: Any) -> Any:
        asked.append(entities[0])
        if entities[0] == first.entities[0]:
            raise SigintDown("Sigint did not answer: ReadTimeout")
        return await real(entities, since)

    svc.sigint.recovery = slow  # type: ignore[method-assign]
    await svc.recovery.look()
    assert asked == [first.entities[0]]  # nor would it answer about the other
    detail = [svc.case_detail(c.id)["recovery"]["trouble"] for c in (first, other)]
    assert all("did not answer" in t for t in detail)
    await svc.recovery.look()
    assert asked[1:] == [other.entities[0], first.entities[0]] and svc.case_detail(other.id)["recovery"]["trouble"] is None


async def test_what_nobody_looked_at_for_long_is_counted_afresh(field: Field) -> None:
    svc = await node(field)
    case = await dip(svc, field)
    assert await svc.recovery.look(now() + 120 * MIN) == 0 and is_open(svc, case)
    assert await svc.recovery.look(now() + 134 * MIN) == 0
    assert await svc.recovery.look(now() + 136 * MIN) == 1


async def test_the_last_step_waits_when_nobody_has_looked_yet(field: Field) -> None:
    svc = await node(field)
    await deliver(svc, alarm())
    [case] = svc.cases()
    await finish(svc, case.id)
    assert is_open(svc, case.id)


async def test_a_repair_that_was_put_off_doesnt_close_under_the_person(field: Field) -> None:
    svc = await node(field)
    case = await dip(svc, field)
    await svc.shelf.defer(case, "adam", due=now() + timedelta(days=3), reason="The part is on order")
    await svc.shelf.resume(case, "adam")
    await svc.recovery.look()
    for m in (10, 20, 30):
        await svc.recovery.look(now() + m * MIN)
    assert is_open(svc, case)


async def test_a_new_alarm_on_a_waiting_case_rings(field: Field) -> None:
    svc = await node(field)
    case = await dip(svc, field)
    assert svc.recovery.quiet(svc.case(case))
    svc.db.execute(
        "UPDATE dispatch_cases SET data = ? WHERE id = ?", (dumps(svc.case(case).data | {"_alerts": {"x": "open"}}), case)
    )
    assert not svc.recovery.quiet(svc.case(case))
