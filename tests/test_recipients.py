"""Who hears about one alarm, set on its own (areed145/relay#199)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from dispatch.app import create_app
from dispatch.bus import MemoryBus
from dispatch.config import Config
from dispatch.db import Database, now
from dispatch.errors import WorkError
from dispatch.models import CaseState
from dispatch.recipients import RecipientRule
from dispatch.service import DispatchService

from .test_setups import alert, setup

ALARMS: dict[str, Any] = {
    "name": "sigint-alarms", "open": "sigint.*.alert.opened", "close": "sigint.*.alert.closed", "when": {"data.class": "alarm"},
    "process": "alarm", "triage": True, "feedback": "data.alert_id", "key": ["data.alert_id"], "group_by": "data.root_entity",
    "title": "{data[summary]}",
}  # fmt: skip
NODE: dict[str, Any] = {
    "site": "lake",
    "store": "memory",
    "processes": {
        "alarm": {"close_on": ["cleared"], "steps": [{"name": "triage", "role": "on-call"}, {"name": "respond", "role": "ops"}]}
    },
    "triggers": [ALARMS],
    "roles": {"adam": ["on-call", "ops"], "sam": ["owner"]},
    "paging": {"batch": "0s", "escalation": {"on-call": [{"to": "on-call"}]}},
}


def rule(**kw: Any) -> RecipientRule:
    given = {"trigger": "sigint-alarms", "to": "owner"}
    return RecipientRule.model_validate(given | kw)


def went_off(i: str = "a-1", record: str = "front-door", kind: str = "opened", **data: Any) -> Any:
    env = alert(f"sigint.alert.{kind}", i)
    env.data |= {"record": record, "class": "alarm", "summary": "Front door open {10 min}"} | data
    return env


async def node(db: Database | None = None, **kw: Any) -> DispatchService:
    svc = DispatchService(Config.model_validate(NODE | kw), db or Database("memory"), MemoryBus("dispatch", "lake"))
    await svc.connect()
    return svc


async def deliver(svc: DispatchService, *envs: Any) -> None:
    bus: Any = svc.bus
    for env in envs:
        await bus.deliver(env)


async def pages(svc: DispatchService) -> list[dict[str, Any]]:
    await svc.outbox.flush()
    bus: Any = svc.bus
    return [e.data for e in bus.published if e.kind == "work.page.requested"]


async def test_one_alarm_goes_to_someone_else_and_opens_one_case() -> None:
    svc = await node()
    await svc.set_recipient("front-door", rule(), "adam")
    await deliver(svc, went_off("a-1"), went_off("a-2", record="freezer-warm"))
    door, freezer = sorted(svc.cases(), key=lambda c: c.data["alert_id"])
    assert [t.queue for t in svc.work_for("sam")] == ["owner"] and [t.queue for t in svc.work_for("adam")] == ["on-call"]
    assert [(p["case_id"], p["to"]) for p in await pages(svc)] == [(door.id, ["sam"]), (freezer.id, ["adam"])]
    await svc.accept(door.id, "sam")
    [respond] = [t for t in svc.case_detail(door.id)["tasks"] if t["step"] == "respond"]
    assert respond["queue"] == "ops"  # only the first step moves
    await deliver(svc, went_off("a-1", kind="closed"))
    assert svc.case(door.id).state is CaseState.CLOSED


async def test_a_quiet_one_is_a_page_without_a_sound_and_no_case() -> None:
    svc = await node()
    await svc.set_recipient("front-door", rule(quiet=True), "adam")
    event = went_off("a-1", **{"class": "alert"})  # which the trigger alone would leave out
    await deliver(svc, event, event, went_off("a-1", kind="closed"))
    assert not svc.cases()
    [page] = await pages(svc)
    assert page["quiet"] and page["to"] == ["sam"] and page["title"] == "Front door open {10 min}"


async def test_what_no_rule_fits_goes_as_before() -> None:
    svc = await node()
    await svc.set_recipient("front-door", rule(quiet=True), "adam")
    await deliver(svc, went_off("a-3", record="x", **{"class": "alert"}), went_off("a-4", record="x"))
    assert [c.data["alert_id"] for c in svc.cases()] == ["a-4"]


async def test_a_knock_on_still_joins_its_root() -> None:
    svc = await node()
    await svc.set_recipient("front-door", rule(), "adam")
    await deliver(svc, went_off("a-1", record="power"), went_off("a-2", root_entity="ent_F"))
    [case] = svc.cases()
    await svc.decline(case.id, "adam")  # its root was a false alarm, so it gets a case after all, for who the rule says
    assert [t.queue for t in svc.work_for("sam")] == ["owner"]


async def test_a_stale_change_is_refused_and_the_same_one_again_is_not() -> None:
    svc = await node()
    assert (await svc.set_recipient("front-door", rule(), "adam")).version == 1
    with pytest.raises(WorkError, match="already there.*at 1"):
        await svc.set_recipient("front-door", rule(quiet=True), "sam")
    assert (await svc.set_recipient("front-door", rule(quiet=True), "sam", version=1)).version == 2
    for dry in (True, False):
        with pytest.raises(WorkError, match="at version 2, not 1"):
            await svc.set_recipient("front-door", rule(to="ops"), "adam", version=1, dry_run=dry)
    again = await svc.set_recipient("front-door", rule(quiet=True), "sam", version=1)
    assert not again.changed and again.version == 2
    with pytest.raises(WorkError, match="at version 2"):
        await svc.remove_recipient("front-door", "adam", version=1)
    await svc.remove_recipient("front-door", "adam", version=2)
    with pytest.raises(WorkError, match="isn't there"):
        await svc.set_recipient("front-door", rule(), "adam", version=2)
    assert (await svc.set_recipient("front-door", rule(), "sam")).version == 4  # not one that someone may still hold
    await svc.outbox.flush()
    bus: Any = svc.bus
    told = [(e.kind, e.data["by"]) for e in bus.published if ".recipient." in e.kind]
    assert told == [
        ("work.recipient.changed", "adam"),
        ("work.recipient.changed", "sam"),
        ("work.recipient.removed", "adam"),
        ("work.recipient.changed", "sam"),
    ]


async def test_a_rule_that_reaches_nobody_is_refused() -> None:
    svc = await node()
    for bad in (rule(to="nobody"), rule(trigger="gone")):
        with pytest.raises(ValueError):
            await svc.set_recipient("front-door", bad, "adam")
    with pytest.raises(ValueError):
        await svc.set_recipient("Front Door", rule(), "adam")
    for given in ({"to": "agent:seer"}, {"to": ""}, {"too": "ops"}):
        with pytest.raises(ValueError):
            rule(**given)
    late = await node(paging={"escalation": {"owner": [{"to": "backup"}], "ops": [{"to": "ops", "after": "15m"}]}})
    with pytest.raises(ValueError, match="nobody holds 'backup'"):  # whom its escalation pages
        await late.set_recipient("front-door", rule(), "adam")
    with pytest.raises(ValueError, match="isn't sent that late"):
        await late.set_recipient("front-door", rule(to="ops", quiet=True), "adam")
    await late.set_recipient("front-door", rule(to="ops"), "adam")
    unpaged = await node(paging=None)
    with pytest.raises(ValueError, match="pages nobody"):
        await unpaged.set_recipient("front-door", rule(quiet=True), "adam")
    assert (await unpaged.set_recipient("front-door", rule(), "adam")).warnings


async def test_a_check_changes_nothing_and_a_sites_setup_leaves_the_rules() -> None:
    db = Database("memory")
    svc = await node(db)
    assert (await svc.set_recipient("front-door", rule(), "adam", dry_run=True)).changed and not svc.recipients.all()
    await svc.set_recipient("front-door", rule(), "adam")
    await svc.set_up("hewie", setup(paging={}), "service:onboard")
    await svc.set_up("hewie", setup(paging={}, roles={}), "service:onboard")
    await svc.take_down("hewie", "service:onboard")
    again = await node(db)  # after a restart too
    assert [(r.alarm, r.version, r.by) for r in again.recipients.all()] == [("front-door", 1, "adam")]


@pytest.mark.parametrize("quiet", [True, False])
async def test_an_alarm_is_heard_though_its_rule_reaches_nobody_any_more(quiet: bool) -> None:
    db = Database("memory")
    svc = await node(db, roles={"adam": ["on-call"]})
    owner = {"roles": {"sam": ["owner"]}, "paging": {}, "processes": {}, "triggers": []}
    await svc.set_up("hewie", setup(**owner), "service:onboard")
    await svc.set_recipient("front-door", rule(quiet=quiet), "adam")
    assert svc.health()["ok"]
    plan = await svc.set_up("hewie", setup(**owner | {"roles": {}}), "service:onboard")
    assert ["'front-door'" in w and "nobody holds 'owner'" in w for w in plan.warnings] == [True]
    assert not svc.health()["ok"] and "front-door" in svc.health()["detail"]
    await deliver(svc, went_off("a-1", **{"class": "alert"}))  # which the trigger alone would leave out
    [case] = svc.cases()
    assert [(p["case_id"], p["to"]) for p in await pages(svc)] == [(case.id, ["adam"])]


@pytest.mark.parametrize("quiet", [True, False])
async def test_signing_in_with_a_role_is_not_enough_to_be_paged(quiet: bool) -> None:
    db = Database("memory")
    await (await node(db)).set_recipient("front-door", rule(quiet=quiet), "adam")
    sign_in = {"issuer": "https://id.example", "audience": ["conn"]}
    svc = await node(db, roles={"adam": ["on-call"]}, sign_in=sign_in)
    assert not svc.health()["ok"]
    with pytest.raises(ValueError, match="nobody holds 'ownr'"):
        await svc.set_recipient("other", rule(to="ownr", quiet=quiet), "adam")
    await deliver(svc, went_off("a-1"))
    [case] = svc.cases()
    assert [(p["case_id"], p["to"]) for p in await pages(svc)] == [(case.id, ["adam"])]


async def test_an_hour_nobody_covers_is_not_silence() -> None:
    soon = [(datetime.now(UTC) + timedelta(hours=h)).strftime("%H:00") for h in (2, 3)]
    svc = await node(
        roles={"adam": ["on-call"]},
        on_call={"timezone": "UTC", "rotas": {"owner": [{"people": ["sam"], "starts": soon[0], "ends": soon[1]}]}},
    )
    await svc.set_recipient("front-door", rule(quiet=True), "adam")
    assert not svc.on_call("owner").people
    await deliver(svc, went_off("a-1"))
    assert len(svc.cases()) == 1


async def test_an_agents_step_stays_the_agents() -> None:
    steps = [{"name": "brief", "agent": "seer"}, {"name": "triage", "role": "on-call"}, {"name": "respond", "role": "ops"}]
    svc = await node(processes={"alarm": {"steps": steps}}, triggers=[ALARMS | {"triage": False}])
    await svc.set_recipient("front-door", rule(), "adam")
    await deliver(svc, went_off("a-1"))
    [case] = svc.cases()
    for who in ("agent:seer", "sam"):
        [task] = [t for t in svc.case_detail(case.id)["tasks"] if t["state"] in ("ready", "claimed")]
        await svc.complete(task["id"], who)
    assert [t["queue"] for t in svc.case_detail(case.id)["tasks"]] == ["agent:seer", "owner", "ops"]


async def test_an_agents_late_step_doesnt_count_as_the_first_that_people_do() -> None:
    """It moves to people when it runs late, and the step after it then ignored the rule (#74)."""
    late = {"name": "brief", "agent": "seer", "sla": "5m", "escalate_to": "ops"}
    steps = [late, {"name": "triage", "role": "on-call"}, {"name": "respond", "role": "ops"}]
    svc = await node(processes={"alarm": {"steps": steps}}, triggers=[ALARMS | {"triage": False}])
    await svc.set_recipient("front-door", rule(), "adam")
    await deliver(svc, went_off("a-1"))
    assert len(svc.sweep(now() + timedelta(minutes=6))) == 1
    [case] = svc.cases()
    for who in ("adam", "sam"):
        [task] = [t for t in svc.case_detail(case.id)["tasks"] if t["state"] in ("ready", "claimed")]
        await svc.complete(task["id"], who)
    assert [t["queue"] for t in svc.case_detail(case.id)["tasks"]] == ["ops", "owner", "ops"]


async def test_a_step_people_gave_to_an_agent_still_counts_as_theirs() -> None:
    steps = [{"name": "triage", "role": "on-call"}, {"name": "respond", "role": "ops"}]
    svc = await node(processes={"alarm": {"steps": steps}}, triggers=[ALARMS | {"triage": False}])
    await svc.set_recipient("front-door", rule(), "adam")
    await deliver(svc, went_off("a-1"))
    [task] = svc.work_for("sam")
    await svc.handoff(task.id, "sam", agent="seer")
    await svc.complete(task.id, "agent:seer")
    assert [t["queue"] for t in svc.case_detail(task.case_id)["tasks"]] == ["agent:seer", "ops"]


OWNER: dict[str, Any] = {"roles": {"sam": ["owner"]}, "paging": {}, "processes": {}, "triggers": []}


async def owned(**kw: Any) -> DispatchService:
    """A node whose owner comes from a site's setup, with a rule that sends the front door to them."""
    svc = await node(roles={"adam": ["on-call", "ops"]}, **kw)
    await svc.set_up("hewie", setup(**OWNER), "service:onboard")
    await svc.set_recipient("front-door", rule(), "adam")
    return svc


async def test_a_role_taken_away_during_the_brief_leaves_the_step_to_the_process() -> None:
    steps = [{"name": "brief", "agent": "seer"}, {"name": "triage", "role": "on-call"}, {"name": "respond", "role": "ops"}]
    svc = await owned(processes={"alarm": {"steps": steps}}, triggers=[ALARMS | {"triage": False}])
    await deliver(svc, went_off("a-1"))
    [case] = svc.cases()
    await svc.set_up("hewie", setup(**OWNER | {"roles": {}}), "service:onboard")
    [brief] = svc.work_for("agent:seer")
    await svc.complete(brief.id, "agent:seer")
    assert [t["queue"] for t in svc.case_detail(case.id)["tasks"]] == ["agent:seer", "on-call"]
    assert [(p["case_id"], p["to"]) for p in await pages(svc)] == [(case.id, ["adam"])]


async def test_a_role_taken_away_while_a_knock_on_was_joined_leaves_its_case_to_the_process() -> None:
    svc = await owned()
    await deliver(svc, went_off("a-1", record="power"), went_off("a-2", root_entity="ent_F"))
    [root] = svc.cases()
    await svc.set_up("hewie", setup(**OWNER | {"roles": {}}), "service:onboard")
    await svc.decline(root.id, "adam")
    [case] = [c for c in svc.cases() if c.state is CaseState.OPEN]
    assert [t["queue"] for t in svc.case_detail(case.id)["tasks"]] == ["on-call"]
    assert [p["to"] for p in await pages(svc) if p["case_id"] == case.id] == [["adam"]]


@pytest.mark.parametrize("brief", [{"role": "agent:seer"}, {}])
async def test_a_step_in_an_agents_queue_stays_the_agents(brief: dict[str, str]) -> None:
    steps = [{"name": "brief"} | brief, {"name": "triage", "role": "on-call"}]
    svc = await node(processes={"alarm": {"steps": steps}}, triggers=[ALARMS | {"triage": False, "queue": "agent:seer"}])
    await svc.set_recipient("front-door", rule(), "adam")
    await deliver(svc, went_off("a-1"))
    [task] = svc.work_for("agent:seer")
    await svc.complete(task.id, "agent:seer")
    assert [t["queue"] for t in svc.case_detail(task.case_id)["tasks"]] == ["agent:seer", "owner"]


async def test_an_events_own_queue_never_stops_its_alarm() -> None:
    svc = await node(processes={"alarm": {"steps": [{"name": "triage"}]}})
    await svc.set_recipient("front-door", rule(), "adam")
    await deliver(svc, went_off("a-1", queue=3))  # the event's data is the case's
    assert [t.queue for t in svc.work_for("sam")] == ["owner"]


async def test_the_warning_speaks_of_signing_in_only_where_people_do() -> None:
    svc = await node(paging=None)
    [held, _] = (await svc.set_recipient("front-door", rule(to="ownr"), "adam")).warnings
    assert "'ownr'" in held and "sign" not in held
    svc = await node(paging=None, sign_in={"issuer": "https://id.example", "audience": ["conn"]})
    [held, _] = (await svc.set_recipient("front-door", rule(to="ownr"), "adam")).warnings
    assert "who signs in" in held


async def test_a_quiet_rule_opens_a_case_once_the_node_pages_nobody() -> None:
    db = Database("memory")
    await (await node(db)).set_recipient("front-door", rule(quiet=True), "adam")
    svc = await node(db, paging=None)
    await deliver(svc, went_off("a-1"))
    assert len(svc.cases()) == 1


def test_the_routes() -> None:
    callers = [
        {"name": "service:conn", "token": "c0nn", "may": ["setup"]},
        {"name": "agent:seer", "token": "s33r"},
    ]
    cfg = Config.model_validate(NODE | {"http": {"callers": callers}})
    c = TestClient(create_app(cfg, start=False))
    body = rule().model_dump()
    url = "/api/recipients/front-door"
    assert c.put(url, json=body, headers={"Authorization": "Bearer s33r"}).status_code == 403
    c.headers["Authorization"] = "Bearer c0nn"
    assert c.put(f"{url}?dry_run=true", json=body).json()["changed"] and c.get("/api/recipients").json() == []
    assert c.put(url, json=body).json() == {"alarm": "front-door", "changed": True, "version": 1, "warnings": []}
    assert c.get(url).json()["rule"] == body and len(c.get("/api/recipients").json()) == 1
    assert c.put(url, json=body | {"quiet": True}).status_code == 409
    assert c.put(f"{url}?version=1", json=body | {"to": "nobody"}).status_code == 422
    assert c.delete(url).status_code == 422 and c.delete(f"{url}?version=3").status_code == 409
    assert c.delete(f"{url}?version=1").json()["by"] == "service:conn"
    assert c.get(url).status_code == 404 and c.delete(f"{url}?version=1").status_code == 404


async def test_an_agent_never_decides_who_hears() -> None:
    svc = await node()
    await svc.set_recipient("front-door", rule(), "adam")
    asked = [
        svc.set_recipient("front-door", rule(quiet=True), "agent:seer", version=1),
        svc.remove_recipient("front-door", "Agent:seer", version=1),
        svc.set_up("hewie", setup(paging={}), "agent:seer"),
        svc.take_down("hewie", "agent:seer"),
    ]
    for ask in asked:
        with pytest.raises(WorkError, match="is an agent"):
            await ask
    assert svc.recipient("front-door").by == "adam" and svc.setups.all() == []


async def test_the_triggers_a_rule_can_name() -> None:
    def on(name: str, **kw: Any) -> dict[str, Any]:
        return {"name": name, "open": "relay.*.site.quiet", **kw}

    more = {
        "agents": {"steps": [{"name": "look", "agent": "seer"}, {"name": "fix", "role": "eng"}]},
        "kates": {"steps": [{"name": "do", "person": "kate"}]},
    }
    asked = [on("queued", queue="eng"), on("plain"), on("agent", process="agents"), on("kate", process="kates")]
    svc = await node(triggers=[ALARMS, *asked, on("broken", process="gone")], processes=NODE["processes"] | more)
    got = {t["name"]: (t["to"], t["person"]) for t in svc.triggers_for()}
    want = {"sigint-alarms": "on-call", "queued": "eng", "plain": svc.cfg.default_queue, "agent": "eng"}
    assert got == {k: (v, None) for k, v in want.items()} | {"kate": (None, "kate")}
    assert [t["name"] for t in svc.triggers_for("sigint.lake.alert.opened")] == ["sigint-alarms"]
    c = TestClient(create_app(Config.model_validate(NODE), start=False))
    assert c.get("/api/triggers?subject=ha.lake.state.changed").json() == []
    assert c.get("/api/triggers").json()[0]["when"] == {"data.class": "alarm"}
