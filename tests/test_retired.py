"""A case says when Lattice no longer has what it is about (areed145/relay#381)."""

from __future__ import annotations

import itertools
from datetime import UTC, datetime
from typing import Any

import pytest
from relay import Envelope, Source
from rich.console import Console

from dispatch.bus import MemoryBus
from dispatch.console import case_view, happened
from dispatch.db import dumps
from dispatch.service import DispatchService

from .test_recipients import ALARMS, deliver, went_off
from .test_shelf import node
from .test_sites import pair

GONE_AT = datetime(2026, 12, 27, 6, 0, tzinfo=UTC)
BY_ADAM = {"cause": {"what": "edit", "edit": 7, "by": "adam", "why": "Taken down"}}


SEQ = itertools.count(1)


async def said(svc: DispatchService, what: str, entity: str = "lt-sensor", **data: Any) -> Envelope:
    env = Envelope(
        source=Source(service="lattice", site="lake"),
        kind=f"lattice.entity.{what}",
        entities=[entity],
        time=GONE_AT,
        data={"namespace": "home", "seq": next(SEQ), "id": entity, "name": "Porch sensor", "kind": "device", **data},
    )
    assert isinstance(svc.bus, MemoryBus)
    await svc.bus.deliver(env)
    return env


async def about(svc: DispatchService, *entities: str) -> str:
    return (await svc.start_case("alarm", "Look at the porch", entities=list(entities), actor="adam")).id


def shown(svc: DispatchService, case_id: str) -> str:
    out = Console(width=140, record=True, file=open("/dev/null", "w"))  # noqa: SIM115
    out.print(case_view(svc.case_detail(case_id)))
    return out.export_text()


async def test_an_open_case_says_who_retired_its_thing_and_why() -> None:
    svc = await node()
    ours, other = await about(svc, "lt-porch", "lt-sensor"), await about(svc, "lt-door")
    env = await said(svc, "retired", **BY_ADAM)
    d = svc.case_detail(ours)
    assert d["state"] == "open" and [t["state"] for t in d["tasks"]] == ["ready"]  # for a person to close
    assert d["retired"] == [
        {
            "id": "lt-sensor",
            "name": "Porch sensor",
            "kind": "device",
            "by": "adam",
            "why": "Taken down",
            "at": "2026-12-27T06:00:00Z",
        }
    ]
    [note] = [h for h in d["history"] if h["kind"] == "work.case.message"]
    assert note["data"]["message"] == "retired" and note["data"]["data"] == {
        "entity": "lt-sensor", "name": "Porch sensor", "by": "adam", "reason": "Taken down"}  # fmt: skip
    assert happened(note) == "Porch sensor was retired in Lattice: Taken down"
    assert "Porch sensor was retired in Lattice by adam: Taken down" in shown(svc, ours)
    assert svc.case_detail(other)["retired"] == [] and len(svc.case_detail(other)["history"]) == len(d["history"]) - 1
    await svc.retired.heard(env)  # Relay delivers it again
    assert len(svc.case_detail(ours)["history"]) == len(d["history"])


async def test_one_that_is_back_is_said_too_and_a_new_thing_is_not() -> None:
    svc = await node()
    case = await about(svc, "lt-sensor")
    await said(svc, "minted")
    await said(svc, "minted", returned=True)  # never known to be gone
    assert not [h for h in svc.case_detail(case)["history"] if h["kind"] == "work.case.message"]
    await said(svc, "retired")  # by no person: its source stopped having it
    [gone] = svc.case_detail(case)["retired"]
    assert (gone["by"], gone["why"]) == (None, None)
    await said(svc, "minted", returned=True)
    d = svc.case_detail(case)
    told = [happened(h) for h in d["history"] if h["kind"] == "work.case.message"]
    assert d["retired"] == [] and told == ["Porch sensor was retired in Lattice", "Porch sensor is back in Lattice"]


async def test_a_case_that_opens_afterwards_and_one_that_ended_say_it_too() -> None:
    svc = await node()
    ended = await about(svc, "lt-sensor")
    await svc.update_case(ended, "adam", close="fine")
    before = len(svc.case_detail(ended)["history"])
    await said(svc, "retired", **BY_ADAM)
    late = await about(svc, "lt-sensor")
    assert [x["id"] for c in (ended, late) for x in svc.case_detail(c)["retired"]] == ["lt-sensor"] * 2
    assert len(svc.case_detail(ended)["history"]) == before  # what happened to it was over


async def test_a_thing_one_of_its_alarms_is_about_counts() -> None:
    svc = await node()
    case = await about(svc, "lt-porch")
    svc._add_alert(case, "a-2", "k", "Porch is cold", ["lt-sensor"], "grouped")
    await said(svc, "retired", **BY_ADAM)
    assert [x["id"] for x in svc.case_detail(case)["retired"]] == ["lt-sensor"]


