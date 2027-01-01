"""The node's own site by Badge's list: real people, as they sign in (areed145/relay#752)."""

from __future__ import annotations

from typing import Any

import pytest

from dispatch.setups import Setup

from .test_badge import CREW, FakeBadge, listen, opened
from .test_projects import alarm, deliver, node, paged

SIGN_IN = {"issuer": "https://id.example.net", "audience": ["conn"], "roles": {"house": ["on-call"]}}


async def home(badge: FakeBadge, **kw: Any) -> Any:
    """A house that two people are on call for. ``kim`` signs in too, and is in no role here."""
    svc = await node(sign_in=SIGN_IN, roles={"adam": ["on-call"], "bea": ["on-call"], "agent:seer": ["triage"]}, **kw)
    listen(svc, badge, "lake")
    await svc.ask_badge()
    return svc


@pytest.fixture
def badge() -> FakeBadge:
    return FakeBadge("adam", "bea", "kim", project="home", made_up=False)


async def test_a_step_cant_go_to_a_name_nobody_has(badge: FakeBadge) -> None:
    svc = await home(badge)
    await deliver(svc, alarm("h-1"))
    [case] = svc.cases()
    task = await svc.claim(svc.open_tasks(case)[0].id, "adam")
    with pytest.raises(LookupError, match="Badge doesn't have them"):
        svc.handovers.offer_step(task, "adam", "bae")
    for site in (None, "hewie"):  # another real site of this node's has no list of its own
        with pytest.raises(LookupError, match="Badge doesn't have them"):
            svc.known("bae", site)
    assert svc.handovers.offer_step(task, "adam", "kim").person == "kim"


async def test_a_case_cant_be_given_to_a_name_nobody_has(badge: FakeBadge) -> None:
    svc = await home(badge)
    with pytest.raises(LookupError):
        await svc.start_case("home", "Leak", assignee="bae")
    assert not svc.cases()
    await svc.start_case("home", "Leak", assignee="kim")
    assert [c.title for c in svc.cases()] == ["Leak"]


async def test_whoever_badge_has_needs_no_role_here(badge: FakeBadge) -> None:
    svc = await node()  # nobody signs in
    listen(svc, badge, "lake")
    with pytest.raises(LookupError, match="in roles or a rota"):
        svc.known("kim", "lake")
    await svc.ask_badge()
    svc.known("kim", "lake")


async def test_without_badge_and_without_a_sign_in_it_cant_either() -> None:
    svc = await node()
    with pytest.raises(LookupError, match="no person 'adma'"):
        await svc.start_case("home", "Leak", assignee="adma")


async def test_whoever_cant_sign_in_any_more_isnt_paged(badge: FakeBadge) -> None:
    svc = await home(badge)
    del badge.people["bea"]
    await svc.ask_badge()
    assert svc.off == {"bea"} and svc.health()["ok"]
    await deliver(svc, alarm("h-1"))
    assert paged(svc) == ["adam"]


async def test_the_house_always_has_somebody_to_page(badge: FakeBadge) -> None:
    svc = await home(badge)
    for gone in ({"kim": True}, {"adam": False, "bea": False}, {}):
        badge.people = gone
        await svc.ask_badge()
        assert svc.off == set() and "nobody for on-call" in str(svc.health())
    await deliver(svc, alarm("h-1"))
    assert paged(svc) == ["adam", "bea"]


async def test_an_agent_isnt_judged_by_a_list_of_people(badge: FakeBadge) -> None:
    svc = await home(badge)
    assert svc.roles_of("agent:seer") == ["triage"]
    svc.known("agent:seer", "lake")


async def test_an_exercise_beside_it_is_as_it_was(badge: FakeBadge) -> None:
    svc = await home(badge)
    await svc.set_up("field", Setup.model_validate(CREW | {"taking_part": ["nora", "adam"]}), "adam")
    _, task = await opened(svc)
    assert paged(svc) == ["nora"] and svc.off == set()
    assert svc.handovers.offer_step(await svc.claim(task.id, "nora"), "nora", "omar").person == "omar"


async def test_whoever_an_exercise_names_is_known_without_a_site(badge: FakeBadge) -> None:
    svc = await home(badge)  # the exercise goes by its setup alone here
    await svc.set_up("field", Setup.model_validate(CREW), "adam")
    svc.known("nora")
    svc.known("nora", "field")
    with pytest.raises(LookupError):
        svc.known("nora", "lake")
