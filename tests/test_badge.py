"""A site that goes by Badge's list: who may be given work there, and what switching somebody off does (areed145/relay#755)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from dispatch.badge import Badge, BadgeLink
from dispatch.config import Config
from dispatch.db import Database
from dispatch.models import Case, Task
from dispatch.service import DispatchService, WorkError
from dispatch.setups import Setup

from .test_projects import PRACTICE, alarm, deliver, node

ROTA = {"rotas": {"pumper": [{"people": ["nora"], "starts": "00:00", "ends": "00:00"}]}}
CREW = PRACTICE | {"roles": {"nora": ["pumper"], "omar": ["pumper"]}, "on_call": ROTA}


class FakeBadge:
    """Badge's ``GET /api/actors``, for one site."""

    def __init__(self, *names: str, project: str = "field", made_up: bool = True) -> None:
        self.about = {"project": project, "made_up": made_up}
        self.people = {n: True for n in names}
        self.down = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("no route")
        assert request.headers["authorization"] == "Bearer reads"
        site = request.url.params["site"]
        more = {"kind": "person", "site": site, **self.about, "listed": True, "added": "x"}
        return httpx.Response(200, json={"items": [{"name": n, "active": on, **more} for n, on in self.people.items()]})


def listen(svc: DispatchService, badge: FakeBadge, *sites: str) -> None:
    link = BadgeLink(url="http://badge", token="reads", sites=list(sites or ["field"]))
    svc.badge = Badge(link, svc.db, httpx.MockTransport(badge))


async def field(badge: FakeBadge, **setup: Any) -> DispatchService:
    svc = await node()
    listen(svc, badge)
    await svc.set_up("field", Setup.model_validate(CREW | setup), "adam")
    return svc


async def opened(svc: DispatchService) -> tuple[Case, Task]:
    await deliver(svc, alarm("f-1", "lake", site="field", record="well-down"))
    [case] = svc.cases()
    return case, svc.open_tasks(case)[0]


@pytest.fixture
def badge() -> FakeBadge:
    return FakeBadge("nora", "omar")


async def test_a_setup_cant_name_somebody_badge_doesnt_have(badge: FakeBadge) -> None:
    svc = await node()
    listen(svc, badge)
    wanted = Setup.model_validate(CREW | {"roles": CREW["roles"] | {"olga": ["pumper"]}})
    plan = await svc.set_up("field", wanted, "adam", dry_run=True)
    assert any("doesn't have olga" in w for w in plan.warnings)  # Badge may only be about to be told
    with pytest.raises(WorkError, match="doesn't have olga"):
        await svc.set_up("field", wanted, "adam")
    assert not svc.setups.rows()
    await svc.set_up("field", Setup.model_validate(CREW), "adam")
    assert svc.health()["ok"] and svc.off == set()


async def test_a_real_person_takes_part_as_themselves(badge: FakeBadge) -> None:
    svc = await field(badge, taking_part=["nora", "adam"])
    _, task = await opened(svc)
    await svc.claim(task.id, "nora")
    assert (await svc.handoff(task.id, "nora", person="adam")).offer
    await svc.claim(task.id, "adam")


async def test_a_step_isnt_handed_to_a_name_badge_doesnt_have(badge: FakeBadge) -> None:
    svc = await field(badge)
    _, task = await opened(svc)
    await svc.claim(task.id, "nora")
    with pytest.raises(LookupError, match="'noora' at field"):
        await svc.handoff(task.id, "nora", person="noora")
    await svc.handoff(task.id, "nora", person="omar")


async def test_switched_off_they_get_nothing_and_their_steps_wait_again(badge: FakeBadge) -> None:
    svc = await field(badge)
    case, task = await opened(svc)
    await svc.claim(task.id, "nora")
    badge.people["nora"] = False
    await svc.ask_badge()

    now = svc.task(task.id)
    assert (now.assignee, now.state.value, now.queue) == (None, "ready", "pumper")
    assert [h["actor"] for h in svc.outbox.history(case.id) if h["kind"] == "work.task.released"] == ["service:badge"]
    assert svc.on_call("pumper").people == ["omar"]  # the rota has only nora, so whoever has the role hears
    assert svc.roles_of("nora") == [] and svc.roles_of("omar") == ["pumper"]
    for does in (svc.claim(task.id, "nora"), svc.complete(task.id, "nora"), svc.update_case(case.id, "nora", close="done")):
        with pytest.raises(WorkError, match="switched off"):
            await does
    await svc.claim(task.id, "omar")
    with pytest.raises(LookupError, match="switched off"):
        await svc.handoff(task.id, "omar", person="nora")

    badge.people["nora"] = True
    await svc.ask_badge()
    assert svc.on_call("pumper").people == ["nora"]