@pytest.mark.parametrize("hears_lattice", [True, False])
@pytest.mark.parametrize("reason", ["retired", "cleared"])
async def test_the_end_of_its_alarm_closes_it_only_while_the_thing_is_there(hears_lattice: bool, reason: str) -> None:
    svc = await node()
    for alert, thing in (("a-1", "lt-sensor"), ("a-2", "lt-door")):
        env = went_off(alert, "front-door")
        env.entities = [thing]
        await deliver(svc, env)
    assert isinstance(svc.bus, MemoryBus)
    if hears_lattice:
        await said(svc, "retired", **BY_ADAM)
    for alert, thing in (("a-1", "lt-sensor"), ("a-2", "lt-door")):
        why = {"alert_id": alert, "reason": reason if alert == "a-1" else "cleared"}
        source = Source(service="sigint", site="lake")
        await deliver(svc, Envelope(source=source, kind="sigint.alert.closed", entities=[thing], data=why))
    gone, there = (next(c for c in svc.cases() if c.data["alert_id"] == a) for a in ("a-1", "a-2"))
    assert there.state == "closed"
    stays = hears_lattice or reason == "retired"  # a site may not hear Lattice, and then Sigint's word has to do
    assert gone.state == ("open" if stays else "closed")
    if stays:
        d = svc.case_detail(gone.id)
        assert [a["state"] for a in d["alerts"]] == ["cleared"]
        assert (await svc.update_case(gone.id, "adam", close="taken down"))["outcome"] == "taken down"


async def test_a_room_whose_sensor_is_gone_waits_for_a_person_too() -> None:
    svc = await node()
    for alert in ("a-1", "a-2"):
        env = went_off(alert, "front-door")
        env.entities = ["lt-room"]
        await deliver(svc, env)
    case = next(c for c in svc.cases() if c.data["alert_id"] == "a-1")
    svc._add_alert(case.id, "a-9", "k", "Door", ["lt-room"], "grouped")
    svc.db.execute("UPDATE dispatch_cases SET data = ? WHERE id = ?",
                   (dumps(case.data | {"_alerts": {"a-1": "open", "a-9": "open"}}), case.id))  # fmt: skip
    case = svc.case(case.id)
    svc._clear_member(case, "a-1", "cleared", {"reason": "retired"}, "trigger:x")
    svc._clear_member(svc.case(case.id), "a-9", "cleared", {"reason": "cleared"}, "trigger:x")  # the last one did clear
    d = svc.case_detail(case.id)
    assert d["state"] == "open" and d["retired"] == []  # the room is there
    assert "an alarm ended because what it watched was retired in Lattice" in [happened(h) for h in d["history"]]


async def test_a_case_that_takes_one_in_waits_for_a_person_too() -> None:
    svc = await node(triggers=[ALARMS | {"triage": True}])
    for alert, thing in (("a-1", "lt-room"), ("a-2", "lt-hall")):
        env = went_off(alert, "front-door")
        env.entities = [thing]
        await deliver(svc, env)
    room, hall = (next(c for c in svc.cases() if c.data["alert_id"] == a) for a in ("a-1", "a-2"))
    source = Source(service="sigint", site="lake")
    await deliver(svc, Envelope(source=source, kind="sigint.alert.closed", data={"alert_id": "a-1", "reason": "retired"}))
    await svc.merge(room.id, hall.id, "adam")
    await deliver(svc, Envelope(source=source, kind="sigint.alert.closed", data={"alert_id": "a-2", "reason": "cleared"}))
    assert svc.case(hall.id).state == "open"


async def test_an_older_word_that_comes_late_changes_nothing() -> None:
    svc = await node()
    case = await about(svc, "lt-sensor")
    gone = await said(svc, "retired", **BY_ADAM)
    await said(svc, "minted", returned=True)
    n = len(svc.case_detail(case)["history"])
    await svc.retired.heard(gone)
    d = svc.case_detail(case)
    assert d["retired"] == [] and len(d["history"]) == n


async def test_a_thing_that_was_merged_goes_by_what_it_is_now() -> None:
    svc = await node()
    case = await about(svc, "lt-sensor")
    await said(svc, "retired", **BY_ADAM)
    await said(svc, "merged", into="lt-b")  # its records came back as part of another
    assert svc.case_detail(case)["retired"] == []
    await said(svc, "merged", "lt-b", into="lt-c")
    await said(svc, "retired", "lt-c", why="x", **BY_ADAM)
    d = svc.case_detail(case)
    assert [x["id"] for x in d["retired"]] == ["lt-c"]
    assert [h["data"]["message"] for h in d["history"] if h["kind"] == "work.case.message"] == ["retired", "returned", "retired"]


async def test_a_node_whose_relay_has_nothing_of_lattices_works_and_tries_again(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = await node()
    assert isinstance(svc.bus, MemoryBus)
    real, tries = svc.bus.consume, []

    async def consume(pattern: str, durable: str, handler: Any) -> None:
        if pattern.startswith("lattice."):
            tries.append(pattern)
            if len(tries) < 3:
                raise LookupError("no stream has it")
        await real(pattern, durable, handler)

    monkeypatch.setattr(svc.bus, "consume", consume)
    svc._heard.pop("dispatch-retired")
    await svc._subscribe()
    assert svc.health()["ok"] and not svc.unheard and svc._deaf_to_lattice
    await svc._subscribe()
    await svc._subscribe()
    assert len(tries) == 3 and not svc._deaf_to_lattice


async def test_the_hub_says_it_of_a_sites_case() -> None:
    async with pair() as p:
        await p.alert()
        [case] = await p.copied()
        await said(p.hub, "retired", "ent_FURNACE", **BY_ADAM)
        assert [x["by"] for x in p.hub.case_detail(case["id"])["retired"]] == ["adam"]
