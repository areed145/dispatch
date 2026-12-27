"""An alarm goes to whoever has the place it is in, asked of Lattice (areed145/relay#343)."""

from __future__ import annotations

import asyncio
import io
from typing import Any

import httpx
import pytest
from rich.console import Console

from dispatch.config import Config
from dispatch.console import case_view
from dispatch.lattice import Lattice, LatticeLink
from dispatch.models import CaseState
from dispatch.service import DispatchService
from dispatch.setups import Running, Setup

from .test_recipients import ALARMS, NODE, deliver, node, rule, went_off

NORTH, SOUTH = "af_element=field/north", "lt-south0"
IDS = {NORTH: "lt-north0", SOUTH: "lt-south0"}
AREAS = {"hierarchy": "routes", "roles": {NORTH: "north-pumper", SOUTH: "south-pumper"}}
FIELD: dict[str, Any] = {
    "triggers": [ALARMS | {"areas": AREAS}],
    "roles": {"adam": ["on-call", "ops"], "nora": ["north-pumper"], "sol": ["south-pumper"], "sam": ["owner"]},
    "paging": {
        "batch": "0s",
        "escalation": {r: [{"to": r}] for r in ("on-call", "north-pumper", "south-pumper")},
    },
    "lattice": {"url": "http://lattice", "namespace": "field"},
}


class Field:
    """A stand-in for Lattice: which place each thing is part of."""

    def __init__(self, svc: DispatchService, **up: str | list[str]) -> None:
        self.up: dict[str, list[str]] = {"lt-north0": ["lt-field"], "lt-south0": ["lt-field"], "lt-field": []}
        self.up |= {f"lt-{k}": [v] if isinstance(v, str) else v for k, v in up.items()}
        self.ids: dict[str, Any] = dict(IDS)
        self.down = False
        self.asked: list[str] = []
        svc.lattice = Lattice(LatticeLink(url="http://lattice", namespace="field"), httpx.MockTransport(self.answer))

    def paths(self, e: str) -> list[list[str]]:
        return [[*p, e] for up in self.up[e] for p in self.paths(up)] or [[e]]

    def answer(self, req: httpx.Request) -> httpx.Response:
        self.asked.append(req.url.path)
        if self.down:
            raise httpx.ConnectError("down")
        if req.url.path == "/api/ns/field/lookup":
            assert req.method == "GET"  # a token that may only read can't POST
            got = self.ids.get(req.url.params["ref"]) or []
            return httpx.Response(200, json={"entities": got if isinstance(got, list) else [got]})
        if req.url.path == "/api/ns/field/hierarchies":
            return httpx.Response(200, json={"hierarchies": [{"name": "equipment"}, {"name": "routes"}]})
        assert req.url.path == "/api/ns/field/hierarchies/routes/path"
        e = req.url.params["ref"]
        if e not in self.up:
            return httpx.Response(404, json={"error": f"{e} names no single entity"})
        return httpx.Response(200, json={"paths": [[{"id": x, "name": x.upper()} for x in p] for p in self.paths(e)]})


def at(entity: str, i: str = "a-1", **data: Any) -> Any:
    env = went_off(i, **data)
    env.entities = [entity]
    return env


def paged(svc: DispatchService, entity: str | None = None) -> list[str]:
    """Who was paged about the open cases, or those about one thing."""
    svc.page()
    assert svc.paging
    return [who for c in svc.cases(entity=entity) for p in svc.paging.of(c) for who in p["paged"]]


def goes_to(svc: DispatchService) -> dict[str, str | None]:
    """Each open case's first entity, and whose queue it waits in."""
    return {c.entities[0]: svc.case_detail(c.id)["tasks"][0]["queue"] for c in svc.cases()}