async def test_whoever_leaves_badge_counts_for_nobody(badge: FakeBadge) -> None:
    svc = await field(badge)
    _, task = await opened(svc)
    await svc.claim(task.id, "nora")
    del badge.people["nora"]
    await svc.ask_badge()
    assert svc.off == {"nora"} and svc.task(task.id).assignee is None


async def test_a_list_that_leaves_nobody_isnt_taken(badge: FakeBadge) -> None:
    svc = await field(badge)
    for people in ({"nora": False, "omar": False}, {}):
        badge.people = people
        await svc.ask_badge()
        assert svc.on_call("pumper").people == ["nora"]
        health = svc.health()
        assert not health["ok"] and "leaves nobody for pumper, so the last one stays" in health["detail"]
    badge.people = {"nora": False, "omar": True}
    await svc.ask_badge()
    assert svc.health()["ok"] and svc.on_call("pumper").people == ["omar"]


async def test_with_badge_stopped_the_copy_stands_also_after_a_restart(badge: FakeBadge) -> None:
    svc = await field(badge)
    badge.people["nora"] = False
    await svc.ask_badge()
    badge.down = True
    await svc.ask_badge()
    assert svc.health()["ok"] and "did not answer" in svc.info()["badge"]["away"]
    assert svc.off == {"nora"}
    await svc.set_up("field", Setup.model_validate(CREW | {"taking_part": ["omar"]}), "adam")  # by the copy

    link = {"url": "http://badge", "token": "reads", "sites": ["field"]}
    again = DispatchService(svc.file.model_copy(update={"badge": BadgeLink.model_validate(link)}), svc.db, svc.bus)
    assert again.off == {"nora"} and again.on_call("pumper").people == ["omar"]


async def test_without_a_first_list_a_setup_waits_for_badge(badge: FakeBadge) -> None:
    svc = await node()
    badge.down = True
    listen(svc, badge)
    with pytest.raises(WorkError, match="there is none yet"):
        await svc.set_up("field", Setup.model_validate(CREW), "adam")
    assert "there is none yet" in svc.health()["detail"]


async def test_a_site_that_isnt_named_is_as_it_was(badge: FakeBadge) -> None:
    svc = await node()
    listen(svc, badge, "elsewhere")
    await svc.set_up("field", Setup.model_validate(CREW | {"roles": {"olga": ["pumper"]}, "on_call": {}}), "adam")
    await svc.ask_badge()
    assert svc.on_call("pumper").people == ["olga"] and svc.off == set()


async def test_somebody_made_up_does_nothing_real_by_badges_word(badge: FakeBadge) -> None:
    badge.people["pia"] = True  # no setup of Dispatch's names them
    svc = await field(badge)
    await deliver(svc, alarm("h-1", "lake", record="freezer-warm"))
    [case] = svc.cases()
    with pytest.raises(WorkError, match="made up for the exercise at field"):
        await svc.claim(svc.open_tasks(case)[0].id, "pia")


async def test_an_answer_about_another_site_isnt_taken(badge: FakeBadge) -> None:
    svc = await field(badge)

    def wrong(request: httpx.Request) -> httpx.Response:
        return badge(httpx.Request("GET", "http://badge/api/actors?site=lake", headers=request.headers))

    svc.badge._http = None
    svc.badge._transport = httpx.MockTransport(wrong)
    await svc.ask_badge()
    assert svc.badge.away == "Badge's answer can't be read"


@pytest.mark.parametrize(
    "link", [{"url": "http://badge"}, {"sites": ["field"]}, {"url": "http://b", "sites": ["f"], "every": "0s"}]
)
def test_what_the_config_may_not_say(link: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Config.model_validate({"badge": link})


def test_a_store_keeps_only_the_sites_it_is_told_of() -> None:
    db = Database("memory")
    Badge(BadgeLink(url="http://badge", sites=["field"]), db).keep("field", {})
    assert Badge(BadgeLink(url="http://badge", sites=["other"]), db).lists == {}
