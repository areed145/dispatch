"""An alarm that is still on when a person closes its case is heard of again (#153)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from dispatch.app import create_app
from dispatch.bus import MemoryBus
from dispatch.db import now
from dispatch.errors import WorkError
from dispatch.models import CaseState
from dispatch.service import DispatchService

from .test_recipients import ALARMS, deliver, pages, rule, went_off
from .test_shelf import HOUR, kinds, node

SOON = HOUR + timedelta(seconds=5)
KNOCK_ON: dict[str, Any] = {"root_entity": "ent_ROOT"}


async def closed(svc: DispatchService, **kw: Any) -> str:
    """The case of one alarm, closed by a person while it is on."""
    await deliver(svc, went_off("a-1"))
    [case] = svc.cases()
    await svc.update_case(case.id, "adam", **({"close": "looked at it"} | kw))
    return case.id


def left(svc: DispatchService) -> list[str]:
    return [c.id for c in svc.cases(state=CaseState.OPEN)]


async def test_an_alarm_still_on_after_its_case_was_closed_opens_one_again_and_pages() -> None:
    svc = await node()
    old = await closed(svc)
    svc.page()
    rang = len(await pages(svc))
    assert await svc.still_on.give_back(now() + HOUR / 2) == 0 and left(svc) == []
    assert svc.case_detail(old)["opens_again"]
    assert await svc.still_on.give_back(now() + SOON) == 1
    [new] = left(svc)
    svc.page(now() + timedelta(minutes=1))
    assert new != old and len(await pages(svc)) == rang + 1
    assert "still on after its case was closed" in (await pages(svc))[-1]["message"]
    seen, was = svc.case_detail(new), svc.case_detail(old)
    assert (seen["again_of"], was["again_as"], was["opens_again"]) == (old, new, None)
    assert [e.get("again_of") for e in await kinds(svc, "work.case.opened")] == [None, old]
    assert await svc.still_on.give_back(now() + 3 * HOUR) == 0
    await deliver(svc, went_off("a-1", kind="closed"))  # its close finds the new case
    assert left(svc) == []


async def test_it_goes_on_for_as_long_as_people_close_it() -> None:
    svc = await node()
    last = await closed(svc)
    for _ in range(3):
        assert await svc.still_on.give_back(now() + SOON) == 1
        [new] = left(svc)
        assert svc.case_detail(new)["again_of"] == last
        await svc.update_case(new, "adam", close="again")
        last = new


@pytest.mark.parametrize("how", ["last step", "cancelled", "a message"])
async def test_every_way_a_case_ends_counts(how: str) -> None:
    svc = await node()
    await deliver(svc, went_off("a-1"))
    [case] = svc.cases()
    if how == "last step":
        for _ in range(2):
            [task] = [t for t in svc.case_detail(case.id)["tasks"] if t["state"] in ("ready", "claimed")]
            assert bool(task["still_on"]) == (task["step"] == "respond")  # only finishing that one closes the case
            await svc.complete(task["id"], "adam")
    elif how == "cancelled":
        await svc.update_case(case.id, "adam", cancel="a mistake")
    else:
        await svc.message(case.id, "cleared", actor="adam")
    assert left(svc) == [] and await svc.still_on.give_back(now() + SOON) == 1


async def test_one_that_cleared_meanwhile_opens_nothing() -> None:
    svc = await node()
    old = await closed(svc)
    await deliver(svc, went_off("a-1", kind="closed"))
    assert svc.case_detail(old)["opens_again"] is None
    assert await svc.still_on.give_back(now() + SOON) == 0 and left(svc) == []


async def test_one_that_clears_just_as_its_case_opens_again_closes_that(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = await node()
    await closed(svc)
    hear, failed = svc.hear_again, []

    async def meanwhile(*args: Any, **kw: Any) -> None:
        if not failed:
            failed.append(1)
            raise OSError("not now")
        await deliver(svc, went_off("a-1", kind="closed"))
        await hear(*args, **kw)

    monkeypatch.setattr(svc, "hear_again", meanwhile)
    assert await svc.still_on.give_back(now() + SOON) == 0  # tried again with the next sweep
    assert await svc.still_on.give_back(now() + SOON) == 1
    assert left(svc) == [] and len(svc.cases()) == 2


async def test_it_is_kept_over_a_restart_and_for_a_case_from_before_the_event_was() -> None:
    svc = await node()
    await deliver(svc, went_off("a-1"))
    svc.db.execute("UPDATE dispatch_alerts SET event = NULL")
    [case] = svc.cases()
    await svc.update_case(case.id, "adam", close="looked at it")
    svc = DispatchService(svc.cfg, svc.db, MemoryBus("dispatch", "lake"))
    await svc.connect()
    assert await svc.still_on.give_back(now() + SOON) == 1
    [new] = svc.cases(state=CaseState.OPEN)
    assert (new.title, new.data["alert_id"], new.correlation) == (case.title, "a-1", case.correlation)


async def test_a_root_and_its_knock_ons_open_one_case_again() -> None:
    svc = await node()
    root = went_off("z-root")
    root.entities = ["ent_ROOT"]
    await deliver(svc, root, went_off("a-1", **KNOCK_ON), went_off("a-2", **KNOCK_ON))
    [case] = svc.cases()
    assert [a["id"] for a in svc.case_detail(case.id)["still_on"]["alarms"]] == ["z-root", "a-1", "a-2"]
    await svc.update_case(case.id, "adam", close="the unit runs")
    await deliver(svc, went_off("a-1", kind="closed"))
    assert await svc.still_on.give_back(now() + SOON) == 2
    [new] = left(svc)
    assert [a["id"] for a in svc.case_detail(new)["alerts"]] == ["z-root", "a-2"]


async def test_one_that_is_in_an_open_case_again_is_left_to_that() -> None:
    svc = await node()
    await closed(svc)
    await deliver(svc, went_off("a-1"))
    [new] = svc.cases(state=CaseState.OPEN)
    assert await svc.still_on.give_back(now() + SOON) == 0 and svc.case(new.id).occurrences == 1


async def test_one_that_is_shelved_by_then_waits_on_the_shelf() -> None:
    svc = await node()
    await closed(svc)
    await svc.shelf.shelve("front-door", "adam", until=now() + 2 * HOUR, reason="Painting the door")
    await svc.still_on.give_back(now() + SOON)
    assert left(svc) == [] and [s.on for s in svc.shelf.shelved()] == [1]
    svc.sweep(now() + 2 * SOON)
    assert await svc.shelf.give_back() == 1 and len(left(svc)) == 1


async def test_a_person_can_close_it_for_good_and_says_why() -> None:
    svc = await node()
    old = await closed(svc, stay_closed="The house is shut for the winter")
    seen = svc.case_detail(old)
    assert seen["stay_closed"] == {"by": "adam", "reason": "The house is shut for the winter"} and seen["opens_again"] is None
    [event] = await kinds(svc, "work.case.closed")
    assert event["stay_closed"] == "The house is shut for the winter" and "opens_again" not in event
    assert await svc.still_on.give_back(now() + 9 * HOUR) == 0 and left(svc) == []
    await deliver(svc, went_off("a-1", kind="closed"), went_off("a-2"))  # when it goes off again, that is news
    assert len(left(svc)) == 1


async def test_who_may_not_close_it_for_good() -> None:
    svc = await node(shelving={"never": ["freezer"]})
    await deliver(svc, went_off("a-1"), went_off("b-1", record="freezer"))
    door, freezer = (next(c.id for c in svc.cases() if c.data["record"] == r) for r in ("front-door", "freezer"))
    assert svc.case_detail(door)["still_on"]["may_stay_closed"] and not svc.case_detail(freezer)["still_on"]["may_stay_closed"]
    [step] = svc.case_detail(door)["tasks"]
    for case, by, kw, why in (
        (door, "agent:seer", {"close": "x", "stay_closed": "y"}, "a person's"),
        (door, "adam", {"close": "x", "stay_closed": " "}, "say why"),
        (door, "adam", {"close": "x", "stay_closed": "y" * 501}, "at most"),
        (door, "adam", {"stay_closed": "y"}, "only when this closes it"),
        (freezer, "adam", {"close": "x", "stay_closed": "y"}, "never leaves that alarm alone"),
    ):
        with pytest.raises(WorkError, match=why):
            await svc.update_case(case, by, **kw)
    with pytest.raises(WorkError, match="doesn't close the case"):
        await svc.complete(step["id"], "adam", stay_closed="y")
    assert len(left(svc)) == 2 and svc.task(step["id"]).open


async def test_a_declined_or_merged_case_was_judged_already() -> None:
    svc = await node(triggers=[ALARMS])
    await deliver(svc, went_off("a-1"), went_off("a-2"), went_off("a-3"))
    a, b, c = sorted(svc.cases(), key=lambda x: str(x.data["alert_id"]))
    await svc.decline(a.id, "adam", "the sensor is wrong")
    await svc.merge(b.id, c.id, "adam")
    assert await svc.still_on.give_back(now() + SOON) == 0
    await svc.update_case(c.id, "adam", close="done")  # with the merged one's alarm, which its case holds now
    assert await svc.still_on.give_back(now() + SOON) == 2


@pytest.mark.parametrize("trigger", [{"again": None}, {"close": None}])
async def test_a_trigger_that_never_opens_one_again(trigger: dict[str, Any]) -> None:
    svc = await node(triggers=[ALARMS | {"triage": False} | trigger])
    await deliver(svc, went_off("a-1"))
    [case] = svc.cases()
    assert svc.case_detail(case.id)["still_on"]["again_after_s"] is None
    await svc.update_case(case.id, "adam", close="done")
    assert await svc.still_on.give_back(now() + 99 * HOUR) == 0


async def test_the_site_says_after_how_long() -> None:
    svc = await node(triggers=[ALARMS | {"triage": False, "again": "20m"}])
    await deliver(svc, went_off("a-1"))
    [case] = svc.cases()
    assert svc.case_detail(case.id)["still_on"]["again_after_s"] == 1200
    with pytest.raises(ValueError, match="longer than zero"):
        await node(triggers=[ALARMS | {"again": "0s"}])


async def test_the_api_says_what_is_still_on_and_takes_the_reason() -> None:
    svc = await node()
    await deliver(svc, went_off("a-1"))
    with TestClient(create_app(svc.cfg, svc, start=False)) as http:
        [case] = http.get("/cases").json()
        assert [a["alarm"] for a in http.get(f"/cases/{case['id']}").json()["still_on"]["alarms"]] == ["front-door"]
        for _ in range(2):
            [task] = [t for t in http.get("/work?for=adam").json() if t["state"] == "ready"]
            body = {"by": "adam"} | ({"stay_closed": "Shut for the winter"} if task["still_on"] else {})
            assert http.post(f"/tasks/{task['id']}/complete", json=body).status_code == 200
        assert http.get(f"/cases/{case['id']}").json()["stay_closed"]["reason"] == "Shut for the winter"


@pytest.mark.parametrize("how", ["for good", "declined"])
async def test_a_later_case_that_was_judged_ends_the_wait_an_earlier_one_began(how: str) -> None:
    svc = await node(triggers=[ALARMS])
    await closed(svc)
    await deliver(svc, went_off("a-1"))  # the source says it once more
    [new] = left(svc)
    if how == "declined":
        await svc.decline(new, "adam", "the sensor is wrong")
    else:
        await svc.update_case(new, "adam", close="done", stay_closed="We moved out")
    assert await svc.still_on.give_back(now() + SOON) == 0 and left(svc) == []


async def test_one_that_goes_to_a_quiet_page_by_then_is_still_said() -> None:
    svc = await node()
    env = went_off("a-1")
    env.time = env.sent = now() - HOUR
    await deliver(svc, env)
    [case] = svc.cases()
    await svc.update_case(case.id, "adam", close="looked at it")
    await svc.set_recipient("front-door", rule(quiet=True), "adam")
    before = len(await pages(svc))
    await svc.still_on.give_back(now() + SOON)
    svc.page(now() + timedelta(minutes=1))
    told = await pages(svc)
    assert left(svc) == [] and len(told) == before + 1 and told[-1]["quiet"]


@pytest.mark.parametrize("gone", ["missing", "off"])
async def test_it_waits_for_a_trigger_that_is_away(gone: str, monkeypatch: pytest.MonkeyPatch) -> None:
    svc = await node()
    await closed(svc)
    with monkeypatch.context() as m:
        if gone == "missing":
            m.setattr(svc, "triggers", [])
        else:
            m.setattr(svc, "is_off", lambda kind, name: True)
        assert await svc.still_on.give_back(now() + SOON) == 0 and left(svc) == []
    assert await svc.still_on.give_back(now() + SOON) == 1 and len(left(svc)) == 1


async def test_a_new_alarm_after_a_closed_case_is_not_called_the_old_one() -> None:
    svc = await node(triggers=[ALARMS | {"triage": False, "close": None, "feedback": None, "key": ["data.record"]}])
    await closed(svc)
    await deliver(svc, went_off("a-2"))
    [new] = left(svc)
    svc.page(now() + timedelta(minutes=1))
    assert svc.case_detail(new)["again_of"] is None and "still on" not in (await pages(svc))[-1]["message"]


async def test_one_that_clears_while_it_cannot_open_yet_stays_over(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = await node()
    await closed(svc)

    async def fails(*args: Any, **kw: Any) -> None:
        await deliver(svc, went_off("a-1", kind="closed"))
        raise OSError("not now")

    with monkeypatch.context() as m:
        m.setattr(svc, "hear_again", fails)
        assert await svc.still_on.give_back(now() + SOON) == 0
    svc.sweep(now() + SOON)  # past the time a close is held for
    assert await svc.still_on.give_back(now() + SOON) == 0 and left(svc) == []


async def test_it_promises_nothing_for_an_alert_whose_event_was_not_kept() -> None:
    svc = await node()
    await deliver(svc, went_off("a-1"))
    svc.db.execute("UPDATE dispatch_alerts SET event = NULL, joined = 'merged'")
    [case] = svc.cases()
    assert svc.case_detail(case.id)["still_on"]["again_after_s"] is None