async def test_an_alarm_goes_to_whoever_has_the_area_it_is_in() -> None:
    svc = await node(**FIELD)
    lattice = Field(svc, w1="lt-north0", w2="lt-south0", pump="lt-w1")
    await deliver(svc, at("lt-w1", "a-1"), at("lt-w2", "a-2"), at("lt-pump", "a-3"))
    assert goes_to(svc) == {"lt-w1": "north-pumper", "lt-w2": "south-pumper", "lt-pump": "north-pumper"}
    assert paged(svc, "lt-w2") == ["sol"]
    [case] = svc.cases(entity="lt-w1")
    assert svc.case_detail(case.id)["area"] == {"id": "lt-north0", "name": "LT-NORTH0", "role": "north-pumper"}

    lattice.up["lt-new"] = ["lt-south0"]  # drilled since: nobody touched Dispatch
    await deliver(svc, at("lt-new", "a-4"))
    assert goes_to(svc)["lt-new"] == "south-pumper"
    assert lattice.asked.count("/api/ns/field/lookup") == 2  # which things the places are is asked once in a while


async def test_the_nearest_area_wins_and_a_thing_can_be_one_itself() -> None:
    areas = {"hierarchy": "routes", "roles": {NORTH: "north-pumper", "lt-w1": "owner"}}
    svc = await node(**FIELD | {"triggers": [ALARMS | {"areas": areas}]})
    Field(svc, w1="lt-north0", pump="lt-w1", w2=["lt-field", "lt-north0"]).ids["lt-w1"] = "lt-w1"
    await deliver(svc, at("lt-pump", "a-1"), at("lt-w2", "a-2"))
    assert goes_to(svc) == {"lt-pump": "owner", "lt-w2": "north-pumper"}


async def test_an_area_that_was_merged_into_another_thing_keeps_its_alarms() -> None:
    svc = await node(**FIELD)
    Field(svc, w2="lt-field").ids[SOUTH] = "lt-field"
    await deliver(svc, at("lt-w2"))
    assert goes_to(svc) == {"lt-w2": "south-pumper"}


@pytest.mark.parametrize(
    ("entity", "why"),
    [
        ("lt-office", "it is in no area"),
        ("lt-unheard", "Lattice says: lt-unheard names no single entity"),
        (None, "the event names no thing"),
    ],
)
async def test_an_alarm_in_no_area_goes_where_the_process_says(entity: str | None, why: str) -> None:
    svc = await node(**FIELD)
    Field(svc, office="lt-field")
    env = at(entity or "")
    env.entities = [entity] if entity else []
    await deliver(svc, env)
    [case] = svc.cases()
    d = svc.case_detail(case.id)
    assert d["tasks"][0]["queue"] == "on-call" and d["area"] == {"why": why}
    assert paged(svc) == ["adam"]


async def test_lattice_not_answering_still_pages_someone() -> None:
    svc = await node(**FIELD)
    lattice = Field(svc, w1="lt-north0")
    lattice.down = True
    await deliver(svc, at("lt-w1", "a-1"), at("lt-w1", "a-2"))
    assert paged(svc) == ["adam", "adam"]
    for case in svc.cases():
        assert svc.case_detail(case.id)["area"] == {"why": "Lattice didn't say where it is"}
    assert len(lattice.asked) <= 2  # then left alone for a minute


async def test_one_question_going_unanswered_does_not_stop_the_other() -> None:
    svc = await node(**FIELD | {"triggers": [ALARMS | {"areas": AREAS, "impact": {}}]})
    lattice = Field(svc, w1="lt-north0")
    svc.lattice._leave("impact")
    await deliver(svc, at("lt-w1"))
    assert goes_to(svc) == {"lt-w1": "north-pumper"} and not any("impact" in a for a in lattice.asked)


async def test_an_area_nobody_has_now_goes_where_the_process_says() -> None:
    svc = await node(**FIELD | {"roles": {"adam": ["on-call"], "sol": ["south-pumper"]}})
    Field(svc, w1="lt-north0")
    await deliver(svc, at("lt-w1"))
    [case] = svc.cases()
    d = svc.case_detail(case.id)
    assert d["tasks"][0]["queue"] == "on-call"
    assert d["area"] == {"id": "lt-north0", "name": "LT-NORTH0", "role": "north-pumper", "why": "nobody now holds 'north-pumper'"}
    health = svc.health()
    assert not health["ok"] and "sends nothing by area where nobody holds 'north-pumper'" in health["detail"]


