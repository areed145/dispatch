"""Somebody made up for an exercise does nothing to what is real, and whoever is real can still take part (areed145/relay#493)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

import pytest

from dispatch.changes import ProcessChange
from dispatch.db import now
from dispatch.decisions import DecisionMade
from dispatch.models import Case, Task
from dispatch.recipients import RecipientRule
from dispatch.retrospectives import RetrospectiveRule, RetrospectiveWritten
from dispatch.rules import RuleChange
from dispatch.service import DispatchService, WorkError
from dispatch.setups import Setup

from .test_paging import pages
from .test_projects import FIELD, HOME, PRACTICE, alarm, deliver, node

CREW = PRACTICE | {"roles": {"nora": ["pumper"], "omar": ["pumper"]}}
SOON = now() + timedelta(hours=1)
SAID = DecisionMade(decided="Leave it", why="It is fine")
MADE_UP = "made up for the exercise at field"


async def both(**setup: Any) -> tuple[DispatchService, Case, Case]:
    """A house and a made-up field on one node, each with an alarm that opened a case."""
    svc = await node()
    await svc.set_up("field", Setup.model_validate(CREW | setup), "adam")
    await deliver(svc, alarm("h-1", "lake", record="freezer-warm"), alarm("f-1", "lake", site="field", record="well-down"))
    cases = {c.process: c for c in svc.cases()}
    return svc, cases["home"], cases["field"]


def step(svc: DispatchService, case: Case) -> Task:
    [t] = svc.db.query("SELECT id FROM dispatch_tasks WHERE case_id = ? AND state IN ('ready', 'claimed')", (case.id,))
    return svc.task(t["id"])


Does = Callable[[DispatchService, Case, str], Awaitable[Any]]
TO_A_CASE: dict[str, Does] = {
    "claim": lambda s, c, who: s.claim(step(s, c).id, who),
    "release": lambda s, c, who: s.release(step(s, c).id, who),
    "hand to a queue": lambda s, c, who: s.handoff(step(s, c).id, who, queue=step(s, c).queue),
    "complete": lambda s, c, who: s.complete(step(s, c).id, who),
    "decide": lambda s, c, who: s.decide(c.id, who, SAID),
    "close": lambda s, c, who: s.update_case(c.id, who, close="done"),
    "message": lambda s, c, who: s.message(c.id, "cleared", actor=who),
    "shelve": lambda s, c, who: s.shelf.shelve_case(c.id, who, until=SOON, reason="Noise"),
    "defer": lambda s, c, who: s.shelf.defer(c.id, who, due=SOON, reason="No part", roles=["on-call", "pumper"]),
}


@pytest.mark.parametrize("does", TO_A_CASE)
async def test_a_made_up_person_works_their_own_case_and_no_real_one(does: str) -> None:
    svc, house, field = await both()
    before = svc.case_detail(house.id)
    with pytest.raises(WorkError, match=MADE_UP):
        await TO_A_CASE[does](svc, house, "nora")
    assert svc.case_detail(house.id) == before
    await TO_A_CASE[does](svc, field, "nora")
    await TO_A_CASE[does](svc, house, "adam")


@pytest.mark.parametrize("does", ["claim", "complete", "close"])
async def test_whoever_is_real_may_work_an_exercise(does: str) -> None:
    svc, _, field = await both()
    await TO_A_CASE[does](svc, field, "adam")


async def test_whoever_nothing_here_names_is_real() -> None:
    """As somebody whose roles come only from their sign-in."""
    svc, house, _ = await both()
    await svc.claim(step(svc, house).id, "kate")


async def test_to_hear_an_exercise_aloud_makes_nobody_real() -> None:
    """A made-up crew takes part too, so that its simulated phones ring."""
    svc, house, field = await both(taking_part=["nora", "adam"])
    with pytest.raises(WorkError, match=MADE_UP):
        await svc.claim(step(svc, house).id, "nora")
    await svc.claim(step(svc, field).id, "adam")
    await svc.claim(step(svc, house).id, "adam")


async def test_a_person_of_a_real_site_is_no_made_up_one() -> None:
    svc, house, _ = await both(exercise=False)
    await svc.claim(step(svc, house).id, "nora")


async def triage() -> tuple[DispatchService, Case, Case]:
    """Both cases wait in triage."""
    svc = await node(triggers=[HOME["triggers"][0] | {"triage": True}])
    trigger = FIELD["triggers"][0] | {"triage": True}
    await svc.set_up("field", Setup.model_validate(CREW | {"triggers": [trigger]}), "adam")
    await deliver(svc, alarm("h-1", "lake"), alarm("f-1", "lake", site="field"))
    cases = {c.process: c for c in svc.cases()}
    return svc, cases["home"], cases["field"]


async def test_triage_of_a_real_case_is_for_real_people() -> None:
    svc, house, field = await triage()
    for does in (svc.accept(house.id, "nora"), svc.decline(house.id, "nora"), svc.merge(house.id, field.id, "nora"),
                 svc.merge(field.id, house.id, "nora")):  # fmt: skip
        with pytest.raises(WorkError, match=MADE_UP):
            await does
    assert svc.case(house.id).triage == "pending" and svc.case(field.id).triage == "pending"
    await svc.accept(field.id, "nora")
    await svc.accept(house.id, "adam")


async def test_a_real_step_is_never_handed_to_a_made_up_person() -> None:
    svc, house, field = await both()
    for case in (house, field):
        await svc.claim(step(svc, case).id, "adam")
    with pytest.raises(WorkError, match=MADE_UP):
        await svc.handoff(step(svc, house).id, "adam", person="nora")
    with pytest.raises(WorkError, match=MADE_UP):
        await svc.handovers.offer("adam", person="nora")
    await svc.handoff(step(svc, field).id, "adam", person="nora")
    await svc.claim(step(svc, field).id, "nora")


async def test_a_made_up_person_takes_no_real_shift_that_a_role_is_offered() -> None:
    svc, house, _ = await both()
    await svc.claim(step(svc, house).id, "adam")
    h = await svc.handovers.offer("adam", role="pumper")
    with pytest.raises(WorkError, match=MADE_UP):
        await svc.handovers.accept(h.id, "nora")
    assert svc.handovers.get(h.id).state == "offered" and step(svc, house).assignee == "adam"


async def test_what_is_shelved_by_name_is_the_exercises_own() -> None:
    svc, _, _ = await both()
    about = {"until": SOON, "reason": "Noise"}
    for site in (None, "lake"):
        with pytest.raises(WorkError, match=MADE_UP):
            await svc.shelf.shelve("freezer-warm", "nora", site=site, **about)
    await svc.shelf.shelve("freezer-warm", "nora", site="field", **about)
    s = await svc.shelf.shelve("freezer-warm", "adam", **about)
    with pytest.raises(WorkError, match=MADE_UP):
        await svc.shelf.take_back(s.id, "nora")


async def test_who_is_on_call_at_the_house_is_for_real_people() -> None:
    svc, _, _ = await both()
    for role, person, by in (("on-call", "adam", "nora"), ("on-call", "nora", "adam")):
        with pytest.raises(WorkError, match=MADE_UP):
            await svc.override(role, person, by, ends=SOON)
    await svc.override("pumper", "omar", "nora", ends=SOON)
    o = await svc.override("on-call", "adam", "adam", ends=SOON)
    with pytest.raises(WorkError, match=MADE_UP):
        await svc.restore(o.id, "nora")


async def test_the_houses_rules_and_processes_are_for_real_people() -> None:
    svc, _, _ = await both()
    off, rule = RuleChange(on=False), RecipientRule(trigger="home-alarms", to="on-call")
    steps = ProcessChange.model_validate({"steps": [{"name": "triage", "role": "pumper", "sla": "20m"}]})
    for does in (
        svc.change_rule("trigger:home-alarms", off, "nora", version=0),
        svc.set_recipient("freezer", rule, "nora"),
        svc.change_process("home", steps, "nora", version=0),
        svc.restore_process("home", "nora", version=0),
        svc.set_retrospective_rule(RetrospectiveRule(), "nora", version=0),
        svc.set_up("hewie", Setup.model_validate({}), "nora"),
        svc.start_case("task", "Look at the boiler", actor="nora"),
    ):
        with pytest.raises(WorkError, match=MADE_UP):
            await does
    await svc.change_rule("trigger:field-alarms", off, "nora", version=0)
    await svc.change_process("field", steps, "nora", version=0)


async def test_what_follows_an_exercises_case_is_part_of_the_exercise() -> None:
    svc, house, field = await both()
    said = RetrospectiveWritten(lesson="Look at the seal first", follow_ups=["Check the seal"])
    for case, who in ((field, "nora"), (house, "adam")):
        await svc.update_case(case.id, "adam", close="done")
        if who == "adam":
            with pytest.raises(WorkError, match=MADE_UP):
                await svc.look_back(case.id, "nora", said)
        await svc.look_back(case.id, who, said)
    follow = {c.data["follow_up_of"]: c.exercise for c in svc.cases() if "follow_up_of" in c.data}
    assert follow == {field.id: True, house.id: False}


async def test_a_real_person_who_takes_a_seat_hears_the_exercise_and_nobody_else_can_make_them() -> None:
    """areed145/relay#745"""

    async def rings(svc: DispatchService, alert: str) -> tuple[list[str], bool]:
        await deliver(svc, alarm(alert, "lake", site="field", record=alert))
        svc.page()
        last = [p for p in pages(svc) if p["event"] == "requested"][-1]
        return last["to"], last["quiet"]

    svc, _, _ = await both()
    await svc.override("pumper", "adam", "kate", ends=SOON)
    assert await rings(svc, "f-2") == (["adam"], True)
    [o] = svc.overrides()
    await svc.restore(o.id, "nora")
    o = await svc.override("pumper", "adam", "adam", ends=SOON)
    assert await rings(svc, "f-3") == (["adam"], False)
    assert svc.seated("field") == {"adam"} and svc.seated("lake") == set()
    await svc.restore(o.id, "nora")
    assert await rings(svc, "f-4") == (["nora", "omar"], True)
    await svc.set_up("field", Setup.model_validate(CREW | {"exercise": True, "roles": {"nora": ["pumper", "on-call"]}}), "adam")
    await svc.override("on-call", "adam", "adam", ends=SOON)  # a shift of real work, which an exercise has a role for too
    assert svc.seated("field") == set()
