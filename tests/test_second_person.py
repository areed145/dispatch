"""A second person before something important goes quiet (areed145/relay#748): what waits, who agrees, the tag, and the end."""

from __future__ import annotations

from collections.abc import Awaitable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from dispatch.app import create_app
from dispatch.changes import ProcessChange
from dispatch.config import Config
from dispatch.db import Database, now
from dispatch.errors import WorkError
from dispatch.recipients import RecipientRule
from dispatch.rules import RuleChange
from dispatch.second_person import Asked, WaitingChange, loosens
from dispatch.service import DispatchService
from dispatch.setups import Setup

from .test_recipients import ALARMS, deliver, pages, went_off
from .test_shelf import HOUR, NODE, kinds, later, node

TWO = {"alarms": ["front-*"], "longest": "4h"}
PAGE = {"name": "gas", "match": "sigint.lake.alert.opened", "when": {"data.record": "gas"}, "to": "owner", "title": "Gas"}


async def two(db: Database | None = None, **kw: Any) -> DispatchService:
    return await node(db, **({"second_person": TWO} | kw))


async def asked(change: Awaitable[Any]) -> WaitingChange:
    with pytest.raises(Asked) as e:
        await change
    return e.value.waiting


def shelving(svc: DispatchService, by: str = "adam", **kw: Any) -> Awaitable[Any]:
    given: dict[str, Any] = {"until": now() + HOUR, "reason": "Painting the door"}
    return svc.shelf.shelve("front-door", by, **given | kw)


async def test_a_listed_alarm_rings_until_somebody_else_agrees() -> None:
    svc = await two()
    w = await asked(shelving(svc))
    assert (w.by, w.needs, w.title, w.why) == ("adam", 1, "Shelve front-door", "Painting the door")
    await deliver(svc, went_off("a-1"), went_off("a-1", kind="closed"))
    assert len(svc.cases()) == 1 and svc.shelf.shelved() == []
    with pytest.raises(WorkError, match="somebody else has to agree"):
        await svc.second.agree(w.id, "Adam ")
    with pytest.raises(WorkError, match="isn't a person"):
        await svc.second.agree(w.id, "agent:seer")
    assert (await svc.second.agree(w.id, "sam"))["made"] is True
    [s] = svc.shelf.shelved()
    assert (s.by, s.agreed_by, s.reason, s.until) == ("adam", ["sam"], "Painting the door", w.until)
    await deliver(svc, went_off("a-2"))
    assert len(svc.cases()) == 1 and svc.second.waiting() == []
    await later(svc, HOUR + timedelta(seconds=1))
    assert len(svc.cases()) == 2  # by itself
    assert [d["needs"] for d in await kinds(svc, "work.change.asked", "work.change.agreed")] == [1, 0]
    [shelved] = await kinds(svc, "work.alarm.shelved")
    assert shelved["agreed_by"] == ["sam"]


async def test_one_that_isnt_listed_and_a_site_without_a_list_are_as_before() -> None:
    svc = await two()
    await svc.shelf.shelve("freezer", "adam", until=now() + HOUR, reason="Defrosting")
    plain = await node()
    await shelving(plain)
    assert [(s.alarm, s.agreed_by) for x in (svc, plain) for s in x.shelf.shelved()] == [("freezer", []), ("front-door", [])]
    with pytest.raises(WorkError, match="a person's to decide"):
        await shelving(plain, "agent:seer")
    assert "agreed_by" not in (await kinds(plain, "work.alarm.shelved"))[0]


async def test_what_an_agent_asks_for_takes_two_people() -> None:
    svc = await two()
    w = await asked(shelving(svc, "agent:seer"))
    assert w.needs == 2
    assert (await svc.second.agree(w.id, "adam"))["made"] is False and svc.shelf.shelved() == []
    with pytest.raises(WorkError, match="already"):
        await svc.second.agree(w.id, "adam")
    await svc.second.agree(w.id, "sam")
    assert svc.shelf.shelved()[0].agreed_by == ["adam", "sam"]