async def test_a_rule_for_one_alarm_goes_before_its_area() -> None:
    svc = await node(**FIELD)
    lattice = Field(svc, w1="lt-north0")
    await svc.set_recipient("front-door", rule(), "adam")
    await deliver(svc, at("lt-w1"))
    assert goes_to(svc) == {"lt-w1": "owner"} and lattice.asked == []


async def test_a_knock_on_stays_with_its_root_and_goes_by_its_own_area_if_that_was_nothing() -> None:
    svc = await node(**FIELD)
    Field(svc, unit="lt-north0", w2="lt-south0")
    await deliver(svc, at("lt-unit", "a-trip"), at("lt-w2", "a-w2", root_entity="lt-unit"))
    [trip] = svc.cases()
    assert goes_to(svc) == {"lt-unit": "north-pumper"}
    await svc.decline(trip.id, "nora", "the speed sensor failed")
    left = svc.case_detail(next(c.id for c in svc.cases() if c.id != trip.id))
    assert left["tasks"][0]["queue"] == "south-pumper" and left["area"]["name"] == "LT-SOUTH0"


async def test_the_declined_alarm_seen_a_second_way_does_not_say_where_its_knock_ons_go() -> None:
    svc = await node(**FIELD)
    Field(svc, unit="lt-north0", w2="lt-south0")
    speed = at("lt-unit", "a-speed", root_entity="lt-unit", same_as="a-trip")  # joins before the well does
    await deliver(svc, at("lt-unit", "a-trip"), speed, at("lt-w2", "a-w2", root_entity="lt-unit"))
    [trip] = svc.cases()
    await svc.decline(trip.id, "nora", "a test of the panel")
    [left] = [svc.case_detail(c.id) for c in svc.cases() if c.id != trip.id]
    assert left["tasks"][0]["queue"] == "south-pumper" and left["area"]["name"] == "LT-SOUTH0"
    assert [a["id"] for a in left["alerts"]] == ["a-w2"]


async def test_an_alarm_that_repeats_is_not_asked_about_again() -> None:
    svc = await node(**FIELD)
    lattice = Field(svc, w1="lt-north0")
    await deliver(svc, at("lt-w1"), at("lt-w1"))
    assert svc.cases()[0].occurrences == 2 and len(lattice.asked) == 3  # what the two places are, and where the well is


async def test_without_areas_nothing_is_asked() -> None:
    svc = await node(lattice=FIELD["lattice"])
    lattice = Field(svc)
    await deliver(svc, at("lt-w1"))
    assert goes_to(svc) == {"lt-w1": "on-call"} and lattice.asked == []
    assert svc.case_detail(svc.cases()[0].id)["area"] is None and svc.triggers_for()[0]["areas"] == []


async def test_a_setup_is_told_what_is_wrong_with_its_areas() -> None:
    svc = await node(triggers=[], lattice=FIELD["lattice"])
    lattice = Field(svc)
    sent = {"triggers": [ALARMS | {"name": "field-alarms", "areas": AREAS}], "roles": {"nora": ["north-pumper"]}}
    lattice.ids[SOUTH] = ["lt-a", "lt-b"]
    said = " | ".join((await svc.set_up("field", Setup.model_validate(sent), "adam", dry_run=True)).warnings)
    assert "nobody holds 'south-pumper', so what is in 'lt-south0' goes where field-alarms's process says" in said
    assert "'north-pumper' has the area 'af_element=field/north' and no escalation, so nobody is paged after them" in said
    assert "Lattice knows no one thing by 'lt-south0'" in said
    for hierarchy, want in (("roads", "no hierarchy 'roads'"), (None, "must say which hierarchy")):
        sent["triggers"][0]["areas"] = AREAS | {"hierarchy": hierarchy}  # type: ignore[index]
        said = " | ".join((await svc.set_up("field", Setup.model_validate(sent), "adam", dry_run=True)).warnings)
        assert want in said and "(have: equipment, routes)" in said
    lattice.down = True
    said = " | ".join((await svc.set_up("field", Setup.model_validate(sent), "adam")).warnings)
    assert "Lattice couldn't be asked about its areas: ConnectError" in said


async def test_areas_without_lattice_say_so() -> None:
    svc = await node(**FIELD | {"lattice": {}})
    await deliver(svc, at("lt-w1"))
    await svc.look_at_areas()
    assert goes_to(svc) == {"lt-w1": "on-call"}
    assert "isn't told where Lattice is" in svc.health()["detail"]


async def test_who_has_which_area_can_be_read() -> None:
    svc = await node(**FIELD)
    want = [{"place": NORTH, "to": "north-pumper"}, {"place": SOUTH, "to": "south-pumper"}]
    assert svc.triggers_for()[0]["areas"] == want and svc.triggers_for()[0]["to"] == "on-call"
    assert svc.standing_rule("trigger:sigint-alarms").areas == want
    assert svc.health()["ok"]


def test_an_area_goes_to_people() -> None:
    for roles in ({NORTH: "agent:seer"}, {NORTH: ""}, {}):
        with pytest.raises(ValueError):
            Running(Config.model_validate(NODE | {"triggers": [ALARMS | {"areas": {"roles": roles}}]}))


async def test_the_case_says_whose_area_it_is() -> None:
    svc = await node(**FIELD)
    lattice = Field(svc, w1="lt-north0", w2="lt-south0")
    await deliver(svc, at("lt-w1", "a-1"))
    lattice.down = True
    await deliver(svc, at("lt-w2", "a-2"))
    said = []
    for e in ("lt-w1", "lt-w2"):
        console = Console(width=140, record=True, file=io.StringIO())
        console.print(case_view(svc.case_detail(svc.cases(entity=e)[0].id)))
        said.append(console.export_text())
    assert "LT-NORTH0, to north-pumper" in said[0]
    assert "none, so its process says who hears: Lattice didn't say where it is" in said[1]


@pytest.mark.parametrize("url", ["http://lattice:port", "http://[::1", "", "lattice"])
async def test_an_address_that_is_no_address_never_loses_an_alarm(url: str) -> None:
    svc = await node(**FIELD | {"lattice": {"url": url}, "triggers": [ALARMS | {"areas": AREAS, "impact": {}}]})
    await deliver(svc, at("lt-w1"))
    assert goes_to(svc) == {"lt-w1": "on-call"} and paged(svc) == ["adam"]
    await svc.set_up("other", Setup.model_validate({"roles": {"nora": ["north-pumper"]}}), "adam")


async def test_a_node_that_pages_nobody_still_needs_someone_in_the_area() -> None:
    svc = await node(**FIELD | {"paging": None, "roles": {"adam": ["on-call"], "sol": ["south-pumper"]}})
    Field(svc, w1="lt-north0", w2="lt-south0")
    await deliver(svc, at("lt-w1", "a-1"), at("lt-w2", "a-2"))
    assert goes_to(svc) == {"lt-w1": "on-call", "lt-w2": "south-pumper"}
    assert "nobody holds 'north-pumper'" in svc.health()["detail"]


async def test_knock_ons_are_not_asked_about_until_their_root_is_declined() -> None:
    svc = await node(**FIELD)
    lattice = Field(svc, unit="lt-north0", **{f"w{i}": "lt-south0" for i in range(9)})
    await deliver(svc, at("lt-unit", "a-trip"))
    asked = len(lattice.asked)
    await deliver(svc, *(at(f"lt-w{i}", f"a-w{i}", root_entity="lt-unit") for i in range(9)))
    assert len(lattice.asked) == asked
    [trip] = svc.cases()
    await svc.decline(trip.id, "nora", "the speed sensor failed")
    assert len(lattice.asked) == asked + 1  # the first one's: the others join its case


async def test_a_slow_lattice_holds_an_alarm_no_longer_than_its_timeout() -> None:
    async def slow(req: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)
        raise AssertionError("it was waited for")

    svc = await node(**FIELD)
    svc.lattice = Lattice(LatticeLink(url="http://lattice", timeout=0.05), httpx.MockTransport(slow))
    async with asyncio.timeout(2):
        await deliver(svc, at("lt-w1", "a-1"), at("lt-w2", "a-2"))
    assert set(goes_to(svc).values()) == {"on-call"}