async def test_it_says_why_and_is_no_longer_than_the_list_allows() -> None:
    svc = await two(shelving={"longest": "24h"})
    with pytest.raises(WorkError, match="why it is shelved"):
        await shelving(svc, reason=" ")
    with pytest.raises(WorkError, match="4h at most"):
        await shelving(svc, until=now() + 5 * HOUR)
    w = await asked(shelving(svc))
    assert (await asked(shelving(svc, until=w.until))).id != ""
    with pytest.raises(WorkError, match="adam asked"):
        await shelving(svc, "sam")
    assert len(svc.second.waiting()) == 1


async def test_a_case_with_a_listed_alarm_waits_and_so_does_its_repair() -> None:
    svc = await two()
    await deliver(svc, went_off("a-1"))
    [case] = svc.cases()
    w = await asked(svc.shelf.shelve_case(case.id, "adam", until=now() + HOUR, reason="Known"))
    assert w.alarms[0]["id"] == "front-door" and svc.shelf.aside(case) is None
    await svc.second.agree(w.id, "sam")
    assert svc.shelf.aside(case) is not None
    due = now() + timedelta(days=10)
    w = await asked(svc.shelf.defer(case.id, "adam", due=due, reason="The part comes in ten days"))
    assert svc.shelf.deferrals() == []
    await svc.second.agree(w.id, "sam")
    [d] = svc.shelf.deferrals()
    assert d.agreed_by == ["sam"] and d.due == due.replace(microsecond=due.microsecond // 1000 * 1000)
    with pytest.raises(WorkError, match="say override, and why"):
        await svc.shelf.resume(case.id, "sam")
    await svc.shelf.resume(case.id, "sam", override=True, why="It came today")
    assert svc.shelf.deferrals() == []
    assert any("It came today" in p["message"] and p["to"] == ["adam"] for p in await pages(svc))


async def test_who_asked_ends_it_and_anybody_else_says_why() -> None:
    svc = await two()
    for by, more in (("adam", {}), ("sam", {"override": True, "why": "Gas smell"})):
        w = await asked(shelving(svc))
        await svc.second.agree(w.id, "sam")
        [s] = svc.shelf.shelved()
        with pytest.raises(WorkError, match="adam did this"):
            await svc.shelf.take_back(s.id, "sam", why="No override")
        await svc.shelf.take_back(s.id, by, **more)  # type: ignore[arg-type]
        assert svc.shelf.shelved() == []
    told = [p for p in await pages(svc) if p["to"] == ["adam"]]
    assert len(told) == 1 and "Gas smell" in told[0]["message"]


async def test_it_is_turned_down_taken_back_or_lapses(tmp_path: Path) -> None:
    svc = await two(Database(f"sqlite:///{tmp_path}/d.db"))
    w = await asked(shelving(svc))
    with pytest.raises(WorkError, match="say why"):
        await svc.second.turn_down(w.id, "sam")
    await svc.second.turn_down(w.id, "sam", "Not while we load")
    with pytest.raises(LookupError):
        await svc.second.agree(w.id, "sam")
    await svc.second.turn_down((await asked(shelving(svc))).id, "adam")
    await asked(shelving(svc))
    await later(svc, 2 * HOUR)
    assert svc.second.own() == [] and svc.shelf.shelved() == []
    found = await kinds(svc, "work.change.turned_down", "work.change.withdrawn", "work.change.lapsed")
    assert [x.get("answer") for x in found] == ["Not while we load", None, None]


async def test_the_role_on_the_list_agrees_and_is_paged() -> None:
    svc = await two(second_person=TWO | {"role": "owner"}, roles={"adam": ["on-call"], "sam": ["owner"], "kit": ["ops"]})
    w = await asked(shelving(svc))
    svc.page()
    [page] = await pages(svc)
    assert page["to"] == ["sam"] and page["title"] == "Agree? Shelve front-door"
    with pytest.raises(WorkError, match="only whoever is owner"):
        await svc.second.agree(w.id, "kit")
    await svc.second.agree(w.id, "sam", setup=False)
    assert svc.shelf.shelved()


async def test_a_listed_rule_is_off_for_a_while_and_comes_back() -> None:
    svc = await two(second_person=TWO | {"rules": ["page:gas"]}, paging=NODE["paging"] | {"events": [PAGE]})
    rule = svc.standing_rule("page:gas")
    assert rule.second_person and rule.weakened is None
    dry = await svc.change_rule("page:gas", RuleChange(on=False), "adam", version=0, dry_run=True)
    assert any("two people" in x for x in dry.warnings) and svc.second.waiting() == []
    await svc.change_rule("page:gas", RuleChange(title="Gas!"), "adam", version=0)  # new words wait for nobody
    off = RuleChange(on=False, title="Gas!")
    w = await asked(svc.change_rule("page:gas", off, "adam", version=1, why="Calibrating"))
    assert svc.standing_rule("page:gas").on and w.until and w.until - now() > 3.9 * HOUR
    await svc.second.agree(w.id, "sam")
    now_ = svc.standing_rule("page:gas")
    assert not now_.on and now_.weakened and (now_.weakened.by, now_.weakened.agreed_by) == ("adam", ["sam"])
    with pytest.raises(WorkError, match="override"):
        await svc.restore_rule("page:gas", "sam", version=now_.version)
    await later(svc, 5 * HOUR)
    back = svc.standing_rule("page:gas")
    assert back.on and back.title == "Gas!" and back.weakened is None and back.by == "sla"
    with pytest.raises(WorkError, match="a person's to decide|is an agent"):
        await svc.change_rule("page:gas", RuleChange(title="Mine"), "agent:seer", version=back.version)


async def test_it_is_off_for_longer_only_when_it_is_agreed_again() -> None:
    svc = await two(second_person={"rules": ["page:gas"]}, paging=NODE["paging"] | {"events": [PAGE]})
    off = RuleChange(on=False)
    first = await asked(svc.change_rule("page:gas", off, "adam", version=0, why="Calibrating", until=now() + HOUR))
    await svc.second.agree(first.id, "sam")
    w = await asked(svc.change_rule("page:gas", off, "adam", version=1, why="Still at it", until=now() + 3 * HOUR))
    await svc.second.agree(w.id, "sam")
    tag = svc.standing_rule("page:gas").weakened
    assert tag and tag.why == "Still at it" and tag.until == w.until
    await later(svc, 4 * HOUR)
    assert svc.standing_rule("page:gas").on and svc.standing_rule("page:gas").change is None


async def test_the_trigger_of_listed_alarms_goes_along() -> None:
    svc = await two()
    w = await asked(svc.change_rule("trigger:sigint-alarms", RuleChange(on=False), "adam", version=0, why="Noise"))
    await deliver(svc, went_off("a-1"))
    assert len(svc.cases()) == 1
    await svc.second.agree(w.id, "sam")
    await deliver(svc, went_off("a-2"))
    assert len(svc.cases()) == 1


async def test_who_hears_about_a_listed_alarm() -> None:
    svc = await two()
    loud = RecipientRule(trigger="sigint-alarms", to="ops")
    plan = await svc.set_recipient("front-door", loud, "adam")  # nobody had said, and it still rings
    hush = loud.model_copy(update={"quiet": True})
    w = await asked(svc.set_recipient("front-door", hush, "adam", version=plan.version, why="Painting"))
    await svc.second.agree(w.id, "sam")
    assert svc.recipient("front-door").rule.quiet
    await later(svc, 5 * HOUR)
    assert svc.recipient("front-door").rule == loud
    version = svc.recipient("front-door").version
    w = await asked(svc.remove_recipient("front-door", "adam", version=version, why="Ops is gone"))
    await svc.second.agree(w.id, "sam")
    with pytest.raises(LookupError):
        svc.recipient("front-door")


SETUP = {
    "namespace": "pad", "processes": {"gas": {"close_on": ["cleared"], "steps": [{"name": "go", "role": "ops"}]}},
    "triggers": [ALARMS | {"name": "pad-alarms", "open": "sigint.pad.alert.opened", "close": "sigint.pad.alert.closed",
                           "process": "gas", "triage": False}],
    "second_person": {"alarms": ["gas-high"], "processes": ["gas"]},
}  # fmt: skip


async def test_a_setup_that_takes_it_off_the_list_waits() -> None:
    svc = await node()
    await svc.set_up("pad", Setup.model_validate(SETUP), "adam")
    assert (await svc.set_up("pad", Setup.model_validate(SETUP), "service:deploy")).changed is False
    stricter = SETUP | {"second_person": SETUP["second_person"] | {"rules": ["page:x"]}}  # type: ignore[operator]
    await svc.set_up("pad", Setup.model_validate(stricter), "adam")
    for gone in ({k: v for k, v in stricter.items() if k != "second_person"}, stricter | {"triggers": []}):
        w = await asked(svc.set_up("pad", Setup.model_validate(gone), "service:deploy"))
        assert w.needs == 2 and svc.setup("pad").setup.second_person
        await svc.second.turn_down(w.id, "service:deploy")
    w = await asked(svc.take_down("pad", "adam", why="The pad is closed"))
    assert await asked(svc.shelf.shelve("gas-high", "adam", until=now() + HOUR, reason="x", site="pad"))
    await svc.second.agree(w.id, "sam")
    with pytest.raises(LookupError):
        svc.setup("pad")


def test_what_loosens_a_setup() -> None:
    assert loosens({"triggers": [{"name": "t"}]}, None) == []
    had = {"second_person": {"rules": ["page:*"], "longest": "4h"}, "paging": {"events": [{"name": "a", "match": "x.y.z.w"}]}}
    assert loosens(had, had) == []
    assert len(loosens(had, {"second_person": {"rules": ["page:*"], "longest": "8h"}})) == 2


async def test_the_steps_of_a_listed_process() -> None:
    svc = await node(second_person={"processes": ["alarm"]})
    steps = [s | ({"sla": "3h"} if s["name"] == "triage" else {}) for s in NODE["processes"]["alarm"]["steps"]]
    change = ProcessChange.model_validate({"steps": steps, "stage": "on"})
    w = await asked(svc.change_process("alarm", change, "adam", version=0, why="Too short"))
    await svc.second.agree(w.id, "sam")
    assert svc.processes.get("alarm").describe()["steps"][0]["sla"] == "3h"


def test_over_http() -> None:
    cfg = Config.model_validate(NODE | {"second_person": TWO})
    with TestClient(create_app(cfg, start=False)) as c:
        body = {"by": "adam", "alarm": "front-door", "until": (now() + HOUR).isoformat(), "reason": "Painting"}
        got = c.post("/shelved", json=body)
        assert got.status_code == 202 and got.json()["asked"] is True
        [w] = c.get("/waiting-changes").json()
        assert w["id"] == got.json()["waiting"]["id"] and "args" not in w
        at = f"/waiting-changes/{w['id']}"
        assert c.post(f"{at}/agree", json={"by": "adam"}).status_code == 409
        assert c.post(f"{at}/agree", json={"by": "sam"}).json()["made"] is True
        [s] = c.get("/shelved").json()
        assert s["agreed_by"] == ["sam"]
        assert c.post(f"/shelved/{s['id']}/return", json={"person": "sam"}).status_code == 409
        assert c.post(f"/shelved/{s['id']}/return", json={"person": "sam", "override": True, "why": "x"}).status_code == 200
        assert c.post(f"{at}/agree", json={"by": "sam"}).status_code == 404