async def test_the_health_check_says_what_is_wrong_with_the_areas_of_the_config_file() -> None:
    svc = await node(**FIELD | {"triggers": [ALARMS | {"areas": AREAS | {"hierarchy": "roads"}}]})
    lattice = Field(svc)
    await svc.look_at_areas()
    assert "no hierarchy 'roads'" in svc.health()["detail"]
    lattice.down = True
    await svc.look_at_areas()  # Lattice stopping is Lattice's to say, and not that the areas are right again
    assert "no hierarchy 'roads'" in svc.health()["detail"]


async def test_a_refused_token_is_said_without_the_password_in_the_address() -> None:
    svc = await node(**FIELD)
    link = LatticeLink(url="http://u:secretpw@lattice", namespace="field")
    svc.lattice = Lattice(link, httpx.MockTransport(lambda req: httpx.Response(401)))
    await svc.look_at_areas()
    said = svc.health()["detail"]
    assert "Lattice refuses to be asked about areas (it answered 401)" in said and "secretpw" not in said


async def test_checking_a_setup_does_not_disturb_an_alarm() -> None:
    svc = await node(**FIELD)
    Field(svc, w1="lt-north0")
    areas = AREAS["roles"]
    found = await asyncio.gather(svc.lattice.area(["lt-w1"], list(areas), "routes"), svc.lattice.misplaced(list(areas), "routes"))
    assert found[0].name == "LT-NORTH0" and found[1] == ([], None)


async def test_places_are_learned_as_they_arrive_and_an_alarm_does_not_wait_for_them_again() -> None:
    svc = await node(**FIELD)
    lattice, late = Field(svc, w1="lt-north0"), True

    async def answer(req: httpx.Request) -> httpx.Response:
        if late and req.url.params.get("ref") == SOUTH:
            await asyncio.sleep(5)
        return lattice.answer(req)

    link = LatticeLink(url="http://lattice", namespace="field", timeout=0.1)
    svc.lattice = Lattice(link, httpx.MockTransport(answer))
    await deliver(svc, at("lt-w1", "a-1"))
    late = False
    svc.lattice._paused.clear()
    await deliver(svc, at("lt-w1", "a-2"))
    assert sorted(svc.case_detail(c.id)["tasks"][0]["queue"] for c in svc.cases()) == ["north-pumper", "on-call"]
    assert lattice.asked.count("/api/ns/field/lookup") == 2  # the one that came in time wasn't asked for again


async def test_a_change_among_the_knock_ons_while_lattice_is_asked_keeps_their_area() -> None:
    svc = await node(**FIELD)
    lattice = Field(svc, unit="lt-north0", w1="lt-south0", w2="lt-south0")
    knock_ons = [at(f"lt-w{i}", f"a-w{i}", root_entity="lt-unit") for i in (1, 2)]
    await deliver(svc, at("lt-unit", "a-trip"), *knock_ons)

    async def answer(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/path"):
            await deliver(svc, went_off("a-w1", kind="closed"))
        return lattice.answer(req)

    svc.lattice = Lattice(LatticeLink(url="http://lattice", namespace="field"), httpx.MockTransport(answer))
    [trip] = svc.cases()
    await svc.decline(trip.id, "nora", "the speed sensor failed")
    [left] = svc.cases(state=CaseState.OPEN)
    assert left.entities == ["lt-w2"] and svc.case_detail(left.id)["tasks"][0]["queue"] == "south-pumper"


async def test_the_health_check_names_an_address_that_is_none_and_no_trigger_that_is_gone() -> None:
    svc = await node(triggers=[], lattice={"url": "http://lattice:port"})
    sent = Setup.model_validate({k: FIELD[k] for k in ("triggers", "roles")})
    await svc.set_up("field", sent, "adam")
    await svc.look_at_areas()
    assert "lattice.url is no address" in svc.health()["detail"]
    await svc.take_down("field", "adam")
    assert svc.health()["ok"]
